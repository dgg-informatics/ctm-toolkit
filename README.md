# Michigan Medicine Clinical Trial Integration Toolkit ⚒️

Pulls clinical trials from AMC, Sparrow (DDOTS) and UMH-West, drafts their
MatchMiner match clauses with an LLM, loads patients, runs matchengine, and builds
a PDF trial-match report per patient. Weekly and nightly runs are cron jobs on the
mipro servers; everything else is a `ctm-*` command.

For the AI curation rules (what each `ctm-llm` stage writes and why), see
[v3.md](v3.md).

## Commands

| Command | Purpose |
| --- | --- |
| `ctm-pipeline` | The weekly trial run: pull, diff, AI annotation, merge into the master, filter |
| `ctm-apply-edits` | Merge a file of hand-edited trials into the master, any day |
| `ctm-review` | Browser page to verify / edit / delete / add one trial's match leaves; applies through `ctm-apply-edits` and logs every change to `curation_reviews` |
| `ctm-trials-report` | Summary of a weekly run: totals, new/changed/deleted trials, clauses built, what needs a look |
| `ctm-load-patients` | Normalize patients from a workbook, or from straylight with `--source straylight` (beta), and load them |
| `ctm-status` | What the pipeline holds now, and whether a fresh match is needed |
| `ctm-match` | Match and report, but only if trials or patients changed |
| `ctm-report` | Build the trial-match report as a PDF, or serve a live-reload preview |
| `ctm-mm trials` | AMC feed or XML / DDOTS API (Sparrow) / West XLSX / CTGov JSON → normalized trials (`01`) |
| `ctm-mm trials-diff` | Split a fresh normalization into unchanged / changed / deleted vs. the master (`02`) |
| `ctm-mm add-manual` | Stage hand-edited trials (`05`) |
| `ctm-mm trials-merge` | Build the new master from carried-forward + newly curated trials (`06`) |
| `ctm-mm trials-filter` | One deduplicated trial per NCT/protocol, with `match_level` (`07`) |
| `ctm-mm patients` / `ctm-mm load` | Workbook or straylight → patient bundle; bundle → patient database |
| `ctm-mm match-prep` | Assemble a frozen `<date>_match` db for matchengine; `--run` to also match |
| `ctm-llm clinical` / `genomic` | AI drafts of clinical / genomic CTML per criterion, title, conditions and disease site (`03c`, `03g`) |
| `ctm-llm autofill-ctml` | **[beta]** Builds `treatment_list.step[0].match` from both stages' suggestions (`04`) — the only writer of match clauses |
| `ctm-fetch` | Fetch one trial from ClinicalTrials.gov by NCT ID |
| `ctm-meta` | CSV comparing coverage, overlap and status across trial sources |

Every command supports `--help`, `-v` (console DEBUG) and `-q` (errors only). The
wrapper commands (`ctm-pipeline`, `ctm-apply-edits`, `ctm-load-patients`) take
`--dry-run`.

## Setup

```bash
uv venv
uv pip install -e ".[all,dev]"
uv pip install "git+https://github.com/wintermutant/matchengine-V2"
cp .env.example .env        # then fill it in
pytest                      # fully offline
ruff check .
```

Extras: `[report]` (PDF), `[preview]` (live reload), `[llm]` (UMGPT), `[db]`,
`[dev]`, `[all]`. WeasyPrint needs Pango: `brew install pango`, or on RHEL/Debian
the `pango` runtime packages. `docker-compose up --build` gives you the app plus a
MongoDB on port 27018 if you'd rather not install Mongo.

The test suite never touches the network: `tests/conftest.py` blocks
`urllib.request.urlopen` and points the ClinicalTrials.gov lookups at canned
responses in `tests/fixtures/clinicaltrial_gov/`.

### Configuration (`.env`)

`.env.example` lists every variable with a comment. Commands find `.env` by
searching up from the working directory, or at `CTM_ENV_FILE` (what cron uses:
`/etc/ctm/.env`). The ones that matter:

