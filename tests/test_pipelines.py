"""The two multi-stage pipelines, and the step runner underneath them.

These used to be bash in /usr/local/bin, untested and unversioned. The
behaviours that matter are stop-at-first-failure and a non-zero exit (which is
what turns a failed cron run into mail). ctm-pipeline and ctm-apply-edits have
their own file, test_ctm_pipeline.py.
"""
import logging
import os

import pytest

from ctm.pipeline.stages import Stage, newest_file, run_stages

# ── The step runner ──────────────────────────────────────────────────────────

def test_stages_run_in_order():
    seen = []
    assert run_stages([
        Stage("one", lambda: seen.append(1)),
        Stage("two", lambda: seen.append(2)),
    ]) == 0
    assert seen == [1, 2]


def test_a_failure_stops_the_run_and_returns_its_code():
    """Every stage consumes the previous one's output, so carrying on past a
    failure produces a master built from half a run."""
    seen = []
    code = run_stages([
        Stage("one", lambda: seen.append(1)),
        Stage("two", lambda: 3),
        Stage("three", lambda: seen.append(3)),
    ])
    assert code == 3
    assert seen == [1], "the stage after the failure must not have run"


def test_dry_run_executes_nothing():
    seen = []
    assert run_stages([Stage("one", lambda: seen.append(1))], dry_run=True) == 0
    assert seen == []


def test_a_failure_is_logged_at_error_with_the_stage_name(caplog):
    """Under cron the console line is all that reaches the mail."""
    run_stages([Stage("ctm-llm general", lambda: 1)])
    failures = [r for r in caplog.records if getattr(r, "event", None) == "stage.failed"]
    assert failures and failures[0].levelname == "ERROR"
    assert failures[0].stage == "ctm-llm general"


# ── newest_file ──────────────────────────────────────────────────────────────


def test_newest_file_skips_excel_lock_files(tmp_path):
    (tmp_path / "real.xlsx").write_text("x")
    (tmp_path / "~$real.xlsx").write_text("lock")
    assert newest_file(tmp_path, "*.xlsx", "workbook").name == "real.xlsx"


def test_newest_file_fails_naming_the_directory(tmp_path, caplog):
    with pytest.raises(SystemExit):
        newest_file(tmp_path, "*.json", "curated trials file")
    assert str(tmp_path) in caplog.text
    assert "curated trials file" in caplog.text


# ── CTM_ENV_FILE ─────────────────────────────────────────────────────────────

def test_ctm_env_file_is_loaded_explicitly(tmp_path, monkeypatch):
    """cron runs with a home directory as cwd, so find_dotenv can never reach
    /etc/ctm/.env — naming it is what lets the entry points replace the shell
    wrapper that used to source it."""
    from ctm.paths import load_env

    env_file = tmp_path / "server.env"
    env_file.write_text("CTM_TEST_SENTINEL=from-the-file\n")
    monkeypatch.setenv("CTM_ENV_FILE", str(env_file))
    monkeypatch.delenv("CTM_TEST_SENTINEL", raising=False)

    assert load_env() == env_file
    assert os.environ["CTM_TEST_SENTINEL"] == "from-the-file"


def test_an_exported_value_still_wins_over_the_file(tmp_path, monkeypatch):
    from ctm.paths import load_env

    env_file = tmp_path / "server.env"
    env_file.write_text("CTM_TEST_SENTINEL=from-the-file\n")
    monkeypatch.setenv("CTM_ENV_FILE", str(env_file))
    monkeypatch.setenv("CTM_TEST_SENTINEL", "exported")
    load_env()
    assert os.environ["CTM_TEST_SENTINEL"] == "exported"


def test_a_missing_ctm_env_file_is_loud(tmp_path, monkeypatch):
    """Silently ignoring it would make every variable missing, and each command
    would fail separately on whichever one it happened to need first."""
    from ctm.paths import load_env

    monkeypatch.setenv("CTM_ENV_FILE", str(tmp_path / "nope.env"))
    with pytest.raises(ValueError, match="not a file"):
        load_env()


# ── ctm-load-patients ────────────────────────────────────────────────────────

def _patient_args(**kwargs):
    import argparse

    base = {"workbook": None, "out": None, "pt_uuid": None, "patient_db": None,
            "run_date": None, "dry_run": False, "source": "workbook",
            "patients_csv": None, "findings_csv": None}
    return argparse.Namespace(**{**base, **kwargs})


def test_load_patients_threads_one_bundle_path_through_both_stages(tmp_path):
    """The bug this pipeline exists to remove: the load stage reading a path it
    guessed rather than the one the normalize stage actually wrote."""
    from ctm.cli import load_patients as load_patients_cli
    from ctm.cli import mm as mm_cli

    workbook = tmp_path / "2026-10-05-patients.xlsx"
    workbook.touch()
    bundle = tmp_path / "2026-10-05_patients.json"

    stages = load_patients_cli.build_stages(workbook, bundle, _patient_args())
    assert [s.label for s in stages] == [
        f"ctm-mm patients {workbook.name}", f"ctm-mm load {bundle.name}"]

    normalize = mm_cli.build_parser().parse_args(
        ["patients", str(workbook), "--out", str(bundle)])
    load = mm_cli.build_parser().parse_args(["load", "--pt-data", str(bundle)])
    assert normalize.out == load.pt_data == str(bundle)


