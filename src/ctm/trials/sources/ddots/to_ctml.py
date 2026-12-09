"""Transform RawDdotsTrial → ClinicalTrialNormalized with entity "sparrow-api".

DDOTS is the one source for Sparrow trials: DDOTS gives the trial list (NCT
numbers), ClinicalTrials.gov the clinical content, eligibility included. The DDOTS
payload is kept under ``_raw._ddots``.

``trial_key`` is ``nct_id``, so a trial West also lists arrives twice (one per
entity); ``trial_hash`` separates them in storage and ``trials-filter`` keeps one.

Teaching the LLM stage to read ``_raw._ddots.eligibility`` is deliberate future
work; see RawDdotsTrial for why the DDOTS text is not a drop-in replacement for
the registry's.
"""
from ctm.schemas.raw.models import RawDdotsTrial
from ctm.trials.sources.ctgov.to_ctml import to_ctml
from ctm.trials.sources.ctgov.to_raw import fetch

ENTITY = "sparrow-api"


def to_ctml_dict(trial: RawDdotsTrial) -> dict:
    ctgov = fetch(trial.nct_id)
    normalized = to_ctml(ctgov)
    normalized.entity = ENTITY

    d = normalized.model_dump()
    d["_summary"] = d.pop("summary")
    d["_raw"] = d.pop("raw")
    d["_raw"]["_ddots"] = trial.model_dump(exclude={"nct_id"})
    return d