| Variable | Purpose |
|---|---|
| `MONGO_URI` (or `MONGO_HOST` + `MONGO_PORT`) | Connection. `match-prep --run` hands it to matchengine as a generated `SECRETS_JSON` |
| `MONGO_DBNAME` | This run's database (`YYYY-MM-DD`, default today). Pin it when stages run separately so they share one |
| `MONGO_MASTER_DBNAME` | Where `06_master_trials` / `07_filtered_trials` live. No default on purpose: an empty master would route every trial to `changed` |
| `MONGO_PATIENT_DBNAME` | Patient database (`latest_clinical`, `latest_genomic`, `latest_patient_data`) |
| `UMGPT_API_KEY`, `UMGPT_BASE_URL`, `UMGPT_MODEL` | The `ctm-llm` stages |
| `DDOTS_API_KEY`, `DDOTS_SECRET_KEY` | `ctm-mm trials --ddots` (see below) |
| `STRAYLIGHT_URL`, `STRAYLIGHT_API_KEY` | `ctm-load-patients --source straylight`: the Supabase gateway (not a postgres DSN) and the **service_role** key |
| `MATCHENGINE_CONFIG` | matchengine config; prod is `/var/lib/ctm/config/matchminer-umich-config.json` |
| `PATIENT_RAW_DIR`, `PATIENT_EXPORT_DIR`, `MATCH_EXPORT_DIR`, `REPORT_EXPORT_DIR`, `MASTER_TRIAL_EXPORT_DIR`, `AUTOFILL_EXPORT_DIR`, `WEST_TRIALS_PATH` | File locations, all under `/var/lib/ctm` by default. Off the server, point them somewhere writable |
| `CTM_CACHE_DIR` | LLM answer caches (default `/var/lib/ctm/cache`, else `~/.cache/ctm`) |
| `CTM_LOG_ENV` | `dev` / `staging` / `prod` (see Logging) |

## The weekly trial run

Cron runs `ctm-pipeline --end 07_filtered_trials; ctm-trials-report` every Monday
at 7am. Only new or changed trials reach the AI.

| Stage | Command | Collection |
|---|---|---|
| `01` | `ctm-mm trials` pulls AMC, DDOTS and West | `00_raw_trials`, `01_normalized_trials` |
| `02` | `ctm-mm trials-diff` against the master | `02_diff_trials` |
| `03c` / `03g` | `ctm-llm clinical`, `ctm-llm genomic` | `03c_clinical_trials`, `03g_genomic_trials` |
| `04` | `ctm-llm autofill-ctml` builds the match clauses | `04_autofill_trials` |
| `06` | `ctm-mm trials-merge --from 04` | `06_master_trials` (master db) |
| `07` | `ctm-mm trials-filter` | `07_filtered_trials` (master db) |

- **diff:** `unchanged` = eligibility identical to the master's copy (its clause and
  any manual edit carry forward; other fields refresh); `changed` = new or
  different eligibility; `deleted` = no longer in any source. The key is
  `protocol_no` for AMC, `nct_id` otherwise, so a trial moving between AMC and
  another source shows as deleted + changed on purpose.
- **merge** writes the master first, then a snapshot into the run database and a
  backup JSON in `MASTER_TRIAL_EXPORT_DIR`. A week with no changed trials skips the
  AI stages and still merges deletions.
- **Partial runs:** `--start`/`--end` take a collection name or prefix (`07`);
  `--start` after `01` needs `--db`. `--start 03c --trials FILE` re-annotates a file
  (backfill).
- `ctm-trials-report` prints the summary the cron mail carries and keeps a copy at
  `MASTER_TRIAL_EXPORT_DIR/trials_report-<db>.txt`. It is chained with `;`, so it
  still reports where a failed pipeline stopped.

### Manual edits and `ctm-review`

