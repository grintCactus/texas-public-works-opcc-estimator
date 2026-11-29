"""Compare already-issued unit schedules on the same complete original base-bid scope.

score_roster(roster, originals, forecasts) accepts unique public project keys and
mappings keyed by those keys. forecasts maps version names to project receipts.
No data discovery, estimator imports, calibration, or new prices occur here.

The original case uses the eligible_evaluate format and original_base_scope_verified
set to True. This asserts that the full printed base schedule, all original base
bidder totals, opening, and their contract identity were independently checked.
Each original position has an explicit bid_scope, or the auditor attests the
entire document is base-only using scope_form="base_only". An unverified opening,
unreconciled original low bidder, or unknown base scope holds every arm.

An issued receipt has lines with row_id, quantity, unit and unit_price_p50, etc.
If amount_p50, etc. are supplied, they must reconcile. Do not pass a partial
subtotal or backfill missing rates from a project headline. The optional
eligible_subtotal field is specifically for a separately issued *same-scope*
subtotal. A full-worksheet headline may include unrelated costs and is ignored.
"""
from collections import Counter
from datetime import date
from itertools import combinations
import json
import math
from statistics import median

from src.eligible_corpus import SCOPE_FIELDS, UNRESOLVED_SCOPE, _canonical_unit, bid_scope_reason, exclusion_reason
from src.eligible_evaluate import index_rows, official_result, require, same_money, schedule_positions, source_cell_error
from src.opcc_accuracy import QUANTILES, _metrics, lump_sum, money


def _verified_original(case):
    require(case.get("original_base_scope_verified") is True, "unverified_complete_original_base")
    require(case.get("opening_evidence") == "original_verified", "unverified_original_opening")
    date.fromisoformat(case["opening"])
    require(case.get("source_url") and len(bytes.fromhex(case.get("source_sha256", ""))) == 32,
            "unidentified_original")
    items = schedule_positions(case)
    require(items, "empty_original_schedule")
    exclusions, eligible, issues = {}, {}, {}
    base_only = case.get("scope_form") == "base_only"
    for key, row in items.items():
        section = bid_scope_reason(row)
        if not any(field in row for field in SCOPE_FIELDS) and not base_only:
            issues[key] = "missing_original_section"
            continue
        if section == "unknown_bid_scope" or (section == "alternate" and base_only):
            issues[key] = "unknown_bid_scope"
            continue
        # A name that sounds like an alternate cannot silently overrule the
        # original auditor's explicit base label. Require a resolved witness.
        if section == "alternate":
            section_fields = {k: row[k] for k in (*SCOPE_FIELDS, "is_alternate") if k in row}
            if bid_scope_reason(section_fields) != "alternate":
                issues[key] = "conflicting_original_section_and_item"
            else:
                exclusions[key] = "alternate"
            continue
        printed = next((row[k] for k in ("unit_raw", "printed_unit", "original_unit") if k in row),
                       row.get("unit"))
        if lump_sum({"unit": row.get("unit")}) and not lump_sum({"unit": printed}):
            issues[key] = "unresolved_original_payment_unit"
            continue
        reason = exclusion_reason(row)
        if reason in UNRESOLVED_SCOPE:
            issues[key] = reason
        elif reason:
            exclusions[key] = reason
        elif not money(row.get("quantity")) or row["quantity"] < 0:
            issues[key] = "missing_or_invalid_quantity"
        else:
            eligible[key] = row
    if issues:
        return {"issues": issues, "excluded": exclusions}
    winner, quotes, _ = official_result(case, items)
    for key, item in eligible.items():
        obs = quotes[winner][key]
        # Allow known spelling aliases without converting quantities or scales.
        original_unit = _canonical_unit(item.get("unit_raw") or item.get("unit"))
        observed_unit = _canonical_unit(obs.get("unit"))
        error = source_cell_error(dict(item, unit_raw=original_unit), dict(obs, unit=observed_unit))
        if error:
            issues[key] = error
        elif item["quantity"] == 0 and obs["extension"] != 0:
            issues[key] = "original_zero_quantity_nonzero_extension"
    if issues:
        return {"issues": issues, "excluded": exclusions}
    require(eligible, "no_eligible_original_base_positions")
    actual = math.fsum(quotes[winner][key]["extension"] for key in eligible)
    require(actual > 0, "nonpositive_actual_eligible_subtotal")
    actual_rates = {key: quotes[winner][key]["unit_price"] for key, item in eligible.items()
                    if item["quantity"] > 0}
    return {"items": eligible, "all_rows": set(items), "excluded": exclusions,
            "actual_rates": actual_rates,
            "actual": actual, "original_low_bidder": winner}


