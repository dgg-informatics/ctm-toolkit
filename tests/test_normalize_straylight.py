"""straylight rows → ctm's Patient / ReportMetadata / Finding."""
from datetime import date
from pathlib import Path

from ctm.patients.sources.straylight.normalize import link_pt_uuid, to_models
from ctm.patients.sources.workbook.reader import read_and_normalize
from ctm.patients.to_matchminer import latest_genomic_docs, to_clinical, to_genomic_docs

FIXTURE = Path(__file__).parent / "fixtures" / "test-pt-data-latest.xlsx"


def report_row(**kw):
    row = {
        "report_uuid": "r1", "lab_report_id": "rp_0000001",
        "lab_report_id_field": "report_metadata.report_uuid",
        "source_patient_id": "pt_0000001", "company": "caris", "test_name": "MI Profile",
        "ordering_physician": "Dr. X", "report_date": "2026-01-01",
        "ingested_at": "2026-12-08T10:00:00+00:00", "mrn": "00123", "first_name": "Ada",
        "last_name": "Lovelace", "dob": "1960-05-04", "gender": "Female",
        "trb_date": None, "entity": "amc", "oncotree_primary_diagnosis": "Breast",
        "primary_dx": "breast ca", "metastasis_sites": None, "referring_clinician": None,
        "report_patient_link": {"pt_uuid": "p1"},
    }
    return {**row, **kw}


def finding_row(**kw):
    row = {"id": 1, "report_uuid": "r1", "biomarker": "KRAS", "variant_category": "MUTATION",
           "protein_change": "p.G12D", "nucleotide_change": None, "cnv_call": None,
           "signature_level": None, "wildtype": "False"}
    return {**row, **kw}


def test_link_shapes():
    assert link_pt_uuid({"report_patient_link": {"pt_uuid": "p1"}}) == "p1"
    assert link_pt_uuid({"report_patient_link": [{"pt_uuid": "p1"}]}) == "p1"
    assert link_pt_uuid({"report_patient_link": None}) is None
    assert link_pt_uuid({"report_patient_link": []}) is None
    assert link_pt_uuid({"report_patient_link": {"pt_uuid": None}}) is None
    assert link_pt_uuid({}) is None


def test_unlinked_report_and_its_findings_are_skipped():
    out = to_models(
        [report_row(), report_row(report_uuid="r2", report_patient_link=None)],
        [finding_row(), finding_row(id=2, report_uuid="r2")])
    assert [p.pt_uuid for p in out.patients] == ["p1"]
    assert [m.report_uuid for m in out.metadata] == ["r1"]
    assert [f.report_uuid for f in out.findings] == ["r1"]
    assert out.unlinked == ["r2"]


def test_report_without_date_is_skipped():
    out = to_models(
        [report_row(), report_row(report_uuid="r2", report_date=None)],
        [finding_row(), finding_row(id=2, report_uuid="r2")])
    assert out.undated == ["r2"]
    assert [m.report_uuid for m in out.metadata] == ["r1"]
    assert [f.report_uuid for f in out.findings] == ["r1"]


def test_patient_comes_from_newest_report():
    out = to_models([report_row(entity="old", report_date="2026-01-01"),
                     report_row(report_uuid="r2", entity="new", report_date="2026-06-01")], [])
    assert out.patients[0].entity == "new"

    tie = to_models([report_row(entity="first", ingested_at="2026-12-08T10:00:00+00:00"),
                     report_row(report_uuid="r2", entity="second",
                                ingested_at="2026-12-08T11:00:00+00:00")], [])
    assert tie.patients[0].entity == "second"


def test_field_mapping():
    out = to_models([report_row(metastasis_sites="liver, bone", trb_date="2026-02-03")],
                    [finding_row()])
    p = out.patients[0]
    assert p.pt_uuid == "p1"
    assert p.sex == "Female"
    assert p.dob == date(1960, 5, 4)
    assert p.trb_date == date(2026, 2, 3)
    assert p.vital_status == "alive"
    assert p.source == "straylight"
    assert p.raw == {"source_patient_id": "pt_0000001"}
    assert p.metastasis_sites == ["liver", "bone"]
    assert (p.mrn, p.first_name, p.last_name) == ("00123", "Ada", "Lovelace")
    assert (p.entity, p.oncotree_primary_diagnosis, p.primary_dx) == ("amc", "Breast", "breast ca")

    m = out.metadata[0]
    assert (m.report_uuid, m.pt_uuid, m.source) == ("r1", "p1", "caris")
    assert m.unique_test_id == "rp_0000001"
    assert m.unique_test_id_source == "report_metadata.report_uuid"
    assert m.report_date == date(2026, 1, 1)
    assert (m.test_name, m.ordering_physician) == ("MI Profile", "Dr. X")

    f = out.findings[0]
    assert (f.pt_uuid, f.report_uuid, f.source, f.report_date) == ("p1", "r1", "caris", date(2026, 1, 1))
    assert (f.biomarker, f.variant_category, f.protein_change) == ("KRAS", "MUTATION", "p.G12D")