def test_load_patients_passes_optional_flags_on(tmp_path):
    from ctm.cli import load_patients as load_patients_cli
    from ctm.cli import mm as mm_cli

    workbook = tmp_path / "wb.xlsx"
    workbook.touch()
    load_patients_cli.build_stages(
        workbook, tmp_path / "b.json",
        _patient_args(pt_uuid="pt_1,pt_2", patient_db="patients_test",
                      run_date="2026-10-05"))
    parsed = mm_cli.build_parser().parse_args(
        ["load", "--pt-data", "b.json", "--patient-db", "patients_test",
         "--run-date", "2026-10-05"])
    assert parsed.patient_db == "patients_test"
    assert parsed.run_date == "2026-10-05"


def test_load_patients_rejects_a_missing_explicit_workbook(tmp_path, caplog):
    from ctm.cli import load_patients as load_patients_cli

    with pytest.raises(SystemExit):
        load_patients_cli.resolve_workbook(str(tmp_path / "nope.xlsx"))
    assert "not found" in caplog.text


def test_load_patients_refuses_to_overwrite_todays_bundle(tmp_path, monkeypatch, caplog):
    """A second same-day load would silently replace the morning's bundle."""
    from ctm.cli import load_patients as load_patients_cli

    monkeypatch.setenv("PATIENT_EXPORT_DIR", str(tmp_path))
    (tmp_path / "2026-10-05_patients.json").touch()
    with pytest.raises(SystemExit):
        load_patients_cli.resolve_bundle(None, "2026-10-05")
    assert "already exists" in caplog.text
    assert load_patients_cli.resolve_bundle(str(tmp_path / "x.json"), "2026-10-05")


# ── ctm-load-patients --source straylight (beta) ─────────────────────────────

@pytest.fixture
def quiet_main(monkeypatch, tmp_path):
    """Run load_patients_cli.main without touching .env or the real log setup."""
    from ctm.cli import load_patients as load_patients_cli

    monkeypatch.setattr(load_patients_cli, "load_env", lambda: None)
    monkeypatch.setattr(load_patients_cli, "configure_logging", lambda **_: None)
    monkeypatch.setenv("PATIENT_EXPORT_DIR", str(tmp_path))
    monkeypatch.setenv("STRAYLIGHT_URL", "http://localhost:8000")
    return load_patients_cli.main


def test_load_patients_straylight_stages(tmp_path):
    from ctm.cli import load_patients as load_patients_cli
    from ctm.cli import mm as mm_cli

    bundle = tmp_path / "2026-12-09_patients.json"
    stages = load_patients_cli.build_stages(
        None, bundle, _patient_args(source="straylight", pt_uuid="reg-1"))
    assert [s.label for s in stages] == [
        "ctm-mm patients --source straylight", f"ctm-mm load {bundle.name}"]
    parsed = mm_cli.build_parser().parse_args(
        ["patients", "--source", "straylight", "--out", str(bundle), "--pt-uuid", "reg-1"])
    assert (parsed.source, parsed.excel, parsed.pt_uuid) == ("straylight", None, "reg-1")


def test_load_patients_workbook_with_straylight_source_fails(quiet_main, caplog):
    with pytest.raises(SystemExit):
        quiet_main(["--source", "straylight", "--workbook", "x.xlsx"])
    assert "--workbook" in caplog.text


def test_load_patients_default_source_is_workbook():
    from ctm.cli import load_patients as load_patients_cli

    assert load_patients_cli.build_parser().parse_args([]).source == "workbook"


def test_load_patients_straylight_dry_run_lists_stages(quiet_main, monkeypatch, caplog):
    from ctm.patients.sources.straylight import reader as straylight

    def must_not_fetch(**_):
        raise AssertionError("a dry run must not call straylight")

    monkeypatch.setattr(straylight, "fetch_patients", must_not_fetch)
    caplog.set_level(logging.INFO)
    quiet_main(["--source", "straylight", "--dry-run"])
    assert "ctm-mm patients --source straylight" in caplog.text
    assert "http://localhost:8000" in caplog.text


def test_load_patients_straylight_begin_line_hides_credentials(quiet_main, monkeypatch, caplog):
    monkeypatch.setenv("STRAYLIGHT_URL", "postgresql://user:s3cret@localhost:5432/postgres")
    caplog.set_level(logging.INFO)
    quiet_main(["--source", "straylight", "--dry-run"])
    assert "s3cret" not in caplog.text
    assert "localhost:5432" in caplog.text
