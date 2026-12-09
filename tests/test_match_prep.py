"""Tests for ctm-mm match-prep — assemble a frozen match db (match/prep.py + _cmd)."""
import argparse
import json

import pytest

from ctm.match.prep import matchengine_command, synthesize_secrets

# ── synthesize_secrets ────────────────────────────────────────────────────────

def test_synthesize_secrets_from_host_port():
    config = {"uri": None, "host": "localhost", "port": 27018}
    assert synthesize_secrets(config, "2026-09-04_match") == {
        "MONGO_HOST": "localhost", "MONGO_PORT": 27018,
        "MONGO_DBNAME": "2026-09-04_match",
    }


def test_synthesize_secrets_parses_uri_with_credentials():
    config = {"uri": "mongodb://deemer:pw@host.example:27017/?authSource=admin"}
    s = synthesize_secrets(config, "2026-09-04_match")
    assert s["MONGO_HOST"] == "host.example"
    assert s["MONGO_PORT"] == 27017
    assert s["MONGO_DBNAME"] == "2026-09-04_match"
    assert s["MONGO_USERNAME"] == s["MONGO_RO_USERNAME"] == "deemer"
    assert s["MONGO_PASSWORD"] == s["MONGO_RO_PASSWORD"] == "pw"
    assert s["MONGO_AUTH_SOURCE"] == "admin"


def test_synthesize_secrets_defaults_authsource_to_admin_when_absent():
    """A URI with credentials but no authSource/db → matchengine must auth against
    admin (pymongo's default), not the target db name."""
    config = {"uri": "mongodb://deemer:pw@localhost:27017/"}
    s = synthesize_secrets(config, "2026-09-04_match")
    assert s["MONGO_AUTH_SOURCE"] == "admin"


def test_synthesize_secrets_uses_uri_default_db_as_authsource():
    config = {"uri": "mongodb://deemer:pw@localhost:27017/somedb"}
    assert synthesize_secrets(config, "2026-09-04_match")["MONGO_AUTH_SOURCE"] == "somedb"


def test_matchengine_command():
    assert matchengine_command("2026-09-04_match") == [
        "matchengine", "match", "--db", "2026-09-04_match"]


# ── matchengine config (2.7.2) ───────────────────────────────────────────────
# Precedence: --config-path, then MATCHENGINE_CONFIG, then matchengine's own
# packaged default (no flag passed at all).

def test_matchengine_command_passes_a_config_path():
    assert matchengine_command("2026-09-04_match", "/var/lib/ctm/config/matchminer-umich-config.json") == [
        "matchengine", "match", "--db", "2026-09-04_match",
        "--config-path", "/var/lib/ctm/config/matchminer-umich-config.json"]


def test_config_flag_wins_over_the_env(tmp_path, monkeypatch):
    from ctm.match.prep import resolve_matchengine_config

    flag, env = tmp_path / "flag.json", tmp_path / "env.json"
    flag.write_text("{}")
    env.write_text("{}")
    monkeypatch.setenv("MATCHENGINE_CONFIG", str(env))
    assert resolve_matchengine_config(str(flag)) == str(flag)


def test_config_from_the_env(tmp_path, monkeypatch):
    from ctm.match.prep import resolve_matchengine_config

    env = tmp_path / "env.json"
    env.write_text("{}")
    monkeypatch.setenv("MATCHENGINE_CONFIG", str(env))
    assert resolve_matchengine_config(None) == str(env)


def test_no_config_means_matchengines_default(monkeypatch):
    from ctm.match.prep import resolve_matchengine_config

    monkeypatch.delenv("MATCHENGINE_CONFIG", raising=False)
    assert resolve_matchengine_config(None) is None
    monkeypatch.setenv("MATCHENGINE_CONFIG", "")      # set but blank: same as unset
    assert resolve_matchengine_config(None) is None


def test_a_missing_config_file_fails_naming_it(tmp_path, monkeypatch, caplog):
    """A typo must not silently fall back to the packaged default, which has no
    _CURATED_METHOD ignore and so matches no AI-built clause."""
    from ctm.match.prep import resolve_matchengine_config

    monkeypatch.setenv("MATCHENGINE_CONFIG", str(tmp_path / "nope.json"))
    with pytest.raises(SystemExit):
        resolve_matchengine_config(None)
    assert "nope.json" in caplog.text and "MATCHENGINE_CONFIG" in caplog.text


def test_match_prep_accepts_config_path():
    from ctm.cli import mm as mm_cli

    parsed = mm_cli.build_parser().parse_args(["match-prep", "--config-path", "x.json"])
    assert parsed.config_path == "x.json"


