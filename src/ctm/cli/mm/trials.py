"""ctm-mm trials, trials-diff, add-manual, trials-merge, trials-filter."""
import json
import logging
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from ctm.cli.mm._shared import _AMC_FETCH, _DDOTS_FETCH, _WEST_DEFAULT, _resolve_out
from ctm.logging_config import (
    fail,
    log_event,
)
from ctm.paths import (
    master_trial_export_dir,
    west_trials_path,
)

log = logging.getLogger(__name__)


def _cmd_trials(args) -> None:
    from ctm import db as ctm_db
    from ctm.trials.sources.amc.to_ctml import to_ctml_dict as amc_to_ctml
    from ctm.trials.sources.amc.to_raw import load as load_amc
    from ctm.trials.sources.ctgov.to_ctml import to_ctml_dict as ctgov_to_ctml
    from ctm.trials.sources.ctgov.to_raw import from_search_response, from_study

    config = ctm_db.mongo_config()

    trials: list[dict] = []

    if args.amc:
        from ctm.trials.sources.amc import to_raw as amc_xml_to_raw

        if args.amc == _AMC_FETCH:
            log.info("Fetching the AMC XML feed ...")
            try:
                raw_trials = amc_xml_to_raw.fetch()
            except RuntimeError as exc:
                fail(str(exc))
        else:
            amc_path = Path(args.amc)
            if not amc_path.exists():
                fail(f"file not found: {amc_path}")
            log.info(f"Reading AMC XML {amc_path} ...")
            raw_trials = load_amc(amc_path)

        log_event(log, "trials.source", "  %d AMC trial(s)", len(raw_trials),
                  source="amc", count=len(raw_trials))
        trials.extend(amc_to_ctml(t) for t in raw_trials)

    if args.ct:
        from ctm.schemas.raw.models import RawCTGovTrial
        ct_path = Path(args.ct)
        if not ct_path.exists():
            fail(f"file not found: {ct_path}")
        log.info(f"Reading CTGov JSON {ct_path} ...")
        data = json.loads(ct_path.read_text())
        # Three accepted formats:
        #   - RawCTGovTrial dump (from ctm-fetch, has flat "nct_id" key)
        #   - CTGov API single study response (has "protocolSection" key)
        #   - CTGov API search response (has "studies" key)
        if "nct_id" in data:
            raw_ct = [RawCTGovTrial.model_validate(data)]
        elif "studies" in data:
            raw_ct = from_search_response(data)
        else:
            raw_ct = [from_study(data)]
        log_event(log, "trials.source", "  %d CTGov trial(s)", len(raw_ct),
                  source="ctgov", count=len(raw_ct))
        trials.extend(ctgov_to_ctml(t) for t in raw_ct)

    if args.sparrow:
        from ctm.trials.sources.sparrow.to_ctml import to_ctml_dict as sparrow_to_ctml
        from ctm.trials.sources.sparrow.to_raw import load as load_sparrow
        sparrow_path = Path(args.sparrow)
        if not sparrow_path.exists():
            fail(f"file not found: {sparrow_path}")
        log.info(f"Reading Sparrow XLSX {sparrow_path} ...")
        raw_sparrow = load_sparrow(sparrow_path)
        log_event(log, "trials.source",
                  "  %d valid Sparrow trial(s) — fetching from ClinicalTrials.gov ...",
                  len(raw_sparrow), source="sparrow", count=len(raw_sparrow))
        for t in raw_sparrow:
            try:
                trials.append(sparrow_to_ctml(t))
                log.info(f"    fetched {t.nct_id}")
            except ValueError as exc:
                log.warning(f"  {exc} (skipping)")
            except Exception as exc:
                log.warning(f"  failed to fetch {t.nct_id}: {exc} (skipping)")

    if args.ddots:
        from ctm.trials.sources.ddots import to_raw as ddots_to_raw
        from ctm.trials.sources.ddots.to_ctml import to_ctml_dict as ddots_to_ctml

        if args.ddots == _DDOTS_FETCH:
            log.info("Querying the DDOTS API ...")
            try:
                payload = ddots_to_raw.fetch(
                    status_short=args.ddots_status_short or None,
                    hospital_id=args.ddots_hospital_id,
                )
            except ddots_to_raw.DdotsApiError as exc:
                # Reported in a 200 body, so say plainly that no trials were read
                # rather than letting it read as an empty result set.
                log.error(str(exc), extra={"event": "trials.fetch_failed",
                                           "source": "ddots",
                                           "rate_limited": exc.is_rate_limited})
                if exc.is_rate_limited:
                    log.error("  DDOTS rate-limits requests — wait before retrying.")
                sys.exit(1)

            raw_ddots = ddots_to_raw.to_raw_trials(payload)
        else:
            ddots_path = Path(args.ddots)
            if not ddots_path.exists():
                fail(f"file not found: {ddots_path}")
            log.info(f"Reading DDOTS JSON {ddots_path} ...")
            try:
                raw_ddots = ddots_to_raw.load(ddots_path)
            except ddots_to_raw.DdotsApiError as exc:
                fail(f"{ddots_path} holds a DDOTS error response, not trial data: {exc}")

        log_event(log, "trials.source",
                  "  %d DDOTS trial(s) with NCT numbers — fetching from "
                  "ClinicalTrials.gov ...",
                  len(raw_ddots), source="ddots", count=len(raw_ddots))
        for t in raw_ddots:
            try:
                trials.append(ddots_to_ctml(t))
                log.info(f"    fetched {t.nct_id}")
            except ValueError as exc:
                log.warning(f"  {exc} (skipping)")
            except Exception as exc:
                log.warning(f"  failed to fetch {t.nct_id}: {exc} (skipping)")

    if args.west:
        from ctm.trials.sources.west.to_ctml import to_ctml_dict as west_to_ctml
        from ctm.trials.sources.west.to_raw import load as load_west

        if args.west == _WEST_DEFAULT:
            west_path = west_trials_path()
            if not west_path.exists():
                fail(f"no UMH-West workbook at {west_path}. Place one there, "
                      "pass --west PATH, or set WEST_TRIALS_PATH.")
        else:
            west_path = Path(args.west)
            if not west_path.exists():
                fail(f"file not found: {west_path}")

        source_modified_at = datetime.fromtimestamp(west_path.stat().st_mtime, tz=UTC).isoformat()
        log.info(f"West:     {west_path} (modified {source_modified_at})")
        log.info(f"Reading West XLSX {west_path} ...")
        raw_west = load_west(west_path)
        log_event(log, "trials.source",
                  "  %d West trial(s) with NCT numbers — fetching from "
                  "ClinicalTrials.gov ...",
                  len(raw_west), source="west", count=len(raw_west))
        for t in raw_west:
            try:
                trials.append(west_to_ctml(t))
                log.info(f"    fetched {t.nct_id}")
            except ValueError as exc:
                log.warning(f"  {exc} (skipping)")
            except Exception as exc:
                log.warning(f"  failed to fetch {t.nct_id}: {exc} (skipping)")

    if not trials:
        fail("no trials normalized (use --amc, --ct, --ddots, --sparrow, or --west)")

    from ctm.trials.lifecycle import compute_trial_hash
    for t in trials:
        t["trial_hash"] = compute_trial_hash(t)

    # First stage in the chain, so this is the one place that legitimately reads the
    # clock: there is no upstream run_date to inherit. Every later stage inherits
    # from here, which is what keeps one weekly run on a single timeline.
    run_date = args.run_date or date.today().isoformat()
    target_db = args.db or config["dbname"]
    log.info(f"Target: {target_db}.{ctm_db.NORMALIZED_COLLECTION} (run_date {run_date})")

    # Cheap and deterministic, so batch replaces are fine here — unlike the LLM
    # stages, an interrupted run costs nothing but time to redo.
    database = ctm_db.get_database(config, target_db)

    # The verbatim source record for each trial, keyed on the same trial_hash as
    # its normalization so the two collections join exactly. Kept so a
    # normalization can be re-derived, or a parser change re-run, without going
    # back to the source system — which for DDOTS costs a rate-limited request.
    ctm_db.replace_collection(
        database,
        ctm_db.RAW_COLLECTION,
        [ctm_db.stamp({"entity": t.get("entity"),
                       "protocol_no": t.get("protocol_no"),
                       "nct_id": t.get("nct_id"),
                       "trial_hash": t["trial_hash"],
                       "_raw": t.get("_raw", {})},
                      "ctm-mm trials", run_date)
         for t in trials],
        ctm_db.DIFF_UNIQUE_KEY,
        ctm_db.DIFF_LOOKUP_KEYS,
    )
    log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(trials), target_db, ctm_db.RAW_COLLECTION,
              count=len(trials), database=target_db, collection=ctm_db.RAW_COLLECTION,
              stage="trials")

    ctm_db.replace_collection(
        database,
        ctm_db.NORMALIZED_COLLECTION,
        [ctm_db.stamp(t, "ctm-mm trials", run_date) for t in trials],
        ctm_db.DIFF_UNIQUE_KEY,
        ctm_db.DIFF_LOOKUP_KEYS,
    )
    log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(trials), target_db, ctm_db.NORMALIZED_COLLECTION,
              count=len(trials), database=target_db, collection=ctm_db.NORMALIZED_COLLECTION,
              stage="trials")

    out_path = _resolve_out(args, None)   # trials has no canonical export
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(trials, indent=2, default=str))
        log.info(f"Saved {len(trials)} trial(s) → {out_path}")


