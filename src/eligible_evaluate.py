"""Evaluate a frozen eligible-unit model against published base bid tabs.

Run python -m src.eligible_evaluate CORPUS VERIFIED_CASES.json RESULTS.json.
A case separates its pre-bid schedule from original bidder columns and an
archived incumbent forecast. Rates and extensions are dollars. Official base
totals identify the winner before any exclusions. Never feed bids to estimate().
"""
import argparse
from collections import Counter
from datetime import date
import hashlib
import json
import math
from pathlib import Path

from src.eligible_corpus import UNRESOLVED_SCOPE, bid_scope_reason, exclusion_reason, printed_unit_label
from src.opcc_accuracy import QUANTILES, UNKNOWN_UNITS, _metrics, money


SCHEDULE_FIELDS = ("row_id", "item_no", "description", "desc_norm", "item_family", "family",
                   "material", "unit", "unit_raw", "quantity", "size_in", "size_bucket",
                   "bid_scope", "section_role", "scope", "pricing_mode", "is_alternate",
                   "not_covered", "uncovered", "is_uncovered", "new_item", "owner_fixed", "coverage_class", "status",
                   "covered", "family_src", "pricing_status", "coverage_status", "source",
                   "printed_unit", "original_unit", "unit_note", "qty_source",
                   "source_page", "source_scope_witness")
SPLITS = ("development_replay", "retrospective_external", "prospective")
EXCLUDED = {"excluded_ls", "not_covered"}
ARMS = ("incumbent", "candidate")


def same_money(left, right):
    return money(left) and money(right) and math.isclose(left, right, rel_tol=0, abs_tol=0.00500001)


def require(test, message):
    if not test:
        raise ValueError(message)


def index_rows(rows):
    indexed = {}
    for row in rows:
        key = row.get("row_id")
        require(isinstance(key, str) and key.strip() and key not in indexed,
                "missing_or_duplicate_row_id")
        indexed[key] = row
    return indexed


def normalized(unit):
    return printed_unit_label(unit)


def official_result(case, schedule):
    totals = case["base_bid_totals"]
    require(totals and all(money(v) and v > 0 for v in totals.values()), "missing_base_totals")
    winner = case["official_low_bidder"]
    low = min(totals.values())
    require(totals.get(winner) == low and list(totals.values()).count(low) == 1,
            "unconfirmed_original_base_low_bidder")
    quotes = case["quotes"]
    require(set(quotes) == set(totals), "original_bidder_columns_differ_from_totals")
    # A non-winning bidder with missing cells cannot enter the basket ranking.
    # Its independently printed base total can still establish the original low bid.
    base_ids = [key for key, item in schedule.items() if bid_scope_reason(item) != "alternate"]
    complete = {}
    for name, column in quotes.items():
        by = index_rows(column)
        complete[name] = (by.keys() <= schedule.keys() and all(key in by for key in base_ids) and
                          all(money(by[key].get("extension")) and by[key]["extension"] >= 0 for key in base_ids) and
                          same_money(math.fsum(by[key]["extension"] for key in base_ids), totals[name]))
    require(complete[winner], "original_winner_extensions_do_not_reconcile_to_full_base")
    return winner, {name: index_rows(col) for name, col in quotes.items()}, complete


def source_cell_error(item, obs):
    rate, amount, qty = obs.get("unit_price"), obs.get("extension"), obs.get("quantity")
    raw_unit = normalized(item.get("unit_raw") or item.get("unit"))
    if raw_unit in UNKNOWN_UNITS or raw_unit != normalized(obs.get("unit")):
        return "original_unit_missing_or_differs"
    if not money(qty) or qty < 0 or qty != item.get("quantity"):
        return "original_quantity_missing_or_differs"
    if qty == 0 and same_money(amount, 0) and (rate is None or money(rate) and rate >= 0):
        return None
    if not money(rate) or rate < 0 or not same_money(rate * qty, amount):
        return "original_unit_price_missing_or_extension_differs"
    return None


