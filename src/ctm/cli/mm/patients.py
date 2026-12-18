"""ctm-mm patients and ctm-mm load: workbook/straylight → bundle → MongoDB."""
import json
import logging
from collections import defaultdict
from datetime import date
from pathlib import Path

from ctm.cli.mm._shared import _resolve_out
from ctm.logging_config import (
    fail,
    log_event,
)
from ctm.paths import (
    patient_export_dir,
    patient_raw_dir,
)

log = logging.getLogger(__name__)


def _build_extras(patients: list, metadata: list, findings: list) -> dict:
    """Lossless per-patient rollup — the ``patient_data`` collection. Every
    normalized field plus each row's ``raw`` catch-all is serialized, so the
    whole workbook survives here even though the matchminer clinical/genomic
    docs only carry the matchable subset."""
    patients_out = {}
    for patient in patients:
        pt_uuid = patient.pt_uuid
        sample_id = patient.pt_uuid   # matches clinical/genomic SAMPLE_ID; no PHI in the key

        findings_by_report: dict[str, list] = {}
        for f in [f for f in findings if f.pt_uuid == pt_uuid]:
            findings_by_report.setdefault(f.report_uuid, []).append(f.model_dump())

        pt_metadata = [m for m in metadata if m.pt_uuid == pt_uuid]
        reports = [
            {**m.model_dump(), "findings": findings_by_report.get(m.report_uuid, [])}
            for m in pt_metadata
        ]

        patients_out[sample_id] = {"patient": patient.model_dump(), "reports": reports}

    return {"patients": patients_out}


def build_bundle(patients: list, metadata: list, findings: list) -> dict:
    """``{clinical, genomic, extras}`` from normalized models — shared by every
    patient source, so the workbook and straylight paths cannot drift apart."""
    from ctm.patients.to_matchminer import (
        latest_genomic_docs,
        to_clinical,
        to_genomic_docs,
    )

    findings_by_pt: dict[str, list] = defaultdict(list)
    for f in findings:
        findings_by_pt[f.pt_uuid].append(f)

    metadata_by_pt: dict[str, list] = defaultdict(list)
    for m in metadata:
        metadata_by_pt[m.pt_uuid].append(m)

    all_clinical: list[dict] = []
    all_genomic: list[dict] = []

    for patient in patients:
        pt_findings = findings_by_pt[patient.pt_uuid]
        pt_meta = metadata_by_pt[patient.pt_uuid]

        # The patient's most recent report.
        newest = patient.latest_report_date or max((m.report_date for m in pt_meta), default=None)
        report_date = newest.isoformat() if newest else None

        clinical = to_clinical(patient, report_date=report_date)
        genomic = to_genomic_docs(patient, pt_findings, clinical_id=None)

        all_clinical.append(clinical)
        all_genomic.extend(genomic)

        # pt_uuid only — never the MRN. This line now lands in a log file that
        # outlives the terminal, and the clinical/genomic docs are PHI-free for
        # the same reason.
        log_event(log, "patients.genomic_built",
                  "  pt_uuid=%s  → %d genomic doc(s)", patient.pt_uuid, len(genomic),
                  pt_uuid=patient.pt_uuid, genomic_docs=len(genomic))

    # Only the newest report's doc per variant goes to matching; the older rows
    # remain in patient_data.
    return {
        "clinical": all_clinical,
        "genomic": latest_genomic_docs(all_genomic),
        "extras": _build_extras(patients, metadata, findings),
    }


def _read_workbook_patients(args, pt_uuid_filter) -> tuple[list, list, list]:
    from ctm.patients.sources.workbook.reader import read_and_normalize

    excel_path = _resolve_patient_workbook(args.excel)
    log.info(f"Reading {excel_path} ...")
    return read_and_normalize(excel_path, pt_uuid_filter=pt_uuid_filter)


def _read_straylight_patients(args, pt_uuid_filter) -> tuple[list, list, list]:
    """Patients and every lab's findings from straylight (beta). ``straylight.fetch_patients``
    is looked up on the module so tests can replace it."""
    from ctm.patients.sources.straylight import reader as straylight
    from ctm.patients.sources.straylight.normalize import to_models

    if args.excel:
        fail("EXCEL is for --source workbook; drop it with --source straylight")
    try:
        if args.patients_csv:
            patient_rows, finding_rows = straylight.read_csvs(args.patients_csv, args.findings_csv)
        else:
            patient_rows, finding_rows = straylight.fetch_patients()
    except straylight.StraylightError as exc:
        fail("straylight: %s", exc)
    except OSError as exc:
        fail("straylight CSV: %s", exc)
    # Loading nothing would empty the patient collections.
    if not patient_rows or not finding_rows:
        fail("straylight returned %d patient(s) with a diagnosis and %d finding(s) — "
             "did sl ingest --source manual and sl registry run?", len(patient_rows), len(finding_rows))
    log_event(log, "straylight.fetched", "  straylight: %d patient(s), %d finding row(s)",
              len(patient_rows), len(finding_rows),
              patients=len(patient_rows), findings=len(finding_rows))

    return to_models(patient_rows, finding_rows, pt_uuid_filter=pt_uuid_filter)


