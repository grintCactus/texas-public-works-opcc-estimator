"""Calibrate a separate allowance on complete municipal unit-priced subtotals.

The development input is an already-scored set of sealed, forward P50 bids.
The target input is the unadjusted eligible subtotal alone. The allowance is
never applied to an item rate, worksheet entry, or uncovered amount.
"""
from dataclasses import dataclass
from datetime import date
from math import isfinite

from src.opcc_accuracy import money
from src.unit_source_identity import ambiguous_source, same_source, source_date_hold


MIN_COMPLETE_PROJECTS = 10
PROJECT_PERCENTILES = {"p70": 70, "p80": 80}


@dataclass(frozen=True)
class ProjectVote:
    project_key: str
    opening: date
    available: date
    actual_to_estimate: float


def development_votes(score, originals, reserved_keys):
    """Take one vote per complete development letting from the strict scope scorer.

    The score must use the frozen P50 control under the version key "control".
    Do not supply new observations from the reserved benchmark. The mandatory
    deny list rejects source aliases as well as exact reserved project keys.
    Only use outcomes with a verified public availability date. A publication
    or agenda later than opening delays that project's first use.
    """
    reserved = tuple(reserved_keys)
    if not reserved or not all(isinstance(key, str) and key for key in reserved):
        raise ValueError("The reserved public contract deny list is required")
    votes = []
    for key, result in score["projects"].items():
        case = originals.get(key, {})
        if (case.get("market") != "municipal" or not key.startswith("external/")
                or case.get("project_key") != key):
            raise ValueError("Risk calibration accepts verified public municipal development cases only")
        if any(same_source("municipal", key, blocked) for blocked in reserved):
            raise ValueError("Reserved source cannot contribute to calibration")
        if result.get("original_hold"):
            continue
        forecast = result["versions"]["control"]["p50"]
        if "subtotal" not in forecast or forecast.get("held"):
            continue
        actual, subtotal = result["actual"], forecast["subtotal"]
        if not (money(actual) and money(subtotal) and actual > 0 and subtotal > 0):
            continue
        if not case.get("outcome_available") or not case.get("outcome_availability_source"):
            continue
        opening = date.fromisoformat(case["opening"])
        available = date.fromisoformat(case["outcome_available"])
        if available < opening or ambiguous_source("municipal", key) or source_date_hold("municipal", key, opening):
            raise ValueError("Unresolved or inconsistent development outcome date")
        if any(same_source("municipal", key, vote.project_key) for vote in votes):
            raise ValueError("A development letting can contribute only one vote")
        ratio = actual / subtotal
        if not isfinite(ratio) or ratio <= 0:
            raise ValueError("Development subtotal ratio must be finite and positive")
        votes.append(ProjectVote(key, opening, available, ratio))
    return tuple(votes)


def recommend_project(base_subtotal, as_of, votes, *, market, project_key=""):
    """Return municipal project amounts as of forecast issuance or the earlier opening."""
    if market != "municipal":
        raise ValueError("Project risk calibration is available for municipal estimates only")
    target = date.fromisoformat(as_of)
    prior = [vote for vote in votes
             if max(vote.opening, vote.available) < target
             and not same_source("municipal", vote.project_key, project_key)]
    ratios = sorted(vote.actual_to_estimate for vote in prior)
    n = len(ratios)
    valid_base = money(base_subtotal) and base_subtotal > 0
    totals = {}
    for label, percentile in PROJECT_PERCENTILES.items():
        if not valid_base or n < MIN_COMPLETE_PROJECTS:
            totals[label] = {"total": None, "multiplier": None, "risk_allowance": None,
                             "held": ("incomplete_eligible_subtotal" if not valid_base
                                      else "insufficient_prior_complete_projects")}
            continue
        index = (percentile * n + 99) // 100 - 1
        multiplier = max(1.0, ratios[index])
        total = base_subtotal * multiplier
        if not isfinite(total):
            raise ValueError("Risk-adjusted subtotal is out of range")
        totals[label] = {"total": total, "multiplier": multiplier,
                         "risk_allowance": total - base_subtotal}
    return {"base_subtotal": base_subtotal if valid_base else None,
            "prior_complete_projects": n, "recommendations": totals}