def incumbent_rates(case, requested, schedule):
    """Incumbent worksheet allocation uses the original full forecast denominator."""
    receipt = case["incumbent"]
    by = index_rows(receipt["lines"])
    require(by.keys() == schedule.keys(), "incumbent_schedule_incomplete")
    priced = [r for r in by.values() if r["status"] == "priced" and
              not (r.get("quantity") == 0 and r.get("market_amount") in (None, 0))]
    fixed = [r for r in by.values() if r["status"] == "owner_set"]
    require(all(money(r.get("market_amount")) and r["market_amount"] >= 0 for r in priced)
            and all(money(r.get("fixed_amount")) and r["fixed_amount"] >= 0 for r in fixed),
            "missing_incumbent_allocation")
    total_fixed = math.fsum(r["fixed_amount"] for r in fixed)
    denominator = math.fsum(r["market_amount"] for r in priced)
    output, problems = {}, set()
    for key in requested:
        it, row = schedule[key], by[key]
        rates = {}
        if not money(it.get("quantity")) or it["quantity"] < 0:
            problems.add("invalid_scheduled_quantity")
        elif row.get("quantity") != it["quantity"]:
            problems.add("incumbent_quantity_missing_or_differs")
        elif (normalized(row.get("unit_raw") or row.get("unit")) !=
              normalized(it.get("unit_raw") or it.get("unit"))):
            problems.add("incumbent_unit_differs")
        elif it["quantity"] == 0:
            if any(row.get(k) not in (None, 0) for k in ("market_amount", "fixed_amount")):
                problems.add("incumbent_zero_quantity_nonzero_extension")
            rates = dict.fromkeys(QUANTILES)
        elif row["status"] not in ("priced", "owner_set"):
            problems.add("incumbent_eligible_price_missing")
        else:
            for q in QUANTILES:
                headline = receipt["headline"].get(q)
                if not money(headline) or headline < total_fixed or (denominator <= 0 and priced):
                    problems.add("incumbent_percentile_unavailable")
                    continue
                amount = (row["fixed_amount"] if row["status"] == "owner_set" else
                          row["market_amount"] * ((headline - total_fixed) / denominator))
                rates[q] = amount / it["quantity"]
        output[key] = rates
    return output, problems


def schedule_positions(case):
    # Only the original takeoff may establish a raw payment unit for a forecast.
    # A subsequently observed winner's unit is checked separately by source_cell_error.
    items = [{**{k: row[k] for k in SCHEDULE_FIELDS if k in row},
              "project_key": row.get("project_key") or case["project_key"]} for row in case["items"]]
    for item in items:
        if item.get("source_scope_witness"):
            item.update(owner=case.get("owner"), market=case.get("market"))
    return index_rows(items)


def predict_case(case, engine):
    """Call the model with bid-independent inputs only; no bidder column is accessed."""
    try:
        date.fromisoformat(case["opening"])
        schedule = schedule_positions(case)
        return engine.estimate(list(schedule.values()), bid_date=case["opening"], n_bidders=case["assumed_bidders"],
                               market=case["market"], project_key=case["project_key"], owner=case.get("owner"))
    except (ValueError, KeyError) as error:
        return {"forecast_error": str(error)}


