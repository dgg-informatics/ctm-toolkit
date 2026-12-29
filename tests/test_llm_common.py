"""Tests for the shared LLM helpers in llm_common (trial IDs, JSON caches, the
known-gene list). The genomic stage itself is tested in test_genomic_ctml.py."""
import io
import json
import urllib.error

import pytest


def test_trial_id_prefers_nct_id():
    from ctm.curation.llm_common import _trial_id
    trial = {"nct_id": "NCT04858334", "protocol_no": "2021.070"}
    assert _trial_id(trial) == "NCT04858334"


def test_trial_id_falls_back_to_protocol_no():
    from ctm.curation.llm_common import _trial_id
    trial = {"nct_id": None, "protocol_no": "2021.070"}
    assert _trial_id(trial) == "2021.070"


def test_load_known_genes(tmp_path):
    from ctm.curation.llm_common import load_known_genes
    kb_path = tmp_path / "kb.json"
    kb_path.write_text(json.dumps([{"name": "BRAF"}, {"name": "Kit"}]))
    genes = load_known_genes(kb_path)
    assert genes == {"BRAF", "KIT"}


def test_load_cache_missing_file_returns_empty(tmp_path):
    from ctm.curation.llm_common import load_cache
    assert load_cache(tmp_path / "does-not-exist.json") == {}


def test_save_and_load_cache_roundtrip(tmp_path):
    from ctm.curation.llm_common import load_cache, save_cache
    cache_path = tmp_path / "cache.json"
    save_cache({"key1": ["hit1"]}, cache_path)
    assert load_cache(cache_path) == {"key1": ["hit1"]}


def _full_trial(nct_id="NCT00000003"):
    return {
        "nct_id": nct_id,
        "protocol_no": None,
        "eligibility": {
            "inclusion": [{"text": "Patients must be >= 18 years old", "sub_criteria": []}],
            "exclusion": [],
        },
        "_summary": {"long_title": "A Study of Olaparib in Patients with a BRCA1 Mutation"},
        "_ctml_suggestions": [
            {"source": "inclusion", "text": "Patients must be >= 18 years old",
             "suggested_node": {"clinical": {"age_numerical": ">=18"}}, "transferred_to_match": False},
        ],
    }


# ── fetch_oncotree_names: an OncoTree outage must not stop the weekly run ──────

# The shape of https://static.oncotree.org/data/tree.json: one root (level 0,
# "Tissue") whose children nest by code. The root is not a diagnosis.
TUMOR_TYPES = {"TISSUE": {"code": "TISSUE", "name": "Tissue", "level": 0, "children": {
    "PNS": {"code": "PNS", "name": "Peripheral Nervous System", "level": 1, "children": {
        "NBL": {"code": "NBL", "name": "Neuroblastoma", "level": 2, "children": {}}}},
    "SKIN": {"code": "SKIN", "name": "Skin", "level": 1, "children": {
        "MEL": {"code": "MEL", "name": "Melanoma", "level": 2, "children": {}}}}}}}
NAMES = {"Peripheral Nervous System", "Neuroblastoma", "Skin", "Melanoma"}


def _ok(*_a, **_k):
    return io.BytesIO(json.dumps(TUMOR_TYPES).encode())


def _timeout(*_a, **_k):
    raise urllib.error.URLError("timed out")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("CTM_CACHE_DIR", str(tmp_path))
    return tmp_path


def test_oncotree_success_saves_a_last_good_copy(cache):
    from ctm.curation.llm_common import fetch_oncotree_names

    assert fetch_oncotree_names(urlopen=_ok, sleep=lambda s: None) == NAMES
    assert set(json.loads((cache / "oncotree_names.json").read_text())) == NAMES


def test_oncotree_retries_a_timeout(cache):
    from ctm.curation.llm_common import fetch_oncotree_names

    calls = []

    def flaky(*a, **k):
        calls.append(1)
        return _timeout() if len(calls) == 1 else _ok()

    assert fetch_oncotree_names(urlopen=flaky, sleep=lambda s: None) == NAMES
    assert len(calls) == 2


def test_oncotree_outage_falls_back_to_the_last_good_copy(cache, caplog):
    from ctm.curation.llm_common import fetch_oncotree_names

    fetch_oncotree_names(urlopen=_ok, sleep=lambda s: None)
    assert fetch_oncotree_names(urlopen=_timeout, sleep=lambda s: None) == NAMES
    assert "last good copy" in caplog.text


def test_oncotree_outage_with_no_copy_fails_cleanly(cache, caplog):
    from ctm.curation.llm_common import fetch_oncotree_names

    with pytest.raises(SystemExit):
        fetch_oncotree_names(urlopen=_timeout, sleep=lambda s: None)
    assert "OncoTree" in caplog.text


def test_oncotree_reads_the_static_tree_not_the_retired_api():
    """oncotree.info/api/tumorTypes now redirects to a 404 (found 2026-12-29)."""
    from ctm.curation.llm_common import ONCOTREE_URL

    assert ONCOTREE_URL == "https://static.oncotree.org/data/tree.json"