def _cmd_raw_to_mm(args) -> None:
    if (args.patients_csv or args.findings_csv) and not (
            args.patients_csv and args.findings_csv and args.source == "straylight"):
        fail("--patients-csv and --findings-csv go together, with --source straylight")
    pt_uuid_filter = (
        {u.strip() for u in args.pt_uuid.split(",") if u.strip()}
        if args.pt_uuid else None
    )

    read = _read_straylight_patients if args.source == "straylight" else _read_workbook_patients
    patients, metadata, findings = read(args, pt_uuid_filter)

    if not patients:
        fail("no patients found (check --pt-uuid or pt_general sheet)")

    log_event(log, "patients.read",
              "  %d patient(s)  %d report(s)  %d finding(s)",
              len(patients), len(metadata), len(findings),
              patients=len(patients), reports=len(metadata), findings=len(findings))

    output = build_bundle(patients, metadata, findings)
    json_str = json.dumps(output, indent=2, default=str)

    # Canonical dated export by default — the disk copy that makes the patient
    # database rebuildable.
    out_path = _resolve_out(
        args, patient_export_dir() / f"{date.today().isoformat()}_patients.json")
    if out_path is None:
        fail("refusing to print patient bundle to stdout; write to a file instead")
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json_str)
    log_event(log, "patients.exported", "Saved → %s", out_path,
              path=str(out_path), patients=len(patients))


def _resolve_patient_workbook(explicit: str | None) -> Path:
    """The workbook to normalize: the path given, else the newest in
    ``PATIENT_RAW_DIR``. Shares ``newest_file`` with ``ctm-load-patients``, which
    resolves its workbook the same way."""
    from ctm.pipeline.stages import newest_file

    if explicit:
        path = Path(explicit)
        if not path.exists():
            fail(f"file not found: {path}")
        return path

    workbook = newest_file(patient_raw_dir(), "*.xlsx", "patient workbook (.xlsx)")
    log_event(log, "patients.workbook", "Using %s", workbook, path=str(workbook))
    return workbook



def _cmd_load(args) -> None:
    from ctm import db as ctm_db
    from ctm.patients.load import DOC_SETS, export_to_disk, prepare

    path = Path(args.pt_data)
    if not path.exists():
        fail(f"file not found: {path}")

    try:
        prepared = prepare(json.loads(path.read_text()))
    except ValueError as exc:
        fail(str(exc))

    config = ctm_db.mongo_config(require_dbname=False)
    patient_db = args.patient_db or config["patient_dbname"]
    if not patient_db:
        fail("set MONGO_PATIENT_DBNAME in .env, or pass --patient-db")

    if prepared.orphans:
        log.warning(f"  {len(prepared.orphans)} genomic SAMPLE_ID(s) have no clinical "
              f"doc — kept without a CLINICAL_ID (unmatchable): {prepared.orphans}")

    run_date = args.run_date or date.today().isoformat()
    database = ctm_db.get_database(config, patient_db)
    doc_sets = {
        "clinical": prepared.clinical,
        "genomic": prepared.genomic,
        "patient_data": prepared.patient_data,
    }
    for base in DOC_SETS:
        docs = doc_sets[base]
        for name in (f"{run_date}_{base}", f"latest_{base}"):
            ctm_db.overwrite_collection(database, name, docs)
        log_event(log, "db.stored", "Stored %d → %s.%s_%s (+ latest_%s)",
                  len(docs), patient_db, run_date, base, base,
                  count=len(docs), database=patient_db,
                  collection=f"{run_date}_{base}", stage="load")

    if args.disk:
        out_dir = Path(args.out_dir) if args.out_dir else patient_export_dir()
        counts = export_to_disk(json.loads(path.read_text()), out_dir)
        for base in DOC_SETS:
            log.info(f"Wrote {counts[base]} file(s) → {out_dir / base}/")