# ── _cmd_match_prep against an in-memory fake client ──────────────────────────

def _matches(doc, query):
    """Minimal filter matcher — just enough of Mongo's query language for these
    fakes: exact equality, $exists, and $gte."""
    for field, cond in (query or {}).items():
        value = doc.get(field)
        if isinstance(cond, dict):
            if "$exists" in cond and cond["$exists"] != (field in doc):
                return False
            if "$gte" in cond and (value is None or value < cond["$gte"]):
                return False
        elif value != cond:
            return False
    return True


class _FakeCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def find(self, query=None):
        return [d for d in self.docs if _matches(d, query)]

    def count_documents(self, query=None, limit=0):
        matched = [d for d in self.docs if _matches(d, query)]
        return len(matched[:limit]) if limit else len(matched)

    def drop(self):
        self.docs = []

    def insert_many(self, docs):
        self.docs.extend(docs)


class _FakeDB:
    def __init__(self, collections=None):
        self.collections = {k: _FakeCollection(v) for k, v in (collections or {}).items()}

    def __getitem__(self, name):
        return self.collections.setdefault(name, _FakeCollection())

    def list_collection_names(self):
        return list(self.collections)


class _FakeClient:
    def __init__(self, dbs=None):
        self.dbs = {k: _FakeDB(v) for k, v in (dbs or {}).items()}

    def __getitem__(self, name):
        return self.dbs.setdefault(name, _FakeDB())


def _match_args(**over):
    d = {"match_db": None, "run_date": "2026-09-04", "trial_db": None,
         "trial_collection": None, "trials_file": None, "clinical_db": None,
         "clinical_collection": None, "genomic_db": None, "genomic_collection": None,
         "pt_data": None, "run": False, "min_match_level": 0}
    return argparse.Namespace(**{**d, **over})


def _base_env(monkeypatch):
    monkeypatch.setenv("MONGO_HOST", "localhost")
    monkeypatch.setenv("MONGO_PORT", "27018")
    monkeypatch.setenv("MONGO_MASTER_DBNAME", "latest_trials")
    monkeypatch.setenv("MONGO_PATIENT_DBNAME", "patients_dev")
    monkeypatch.delenv("MONGO_DBNAME", raising=False)


def test_match_prep_assembles_from_mongo_defaults(monkeypatch):
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    # sources: master trials + latest patient collections, with _id-bearing docs
    client = _FakeClient({
        "latest_trials": {"06_master_trials": [{"_id": 1, "protocol_no": "A"},
                                               {"_id": 2, "protocol_no": "B"}]},
        "patients_dev": {
            "latest_clinical": [{"_id": 10, "SAMPLE_ID": "pt_1", "BIRTH_DATE": "1957-04-28"}],
            "latest_genomic": [{"_id": 20, "SAMPLE_ID": "pt_1", "CLINICAL_ID": 10}],
        },
    })
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    mm_cli._cmd_match_prep(_match_args())

    match_db = client["2026-09-04_match"]
    assert [d["protocol_no"] for d in match_db["trial"].docs] == ["A", "B"]
    # clinical copied (id preserved) and healed with matchengine birthdate fields
    clin = match_db["clinical"].docs[0]
    assert clin["_id"] == 10 and clin["BIRTH_DATE_INT"] == 19570428
    # _id + CLINICAL_ID preserved through the copy → link survives
    assert match_db["genomic"].docs[0]["CLINICAL_ID"] == 10


def test_match_prep_from_files_links_pt_data(monkeypatch, tmp_path):
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    trials_file = tmp_path / "trials.json"
    trials_file.write_text(json.dumps([{"protocol_no": "X"}]))
    pt_file = tmp_path / "pts.json"
    pt_file.write_text(json.dumps({
        "clinical": [{"SAMPLE_ID": "pt_1"}],
        "genomic": [{"SAMPLE_ID": "pt_1", "TRUE_HUGO_SYMBOL": "KRAS"}],
        "extras": {"patients": {}},
    }))

    client = _FakeClient()
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    mm_cli._cmd_match_prep(_match_args(trials_file=str(trials_file), pt_data=str(pt_file)))

    match_db = client["2026-09-04_match"]
    assert [d["protocol_no"] for d in match_db["trial"].docs] == ["X"]
    # --pt-data path links genomic → clinical on the fly
    clinical_id = match_db["clinical"].docs[0]["_id"]
    assert match_db["genomic"].docs[0]["CLINICAL_ID"] == clinical_id


