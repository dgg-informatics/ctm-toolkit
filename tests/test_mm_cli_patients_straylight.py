"""`ctm-mm patients --source straylight`: straylight rows → the same bundle shape."""
import json

import pytest
from test_normalize_straylight import finding_row, patient_row

from ctm.cli import mm as mm_cli
from ctm.patients.sources.straylight import reader as straylight


def _run(argv):
    args = mm_cli.build_parser().parse_args(argv)
    return mm_cli.command_handlers()[args.command](args)


@pytest.fixture
def rows(monkeypatch, tmp_path):
    """Serve fixed straylight rows; the list is mutable per test."""
    monkeypatch.setenv("PATIENT_EXPORT_DIR", str(tmp_path))
    served = {"patients": [patient_row(pt_uuid="reg-1", latest_report_date="2026-06-01")],
              "findings": [finding_row(pt_uuid="reg-1")]}
    monkeypatch.setattr(straylight, "fetch_patients",
                        lambda **_: (served["patients"], served["findings"]))
    return served


def test_straylight_source_writes_bundle_keyed_by_registry_id(rows, tmp_path):
    out = tmp_path / "bundle.json"
    _run(["patients", "--source", "straylight", "--out", str(out)])
    bundle = json.loads(out.read_text())
    assert [c["SAMPLE_ID"] for c in bundle["clinical"]] == ["reg-1"]
    assert bundle["clinical"][0]["VITAL_STATUS"] == "alive"
    assert bundle["clinical"][0]["REPORT_DATE"] == "2026-06-01"   # the newest report, even one with no findings
    assert [g["SAMPLE_ID"] for g in bundle["genomic"]] == ["reg-1"]
    assert bundle["genomic"][0]["TRUE_HUGO_SYMBOL"] == "KRAS"
    assert list(bundle["extras"]["patients"]) == ["reg-1"]


def test_straylight_error_becomes_fail(monkeypatch, tmp_path, caplog):
    def boom(**_):
        raise straylight.StraylightError("/rest/v1/patient → HTTP 401: JWT invalid")

    monkeypatch.setattr(straylight, "fetch_patients", boom)
    with pytest.raises(SystemExit):
        _run(["patients", "--source", "straylight", "--out", str(tmp_path / "b.json")])
    assert "401" in caplog.text


@pytest.mark.parametrize("empty", ["patients", "findings"])
def test_nothing_from_straylight_fails_before_writing(rows, tmp_path, caplog, empty):
    """Loading nothing would empty the patient collections."""
    rows[empty].clear()
    with pytest.raises(SystemExit):
        _run(["patients", "--source", "straylight", "--out", str(tmp_path / "b.json")])
    assert "sl registry" in caplog.text
    assert not (tmp_path / "b.json").exists()


def test_straylight_pt_uuid_filter_no_match_fails(rows, tmp_path, caplog):
    with pytest.raises(SystemExit):
        _run(["patients", "--source", "straylight", "--pt-uuid", "nope",
              "--out", str(tmp_path / "b.json")])
    assert "no patients found" in caplog.text


def test_excel_with_straylight_source_fails(rows, caplog):
    with pytest.raises(SystemExit):
        _run(["patients", "x.xlsx", "--source", "straylight"])
    assert "EXCEL" in caplog.text


def test_default_source_is_workbook():
    args = mm_cli.build_parser().parse_args(["patients"])
    assert args.source == "workbook"


def test_csvs_instead_of_the_api(monkeypatch, tmp_path):
    def must_not_fetch(**_):
        raise AssertionError("with CSVs, the API is not called")

    monkeypatch.setattr(straylight, "fetch_patients", must_not_fetch)
    (tmp_path / "p.csv").write_text("pt_uuid,oncotree_primary_diagnosis,latest_report_date\nreg-1,Breast,2026-06-01\n")
    (tmp_path / "f.csv").write_text("id,pt_uuid,report_uuid,lab,report_date,biomarker,variant_category,wildtype\n"
                                    "1,reg-1,r1,caris,2026-06-01,KRAS,MUTATION,False\n")
    out = tmp_path / "bundle.json"
    _run(["patients", "--source", "straylight", "--patients-csv", str(tmp_path / "p.csv"),
          "--findings-csv", str(tmp_path / "f.csv"), "--out", str(out)])
    bundle = json.loads(out.read_text())
    assert [g["TRUE_HUGO_SYMBOL"] for g in bundle["genomic"]] == ["KRAS"]


def test_csvs_need_both_files_and_the_straylight_source(caplog):
    for argv in (["--source", "straylight", "--patients-csv", "p.csv"], ["--patients-csv", "p.csv", "--findings-csv", "f.csv"]):
        with pytest.raises(SystemExit):
            _run(["patients", *argv])
    assert "--patients-csv and --findings-csv" in caplog.text