def _read_trials_json(path: Path, what: str) -> list[dict]:
    """Read a trials JSON file, failing with a readable message rather than a traceback.

    A truncated or empty file is a plausible real failure — an interrupted write, a
    stray `/dev/null` — and json.loads' JSONDecodeError says nothing about which
    file or which argument was at fault.
    """
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        fail(f"{what} file {path} is not valid JSON: {exc}")


def _read_new_trials(args, config, target_db) -> tuple[list[dict], str]:
    """The fresh normalization, from --new if given or else 01_normalized_trials."""
    from ctm import db as ctm_db

    if args.new:
        new_path = Path(args.new)
        if not new_path.exists():
            fail(f"file not found: {new_path}")
        return _read_trials_json(new_path, "--new"), str(new_path)

    trials = ctm_db.read_collection(
        ctm_db.get_database(config, target_db), ctm_db.NORMALIZED_COLLECTION,
        keep_metadata=True,
    )
    described = f"{target_db}.{ctm_db.NORMALIZED_COLLECTION}"
    if not trials:
        fail(f"no trials in {described}. Run ctm-mm trials first, or pass --new.")
    return trials, described


def _read_master(args, config) -> tuple[list[dict], str]:
    """The previous master plus a human-readable description of where it came from.

    A file given via --master wins over the master collection. A --master path
    that does not exist is an error rather than an empty master: the old
    `if exists() else []` fallback meant a typo silently routed every trial to
    `changed`, re-running full curation.
    """
    from ctm import db as ctm_db

    if args.master:
        master_path = Path(args.master)
        if not master_path.exists():
            fail(f"master file not found: {master_path}")
        return _read_trials_json(master_path, "--master"), str(master_path)

    db_name = args.master_db or config["master_dbname"]
    collection = args.master_collection or config["master_collection"]
    trials = ctm_db.read_collection(ctm_db.get_database(config, db_name), collection)
    return trials, f"{db_name}.{collection}"


