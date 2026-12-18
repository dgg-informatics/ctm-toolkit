"""ctm-mm — MatchMiner import tooling CLI.

v2: the trial stages store to MongoDB only by default. Pass --out (or --out-prefix
for trials-diff) to also write a file. Two stages additionally drop a dated JSON
into a canonical directory: `ctm-mm trials-merge` writes the master backup to
MASTER_TRIAL_EXPORT_DIR, and `ctm-llm autofill-ctml` a copy of 04 to
AUTOFILL_EXPORT_DIR (both overridable with --out, suppress with --no-disk).

Usage:
  ctm-mm patients PATH/TO/patient_data.xlsx [options]
  ctm-mm trials [--amc [XML]] [--ct JSON] [--ddots [JSON]] [--west XLSX] [--out PATH]
  ctm-mm trials-diff [--new JSON] [--out-prefix PREFIX] [--master JSON] [--db NAME]
  ctm-mm trials-merge [--from COLLECTION] [--out JSON]

Options:
  --pt-uuid N[,N...]  Filter to one or more patients by pt_uuid, comma-separated (patients command)
  --out PATH     Also write output to this file (trial stages default to MongoDB only)
"""
import argparse
import logging
import sys

from ctm.cli.mm._shared import _AMC_FETCH, _DDOTS_FETCH, _WEST_DEFAULT, _resolve_out
from ctm.cli.mm.match_prep import _cmd_match_prep
from ctm.cli.mm.patients import (
    _build_extras,
    _cmd_load,
    _cmd_raw_to_mm,
    _resolve_patient_workbook,
    build_bundle,
)
from ctm.cli.mm.trials import (
    _cmd_add_manual,
    _cmd_trials,
    _cmd_trials_diff,
    _cmd_trials_filter,
    _cmd_trials_merge,
)
from ctm.logging_config import (
    add_logging_arguments,
    command_context,
    configure_logging,
    verbosity_from_args,
)
from ctm.paths import load_env

log = logging.getLogger(__name__)


# Re-exported: command_handlers() looks the handlers up here at call time, so tests
# and other commands can patch e.g. ``ctm.cli.mm._cmd_match_prep`` in one place.
__all__ = [
    "_AMC_FETCH", "_DDOTS_FETCH", "_WEST_DEFAULT", "_build_extras", "_cmd_add_manual",
    "_cmd_load", "_cmd_match_prep", "_cmd_raw_to_mm", "_cmd_trials", "_cmd_trials_diff",
    "_cmd_trials_filter", "_cmd_trials_merge", "_resolve_out", "_resolve_patient_workbook",
    "build_bundle", "build_parser", "command_handlers", "main",
]


