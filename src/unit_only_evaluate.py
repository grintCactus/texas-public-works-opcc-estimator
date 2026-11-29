"""Score each issued unit percentile independently of the other two percentiles.

Run python -m src.unit_only_evaluate OBSERVATIONS VERIFIED_CASES.json OUTPUT.json.
Preserve a separately frozen forecast snapshot before accessing original outcomes.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from src.eligible_corpus import UNRESOLVED_SCOPE, exclusion_reason
from src.eligible_evaluate import (
    ARMS, EXCLUDED, SPLITS, evaluate, incumbent_rates, index_rows, money, normalized, official_result,
    predict_case, require, same_money, schedule_positions, source_cell_error, summarize,
)
from src.opcc_accuracy import QUANTILES, _metrics


INCOMPLETE_LINE = {"candidate_eligible_price_missing", "incumbent_eligible_price_or_percentile_missing"}


def rate(value):
    return money(value) and value >= 0



def bind_unit_evidence(case, result, prediction):
    """Build unit denominators from the original physical schedule, independent of a model's coverage."""
    if not result.get("official_low_bidder"):
        return
    schedule = schedule_positions(case)
    winner, quotes, _ = official_result(case, schedule)
    sources = index_rows(prediction.get("lines", []))
    reasons = {key: exclusion_reason(item) for key, item in schedule.items()}
    eligible = [key for key, reason in reasons.items() if not reason or reason in UNRESOLVED_SCOPE]
    baseline, _ = incumbent_rates(case, eligible, schedule)
    for row in result["lines"]:
        key = row["row_id"]
        item = schedule[key]
        source = sources[key]
        row["unit_method"] = {k: source[k] for k in
                              ("references", "reference_projects", "available_projects", "thin_evidence",
                               "p70_factor", "p80_factor", "calibration_n", "calibration_scope",
                               "reason", "hold_reason") if k in source}
        row["registered_unit_eligible"] = key in baseline
        if key in baseline:
            row["unit_diagnostic_incumbent"] = baseline[key]
            row["original_unit_error"] = reasons[key] or source_cell_error(item, quotes[winner][key])
            row["candidate_verified_rate_position"] = (
                source["status"] not in EXCLUDED and source.get("quantity") == item["quantity"]
                and normalized(source.get("unit")) == normalized(item["unit"]))