def test_match_prep_run_invokes_matchengine_with_synthesized_secrets(monkeypatch):
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    client = _FakeClient({
        "latest_trials": {"06_master_trials": []},
        "patients_dev": {"latest_clinical": [], "latest_genomic": []},
    })
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    calls = {}

    def _fake_run(cmd, env=None):
        calls["cmd"] = cmd
        calls["secrets"] = json.loads(env["SECRETS_JSON"])
        return argparse.Namespace(returncode=0)

    monkeypatch.setattr("subprocess.run", _fake_run)

    # Returned, not exited: ctm-match runs reports after this, so the process
    # must survive it. mm_cli.main() is what turns a non-zero code into an exit.
    assert mm_cli._cmd_match_prep(_match_args(run=True)) == 0
    assert calls["cmd"] == ["matchengine", "match", "--db", "2026-09-04_match"]
    assert calls["secrets"]["MONGO_DBNAME"] == "2026-09-04_match"


def test_match_prep_forwards_a_matchengine_failure(monkeypatch):
    """A non-zero code has to reach the caller — ctm-match refuses to advance
    its state on it, so a failed match is retried rather than recorded as done."""
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    monkeypatch.setattr("ctm.db.get_client", lambda config: _FakeClient({
        "latest_trials": {"06_master_trials": []},
        "patients_dev": {"latest_clinical": [], "latest_genomic": []},
    }))
    monkeypatch.setattr("subprocess.run",
                        lambda cmd, env=None: argparse.Namespace(returncode=3))

    assert mm_cli._cmd_match_prep(_match_args(run=True)) == 3


def test_match_prep_errors_without_master_db(monkeypatch):
    from ctm.cli import mm as mm_cli

    monkeypatch.setenv("MONGO_HOST", "localhost")
    monkeypatch.setenv("MONGO_PORT", "27018")
    monkeypatch.delenv("MONGO_DBNAME", raising=False)
    monkeypatch.delenv("MONGO_MASTER_DBNAME", raising=False)
    monkeypatch.setattr("ctm.db.get_client", lambda config: _FakeClient())

    with pytest.raises(SystemExit):
        mm_cli._cmd_match_prep(_match_args())


# ── resolve_trial_collection ───────────────────────────────────────────────────

def test_match_prep_prefers_filtered_collection():
    """07 is why matchengine stops seeing duplicates; the default must point there."""
    from ctm.match.prep import resolve_trial_collection
    config = {"master_collection": "06_master_trials",
              "filtered_collection": "07_filtered_trials"}
    assert resolve_trial_collection(config, override=None,
                                    existing={"06_master_trials", "07_filtered_trials"}) \
        == "07_filtered_trials"


def test_match_prep_falls_back_to_master_when_unfiltered():
    """An existing deployment that has not run trials-filter yet must keep working."""
    from ctm.match.prep import resolve_trial_collection
    config = {"master_collection": "06_master_trials",
              "filtered_collection": "07_filtered_trials"}
    assert resolve_trial_collection(config, override=None,
                                    existing={"06_master_trials"}) == "06_master_trials"


def test_match_prep_override_wins_over_both():
    from ctm.match.prep import resolve_trial_collection
    config = {"master_collection": "06_master_trials",
              "filtered_collection": "07_filtered_trials"}
    assert resolve_trial_collection(config, override="my_trials",
                                    existing={"06_master_trials", "07_filtered_trials"}) \
        == "my_trials"


# ── match_level_query ───────────────────────────────────────────────────────

def test_match_level_query_zero_means_no_filter():
    from ctm.match.prep import match_level_query
    assert match_level_query(0) is None


def test_match_level_query_builds_gte():
    from ctm.match.prep import match_level_query
    assert match_level_query(1) == {"match_level": {"$gte": 1}}
    assert match_level_query(2) == {"match_level": {"$gte": 2}}
    assert match_level_query(3) == {"match_level": {"$gte": 3}}


# ── --min-match-level in _cmd_match_prep ───────────────────────────────────

def test_match_prep_min_match_level_filters_trials(monkeypatch):
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    client = _FakeClient({
        "latest_trials": {"06_master_trials": [
            {"_id": 1, "protocol_no": "A", "match_level": 1},
            {"_id": 2, "protocol_no": "B", "match_level": 2},
        ]},
        "patients_dev": {"latest_clinical": [], "latest_genomic": []},
    })
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    mm_cli._cmd_match_prep(_match_args(min_match_level=2))

    match_db = client["2026-09-04_match"]
    assert [d["protocol_no"] for d in match_db["trial"].docs] == ["B"]


