"""straylight rows → ctm's Patient / ReportMetadata / Finding."""
from datetime import date
from pathlib import Path

from ctm.cli.mm.patients import build_bundle
from ctm.patients.sources.straylight.normalize import to_models
from ctm.patients.sources.workbook.reader import read_and_normalize

FIXTURE = Path(__file__).parent / "fixtures" / "test-pt-data-latest.xlsx"


def patient_row(**kw):
    row = {
        "pt_uuid": "p1", "mrn": "00123", "first_name": "Ada", "last_name": "Lovelace",
        "dob": "1960-05-04", "sex": "Female", "entity": "amc",
        "oncotree_primary_diagnosis": "Breast", "primary_dx": "breast ca",
        "metastasis_sites": None, "referring_clinician": None, "trb_date": None,
        "latest_report_date": "2026-01-01",
    }
    return {**row, **kw}


def finding_row(**kw):
    row = {"id": 1, "pt_uuid": "p1", "report_uuid": "r1", "lab": "manual", "report_date": "2026-01-01",
           "biomarker": "KRAS", "variant_category": "MUTATION", "protein_change": "p.G12D",
           "nucleotide_change": None, "cnv_call": None, "signature_level": None, "wildtype": "False"}
    return {**row, **kw}


def test_field_mapping():
    [p], [m], [f] = to_models([patient_row(metastasis_sites="liver, bone", trb_date="2026-02-03")],
                              [finding_row()])
    assert (p.pt_uuid, p.mrn, p.first_name, p.last_name) == ("p1", "00123", "Ada", "Lovelace")
    assert (p.sex, p.dob, p.trb_date) == ("Female", date(1960, 5, 4), date(2026, 2, 3))
    assert (p.entity, p.oncotree_primary_diagnosis, p.primary_dx) == ("amc", "Breast", "breast ca")
    assert (p.vital_status, p.source, p.metastasis_sites) == ("alive", "straylight", ["liver", "bone"])
    assert p.latest_report_date == date(2026, 1, 1)

    assert (m.report_uuid, m.pt_uuid, m.source, m.report_date) == ("r1", "p1", "manual", date(2026, 1, 1))
    assert (f.pt_uuid, f.report_uuid, f.source, f.report_date) == ("p1", "r1", "manual", date(2026, 1, 1))
    assert (f.biomarker, f.variant_category, f.protein_change) == ("KRAS", "MUTATION", "p.G12D")


def test_findings_from_every_report_and_lab_are_kept():
    _, metadata, findings = to_models([patient_row()], [
        finding_row(), finding_row(id=2, biomarker="TP53"),
        finding_row(id=3, report_uuid="r2", lab="caris", report_date="2026-06-01")])
    assert [(m.report_uuid, m.source) for m in metadata] == [("r1", "manual"), ("r2", "caris")]
    assert [(f.report_uuid, f.biomarker) for f in findings] == [("r1", "KRAS"), ("r1", "TP53"), ("r2", "KRAS")]


def test_findings_of_patients_not_loaded_are_dropped():
    """Patients with no diagnosis aren't fetched, but their findings are."""
    patients, metadata, findings = to_models(
        [patient_row()], [finding_row(), finding_row(id=2, pt_uuid="p2", report_uuid="r2")])
    assert [p.pt_uuid for p in patients] == ["p1"]
    assert [m.report_uuid for m in metadata] == ["r1"]
    assert [f.report_uuid for f in findings] == ["r1"]


def test_pt_uuid_filter():
    patients, metadata, findings = to_models(
        [patient_row(), patient_row(pt_uuid="p2")],
        [finding_row(), finding_row(id=2, pt_uuid="p2", report_uuid="r2")], pt_uuid_filter={"p2"})
    assert [p.pt_uuid for p in patients] == ["p2"]
    assert [m.report_uuid for m in metadata] == ["r2"]
    assert [f.report_uuid for f in findings] == ["r2"]


# ── equivalence with the workbook path ───────────────────────────────────────

_STRAYLIGHT_WILDTYPE = {"true": "True", "false": "False", "indeterminate": "Indeterminate"}


def _as_straylight(patients, metadata, findings):
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    patient_rows = [patient_row(
        pt_uuid="reg-" + p.pt_uuid, mrn=p.mrn, first_name=p.first_name, last_name=p.last_name,
        dob=iso(p.dob), sex=p.sex, entity=p.entity,
        oncotree_primary_diagnosis=p.oncotree_primary_diagnosis, primary_dx=p.primary_dx,
        metastasis_sites=", ".join(p.metastasis_sites) or None,
        referring_clinician=p.referring_clinician, trb_date=iso(p.trb_date),
        latest_report_date=iso(max((m.report_date for m in metadata if m.pt_uuid == p.pt_uuid), default=None)))
        for p in patients]
    finding_rows = [finding_row(
        id=i, pt_uuid="reg-" + f.pt_uuid, report_uuid=f.report_uuid, report_date=iso(f.report_date),
        biomarker=f.biomarker, variant_category=f.variant_category, protein_change=f.protein_change,
        nucleotide_change=f.nucleotide_change, cnv_call=f.cnv_call, signature_level=f.signature_level,
        wildtype=_STRAYLIGHT_WILDTYPE.get(f.wildtype, f.wildtype))
        for i, f in enumerate(findings)]
    return patient_rows, finding_rows


def _docs(patients, metadata, findings):
    bundle = build_bundle(patients, metadata, findings)

    def scrub(d):
        d = {k: v for k, v in d.items() if k not in ("_updated", "CLINICAL_ID", "VITAL_STATUS")}
        d["SAMPLE_ID"] = d["SAMPLE_ID"].removeprefix("reg-")
        return d

    key = lambda d: (d["SAMPLE_ID"], d.get("TRUE_HUGO_SYMBOL") or "",  # noqa: E731
                     d.get("VARIANT_CATEGORY") or "", d.get("TRUE_PROTEIN_CHANGE") or "",
                     str(d.get("CNV_CALL")), str(d.get("MMR_STATUS")))
    return (sorted(map(scrub, bundle["clinical"]), key=key), sorted(map(scrub, bundle["genomic"]), key=key))


def test_matches_workbook_path():
    workbook = read_and_normalize(FIXTURE)
    assert workbook[2], "fixture has findings, or this test proves nothing"
    assert _docs(*to_models(*_as_straylight(*workbook))) == _docs(*workbook)