def _cmd_trials_diff(args) -> None:
    from ctm import db as ctm_db
    from ctm.trials.lifecycle import split_by_eligibility

    config = ctm_db.mongo_config(require_master=not args.master and not args.master_db)
    target_db = args.db or config["dbname"]

    new_trials, new_source = _read_new_trials(args, config, target_db)
    log_event(log, "trials.diff_input", "New: %d trial(s) from %s",
              len(new_trials), new_source,
              role="new", count=len(new_trials), source_description=new_source)
    master_trials, master_source = _read_master(args, config)

    if not master_trials and not args.allow_empty_master:
        fail(
            f"master is empty ({master_source}). Every trial would route to "
            "'changed', re-running full curation. Pass --allow-empty-master if this "
            "really is the first-ever run."
        )

    log_event(log, "trials.diff_input", "Master: %d trial(s) from %s",
              len(master_trials), master_source,
              role="master", count=len(master_trials),
              source_description=master_source)

    # --run-date wins; otherwise inherit from the normalized documents so this stage
    # stays on the run that produced them. A JSON file carries no run to inherit
    # from, so there today is the only honest answer.
    run_date = args.run_date or ctm_db.inherited_run_date(
        new_trials, fallback=date.today().isoformat())
    log.info(f"Target: {target_db}.{ctm_db.DIFF_COLLECTION} (run_date {run_date})")

    # Upstream provenance has done its job now that run_date is known; it must not
    # reach the JSON files, and each stage re-stamps rather than inherits.
    new_trials = [ctm_db.strip_metadata(t) for t in new_trials]
    master_trials = [ctm_db.strip_metadata(t) for t in master_trials]

    unchanged, changed, deleted = split_by_eligibility(new_trials, master_trials)

    # For the run log only: 02 still stores a new trial as "changed". Here `new`
    # (no master entry) and `changed` (eligibility differs) are disjoint, and the
    # keys are logged so the log alone says what the run touched. Trial IDs are
    # not PHI.
    from ctm.trials.lifecycle import trial_key
    master_keys = {trial_key(t) for t in master_trials}
    new_keys = sorted(trial_key(t) for t in changed if trial_key(t) not in master_keys)
    changed_keys = sorted(trial_key(t) for t in changed if trial_key(t) in master_keys)
    deleted_keys = sorted(trial_key(t) for t in deleted)
    log_event(log, "trials.diff", "%d unchanged, %d changed, %d new, %d deleted",
              len(unchanged), len(changed_keys), len(new_keys), len(deleted),
              unchanged=len(unchanged), changed=len(changed_keys), new=len(new_keys),
              deleted=len(deleted), new_keys=new_keys, changed_keys=changed_keys,
              deleted_keys=deleted_keys)

    # Files before Mongo when asked for: a standalone mongod is not a replica
    # set, so there is no transaction to roll back a partial write, and complete
    # files on disk keep the command safely re-runnable. v2: only when a prefix
    # is given (and not suppressed with --no-disk).
    if args.out_prefix and args.disk is not False:
        prefix = args.out_prefix
        Path(f"{prefix}-unchanged.json").write_text(json.dumps(unchanged, indent=2, default=str))
        Path(f"{prefix}-changed.json").write_text(json.dumps(changed, indent=2, default=str))
        Path(f"{prefix}-deleted.json").write_text(json.dumps(deleted, indent=2, default=str))
        log.info(f"Saved → {prefix}-unchanged.json, {prefix}-changed.json, {prefix}-deleted.json")

    # Stamped copies, so the files above stay byte-identical to pre-Mongo output.
    docs = [
        ctm_db.stamp(trial, "ctm-mm trials-diff", run_date, diff_status=status)
        for status, bucket in (("unchanged", unchanged), ("changed", changed), ("deleted", deleted))
        for trial in bucket
    ]
    ctm_db.replace_collection(
        ctm_db.get_database(config, target_db),
        ctm_db.DIFF_COLLECTION,
        docs,
        ctm_db.DIFF_UNIQUE_KEY,
        ctm_db.DIFF_LOOKUP_KEYS,
    )
    log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(docs), target_db, ctm_db.DIFF_COLLECTION,
              count=len(docs), database=target_db, collection=ctm_db.DIFF_COLLECTION,
              stage="trials-diff")


