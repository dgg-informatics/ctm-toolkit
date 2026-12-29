"""Shared helpers for the LLM curation stages.

The drafting itself lives in ``clinical_ctml`` (``ctm-llm clinical``) and
``genomic_ctml`` (``ctm-llm genomic``). This module keeps what they, and
other code, share: the UMGPT client, the OncoTree name list and clinical-node
validation, content-filter detection, criterion text, JSON caches keyed by MD5,
trial IDs, the known-gene list, and the ``conditions`` record.

3.0.0 merged ``eligibility_to_ctml`` (named for the single pre-2.4 pass) and
``trials_curate`` (what was left of the old biomarker stage) into this module.
"""
import hashlib
import json
import logging
import os
import re
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)


def _cache_key(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


# OncoTree retired its REST API in December 2026 (oncotree.info/api/tumorTypes now
# redirects to a 404; oncotree.mskcc.org returns 504). The site is static now and
# publishes the whole tree, latest stable version, as one file.
ONCOTREE_URL = "https://static.oncotree.org/data/tree.json"
ONCOTREE_CACHE = "oncotree_names.json"
_ONCOTREE_TRIES = (0, 10, 30)          # seconds to wait before each attempt


def _tree_names(tree: dict) -> set[str]:
    """Every node name in tree.json except the level-0 root ("Tissue")."""
    names: set[str] = set()
    stack = list(tree.values())
    while stack:
        node = stack.pop()
        if node.get("level") and node.get("name"):
            names.add(node["name"])
        stack.extend((node.get("children") or {}).values())
    return names


def fetch_oncotree_names(urlopen=urllib.request.urlopen, sleep=None) -> set[str]:
    """Every OncoTree diagnosis name, for validating clinical nodes.

    Tried three times. Each success is saved as a last good copy in the cache
    directory, and an outage falls back to it with a warning: the list changes a
    few times a year, so a week-old copy is fine, while a dead weekly run is not
    (oncotree.info timing out once stopped the 2026-12-28 pipeline at 03c).
    With no copy at all it fails with a message, not a traceback.
    """
    import time

    from ctm.logging_config import fail
    from ctm.paths import cache_path

    sleep = sleep or time.sleep
    copy = cache_path(ONCOTREE_CACHE)
    error = None
    for wait in _ONCOTREE_TRIES:
        sleep(wait)
        try:
            with urlopen(ONCOTREE_URL, timeout=30) as r:
                names = _tree_names(json.loads(r.read()))
        except (OSError, ValueError, KeyError, TypeError) as exc:   # URLError/timeout are OSError
            error = exc
            continue
        if names:
            copy.write_text(json.dumps(sorted(names)))
            return names
        error = ValueError("empty tumor type list")
    if copy.exists():
        log.warning("OncoTree unreachable (%s); using the last good copy from %s",
                    error, copy)
        return set(json.loads(copy.read_text()))
    fail("OncoTree unreachable after %d tries (%s) and no saved copy at %s — "
         "retry later, or resume this run with ctm-pipeline --start 03c --db <run db>",
         len(_ONCOTREE_TRIES), error, copy)


# matchengine's age_range_to_date_int_query: years (decimals are months), one of
# these operators, no "!" (it has no negated form and would KeyError).
_AGE = re.compile(r"^(>=|<=|==|>|<)(\d+(?:\.\d+)?)$")
MAX_AGE_YEARS = 120


def _valid_age(value) -> bool:
    m = _AGE.match(str(value).strip())
    return bool(m) and float(m.group(2)) <= MAX_AGE_YEARS


def _validate_node(node: dict | None, valid: set[str]) -> dict | None:
    """Recursively walk a CTML node and fix/drop invalid oncotree names."""
    from ctm.curation.oncotree_mapping import fix_oncotree_name
    if node is None:
        return None
    # logical wrappers
    for key in ("and", "or"):
        if key in node:
            fixed = [_validate_node(child, valid) for child in node[key]]
            fixed = [c for c in fixed if c is not None]
            return {key: fixed} if fixed else None
    # clinical leaf
    if "clinical" in node:
        clinical = dict(node["clinical"])
        if "age_numerical" in clinical and not _valid_age(clinical["age_numerical"]):
            del clinical["age_numerical"]
        if "oncotree_primary_diagnosis" in clinical:
            fixed = fix_oncotree_name(clinical["oncotree_primary_diagnosis"], valid)
            if fixed is None:
                del clinical["oncotree_primary_diagnosis"]
            else:
                clinical["oncotree_primary_diagnosis"] = fixed
        return {"clinical": clinical} if clinical else None
    # genomic leaf — no oncotree fields, pass through
    return node


def load_cache(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {}


def save_cache(cache: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2))


def is_content_filter(exc: Exception) -> bool:
    """True if an LLM call failed because a provider content filter rejected it.

    Azure returns this as a hard 400 with ``code='content_filter'`` — deterministic
    for a given prompt, so retrying is pointless. Clinical eligibility text (tumor,
    death, toxicity language) trips it routinely, and one criterion must not crash a
    run of hundreds of trials. Detected without importing openai, which lives behind
    the [llm] extra.
    """
    return getattr(exc, "code", None) == "content_filter" or "content_filter" in str(exc)


def build_client():
    try:
        from openai import OpenAI
    except ImportError:
        raise ImportError("Run: uv pip install 'ctm-toolkit[llm]'") from None

    api_key = os.environ.get("UMGPT_API_KEY")
    base_url = os.environ.get("UMGPT_BASE_URL")
    if not api_key:
        raise ValueError("UMGPT_API_KEY not set in environment")
    if not base_url:
        raise ValueError("UMGPT_BASE_URL not set in environment")

    # Which model answered is part of a run's provenance: a drafted match node is
    # only reproducible against the model that produced it.
    log.info("LLM: %s via %s", os.environ.get("UMGPT_MODEL") or "gpt-4o", base_url,
             extra={"event": "llm.client", "model": os.environ.get("UMGPT_MODEL") or "gpt-4o",
                    "base_url": base_url})
    return OpenAI(api_key=api_key, base_url=base_url, timeout=30.0)


def _criterion_full_text(criterion: dict, depth: int = 0) -> str:
    """Recursively build indented text for a criterion and all its sub_criteria."""
    indent = "  " * depth
    lines = [f"{indent}{criterion['text']}"]
    for sub in criterion.get("sub_criteria", []):
        lines.append(_criterion_full_text(sub, depth + 1))
    return "\n".join(lines)


def conditions_suggestion(trial: dict) -> dict | None:
    """The ``_raw.conditions`` entry: CTGov conditions keyword-mapped to OncoTree.

    West and DDOTS only (AMC has no conditions). No model call — the
    keyword list in oncotree_mapping, which ``ctm-mm trials`` used to write
    straight into the match tree. Only autofill-ctml writes the match now.
    """
    from ctm.curation.oncotree_mapping import ctgov_conditions_to_oncotree, diagnoses_to_match_node
    conditions = [c for c in (trial.get("_raw") or {}).get("conditions") or [] if c]
    if not conditions:
        return None
    diagnoses = ctgov_conditions_to_oncotree(conditions)
    return {
        "source": "_raw.conditions",
        "text": "; ".join(conditions),
        "suggested_node": diagnoses_to_match_node(diagnoses),
        "transferred_to_match": None,
        "mapping_source": "keyword_oncotree_map",
    }


def _trial_id(trial: dict) -> str:
    return trial.get("nct_id") or trial.get("protocol_no") or "unknown"


def load_known_genes(kb_path: Path) -> set[str]:
    kb = json.loads(kb_path.read_text())
    return {g["name"].upper() for g in kb}