def test_wildtype_casing():
    out = to_models([report_row()], [finding_row(wildtype="True"),
                                     finding_row(id=2, wildtype="Indeterminate")])
    assert [f.wildtype for f in out.findings] == ["true", "indeterminate"]


def test_pt_uuid_filter():
    out = to_models(
        [report_row(), report_row(report_uuid="r2", report_patient_link={"pt_uuid": "p2"})],
        [finding_row(), finding_row(id=2, report_uuid="r2")], pt_uuid_filter={"p2"})
    assert [p.pt_uuid for p in out.patients] == ["p2"]
    assert [m.report_uuid for m in out.metadata] == ["r2"]
    assert [f.report_uuid for f in out.findings] == ["r2"]


# ── equivalence with the workbook path ───────────────────────────────────────

_STRAYLIGHT_WILDTYPE = {"true": "True", "false": "False", "indeterminate": "Indeterminate"}


def _as_straylight(patients, metadata, findings):
    by_pt = {p.pt_uuid: p for p in patients}
    reports = []
    for m in metadata:
        p = by_pt[m.pt_uuid]
        reports.append(report_row(
            report_uuid=m.report_uuid, lab_report_id=m.report_uuid,
            source_patient_id=p.pt_uuid, company=m.source, test_name=m.test_name,
            ordering_physician=m.ordering_physician, report_date=m.report_date.isoformat(),
            mrn=p.mrn, first_name=p.first_name, last_name=p.last_name,
            dob=p.dob.isoformat() if p.dob else None, gender=p.sex,
            trb_date=p.trb_date.isoformat() if p.trb_date else None, entity=p.entity,
            oncotree_primary_diagnosis=p.oncotree_primary_diagnosis, primary_dx=p.primary_dx,
            metastasis_sites=", ".join(p.metastasis_sites) or None,
            referring_clinician=p.referring_clinician,
            report_patient_link={"pt_uuid": "reg-" + p.pt_uuid}))
    rows = [finding_row(
        id=i, report_uuid=f.report_uuid, biomarker=f.biomarker,
        variant_category=f.variant_category, protein_change=f.protein_change,
        nucleotide_change=f.nucleotide_change, cnv_call=f.cnv_call,
        signature_level=f.signature_level,
        wildtype=_STRAYLIGHT_WILDTYPE.get(f.wildtype, f.wildtype))
        for i, f in enumerate(findings)]
    return reports, rows


def _docs(patients, metadata, findings):
    clinical, genomic = [], []
    for p in patients:
        dates = [m.report_date for m in metadata if m.pt_uuid == p.pt_uuid]
        clinical.append(to_clinical(p, report_date=max(dates).isoformat() if dates else None))
        genomic.extend(to_genomic_docs(p, [f for f in findings if f.pt_uuid == p.pt_uuid]))
    genomic = latest_genomic_docs(genomic)

    def scrub(d):
        d = {k: v for k, v in d.items() if k not in ("_updated", "CLINICAL_ID", "VITAL_STATUS")}
        d["SAMPLE_ID"] = d["SAMPLE_ID"].removeprefix("reg-")
        return d

    key = lambda d: (d["SAMPLE_ID"], d.get("TRUE_HUGO_SYMBOL") or "",  # noqa: E731
                     d.get("VARIANT_CATEGORY") or "", d.get("TRUE_PROTEIN_CHANGE") or "",
                     str(d.get("CNV_CALL")), str(d.get("MMR_STATUS")))
    return (sorted(map(scrub, clinical), key=key), sorted(map(scrub, genomic), key=key))


def test_matches_workbook_path():
    patients, metadata, findings = read_and_normalize(FIXTURE)
    assert findings, "fixture has findings, or this test proves nothing"
    out = to_models(*_as_straylight(patients, metadata, findings))
    assert not out.unlinked and not out.undated
    workbook_clinical, workbook_genomic = _docs(patients, metadata, findings)
    sl_clinical, sl_genomic = _docs(out.patients, out.metadata, out.findings)
    assert sl_clinical == workbook_clinical
    assert sl_genomic == workbook_genomic


def test_text_dob_parses_like_the_workbook_and_never_crashes():
    """straylight keeps dob as the text typed into the workbook; one odd cell must
    not abort the load (and drag the DOB into a traceback in the run log)."""
    out = to_models([report_row(dob="03/15/1960"),
                     report_row(report_uuid="r2", dob="sometime in 1960",
                                report_patient_link={"pt_uuid": "p2"})], [])
    dobs = {p.pt_uuid: p.dob for p in out.patients}
    assert dobs == {"p1": date(1960, 3, 15), "p2": None}