def _validate_curation_structure(trial: dict, label: str) -> None:
    """Fail if a hand-edited trial has broken the CTML structure.

    Curation edits the match clauses in ``treatment_list``; validating them
    against the CTML models catches a curator who mangled the shape (a stray key,
    a wrong type) rather than only the values. The rest of the trial body is not
    re-validated here — the curator is not meant to touch it.
    """
    from pydantic import ValidationError

    from ctm.schemas.matchminer.clinical_trial import CtmlEligibility, CtmlTreatmentList

    for field, model in (("treatment_list", CtmlTreatmentList), ("eligibility", CtmlEligibility)):
        if field in trial:
            try:
                model.model_validate(trial[field])
            except ValidationError as exc:
                fail(f"{label} has a malformed {field}: {exc}")


def _cmd_add_manual(args) -> None:
    from ctm import db as ctm_db

    config = ctm_db.mongo_config()
    target_db = args.db or config["dbname"]
    run_date = args.run_date or date.today().isoformat()

    trials = _read_trials_json(Path(args.trials), "--trials")
    if not trials:
        fail(f"{args.trials} contains no trials")
    log.info(f"Read {len(trials)} hand-curated trial(s) from {args.trials}")

    collection = ctm_db.open_collection(
        ctm_db.get_database(config, target_db), ctm_db.MANUAL_COLLECTION,
        ctm_db.DIFF_UNIQUE_KEY, ctm_db.DIFF_LOOKUP_KEYS,
    )
    log.info(f"Target: {target_db}.{ctm_db.MANUAL_COLLECTION} (append, run_date {run_date})")

    for i, trial in enumerate(trials, 1):
        label = f"trial {i} ({trial.get('nct_id') or trial.get('protocol_no') or '?'})"
        _validate_curation_structure(trial, label)
        # Envelope first (this stage's provenance), then sticky curation provenance.
        stamped = ctm_db.stamp(trial, "ctm-mm add-manual", run_date)
        stamped = ctm_db.stamp_curation(
            stamped, curated_by=getattr(args, "curated_by", None) or ctm_db.CURATED_MANUAL,
            curated_by_user=args.curated_by_user)
        ctm_db.upsert_doc(collection, stamped, ctm_db.DIFF_UNIQUE_KEY)

    log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(trials), target_db, ctm_db.MANUAL_COLLECTION,
              count=len(trials), database=target_db, collection=ctm_db.MANUAL_COLLECTION,
              stage="add-manual")