def _score_version(original, receipt):
    if not receipt:
        return {q: {"held": "missing_project_forecast"} for q in QUANTILES}
    try:
        require(not receipt.get("forecast_error"), "forecast_failed")
        rows = index_rows(receipt["lines"])
        require(rows.keys() <= original["all_rows"], "forecast_contains_unissued_positions")
    except (ValueError, KeyError, TypeError) as error:
        return {q: {"held": str(error)} for q in QUANTILES}
    results = {}
    for q in QUANTILES:
        amounts, issues, rates = [], {}, {}
        for key, item in original["items"].items():
            row = rows.get(key)
            if row is None:
                issues[key] = "missing_eligible_forecast_position"
                continue
            qty, issued_qty = item["quantity"], row.get("quantity")
            if not money(issued_qty) or qty != issued_qty:
                issues[key] = "forecast_quantity_missing_or_differs"
                continue
            if _canonical_unit(row.get("unit")) != _canonical_unit(item["unit"]):
                issues[key] = "forecast_payment_unit_missing_or_differs"
                continue
            rate, amount_key = row.get("unit_price_" + q), "amount_" + q
            if qty == 0:
                amount = row.get(amount_key, row.get("market_amount"))
                if rate is not None and (not money(rate) or rate < 0):
                    issues[key] = "invalid_zero_quantity_rate"
                elif ((amount is None and rate is None) or
                      (amount is not None and (not money(amount) or amount != 0))):
                    issues[key] = "unverified_zero_quantity_extension"
                else:
                    amounts.append(0)
                continue
            if "status" in row and row["status"] not in {"priced", "covered", "low_confidence", "high_confidence"}:
                issues[key] = "eligible_position_declined_by_model"
            elif not money(rate) or rate < 0:
                issues[key] = "missing_or_invalid_eligible_unit_price"
            elif amount_key in row and not same_money(row[amount_key], rate * qty):
                issues[key] = "issued_extension_does_not_reconcile"
            else:
                amounts.append(rate * qty)
                rates[key] = rate
        results[q] = {"verified_unit_rates": rates}
        if issues:
            results[q].update(held="incomplete_eligible_forecast", positions=issues)
            continue
        subtotal = math.fsum(amounts)
        if "eligible_subtotal" in receipt and (not isinstance(receipt["eligible_subtotal"], dict) or
                                              not same_money(receipt["eligible_subtotal"].get(q), subtotal)):
            results[q]["held"] = "issued_eligible_subtotal_does_not_reconcile"
        else:
            results[q]["subtotal"] = subtotal
    return results


def _metrics_for(keys, projects, arm, q):
    pairs = [(projects[k]["versions"][arm][q]["subtotal"], projects[k]["actual"]) for k in keys]
    result = _metrics(pairs)
    shortfalls = [(actual - total) / actual for total, actual in pairs
                  if total < actual and not math.isclose(total, actual, rel_tol=0, abs_tol=1e-8)]
    return dict(result, under=len(shortfalls),
                median_shortfall_when_under=median(shortfalls) if shortfalls else None)


def _paired_unit_metrics(projects, arms, quantile):
    """Observe common measurable pay positions, including projects with missing model rates."""
    project_errors = {arm: [] for arm in arms}
    verified = common = observed_zero = 0
    for project in projects.values():
        actual = project.get("actual_rates", {})
        observed_zero += sum(value == 0 for value in actual.values())
        positive = {key for key, value in actual.items() if value > 0}
        verified += len(positive)
        rates = {arm: project["versions"][arm][quantile].get("verified_unit_rates", {}) for arm in arms}
        eligible = sorted(positive.intersection(*(values.keys() for values in rates.values())))
        common += len(eligible)
        if eligible:
            for arm in arms:
                project_errors[arm].append(median(abs(rates[arm][key] - actual[key]) / actual[key]
                                                  for key in eligible))
    return {"verified_positive_positions": verified, "common_positive_positions": common,
            "verified_zero_positions": observed_zero,
            "projects_with_comparable_positions": len(next(iter(project_errors.values()))),
            "project_balanced_median_absolute_unit_error": {
                arm: median(values) if values else None for arm, values in project_errors.items()}}