- **`ctm-review`** (on the server, then `ssh -L 8765:localhost:8765 <server>` and open
  http://localhost:8765): search an NCT or protocol number, then verify ✓, edit ✎,
  delete ✗ or add + leaves (or whole `and`/`or` groups) of the match clause, each
  with an optional note. Apply runs `ctm-apply-edits` and writes one document per
  action to `curation_reviews` (before/after, note, reviewer, source text). Leaves
  are marked `_CURATED_METHOD: "verified"` or `"manual"`. The sidebar lists trials
  the AI drafted since a date, and trials split into automatic-only and manually
  edited. Unapplied actions are lost on reload. Pass `--reviewer NAME` when running
  as the service account.
- **`ctm-apply-edits --file edits.json`**: export trials from the latest
  `06_master_trials`, edit, apply (`05` add-manual → `06` merge → `07` filter).

`curated_by` on a master row says who curated it: `auto` (the pipeline),
`manual-edit` (apply-edits / review), or the pre-2.6 `manual-curation`. When a
changed source makes the AI re-draft a `manual-edit` trial, merge logs
`trials_merge.manual_edit_superseded` as a warning so it reaches the cron mail.

### Deduplication and `match_level`

The same NCT can sit in the master two to four times (AMC, DDOTS, West), and
matchengine reports one match per document. `trials-filter` keeps one per trial,
unmerged, and is fully regenerable from `06`:

1. Group by `nct_id` (else `protocol_no`).
2. Keep only the highest-precedence entity: `amc > sparrow-api > west`.
3. Among those, rows with identical eligibility collapse to the lowest
   `trial_hash`; rows with different eligibility (distinct studies under one NCT)
   are all kept.

Each kept document gets `entities`, `filtered_reason` and `match_level`:

| `match_level` | Meaning |
|---|---|
| 3 | any `genomic` leaf |
| 2 | clinical beyond age (diagnosis, gender, …) |
| 1 | age only |
| 0 | no criteria (an empty match matches nobody) |

Provenance markers (`_CURATED_METHOD`) don't count as criteria.
`ctm-mm match-prep --min-match-level N` keeps `match_level >= N`; 2 drops age-only
noise, 3 is a research lens ("what did the genomics open up") and hides real
enrolment options.

### Trial sources

- **AMC** — `--amc` pulls the OCTSU XML feed (`AMC_FEED_URL` to override); `--amc FILE`
  reads an export. A feed with no `<PROTOCOL>` elements is an error, since a served
  error page is also valid XML.
- **DDOTS (Sparrow)** — `--ddots` queries the API, `--ddots FILE` replays a saved
  response. NCT numbers resolve against ClinicalTrials.gov, which supplies all
  clinical content; the DDOTS payload is kept under `_raw._ddots`, entity
  `sparrow-api`. Three things to know:
  - DDOTS reports rate limiting *inside a 200 response*; the loader fails loudly on
    it rather than reading "no open trials". Replay a saved response to iterate.
  - The registry is shared across hospitals, so queries are scoped to
    `DDOTS_HOSPITAL_ID` (default `18`, Sparrow).
  - Credentials travel as query parameters: never log the request URL.
- **UMH-West** — `--west` reads `WEST_TRIALS_PATH`
  (`/var/lib/ctm/sources/trials-west-latest.xlsx`), replaced in place; its mtime is
  stamped as `_raw._west.source_modified_at` and kept out of `trial_hash`.

DDOTS eligibility text is stored but not used: it arrives in several incompatible
layouts and is sometimes abridged. ClinicalTrials.gov's is used instead.

## Patients

```bash
ctm-load-patients                          # newest *.xlsx in PATIENT_RAW_DIR → patient db
ctm-load-patients --workbook pts.xlsx      # a specific workbook
ctm-load-patients --source straylight      # beta: straylight instead of a workbook
```

It runs `ctm-mm patients` then `ctm-mm load`, writing the bundle to disk first so a
Mongo failure still leaves the normalized file. Each load writes dated
`<date>_clinical` / `_genomic` / `_patient_data` collections and refreshes the
`latest_*` ones. `SAMPLE_ID` is the patient's `pt_uuid` — never an MRN — so
`clinical`/`genomic` carry no PHI. "Newest" workbook means modification time, not
the filename (`cp -p` preserves it).

### The workbook

Copy `tests/fixtures/test-pt-data-latest.xlsx`. **A filled-in workbook is PHI:
never commit one.**

- `pt_general`: one row per patient.
- `report_metadata`: one row per lab report. `report_date` is required (a report
  without one is skipped, with its findings). Among a patient's findings for the
  same gene, category and protein change, only the most recent report's go to
  matching; all of them stay in `patient_data`.
- `*_findings` sheets, one per lab (the list is `SHEET_NORMALIZERS` in
  `patients/sources/workbook/normalize.py`). Extra columns are kept in each
  finding's `raw`. Core columns:

| Column | Notes |
|---|---|
| `biomarker` | HGNC symbol → `TRUE_HUGO_SYMBOL` (not validated). Fusions as `GENE1::GENE2` |
| `variant_category` | `MUTATION`, `CNV`, `SIGNATURE`, `SV`, or `Other` (kept, never matched) |
| `protein_change` | Stored as `p.` + UPPERCASE (`l858r` → `p.L858R`); matchengine compares it exactly. Three-letter residues are not translated |
| `cnv_call` | `High Amplification` → `High level amplification`, `Low Amplification` → `Gain`, `Homozygous Deletion` / `Heterozygous Deletion` → lowercase `deletion` |
| `signature_level` | `Deficient` → `Deficient (MMR-D / MSI-H)`; `Proficient` / `Stable` → `Proficient (MMR-P / MSS)` |
| `wildtype` | `TRUE` / `FALSE` (blank = `FALSE`); ignored for SV and SIGNATURE |
| `nucleotide_change` | Stored, not matchable |

Inputs are case-insensitive. `oncotree_primary_diagnosis` must be an OncoTree name,
not free text, or it won't match.

### Straylight (beta)

Reads straylight's `interop_matchminer_patient` and `interop_matchminer_link` views over
PostgREST: the patients, and every lab's findings. Those views are a fixed format that
straylight keeps stable (its `src/straylight/handoff.py`); don't read its tables. By hand only:

```bash
sl ingest --source manual && sl registry     # in straylight; always rerun sl registry after an ingest
ctm-load-patients --source straylight
```

To load from files instead of the API, give the two CSVs `sl export --format matchminer`
wrote: `--patients-csv <date>_patient.csv --findings-csv <date>_interop_matchminer.csv`.

Only patients with an OncoTree diagnosis are loaded, which today means those in
straylight's manual workbook; their findings come from all of their reports.
`SAMPLE_ID` is the registry `pt_uuid`. `VITAL_STATUS` is always `alive`.
`ctm-status`'s stale-workbook marker doesn't apply to straylight loads. The workbook
source stays, and is still the default.

## Matching

```bash
ctm-status          # what's loaded, and is a match needed? (exit 0 current, 1 stale, 2 not ready)
ctm-match           # match + reports if trials or patients changed; otherwise nothing
ctm-match --force   # match regardless
ctm-match --dry-run
```

Cron runs `ctm-match` nightly at 1am. It reconciles rather than reacts: it compares
each input's watermark (the timestamp in its newest `ObjectId`) with what the last
match consumed, recorded in `pipeline_state`. So two changes minutes apart give one
match, a re-run is a no-op, and a missed run is repaired by the next one. State
advances only after reports are written.

Each match rebuilds `<date>_match` from scratch (`match-prep` copies `07` trials and
the latest patients, then matchengine runs). The drop is guarded on the `_match`
suffix. Matches are exported to `MATCH_EXPORT_DIR/<date>_trial_match.json`, so old
match databases are disposable.

The matchengine config comes from `--config-path`, else `MATCHENGINE_CONFIG`, else
matchengine's packaged one. Ours sets `"ignore": true` on `_CURATED_METHOD`
(clinical and genomic — without it no AI-built clause matches) and on genomic
`EXON`, `VARIANT_CLASSIFICATION`, `CNV_CALL`. JSON keeps the last duplicate key, so
delete a key's old mapping when adding its `ignore`.

## Reports

```bash
ctm-report --all --run-date 2026-09-15       # one PDF per patient in that match db
ctm-report --sample-id pt_0000016            # one patient
ctm-report --match-db 2026-09-15_match --patient-db patients_dev --all --out-dir ./reports
ctm-report --pts tests/fixtures/test-pts-v0.0.1.json \
           --trials tests/fixtures/test-trials-v0.0.1.json \
           --matches tests/fixtures/test-matches-v0.0.1.json \
           --sample-id 8 --preview          # file mode + live reload at localhost:5500
```

Mongo mode reads the match db plus `latest_patient_data` from the patient db.
Patients with no matches still get a "no trial matches" report. The primary match
prefers arm over step, then genomic over clinical, then `sort_order`. Templates are
in `src/ctm/templates/`, styling in `src/ctm/static/report.css`.

`scripts/create_default_views.js` creates Compass views on a match db
(`mongosh "mongodb://localhost:27018/<db>" scripts/create_default_views.js`);
`trial_match_meaningful` and `uniq_matches_full` are the noise-filtered ones.

## Logging

```bash
CTM_LOG_ENV=dev       # console INFO, no log file (default)
CTM_LOG_ENV=staging   # console INFO, run log at DEBUG
CTM_LOG_ENV=prod      # console WARNING, run log at INFO — a clean cron run mails nothing
```

The run log is JSON lines at `<CTM_LOG_DIR>/<run id>.log` (default
`/var/lib/ctm/logs`); the run id defaults to `MONGO_DBNAME`, so all stages of one
run share a file. Overrides: `CTM_LOG_LEVEL`, `CTM_LOG_DIR`, `CTM_LOG_FILE`,
`CTM_LOG_FILE_LEVEL`, `CTM_LOG_FORMAT`, `CTM_LOG_CONFIG`, `CTM_RUN_ID`.

Dashboard events (field names are a contract: add, don't rename):

| Event | Fields |
|---|---|
| `pipeline.begin` | `database`, `start`, `end` |
| `stage.begin` / `stage.ok` / `stage.failed` | `stage`, `position`, `total`, `exit_code` |
| `pipeline.no_changes` | `database` |
| `trials.source` | `source`, `count` |
| `trials.diff` | `unchanged`, `changed`, `new`, `deleted`, `new_keys`, `changed_keys`, `deleted_keys` |
| `llm.autofill` | `trial`, `filled`, `reason`, `nodes`, `leaves`, `genomic_leaves`, `match_level`, … |
| `trials_merge.manual_edit_superseded` | `trial_keys` (WARNING) |
| `trials.filtered` | `kept`, `excluded`, `read`, `match_levels` |
| `command.end` | `exit_code`, `duration_s` |

```bash
jq -c 'select(.event=="trials.filtered") | .match_levels' /var/lib/ctm/logs/2026-11-23.log
```

**No PHI in logs**: log `pt_uuid`, never an MRN or name. A redaction filter is a
backstop, and `tests/test_logging_no_phi.py` enforces it end to end.

## Project layout

```
src/ctm/
  db.py  paths.py  logging_config.py   shared plumbing
  cli/        one module per ctm-* command (ctm-mm is the package cli/mm/)
  pipeline/   Stage runner, pipeline_state watermarks
  trials/     lifecycle (diff/merge), filter (07), weekly report,
              sources/<source>/{to_raw,to_ctml}.py for amc, ctgov, ddots, west
  curation/   ctm-llm stages: clinical, genomic, autofill
  patients/   sources/{workbook,straylight}/, to_matchminer.py, load.py
  match/      match-prep
  review/     ctm-review actions + HTTP server
  reports/    report builder;  templates/ static/ content/ refs/  packaged assets
  schemas/    pydantic models (raw, normalized, matchminer, storage)
tests/fixtures/   mock data only — every name, MRN and NCT is fabricated
```

Assets live inside `src/ctm/` so an installed wheel can render reports; anchor new
asset paths to the package (`paths.py`), never the repo root
(`tests/test_packaging.py` checks).

## Extending matchengine

Matchable fields are config-driven: add the key under
`ctml_collection_mappings.<clinical|genomic>.trial_key_mappings` in the matchengine
config, plus `projections` and `indices`. `"sample_value": "nomap"` matches the
trial and patient values exactly; a named function in
`matchengine/plugins/DFCIQueryTransformers.py` turns the trial's value into a Mongo
query instead (how `MSI-H` / `MSI_H` variants collapse). A clinical field also
needs adding to `MMClinical` and populating from the patient source.

Transforms only ever see the trial's value, never the patient, so a threshold that
depends on another patient attribute (creatinine by age and sex, "1.5× ULN") can't
be one transform. It can be written as an `or` of `and` branches, one per row of
the lookup table, at the cost of verbose curation. Otherwise it stays in
`eligibility` for a human to read.
