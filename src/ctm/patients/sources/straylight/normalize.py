"""straylight rows → ctm's Patient / ReportMetadata / Finding (beta).

straylight has already decided who each patient is, so this only renames columns. From
these models on, the straylight source runs exactly the workbook path's code, so every
matchengine rule stays in ``to_matchminer``.

The patient key is straylight's registry ``pt_uuid``, which becomes ``SAMPLE_ID``.
"""
from ctm.schemas.raw.normalized import Finding, Patient, ReportMetadata

SOURCE = "straylight"
# straylight has no vital status; matching assumes alive.
VITAL_STATUS = "alive"


def _patient(row: dict) -> Patient:
    sites = [s.strip() for s in (row.get("metastasis_sites") or "").split(",") if s.strip()]
    return Patient(**{**row, "metastasis_sites": sites, "vital_status": VITAL_STATUS, "source": SOURCE})


def to_models(patient_rows: list[dict], finding_rows: list[dict],
              pt_uuid_filter: set[str] | None = None,
              ) -> tuple[list[Patient], list[ReportMetadata], list[Finding]]:
    """``(patients, metadata, findings)``. Findings of patients not in ``patient_rows`` are
    dropped. A report is known only by its findings: one with none isn't in ``metadata``."""
    patients = [_patient(row) for row in patient_rows
                if pt_uuid_filter is None or row["pt_uuid"] in pt_uuid_filter]
    wanted = {p.pt_uuid for p in patients}

    reports: dict[str, ReportMetadata] = {}
    findings: list[Finding] = []
    for row in finding_rows:
        if row["pt_uuid"] not in wanted:
            continue
        finding = Finding(**{k: v for k, v in row.items() if k not in ("id", "lab")}, source=row["lab"])
        findings.append(finding)
        reports.setdefault(finding.report_uuid, ReportMetadata(
            report_uuid=finding.report_uuid, pt_uuid=finding.pt_uuid,
            source=finding.source, report_date=finding.report_date))
    return patients, list(reports.values()), findings