def independent_percentiles(results):
    """Unit diagnostics may include valid lines from an otherwise incomplete base."""
    quantiles = {}
    for q in QUANTILES:
        scope_counts = Counter()
        missing = Counter()
        candidate_holds = Counter()
        project_holds = Counter()
        units = {arm: [] for arm in ARMS}
        paired_units = {arm: [] for arm in ARMS}
        projects = {arm: [] for arm in ARMS}
        paired_projects = {arm: [] for arm in ARMS}
        for case in results:
            if not case.get("lines") or not case.get("official_low_bidder"):
                project_holds["unverified_original_or_scope"] += 1
                continue
            covered = [r for r in case["lines"] if r.get("registered_unit_eligible", r["status"] not in EXCLUDED)]
            scope_counts["all_original_positions"] += len(case["lines"])
            scope_counts["outside_scope"] += len(case["lines"]) - len(covered)
            physical_verified = True
            for row in covered:
                # A missing unit at a different percentile has no bearing on this one.
                if row.get("original_unit_error",set(row["issues"]) - INCOMPLETE_LINE):
                    physical_verified = False
                    scope_counts["unverified_geometry_or_winning_cell"] += 1
                    continue
                if row["quantity"] == 0:
                    scope_counts["zero_quantity"] += 1
                    continue
                observed = row["winner_unit_price"]
                if not rate(observed):
                    physical_verified = False
                    scope_counts["unverified_geometry_or_winning_cell"] += 1
                    continue
                if observed == 0:
                    scope_counts["zero_winning_rate"] += 1
                    continue
                scope_counts["comparable_original_units"] += 1
                pair = {}
                for arm in ARMS:
                    if arm == "candidate" and not row.get("candidate_verified_rate_position",True):
                        continue
                    if arm == "incumbent":
                        val = row.get("unit_diagnostic_incumbent",row.get(arm, {})).get(q)
                    else:
                        val = row.get(arm, {}).get(q)
                    if rate(val):
                        units[arm].append((val, observed))
                        pair[arm] = val
                if "candidate" not in pair:
                    method = row.get("unit_method", {})
                    if not row.get("candidate_verified_rate_position", True):
                        why = "candidate_row_geometry_or_scope"
                    elif row.get("market_unit") is None:
                        why = "no_comparable_prior_unit_basis"
                    elif row["market_unit"] == 0:
                        why = "zero_unit_basis_for_multiplier"
                    elif q != "p50" and method.get("calibration_n", 0) < 10:
                        why = "insufficient_prior_unit_residuals"
                    else:
                        why = "candidate_rate_unavailable"
                    candidate_holds[why] += 1
                if len(pair) == len(ARMS):
                    for arm,val in pair.items():
                        paired_units[arm].append((val, observed))
                else:
                    missing[" and ".join(arm for arm in ARMS if arm not in pair)] += 1
            actual = case.get("official_eligible_subtotal")
            if not physical_verified or not money(actual) or actual <= 0:
                project_holds["unverified_eligible_project_amount"] += 1
                continue
            available = {}
            for arm in ARMS:
                if arm == "candidate" and any(not r.get("candidate_verified_rate_position",True) for r in covered):
                    continue
                value = case.get("predictions",{}).get(arm,{}).get(q)
                if not rate(value):
                    continue
                if arm == "candidate" and not same_money(value, case["candidate_headline"].get(q)):
                    continue
                available[arm] = value
                projects[arm].append((value, actual))
            if len(available) == len(ARMS):
                for arm,v in available.items():
                    paired_projects[arm].append((v,actual))
            else:
                project_holds[" and ".join(arm for arm in ARMS if arm not in available)] += 1
        denominator = scope_counts["comparable_original_units"]
        n = len(paired_units["candidate"])
        quantiles[q] = {
            "unit_scope": dict(scope_counts), "paired_units": n,
            "paired_share_of_comparable_units": n/denominator if denominator else None,
            "units_missing_rates_by_arm": dict(missing), "candidate_rate_holds": dict(candidate_holds),
            "all_available_units_by_arm": {a:_metrics(units[a]) for a in ARMS},
            "same_units": {a:_metrics(paired_units[a]) for a in ARMS},
            "all_available_projects_by_arm": {a:_metrics(projects[a]) for a in ARMS},
            "same_projects": {a:_metrics(paired_projects[a]) for a in ARMS},
            "project_holds": dict(project_holds),
        }
    return quantiles


def main():
    from src.unit_only_estimator import UnitOnlyEstimator
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("observations", "cases", "output"):
        p.add_argument(name,type=Path)
    args = p.parse_args()
    content=args.cases.read_bytes()
    cases=sorted(json.loads(content),key=lambda c:c["opening"])
    require(len({c["project_key"] for c in cases})==len(cases), "duplicate_project_key")
    require(len({c["source_sha256"] for c in cases})==len(cases), "duplicate_bid_tab")
    snapshot_path=args.output.with_suffix(".forecasts.json")
    require(not args.output.exists() and not snapshot_path.exists(), "output_files_already_exist")
    engine=UnitOnlyEstimator(args.observations)
    forecasts={c["project_key"]:predict_case(c,engine) for c in cases}
    digest=hashlib.sha256(content).hexdigest()
    with snapshot_path.open("x") as f:
        json.dump({"input_sha256":digest, "training":engine.provenance(), "forecasts":forecasts},
                  f,indent=2,allow_nan=False)
        f.write("\n")
    results=[evaluate(c,forecasts[c["project_key"]]) for c in cases]
    for case,result in zip(cases,results,strict=True):
        bind_unit_evidence(case,result,forecasts[case["project_key"]])
    groups={k:[r for r in results if r["cohort"] == k] for k in SPLITS}
    output={"input_sha256":digest, "forecast_sha256":hashlib.sha256(snapshot_path.read_bytes()).hexdigest(),
            "projects":results, "complete_project_pairs_by_cohort":{k:summarize(rows) for k,rows in groups.items()},
            "percentiles_by_cohort":{k:independent_percentiles(rows) for k,rows in groups.items()},
            "all_originals_percentiles":independent_percentiles(results),
            "percentiles_by_project":{r["project_key"]:independent_percentiles([r]) for r in results}}
    with args.output.open("x") as f:
        json.dump(output,f,indent=2,allow_nan=False)
        f.write("\n")


if __name__=="__main__":
    main()