def build_parser() -> argparse.ArgumentParser:
    """The full ctm-mm parser.

    Separate from ``main()`` so callers can build a subcommand's Namespace the
    way the CLI would — `ctm.pipeline.stages` runs these stages in-process, and the
    test suite does the same. Hand-rolling a Namespace means every new flag
    breaks a caller with an AttributeError; going through the parser keeps the
    defaults in one place.
    """
    parser = argparse.ArgumentParser(
        prog="ctm-mm",
        description="CTM → MatchMiner import tooling",
    )
    add_logging_arguments(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    p_patients = sub.add_parser(
        "patients",
        help="Normalize Excel template → matchminer-compatible JSON ({clinical, genomic})",
    )
    p_patients.add_argument("excel", metavar="EXCEL", nargs="?",
                            help="Path to the filled-in patient-data workbook (.xlsx). "
                                 "Omit to read the newest .xlsx in PATIENT_RAW_DIR. "
                                 "--source workbook only")
    p_patients.add_argument("--source", choices=("workbook", "straylight"), default="workbook",
                            help="Where patients come from: the Excel workbook (default), or "
                                 "straylight's patients and every lab's findings over "
                                 "PostgREST (beta; needs "
                                 "STRAYLIGHT_URL and STRAYLIGHT_API_KEY in .env, and sl registry "
                                 "run after the last sl ingest)")
    for name, which in (("patients", "_patient"), ("findings", "_interop_matchminer")):
        p_patients.add_argument(f"--{name}-csv", dest=f"{name}_csv", metavar="PATH",
                                help=f"With --source straylight and its partner flag: read the "
                                     f"<date>{which}.csv that sl export --format matchminer "
                                     "wrote, instead of the API")
    p_patients.add_argument("--pt-uuid", dest="pt_uuid", metavar="ID[,ID...]",
                            help="Filter to one or more patients by pt_uuid (comma-separated, e.g. "
                                 "pt_0000001,pt_0000002). With --source straylight, these are "
                                 "registry pt_uuids")
    p_patients.add_argument("--out", metavar="PATH",
                            help="Write the bundle here instead of the canonical "
                                 "PATIENT_EXPORT_DIR path")
    p_patients.add_argument("--disk", action=argparse.BooleanOptionalAction, default=None,
                            help="--no-disk prints the bundle to stdout instead of "
                                 "writing it (for piping)")

    p_trials = sub.add_parser(
        "trials",
        help="Normalize raw trial sources → MatchMiner CTML JSON",
    )
    p_trials.add_argument("--amc", metavar="XML", nargs="?", const=_AMC_FETCH,
                          help="Pull AMC trials from the OCTSU XML feed (override with "
                               "AMC_FEED_URL). Pass a path to read a local export instead")
    p_trials.add_argument("--ct", metavar="JSON", help="Path to ClinicalTrials.gov JSON (single study or search response)")
    # Optional value: bare --ddots queries the API, --ddots FILE replays a saved
    # response. Omitting it entirely still means "no sparrow-api trials this run",
    # so a forgotten flag never triggers a live pull.
    p_trials.add_argument("--ddots", metavar="JSON", nargs="?", const=_DDOTS_FETCH,
                          help="Pull the Sparrow trial list from the DDOTS API (needs "
                               "DDOTS_API_KEY and DDOTS_SECRET_KEY in .env). Pass a path to "
                               "replay a saved /protocol response instead. NCT numbers are "
                               "resolved against ClinicalTrials.gov; entity is 'sparrow-api'")
    p_trials.add_argument("--ddots-hospital-id", dest="ddots_hospital_id", metavar="ID",
                          default=None,
                          help="DDOTS hospital_id to scope a bare --ddots fetch (default: "
                               "DDOTS_HOSPITAL_ID, else 18 = Sparrow). The registry is shared "
                               "across institutions, so an unscoped query returns other "
                               "hospitals' protocols")
    p_trials.add_argument("--ddots-status-short", dest="ddots_status_short", metavar="CODE",
                          default="O",
                          help="DDOTS status_short filter for a bare --ddots fetch (default: O = open). "
                               "Pass an empty string for every status")
    p_trials.add_argument("--west", metavar="XLSX", nargs="?", const=_WEST_DEFAULT,
                          help="Path to the UMH-West trials Excel template (NCT numbers are "
                               "resolved against ClinicalTrials.gov). Pass the flag bare to "
                               "read the default location (override with WEST_TRIALS_PATH)")
    p_trials.add_argument("--out", metavar="PATH",
                          help="Write the MatchMiner CTML JSON output to this path")
    # v2: MongoDB only by default; pass --out (or --disk with --out) to also write a file.
    p_trials.add_argument("--disk", action=argparse.BooleanOptionalAction, default=None,
                          help="Force the JSON file output on/off (default: MongoDB only)")
    p_trials.add_argument("--db", metavar="NAME",
                          help="Override MONGO_DBNAME for this run's 00_raw_trials and "
                               "01_normalized_trials collections")
    p_trials.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                          help="Run date stamped on stored documents (default: today)")

    p_trials_diff = sub.add_parser(
        "trials-diff",
        help="Split a fresh trial normalization into unchanged/changed/deleted vs. the previous master",
    )
    p_trials_diff.add_argument("--new", metavar="JSON",
                               help="Fresh normalized trials JSON from ctm-mm trials. Omit to read "
                                    "the 01_normalized_trials collection instead")
    p_trials_diff.add_argument("--master", metavar="JSON",
                               help="Previous master trials JSON. Omit to read the master from "
                                    "MONGO_MASTER_COLLECTION in MONGO_MASTER_DBNAME instead")
    # Default True through the 1.x line so the file-based pipeline keeps working
    # v2: MongoDB only by default. Pass --out-prefix to also write the three files.
    p_trials_diff.add_argument("--disk", action=argparse.BooleanOptionalAction, default=None,
                               help="Force the JSON files on/off (default: MongoDB only)")
    p_trials_diff.add_argument("--out-prefix", metavar="PREFIX",
                               help="Output path prefix; writes PREFIX-unchanged.json, "
                                    "PREFIX-changed.json, PREFIX-deleted.json")
    p_trials_diff.add_argument("--db", metavar="NAME",
                               help="Override MONGO_DBNAME for this run's 02_diff_trials collection")
    p_trials_diff.add_argument("--master-db", dest="master_db", metavar="NAME",
                               help="Override MONGO_MASTER_DBNAME — the database the master is read from")
    p_trials_diff.add_argument("--master-collection", dest="master_collection", metavar="NAME",
                               help="Override MONGO_MASTER_COLLECTION (default 06_master_trials)")
    p_trials_diff.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                               help="Run date stamped on stored documents (default: today)")
    p_trials_diff.add_argument("--allow-empty-master", dest="allow_empty_master", action="store_true",
                               help="Permit an empty master; every trial routes to 'changed'. "
                                    "Only correct on the first-ever run")

    p_add_manual = sub.add_parser(
        "add-manual",
        help="Ingest a hand-edited trials file (exported from 06_master_trials) into "
             "05_manual_curated_trials, stamping curation provenance",
    )
    p_add_manual.add_argument("--trials", required=True, metavar="JSON",
                              help="Manually curated trials JSON — an exported 04_autofill_trials "
                                   "file with match clauses finalized by a human")
    p_add_manual.add_argument("--db", metavar="NAME",
                              help="Override MONGO_DBNAME for this run's 05_manual_curated_trials collection")
    p_add_manual.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                              help="Run date stamped on the storage envelope (default: today)")
    p_add_manual.add_argument("--curated-by-user", dest="curated_by_user", metavar="USER",
                              help="Curator account for provenance (default: the OS user; set this "
                                   "when running under a shared service account)")
    p_add_manual.add_argument("--curated-by", dest="curated_by", metavar="METHOD",
                              default="manual-edit",
                              help="Curation method recorded as curated_by (default: manual-edit)")

    p_trials_merge = sub.add_parser(
        "trials-merge",
        help="Merge the previous master, freshly curated trials (05), and the diff's deletions "
             "into 06_master_trials",
    )
    # Mongo flow (default): previous master from MONGO_MASTER_*; new curated from
    # 05; deletions from 02_diff_trials.
    p_trials_merge.add_argument("--db", metavar="NAME",
                                help="Override MONGO_DBNAME (holds 05_manual_curated_trials and "
                                     "02_diff_trials for this run)")
    p_trials_merge.add_argument("--master-db", dest="master_db", metavar="NAME",
                                help="Override MONGO_MASTER_DBNAME — where the previous master is read "
                                     "from and the new one written")
    p_trials_merge.add_argument("--master-collection", dest="master_collection", metavar="NAME",
                                help="Override MONGO_MASTER_COLLECTION (default 06_master_trials)")
    p_trials_merge.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                                help="Run date stamped on the new master's envelope (default: today)")
    p_trials_merge.add_argument("--out", metavar="JSON",
                                help="Also write the new master to this JSON file")
    p_trials_merge.add_argument("--allow-empty-master", dest="allow_empty_master", action="store_true",
                                help="Permit an empty previous master (first-ever master build)")
    p_trials_merge.add_argument("--from", dest="source_collection", metavar="COLLECTION",
                                choices=["05_manual_curated_trials", "04_autofill_trials"],
                                default="05_manual_curated_trials",
                                help="Where this run's new trials come from: 05_manual_curated_trials "
                                     "(manual edits, the default) or 04_autofill_trials (ctm-pipeline: "
                                     "stamped curated_by=auto; may be empty in a week with no changes)")

    p_trials_filter = sub.add_parser(
        "trials-filter",
        help="Derive 07_filtered_trials from 06_master_trials: one document per trial, "
             "chosen by source precedence (amc > sparrow-api > west)",
    )
    p_trials_filter.add_argument("--db", metavar="NAME",
                                 help="Override MONGO_DBNAME — this run's database, which "
                                      "also receives a copy of the filtered trials")
    p_trials_filter.add_argument("--master-db", dest="master_db", metavar="NAME",
                                 help="Override MONGO_MASTER_DBNAME — where the master is read "
                                      "from and the filtered collection is written")
    p_trials_filter.add_argument("--master-collection", dest="master_collection", metavar="NAME",
                                 help="Override MONGO_MASTER_COLLECTION (default 06_master_trials)")
    p_trials_filter.add_argument("--filtered-collection", dest="filtered_collection",
                                 metavar="NAME",
                                 help="Override MONGO_FILTERED_COLLECTION (default 07_filtered_trials)")
    p_trials_filter.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                                 help="Run date stamped on the storage envelope "
                                      "(default: inherited from the master)")
    p_trials_filter.add_argument("--out", metavar="JSON",
                                 help="Also write the filtered trials to this JSON file")

    p_load = sub.add_parser(
        "load",
        help="Ingest a ctm-mm patients JSON file into the patient database "
             "(clinical + genomic + patient_data)",
    )
    p_load.add_argument("--pt-data", dest="pt_data", required=True, metavar="JSON",
                        help="Output of `ctm-mm patients`: {clinical, genomic, extras}")
    p_load.add_argument("--patient-db", dest="patient_db", metavar="NAME",
                        help="Override MONGO_PATIENT_DBNAME for this run")
    p_load.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                        help="Date for the immutable snapshot collections (default: today)")
    p_load.add_argument("--disk", action="store_true",
                        help="Also split the payload to clinical/, genomic/, patient_data/ "
                             "folders (one JSON per doc — a matchengine-loadable fallback)")
    p_load.add_argument("--out-dir", dest="out_dir", metavar="DIR",
                        help="Directory for --disk output (default: PATIENT_EXPORT_DIR)")

    p_match = sub.add_parser(
        "match-prep",
        help="Assemble a frozen <date>_match db (trial + clinical + genomic) for "
             "matchengine; --run to also match",
    )
    p_match.add_argument("--match-db", dest="match_db", metavar="NAME",
                         help="Assembled match database name (default: <date>_match)")
    p_match.add_argument("--run-date", dest="run_date", metavar="YYYY-MM-DD",
                         help="Date for the match db name (default: today)")
    # Trial source: Mongo master (default) or a one-off file
    p_match.add_argument("--trial-db", dest="trial_db", metavar="NAME",
                         help="Source db for trials (default: MONGO_MASTER_DBNAME)")
    p_match.add_argument("--trial-collection", dest="trial_collection", metavar="NAME",
                         help="Source collection for trials (overrides both "
                              "MONGO_FILTERED_COLLECTION and MONGO_MASTER_COLLECTION; "
                              "default: 07_filtered_trials if present, else 06_master_trials)")
    p_match.add_argument("--trials-file", dest="trials_file", metavar="JSON",
                         help="One-off: read a trials JSON array from disk instead of Mongo")
    # Patient source: Mongo patient db (default) or a one-off patients bundle
    p_match.add_argument("--clinical-db", dest="clinical_db", metavar="NAME",
                         help="Source db for clinical (default: MONGO_PATIENT_DBNAME)")
    p_match.add_argument("--clinical-collection", dest="clinical_collection", metavar="NAME",
                         help="Source collection for clinical (default: latest_clinical)")
    p_match.add_argument("--genomic-db", dest="genomic_db", metavar="NAME",
                         help="Source db for genomic (default: MONGO_PATIENT_DBNAME)")
    p_match.add_argument("--genomic-collection", dest="genomic_collection", metavar="NAME",
                         help="Source collection for genomic (default: latest_genomic)")
    p_match.add_argument("--pt-data", dest="pt_data", metavar="JSON",
                         help="One-off: read a ctm-mm patients bundle {clinical, genomic, "
                              "extras} from disk (linked on the fly) instead of Mongo")
    p_match.add_argument("--config-path", dest="config_path", metavar="JSON",
                         help="matchengine config passed with --run (default: "
                              "MATCHENGINE_CONFIG, else matchengine's packaged one)")
    p_match.add_argument("--run", action="store_true",
                         help="Also run matchengine against the assembled db (uses .env-"
                              "derived SECRETS_JSON)")
    p_match.add_argument("--min-match-level", dest="min_match_level", type=int,
                         choices=[0, 1, 2, 3], default=0, metavar="N",
                         help="Only match trials whose match clause is at least this "
                              "specific: 0 all, 1 any criteria, 2 clinical beyond age, "
                              "3 genomic. Requires a collection carrying match_level "
                              "(07_filtered_trials)")

    return parser


def command_handlers() -> dict:
    """Subcommand name → handler, shared with `ctm.pipeline.stages`, which runs some of
    these as stages of a larger job.

    A function rather than a module constant because every handler is defined
    below this point in the file.
    """
    return {
        "patients": _cmd_raw_to_mm,
        "trials": _cmd_trials,
        "trials-diff": _cmd_trials_diff,
        "add-manual": _cmd_add_manual,
        "trials-merge": _cmd_trials_merge,
        "trials-filter": _cmd_trials_filter,
        "load": _cmd_load,
        "match-prep": _cmd_match_prep,
    }


def main() -> None:
    # load_env() first so .env can also carry the CTM_LOG_* settings.
    load_env()
    args = build_parser().parse_args()
    configure_logging(verbosity=verbosity_from_args(args))

    dispatch = command_handlers()
    with command_context(log, f"ctm-mm {args.command}"):
        # A subcommand may return an exit code rather than raise — match-prep
        # forwards matchengine's. Returning None means success, as most do.
        code = dispatch[args.command](args)
        if code:
            sys.exit(code)




if __name__ == "__main__":
    main()