def score_roster(roster, originals, forecasts):
    """Score the supplied fixed roster and report all-version and pairwise complete-case overlap."""
    roster = list(roster)
    require(roster and all(isinstance(k, str) and k.strip() for k in roster)
            and len(set(roster)) == len(roster), "empty_or_duplicate_roster_entries")
    require(forecasts and all(isinstance(a, str) and a.strip() for a in forecasts), "missing_version_ids")
    keys = set(roster)
    require(originals.keys() <= keys and all(by.keys() <= keys for by in forecasts.values()),
            "project_outside_registered_roster")
    projects = {}
    for key in roster:
        case = originals.get(key)
        result = projects[key] = {"versions": {}}
        try:
            require(case is not None, "missing_original")
            require(case.get("project_key") == key, "original_project_key_mismatch")
            original = _verified_original(case)
            result["excluded"] = original["excluded"]
            if original.get("issues"):
                result["original_position_issues"] = original["issues"]
                raise ValueError("unresolved_original_positions")
            result.update(actual=original["actual"], actual_rates=original["actual_rates"],
                          original_low_bidder=original["original_low_bidder"],
                          eligible_row_ids=list(original["items"]))
        except (ValueError, KeyError, TypeError) as error:
            result["original_hold"] = str(error)
            result["versions"] = {arm: {q: {"held": "original_held"} for q in QUANTILES} for arm in forecasts}
            continue
        for arm, predictions in forecasts.items():
            receipt = predictions.get(key)
            if receipt and receipt.get("project_key", key) != key:
                result["versions"][arm] = {q: {"held": "forecast_project_key_mismatch"} for q in QUANTILES}
            else:
                result["versions"][arm] = _score_version(original, receipt)
    summary = {}
    for q in QUANTILES:
        complete = {a: {k for k in roster if "subtotal" in projects[k]["versions"][a][q]} for a in forecasts}
        all_common = set.intersection(*complete.values())
        def scope(group, arms):
            ordered = [k for k in roster if k in group]
            return {"projects": ordered, "metrics": {a: _metrics_for(ordered, projects, a, q) for a in arms}}
        individual = {}
        for arm, group in complete.items():
            held = [k for k in roster if k not in group]
            individual[arm] = dict(scope(group, [arm]), held_projects=held, hold_reasons=dict(Counter(
                projects[k].get("original_hold") or projects[k]["versions"][arm][q]["held"] for k in held)))
        pairwise = []
        for a, b in combinations(forecasts, 2):
            both = scope(complete[a] & complete[b], (a, b))
            changes = {"improved": [], "worsened": [], "tied": []}
            for key in both["projects"]:
                actual = projects[key]["actual"]
                arms = projects[key]["versions"]
                previous = abs(arms[a][q]["subtotal"] - actual)
                current = abs(arms[b][q]["subtotal"] - actual)
                direction = "tied" if math.isclose(previous, current, rel_tol=0, abs_tol=1e-8) else (
                    "improved" if current < previous else "worsened")
                changes[direction].append(key)
            both.update(change_projects=changes, change_counts={k: len(v) for k, v in changes.items()},
                        unit_accuracy=_paired_unit_metrics(projects, (a, b), q),
                        versions=[a, b], only_complete={a: sorted(complete[a] - complete[b]),
                                                        b: sorted(complete[b] - complete[a])},
                        neither_complete=sorted(keys - (complete[a] | complete[b])))
            pairwise.append(both)
        summary[q] = {"by_version": individual, "all_common": scope(all_common, forecasts), "pairwise": pairwise}
    return {"roster_size": len(roster), "roster": roster, "projects": projects, "summary": summary}


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description="Score fixed, previously issued project unit-price receipts.")
    for field in ("roster", "originals", "forecasts"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    inputs = [json.loads(path.read_text(encoding="utf-8")) for path in (args.roster, args.originals, args.forecasts)]
    print(json.dumps(score_roster(*inputs), allow_nan=False))
