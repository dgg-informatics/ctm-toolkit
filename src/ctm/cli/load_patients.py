"""ctm-load-patients — workbook in, patient database updated, bundle on disk.

Two stages that were always run together: normalize the workbook to a
``{clinical, genomic, extras}`` bundle, then ingest that bundle into the patient
database. Splitting them meant copying a generated path from the first command
into the second by hand, which is the kind of step that gets skipped — and a
skipped patient load is exactly the failure the whole reconcile design exists to
catch, since the next match then runs against a stale cohort.

The bundle is written to disk *before* it is loaded, deliberately. It is the
lossless record of the workbook, so a patient database that is dropped or
re-loaded can be rebuilt from it without going back to whoever assembled the
spreadsheet.

Usage:
  ctm-load-patients                       the newest .xlsx in PATIENT_RAW_DIR
  ctm-load-patients --workbook PATH       a specific workbook
  ctm-load-patients --source straylight   patients and findings from straylight (beta)
  ctm-load-patients --source straylight --patients-csv P --findings-csv F
                                          the same, from sl export's CSVs
  ctm-load-patients --dry-run             list the stages, change nothing

``--source straylight`` (beta) reads straylight's ``interop_matchminer_*``
views, every lab included, over PostgREST
(``ctm.patients.sources.straylight.reader``) instead of a workbook. ``SAMPLE_ID`` is
then straylight's registry ``pt_uuid``, so run ``sl registry`` after ``sl ingest`` first.
"""
import argparse
import logging
import os
import sys
from datetime import date
from pathlib import Path

from ctm.logging_config import (
    add_logging_arguments,
    command_context,
    configure_logging,
    fail,
    log_event,
    verbosity_from_args,
)
from ctm.paths import load_env, patient_export_dir, patient_raw_dir
from ctm.patients.sources.straylight import reader as straylight
from ctm.pipeline.stages import Stage, newest_file, run_stages

log = logging.getLogger(__name__)


def resolve_workbook(explicit: str | None) -> Path:
    """The workbook to ingest: the one named, else the newest in PATIENT_RAW_DIR.

    "Newest" is modification time, not the date in the filename — the filename
    carries no meaning here, unlike a curated trials file whose prefix names its
    run. Note that a plain ``cp`` sets mtime to now, so copying in an older
    workbook makes it the newest; ``cp -p`` preserves the original.
    """
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            fail("file not found: %s", path)
        return path
    return newest_file(patient_raw_dir(), "*.xlsx", "patient workbook (.xlsx)")


def resolve_bundle(explicit: str | None, run_date: str) -> Path:
    """Where the bundle goes: the path named, else PATIENT_EXPORT_DIR/<run-date>_patients.json.

    The default refuses to overwrite. A second load on the same day would replace
    that day's bundle, the lossless record of the earlier workbook. Naming
    ``--out`` explicitly is the way to overwrite on purpose.
    """
    if explicit:
        return Path(explicit).expanduser()
    bundle = patient_export_dir() / f"{run_date}_patients.json"
    if bundle.exists():
        fail("%s already exists — a second load today would overwrite it. "
             "Pass --out to write elsewhere (or to overwrite on purpose)", bundle)
    return bundle


def build_stages(workbook: Path | None, bundle: Path, args) -> list[Stage]:
    """Normalize, then load. The bundle path is computed here and passed to both,
    so the second stage reads exactly what the first wrote rather than guessing
    at a generated name."""
    from ctm.cli import mm as mm_cli

    def mm(*argv):
        parsed = mm_cli.build_parser().parse_args(argv)
        return lambda: mm_cli.command_handlers()[parsed.command](parsed)

    if args.source == "straylight":
        normalize = ["patients", "--source", "straylight", "--out", str(bundle)]
        normalize_label = "ctm-mm patients --source straylight"
    else:
        normalize = ["patients", str(workbook), "--out", str(bundle)]
        normalize_label = f"ctm-mm patients {workbook.name}"
    if args.pt_uuid:
        normalize += ["--pt-uuid", args.pt_uuid]
    if args.patients_csv or args.findings_csv:
        normalize += ["--patients-csv", args.patients_csv or "", "--findings-csv", args.findings_csv or ""]

    load = ["load", "--pt-data", str(bundle)]
    if args.patient_db:
        load += ["--patient-db", args.patient_db]
    if args.run_date:
        load += ["--run-date", args.run_date]

    return [
        Stage(normalize_label, mm(*normalize)),
        Stage(f"ctm-mm load {bundle.name}", mm(*load)),
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ctm-load-patients",
        description="Normalize patients (from a workbook, or from straylight) and load them "
                    "into the patient database",
    )
    parser.add_argument("--source", choices=("workbook", "straylight"), default="workbook",
                        help="workbook (default) or straylight: patients and every lab's "
                             "findings over PostgREST (beta; needs STRAYLIGHT_URL and "
                             "STRAYLIGHT_API_KEY, and sl registry run after the last sl ingest)")
    parser.add_argument("--workbook", metavar="PATH",
                        help="Patient workbook (default: newest .xlsx in PATIENT_RAW_DIR). "
                             "--source workbook only")
    parser.add_argument("--out", metavar="PATH",
                        help="Normalized bundle path "
                             "(default: PATIENT_EXPORT_DIR/<run-date>_patients.json)")
    parser.add_argument("--patients-csv", dest="patients_csv", metavar="PATH",
                        help="With --source straylight: the sl export CSVs instead of the API "
                             "(give --findings-csv too)")
    parser.add_argument("--findings-csv", dest="findings_csv", metavar="PATH")
    parser.add_argument("--pt-uuid", dest="pt_uuid", metavar="ID[,ID...]",
                        help="Only these patients, comma-separated (registry pt_uuids "
                             "with --source straylight)")
    parser.add_argument("--patient-db", dest="patient_db", metavar="NAME",
                        help="Patient database (default: MONGO_PATIENT_DBNAME)")
    parser.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                        help="Dates the bundle and the snapshot collections "
                             "(default: today)")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true",
                        help="List the stages without running them")
    add_logging_arguments(parser)
    return parser


def main(argv: list[str] | None = None) -> None:
    load_env()
    args = build_parser().parse_args(argv)
    configure_logging(verbosity=verbosity_from_args(args))

    with command_context(log, "ctm-load-patients"):
        if args.source == "straylight" and args.workbook:
            fail("--workbook is for --source workbook; drop it with --source straylight")
        run_date = args.run_date or date.today().isoformat()
        if args.source == "straylight":
            workbook = None
            bundle = resolve_bundle(args.out, run_date)
            # The URL only, minus any user:password@ — the key never reaches a log line.
            url = straylight.safe_url(os.environ.get("STRAYLIGHT_URL") or "STRAYLIGHT_URL unset")
            log_event(log, "patients.begin", "Loading from straylight (%s) → %s", url, bundle,
                      source="straylight", bundle=str(bundle), run_date=run_date)
        else:
            workbook = resolve_workbook(args.workbook)
            bundle = resolve_bundle(args.out, run_date)
            log_event(log, "patients.begin", "Loading %s → %s", workbook.name, bundle,
                      source="workbook", workbook=str(workbook), bundle=str(bundle),
                      run_date=run_date)

        code = run_stages(build_stages(workbook, bundle, args), dry_run=args.dry_run)
        if code:
            sys.exit(code)
        if not args.dry_run:
            log_event(log, "patients.complete",
                      "Patients loaded — ctm-match will pick them up. Bundle: %s",
                      bundle, bundle=str(bundle), run_date=run_date)


if __name__ == "__main__":
    main()
