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
