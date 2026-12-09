"""straylight rows → ctm's Patient / ReportMetadata / Finding (beta).

The rows are what ``ctm.patients.sources.straylight.reader.fetch_manual`` reads: ``report_metadata`` with
its ``report_patient_link`` embedded, and ``interop_matchminer``. From these
models on, the straylight source runs exactly the workbook path's code, so every
matchengine rule stays in ``to_matchminer``.

The patient key is straylight's **registry** ``pt_uuid`` (``report_patient_link``),
which becomes ``SAMPLE_ID``. A report with no link (an ``sl registry`` conflict,
or registry not re-run since ingest) is skipped with its findings, and so is one
with no ``report_date``; both are returned so the caller can warn.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from ctm.schemas.raw.models import _to_date
from ctm.schemas.raw.normalized import Finding, Patient, ReportMetadata

SOURCE = "straylight"
# straylight's report_metadata has no vital status; matching assumes alive.
VITAL_STATUS = "alive"


@dataclass
class StraylightModels:
    patients: list[Patient] = field(default_factory=list)
    metadata: list[ReportMetadata] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    unlinked: list[str] = field(default_factory=list)   # report_uuids with no registry pt_uuid
    undated: list[str] = field(default_factory=list)    # report_uuids with no report_date


def link_pt_uuid(row: dict) -> str | None:
    """The registry pt_uuid from the embedded one-to-one link: object, list, or nothing."""
    link = row.get("report_patient_link")
    if isinstance(link, list):
        link = link[0] if link else None
    pt_uuid = (link or {}).get("pt_uuid")
    return str(pt_uuid) if pt_uuid else None


def _date(text: str | None) -> date | None:
    """The workbook path's parser: ISO, 15-Mar-60 or 03/15/1960, else None. straylight
    keeps ``dob`` as the text typed into the workbook, so it must never raise."""
    return _to_date(text)


def _patient(pt_uuid: str, row: dict) -> Patient:
    sites = [s.strip() for s in (row.get("metastasis_sites") or "").split(",") if s.strip()]
    raw = {"source_patient_id": row["source_patient_id"]} if row.get("source_patient_id") else {}
    return Patient(
        pt_uuid=pt_uuid,
        mrn=row.get("mrn"),
        first_name=row.get("first_name"),
        last_name=row.get("last_name"),
        dob=_date(row.get("dob")),
        sex=row.get("gender"),
        vital_status=VITAL_STATUS,
        entity=row.get("entity"),
        primary_dx=row.get("primary_dx"),
        oncotree_primary_diagnosis=row.get("oncotree_primary_diagnosis"),
        metastasis_sites=sites,
        referring_clinician=row.get("referring_clinician"),
        source=SOURCE,
        trb_date=_date(row.get("trb_date")),
        raw=raw,
    )


def to_models(report_rows: list[dict], finding_rows: list[dict],
              pt_uuid_filter: set[str] | None = None) -> StraylightModels:
    out = StraylightModels()
    kept: dict[str, ReportMetadata] = {}
    rows_by_pt: dict[str, list[dict]] = defaultdict(list)

    for row in report_rows:
        report_uuid = str(row["report_uuid"])
        pt_uuid = link_pt_uuid(row)
        if pt_uuid is None:
            out.unlinked.append(report_uuid)
            continue
        if _date(row.get("report_date")) is None:
            out.undated.append(report_uuid)
            continue
        if pt_uuid_filter is not None and pt_uuid not in pt_uuid_filter:
            continue
        kept[report_uuid] = ReportMetadata(
            report_uuid=report_uuid,
            pt_uuid=pt_uuid,
            source=row.get("company") or "manual",
            test_name=row.get("test_name"),
            unique_test_id=row.get("lab_report_id"),
            unique_test_id_source=row.get("lab_report_id_field"),
            ordering_physician=row.get("ordering_physician"),
            report_date=_date(row["report_date"]),
        )
        rows_by_pt[pt_uuid].append(row)

    for pt_uuid, rows in rows_by_pt.items():
        newest = max(rows, key=lambda r: (r["report_date"], r.get("ingested_at") or ""))
        out.patients.append(_patient(pt_uuid, newest))
    out.metadata = list(kept.values())

    for row in finding_rows:
        report = kept.get(str(row["report_uuid"]))
        if report is None:
            continue
        out.findings.append(Finding(
            pt_uuid=report.pt_uuid,
            report_uuid=report.report_uuid,
            source=report.source,
            report_date=report.report_date,
            biomarker=row.get("biomarker"),
            variant_category=row.get("variant_category"),
            protein_change=row.get("protein_change"),
            cnv_call=row.get("cnv_call"),
            signature_level=row.get("signature_level"),
            wildtype=row.get("wildtype"),
            nucleotide_change=row.get("nucleotide_change"),
        ))
    return out
