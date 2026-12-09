"""ctm-mm match-prep: assemble the frozen match db and optionally run matchengine."""
import json
import logging
from datetime import date
from pathlib import Path

from ctm.logging_config import (
    fail,
    log_event,
)

log = logging.getLogger(__name__)


def _cmd_match_prep(args) -> int | None:
    import os

    from ctm import db as ctm_db
    from ctm.match.prep import (
        DEFAULT_CLINICAL_COLLECTION,
        DEFAULT_GENOMIC_COLLECTION,
        match_level_query,
        matchengine_command,
        resolve_matchengine_config,
        resolve_trial_collection,
        synthesize_secrets,
    )
    from ctm.patients.load import ensure_matchengine_clinical, prepare

    run_date = args.run_date or date.today().isoformat()
    match_db_name = args.match_db or f"{run_date}_match"

    config = ctm_db.mongo_config(require_dbname=False)
    client = ctm_db.get_client(config)
    match_db = client[match_db_name]

    # ── trials → match_db.trial (Mongo master, or a one-off file) ──────────────
    if args.trials_file:
        trials = json.loads(Path(args.trials_file).read_text())
        if args.min_match_level == 0:
            n_trial = ctm_db.overwrite_collection(match_db, "trial", trials)
            trial_src = args.trials_file
        else:
            # A doc with no match_level key is unclassified, not uncurated — -1
            # keeps it below every real threshold instead of passing as level 0.
            if not any("match_level" in t for t in trials):
                fail(f"--min-match-level {args.min_match_level} needs match_level, "
                      f"which {args.trials_file} does not carry. "
                      "Run ctm-mm trials-filter, or drop the flag.")
            filtered = [t for t in trials if t.get("match_level", -1) >= args.min_match_level]
            n_trial = ctm_db.overwrite_collection(match_db, "trial", filtered)
            trial_src = f"{args.trials_file} (match_level >= {args.min_match_level})"
    else:
        trial_db = args.trial_db or config["master_dbname"]
        if not trial_db:
            fail("set MONGO_MASTER_DBNAME (or --trial-db), or pass --trials-file")
        trial_coll = resolve_trial_collection(
            config, args.trial_collection,
            set(client[trial_db].list_collection_names()),
        )
        source = client[trial_db][trial_coll]
        trial_query = match_level_query(args.min_match_level)
        if trial_query is not None:
            # An existence probe would pass a partially-stamped collection and
            # then silently drop every trial missing match_level from the $gte
            # filter — count what's missing instead, and refuse if anything is.
            unstamped = source.count_documents({"match_level": {"$exists": False}})
            total = source.count_documents({})
            if total == 0:
                fail(f"--min-match-level {args.min_match_level} needs match_level, "
                      f"but {trial_db}.{trial_coll} is empty. "
                      "Run ctm-mm trials-filter to populate it.")
            elif unstamped:
                fail(f"--min-match-level {args.min_match_level} needs every trial to "
                      f"carry match_level, but {unstamped} of {total} in "
                      f"{trial_db}.{trial_coll} do not. "
                      "Run ctm-mm trials-filter to regenerate it.")
        n_trial = ctm_db.copy_collection(source, match_db["trial"], trial_query)
        trial_src = f"{trial_db}.{trial_coll}"
        if trial_query is not None:
            trial_src += f" (match_level >= {args.min_match_level})"
    log_event(log, "match_prep.collection", "trial:    %d from %s", n_trial, trial_src,
              collection="trial", count=n_trial, source_description=trial_src)

    # ── clinical + genomic → match_db (Mongo patient db, or a one-off bundle) ──
    if args.pt_data:
        prepared = prepare(json.loads(Path(args.pt_data).read_text()))
        n_clin = ctm_db.overwrite_collection(match_db, "clinical", prepared.clinical)
        n_gen = ctm_db.overwrite_collection(match_db, "genomic", prepared.genomic)
        log_event(log, "match_prep.collection", "clinical: %d from %s (linked)",
                  n_clin, args.pt_data, collection="clinical", count=n_clin,
                  source_description=args.pt_data)
        log_event(log, "match_prep.collection", "genomic:  %d from %s (linked)",
                  n_gen, args.pt_data, collection="genomic", count=n_gen,
                  source_description=args.pt_data)
    else:
        clin_db = args.clinical_db or config["patient_dbname"]
        gen_db = args.genomic_db or config["patient_dbname"]
        if not clin_db or not gen_db:
            fail("set MONGO_PATIENT_DBNAME (or --clinical-db/--genomic-db), "
                  "or pass --pt-data")
        clin_coll = args.clinical_collection or DEFAULT_CLINICAL_COLLECTION
        gen_coll = args.genomic_collection or DEFAULT_GENOMIC_COLLECTION
        # Clinical is read-transformed rather than plain-copied: heal the matchengine
        # birthdate fields in case latest_clinical was loaded before they were added
        # (idempotent). Genomic is a straight copy — its CLINICAL_ID is already set.
        clin_docs = ensure_matchengine_clinical(
            list(client[clin_db][clin_coll].find({})))
        n_clin = ctm_db.overwrite_collection(match_db, "clinical", clin_docs)
        n_gen = ctm_db.copy_collection(client[gen_db][gen_coll], match_db["genomic"])
        log_event(log, "match_prep.collection", "clinical: %d from %s.%s",
                  n_clin, clin_db, clin_coll, collection="clinical", count=n_clin,
                  source_description=f"{clin_db}.{clin_coll}")
        log_event(log, "match_prep.collection", "genomic:  %d from %s.%s",
                  n_gen, gen_db, gen_coll, collection="genomic", count=n_gen,
                  source_description=f"{gen_db}.{gen_coll}")

    log.info(f"Assembled → {match_db_name}.{{trial, clinical, genomic}}")

    # ── run matchengine, or print the command ─────────────────────────────────
    if args.run:
        import subprocess
        cmd = matchengine_command(
            match_db_name, resolve_matchengine_config(getattr(args, "config_path", None)))
        env = {**os.environ, "SECRETS_JSON": json.dumps(synthesize_secrets(config, match_db_name))}
        log.info(f"Running: {' '.join(cmd)}")
        try:
            result = subprocess.run(cmd, env=env)
        except FileNotFoundError:
            fail("'matchengine' not found on PATH. Run it yourself against "
                  f"{match_db_name}, or install matchengine in this environment.")
        # Returned rather than exited, so `ctm-match` can run reports afterwards
        # instead of the process ending here. main() turns non-zero into exit.
        return result.returncode
    else:
        log.info(f"Run it with:  ctm-mm match-prep --run --match-db {match_db_name}")
        log.info(f"        (or:  matchengine match --db {match_db_name})")