def evaluate(case, prediction):
    """Return all available per-row evidence even when the project comparison is held."""
    result = {k: case.get(k) for k in ("project_key", "title", "cohort", "opening", "source_url",
                                        "source_sha256", "opening_evidence", "incumbent_evidence")}
    result.update(status="held", reasons=[], lines=[])
    try:
        require(case["cohort"] in SPLITS and case.get("opening_evidence") == "original_verified",
                "unverified_opening_or_cohort")
        date.fromisoformat(case["opening"])
        require(case.get("source_url") and len(bytes.fromhex(case["source_sha256"])) == 32,
                "original_source_not_identified")
        schedule = schedule_positions(case)
        require(bool(schedule), "empty_schedule")
        unknown = [key for key, item in schedule.items() if bid_scope_reason(item) == "unknown_bid_scope"]
        if unknown:
            result["unresolved_base_positions"] = unknown
            result["reasons"].append("unknown_bid_scope")
            return result
        winner, quotes, complete = official_result(case, schedule)
        result.update(official_low_bidder=winner, full_original_low=case["base_bid_totals"][winner])
        require("forecast_error" not in prediction, prediction.get("forecast_error"))
        predicted = index_rows(prediction["lines"])
        require(predicted.keys() == schedule.keys(), "candidate_schedule_incomplete")
        reasons = set()
        retained = []
        for key, item in schedule.items():
            line, obs = predicted[key], quotes[winner].get(key, {})
            status = line["status"]
            excluded = status in EXCLUDED
            rates = {q: line.get("unit_price_" + q) for q in QUANTILES}
            row = dict(row_id=key, item_no=item["item_no"], description=item["description"],
                       quantity=item["quantity"], unit=item.get("unit_raw") or item["unit"],
                       status=status, market_unit=line.get("market_unit"),
                       reference_projects=line.get("reference_projects"), price_basis=line.get("price_basis"),
                       winner_unit_price=obs.get("unit_price"),
                       winner_extension=obs.get("extension"), candidate=rates, issues=[])
            scope_reason = exclusion_reason(item)
            row["scope_reason"] = scope_reason or None
            unresolved = scope_reason in UNRESOLVED_SCOPE
            if unresolved:
                row["issues"].append(scope_reason)
            if bool(scope_reason) != excluded and not unresolved:
                row["issues"].append("candidate_scope_differs_from_registered_filter")
            if scope_reason == "lump_sum" and status != "excluded_ls":
                row["issues"].append("lump_sum_scope_error")
            if excluded:
                if line.get("market_unit") is not None or any(v is not None for v in rates.values()):
                    row["issues"].append("excluded_line_received_model_price")
            if not scope_reason or unresolved:
                retained.append(key)
                if (line.get("quantity") != item["quantity"] or
                        normalized(line.get("unit")) != normalized(item["unit"])):
                    row["issues"].append("candidate_quantity_or_unit_differs")
                error = source_cell_error(item, obs)
                if error:
                    row["issues"].append(error)
                if item["quantity"] == 0:
                    if not same_money(line.get("market_amount"), 0):
                        row["issues"].append("candidate_zero_quantity_extension_unverified")
                elif status != "priced" or not all(money(v) and v >= 0 for v in rates.values()):
                    row["issues"].append("candidate_eligible_price_missing")
            reasons.update(row["issues"])
            result["lines"].append(row)
        if not retained:
            reasons.add("no_eligible_lines")
        original_verified = all(not exclusion_reason(schedule[k])
                                and not source_cell_error(schedule[k], quotes[winner][k]) for k in retained)
        result["official_eligible_subtotal"] = (math.fsum(quotes[winner][k]["extension"] for k in retained)
                                               if retained and original_verified else None)
        ranking = {}
        for name, col in quotes.items():
            if original_verified and retained and complete[name] and all(not source_cell_error(schedule[k], col[k]) for k in retained):
                ranking[name] = math.fsum(col[k]["extension"] for k in retained)
        result["eligible_basket_subtotals"] = dict(sorted(ranking.items(), key=lambda kv: kv[1]))
        result["basket_bidder_columns_held"] = sorted(set(quotes) - set(ranking))
        result["candidate_hold_reason"] = prediction.get("hold_reason")
        result["prior_calibration"] = prediction.get("calibration")
        result["candidate_headline"] = {q: prediction["headline"].get(q) for q in QUANTILES}
        if original_verified and retained and result["official_eligible_subtotal"] <= 0:
            reasons.add("nonpositive_official_eligible_subtotal")
        baseline, errors = incumbent_rates(case, retained, schedule)
        reasons.update(errors)
        if case.get("incumbent_evidence") != "prior_date_frozen":
            reasons.add("incumbent_forward_evidence_incomplete")
        eligible_rows = [r for r in result["lines"] if r["row_id"] in baseline]
        for row in eligible_rows:
            row["incumbent"] = baseline[row["row_id"]]
            if len(row["incumbent"]) != len(QUANTILES):
                row["issues"].append("incumbent_eligible_price_or_percentile_missing")
        sums = {}
        for arm in ARMS:
            sums[arm] = {}
            for q in QUANTILES:
                physical = [r for r in eligible_rows if r["quantity"] != 0]
                values = [r[arm].get(q) for r in physical]
                subtotal = None
                if eligible_rows and all(money(v) and money(r["quantity"]) and r["quantity"] > 0
                                         for v, r in zip(values, physical, strict=True)):
                    subtotal = math.fsum(v * r["quantity"] for v, r in zip(values, physical, strict=True))
                sums[arm][q] = subtotal
                if arm == "candidate" and subtotal is not None and not same_money(
                        subtotal, result["candidate_headline"][q]):
                    reasons.add("candidate_units_do_not_reconcile_to_headline")
        result["predictions"] = sums
        result["eligible_lines"] = len(retained)
        result["reasons"] = sorted(reasons)
        result["status"] = "held" if reasons else "paired"
    except (ValueError, KeyError) as error:
        result["reasons"].append(str(error))
    return result