def test_match_prep_min_match_level_zero_copies_everything(monkeypatch):
    """Default 0 must reproduce today's unfiltered behaviour exactly."""
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    client = _FakeClient({
        "latest_trials": {"06_master_trials": [
            {"_id": 1, "protocol_no": "A", "match_level": 1},
            {"_id": 2, "protocol_no": "B", "match_level": 2},
        ]},
        "patients_dev": {"latest_clinical": [], "latest_genomic": []},
    })
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    mm_cli._cmd_match_prep(_match_args())

    match_db = client["2026-09-04_match"]
    assert [d["protocol_no"] for d in match_db["trial"].docs] == ["A", "B"]


def test_match_prep_min_match_level_errors_when_field_absent(monkeypatch):
    """Without the guard, this would silently copy zero trials and produce an
    empty match run with no explanation."""
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    client = _FakeClient({
        "latest_trials": {"06_master_trials": [{"_id": 1, "protocol_no": "A"}]},
        "patients_dev": {"latest_clinical": [], "latest_genomic": []},
    })
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    with pytest.raises(SystemExit) as exc:
        mm_cli._cmd_match_prep(_match_args(min_match_level=2))

    assert exc.value.code == 1


def test_match_prep_min_match_level_errors_when_collection_empty(monkeypatch):
    """An empty source collection is a different problem from a partially-stamped
    one and must say so, not claim it "does not carry match_level"."""
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    client = _FakeClient({
        "latest_trials": {"06_master_trials": []},
        "patients_dev": {"latest_clinical": [], "latest_genomic": []},
    })
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    with pytest.raises(SystemExit) as exc:
        mm_cli._cmd_match_prep(_match_args(min_match_level=2))

    assert exc.value.code == 1


def test_match_prep_min_match_level_errors_on_partial_stamp(monkeypatch):
    """An existence probe would pass this (some docs carry match_level) and then
    silently drop the unstamped ones from the $gte filter — must refuse instead."""
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    client = _FakeClient({
        "latest_trials": {"06_master_trials": [
            {"_id": 1, "protocol_no": "A", "match_level": 3},
            {"_id": 2, "protocol_no": "B"},
        ]},
        "patients_dev": {"latest_clinical": [], "latest_genomic": []},
    })
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    with pytest.raises(SystemExit) as exc:
        mm_cli._cmd_match_prep(_match_args(min_match_level=2))

    assert exc.value.code == 1
    # nothing was copied — the guard fires before any Mongo write
    assert client["2026-09-04_match"]["trial"].docs == []


# ── --min-match-level with --trials-file ────────────────────────────────────

def test_match_prep_trials_file_ignores_min_match_level_at_zero(monkeypatch, tmp_path):
    """At the default 0, the --trials-file path behaves exactly as before."""
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    trials_file = tmp_path / "trials.json"
    trials_file.write_text(json.dumps([{"protocol_no": "A"}, {"protocol_no": "B"}]))
    client = _FakeClient()
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    mm_cli._cmd_match_prep(_match_args(trials_file=str(trials_file)))

    match_db = client["2026-09-04_match"]
    assert [d["protocol_no"] for d in match_db["trial"].docs] == ["A", "B"]


def test_match_prep_trials_file_errors_when_no_match_level(monkeypatch, tmp_path):
    """The flag must not be silently ignored on the file path: if no trial in the
    file carries match_level, refuse rather than copy everything unfiltered."""
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    trials_file = tmp_path / "trials.json"
    trials_file.write_text(json.dumps([{"protocol_no": "A"}, {"protocol_no": "B"}]))
    client = _FakeClient()
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    with pytest.raises(SystemExit) as exc:
        mm_cli._cmd_match_prep(_match_args(trials_file=str(trials_file), min_match_level=2))

    assert exc.value.code == 1
    assert client["2026-09-04_match"]["trial"].docs == []


def test_match_prep_trials_file_filters_by_match_level(monkeypatch, tmp_path):
    from ctm.cli import mm as mm_cli

    _base_env(monkeypatch)
    trials_file = tmp_path / "trials.json"
    trials_file.write_text(json.dumps([
        {"protocol_no": "A", "match_level": 1},
        {"protocol_no": "B", "match_level": 2},
        {"protocol_no": "C", "match_level": 3},
    ]))
    client = _FakeClient()
    monkeypatch.setattr("ctm.db.get_client", lambda config: client)

    mm_cli._cmd_match_prep(_match_args(trials_file=str(trials_file), min_match_level=2))

    match_db = client["2026-09-04_match"]
    assert [d["protocol_no"] for d in match_db["trial"].docs] == ["B", "C"]