def _cmd_trials_merge(args) -> None:
    from ctm import db as ctm_db
    from ctm.trials.lifecycle import reconcile_master, trial_key

    config = ctm_db.mongo_config(require_master=not args.master_db)
    target_db = args.db or config["dbname"]
    master_db = args.master_db or config["master_dbname"]
    master_collection = args.master_collection or config["master_collection"]
    run_date = args.run_date or date.today().isoformat()

    run_database = ctm_db.get_database(config, target_db)
    master_database = ctm_db.get_database(config, master_db)

    # Three inputs: this run's new trials, the authoritative previous master, and
    # the diff's deletions. The new trials are manual edits (05, the default) or,
    # for ctm-pipeline, the AI's output straight from 04.
    source = getattr(args, "source_collection", None) or ctm_db.MANUAL_COLLECTION
    new_curated = ctm_db.read_collection(run_database, source, keep_metadata=True)
    if source == ctm_db.LLM_AUTOFILL_COLLECTION:
        # Nobody signed these off, so say so — and overwrite whatever curation
        # stamp a backfilled trial carried in from the old master.
        new_curated = [ctm_db.stamp_curation(t, curated_by=ctm_db.CURATED_AUTO)
                       for t in new_curated]
        if not new_curated:
            # A week with no changed trials: carry the master forward and still
            # apply the diff's deletions.
            log.info(f"No trials in {target_db}.{source} — carrying the master forward.")
    elif not new_curated:
        fail(f"no trials in {target_db}.{source}. Run ctm-mm add-manual first.")

    previous_master = ctm_db.read_collection(master_database, master_collection,
                                             keep_metadata=True)
    if not previous_master and not args.allow_empty_master:
        fail(f"previous master {master_db}.{master_collection} is empty. "
              "Pass --allow-empty-master to build the first master.")

    diff_docs = ctm_db.read_collection(run_database, ctm_db.DIFF_COLLECTION,
                                       {"diff_status": "deleted"})
    deleted_keys = {trial_key(t) for t in diff_docs}

    log.info(f"Curated: {len(new_curated)} from {target_db}.{source}")
    log.info(f"Master:  {len(previous_master)} from {master_db}.{master_collection}")
    log.info(f"Deleted: {len(deleted_keys)} key(s) from {target_db}.{ctm_db.DIFF_COLLECTION}")

    # A trial someone fixed by hand is about to be replaced: its source changed
    # and the AI re-drafted it, or a second edit landed. Either way the earlier
    # fix is gone, so name the trials. Pre-2.6 "manual-curation" rows are every
    # trial the old weekly flow touched, so only "manual-edit" counts here.
    incoming = {trial_key(t) for t in new_curated}
    superseded_edits = sorted(
        trial_key(t) for t in previous_master
        if t.get("curated_by") == ctm_db.CURATED_MANUAL_EDIT and trial_key(t) in incoming
    )
    if superseded_edits:
        log_event(log, "trials_merge.manual_edit_superseded",
                  "%d manually edited trial(s) replaced from %s — re-check: %s",
                  len(superseded_edits), source, ", ".join(superseded_edits),
                  level=logging.WARNING, trial_keys=superseded_edits, source=source)

    master = reconcile_master(previous_master, new_curated, deleted_keys)

    # Re-stamp the run envelope on every row (merge built this whole snapshot this
    # run); curation provenance rides along untouched. Then guard the master
    # strictly — nothing without valid curation provenance reaches 06. Validation
    # runs before the write, so a bad row leaves the existing master intact.
    from pydantic import ValidationError

    from ctm.schemas.storage import validate_master
    stamped = [ctm_db.stamp(t, "ctm-mm trials-merge", run_date) for t in master]
    for t in stamped:
        try:
            validate_master(t)
        except ValidationError as exc:
            ident = t.get("trial_key") or t.get("nct_id") or t.get("protocol_no") or "?"
            fail(f"trial {ident} is not fit for {master_db}.{master_collection} "
                  f"(missing or malformed curation provenance?). Master left unchanged.\n{exc}")

    ctm_db.replace_collection(master_database, master_collection, stamped,
                              ctm_db.DIFF_UNIQUE_KEY, ctm_db.DIFF_LOOKUP_KEYS)
    log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(stamped), master_db, master_collection,
              count=len(stamped), database=master_db, collection=master_collection,
              stage="trials-merge")

    # Also snapshot the master into this run's own database, so a run's record is
    # self-contained: 01 through 05 plus the 06 it produced. The master database
    # stays authoritative — this copy is history, never a read source.
    if target_db != master_db:
        ctm_db.replace_collection(run_database, master_collection, stamped,
                                  ctm_db.DIFF_UNIQUE_KEY, ctm_db.DIFF_LOOKUP_KEYS)
        log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(stamped), target_db, master_collection,
              count=len(stamped), database=target_db, collection=master_collection,
              stage="trials-merge.run-copy")
    else:
        log.info(f"Run database is {target_db}, same as the master — skipping the run copy.")

    # Canonical master backup by default; --out overrides the path.
    default_export = master_trial_export_dir() / f"trials_master-{run_date}.json"
    out_path = Path(args.out) if args.out else default_export
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(stamped, indent=2, default=str))
    log.info(f"Saved {len(stamped)} trial(s) → {out_path}")