def summarize(cases):
    paired = [r for r in cases if r["status"] == "paired"]
    out = {"projects": len(cases), "paired": len(paired), "held": len(cases) - len(paired),
           "hold_reasons": dict(Counter(reason for case in cases for reason in case["reasons"]))}
    rows = [r for case in paired for r in case["lines"] if r["status"] not in EXCLUDED]
    out["eligible_paired_rows"] = len(rows)
    out["zero_quantity_rows_omitted_from_unit_accuracy"] = sum(r["quantity"] == 0 for r in rows)
    rows = [r for r in rows if r["quantity"] > 0]
    out["zero_unit_outcomes_omitted_from_percentage_error"] = sum(r["winner_unit_price"] == 0 for r in rows)
    for arm in ARMS:
        out[arm] = {
            "project": {q: _metrics([(c["predictions"][arm][q], c["official_eligible_subtotal"])
                                    for c in paired]) for q in QUANTILES},
            "unit": {q: _metrics([(r[arm][q], r["winner_unit_price"]) for r in rows
                                  if r["winner_unit_price"] > 0]) for q in QUANTILES}}
    return out


def main():
    from src.eligible_estimator import EligibleEstimator
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("corpus", "cases", "output"):
        p.add_argument(key, type=Path)
    args = p.parse_args()
    content = args.cases.read_bytes()
    cases = json.loads(content)
    require(len(set(c["project_key"] for c in cases)) == len(cases), "duplicate_project_key")
    require(len(set(c["source_sha256"] for c in cases)) == len(cases), "duplicate_bid_tab")
    cases.sort(key=lambda c: c["opening"])
    corpus_hash = hashlib.sha256(content).hexdigest()
    forecast_path = args.output.with_suffix(".forecasts.json")
    require(not args.output.exists() and not forecast_path.exists(), "output_files_already_exist")
    engine = EligibleEstimator(args.corpus)
    forecasts = {c["project_key"]: predict_case(c, engine) for c in cases}
    # Persist the entire candidate run before the independent scorer looks at any bidder column.
    snapshot = {"input_sha256": corpus_hash, "training": engine.provenance(), "forecasts": forecasts}
    with forecast_path.open("x") as f:
        json.dump(snapshot, f, indent=2, allow_nan=False)
        f.write("\n")
    results = [evaluate(c, forecasts[c["project_key"]]) for c in cases]
    output = {"input_sha256": corpus_hash, "forecast_sha256": hashlib.sha256(forecast_path.read_bytes()).hexdigest(),
              "projects": results,
              "by_cohort": {name: summarize([r for r in results if r["cohort"] == name]) for name in SPLITS}}
    with args.output.open("x") as f:
        json.dump(output, f, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
