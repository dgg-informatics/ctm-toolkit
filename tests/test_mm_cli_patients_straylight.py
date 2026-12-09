"""`ctm-mm patients --source straylight`: straylight rows → the same bundle shape."""
import json
import logging

import pytest
from test_normalize_straylight import finding_row, report_row

from ctm.cli import mm as mm_cli
from ctm.patients.sources.straylight import reader as straylight


def _run(argv):
    args = mm_cli.build_parser().parse_args(argv)
    return mm_cli.command_handlers()[args.command](args)


@pytest.fixture
def rows(monkeypatch, tmp_path):
    """Serve fixed straylight rows; the list is mutable per test."""
    monkeypatch.setenv("PATIENT_EXPORT_DIR", str(tmp_path))
    served = {"reports": [report_row(report_patient_link={"pt_uuid": "reg-1"})],
              "findings": [finding_row()]}
    monkeypatch.setattr(straylight, "fetch_manual",
                        lambda **_: (served["reports"], served["findings"]))
    return served


def test_straylight_source_writes_bundle_keyed_by_registry_id(rows, tmp_path):
    out = tmp_path / "bundle.json"
    _run(["patients", "--source", "straylight", "--out", str(out)])
    bundle = json.loads(out.read_text())
    assert [c["SAMPLE_ID"] for c in bundle["clinical"]] == ["reg-1"]
    assert bundle["clinical"][0]["VITAL_STATUS"] == "alive"
    assert [g["SAMPLE_ID"] for g in bundle["genomic"]] == ["reg-1"]
    assert bundle["genomic"][0]["TRUE_HUGO_SYMBOL"] == "KRAS"
    assert list(bundle["extras"]["patients"]) == ["reg-1"]


def test_unlinked_reports_logged_as_warning_without_phi(rows, tmp_path, caplog):
    rows["reports"].append(report_row(report_uuid="r-unlinked", report_patient_link=None,
                                      first_name="Zelda", mrn="00999"))
    caplog.set_level(logging.INFO)
    _run(["patients", "--source", "straylight", "--out", str(tmp_path / "b.json")])
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("r-unlinked" in r.getMessage() and "1" in r.getMessage() for r in warnings)
    assert "Zelda" not in caplog.text
    assert "00999" not in caplog.text


def test_straylight_error_becomes_fail(monkeypatch, tmp_path, caplog):
    def boom(**_):
        raise straylight.StraylightError("/rest/v1/report_metadata → HTTP 401: JWT invalid")

    monkeypatch.setattr(straylight, "fetch_manual", boom)
    with pytest.raises(SystemExit):
        _run(["patients", "--source", "straylight", "--out", str(tmp_path / "b.json")])
    assert "401" in caplog.text


def test_no_manual_reports_fails(rows, tmp_path, caplog):
    rows["reports"].clear()
    with pytest.raises(SystemExit):
        _run(["patients", "--source", "straylight", "--out", str(tmp_path / "b.json")])
    assert "sl ingest --source manual" in caplog.text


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