def _cmd_trials_filter(args) -> None:
    """Derive 07_filtered_trials from 06_master_trials.

    Read-only with respect to the master. The filtered collection holds no
    curation of its own — only copies of master documents — so it is safe to
    regenerate at any time, and a bad run costs nothing but a re-run.
    """
    from ctm import db as ctm_db
    from ctm.trials.filter import filter_trials

    config = ctm_db.mongo_config(require_master=not args.master_db)
    master_db = args.master_db or config["master_dbname"]
    master_collection = args.master_collection or config["master_collection"]
    filtered_collection = args.filtered_collection or config["filtered_collection"]
    run_db = args.db or config["dbname"]

    database = ctm_db.get_database(config, master_db)
    rows = ctm_db.read_collection(database, master_collection, keep_metadata=True)
    if not rows:
        fail(f"no trials in {master_db}.{master_collection}. "
              "Run ctm-mm trials-merge first.")

    # A stage must not read the clock when its input already carries a run_date:
    # the weekly cycle spans days, and date.today() would decorrelate this run's
    # documents from the master they came from.
    run_date = args.run_date or ctm_db.inherited_run_date(rows, date.today().isoformat())

    filtered = filter_trials([ctm_db.strip_metadata(row) for row in rows])
    log.info(f"Master:   {len(rows)} row(s) from {master_db}.{master_collection}")
    # String keys: this lands in a JSON log line, read by the dashboard.
    match_levels = {str(level): 0 for level in (3, 2, 1, 0)}
    for trial in filtered:
        match_levels[str(trial["match_level"])] += 1
    log_event(log, "trials.filtered", "Filtered: %d trial(s) (%d excluded); match_level %s",
              len(filtered), len(rows) - len(filtered),
              " ".join(f"{k}:{v}" for k, v in match_levels.items()),
              kept=len(filtered), excluded=len(rows) - len(filtered),
              read=len(rows), match_levels=match_levels)
    reasons: dict[str, int] = {}
    for trial in filtered:
        reasons[trial["filtered_reason"]] = reasons.get(trial["filtered_reason"], 0) + 1
    for reason in sorted(reasons):
        log_event(log, "trials.filter_reason", "  %s: %d", reason, reasons[reason],
                  reason=reason, count=reasons[reason])

    stamped = [ctm_db.stamp(trial, "ctm-mm trials-filter", run_date) for trial in filtered]
    ctm_db.replace_collection(database, filtered_collection, stamped,
                              ctm_db.DIFF_UNIQUE_KEY, ctm_db.DIFF_LOOKUP_KEYS)
    log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(stamped), master_db, filtered_collection,
              count=len(stamped), database=master_db, collection=filtered_collection,
              stage="trials-filter")

    # Also snapshot the filtered set into this run's own database — a per-run
    # audit copy. The master database stays authoritative for reads (match-prep
    # reads 07 from the master, never from this copy).
    if run_db != master_db:
        ctm_db.replace_collection(ctm_db.get_database(config, run_db), filtered_collection,
                                  stamped, ctm_db.DIFF_UNIQUE_KEY, ctm_db.DIFF_LOOKUP_KEYS)
        log_event(log, "db.stored", "Stored %d doc(s) → %s.%s",
              len(stamped), run_db, filtered_collection,
              count=len(stamped), database=run_db, collection=filtered_collection,
              stage="trials-filter.run-copy")
    else:
        log.info(f"Run database is {run_db}, same as the master — skipping the run copy.")

    if args.out:
        Path(args.out).write_text(json.dumps(filtered, indent=2, default=str))
        log.info(f"Saved {len(filtered)} trial(s) → {args.out}")


