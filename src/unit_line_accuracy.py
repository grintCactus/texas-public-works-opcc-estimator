"""Forward-in-time accuracy on the unit-priced lines (the project's measure since 2026-11-22).

    python src/unit_line_accuracy.py                 # the unit-line measure
    python src/unit_line_accuracy.py --covered       # production's covered scope, for comparison
    python src/unit_line_accuracy.py --json out.json # also write every letting's record

What is measured.  Every public letting is priced by estimate_low_bid.calibrate_forward(write=False): reference
cells, index, discount, comparables, centring and the P80 divisor from lettings dated strictly before it.  With
the unit-line measure (SCOPE_UNIT_LINES) each back-test schedule leaves out its lump-sum lines (LS-type units,
and mobilization in any unit) and its owner-set money; the actual is the low bidder's own amount on the remaining
covered lines that the pass priced (uncovered and unpriced lines are out of both sides).  Centring, the P80
divisor and the guard are fitted on those records.  Production's own P50 / P80 for a new schedule are not changed
by this script: it writes nothing.

Reported (municipal lettings from 2024-01-01, TxDOT from 2023-01-01, each with a P80): P80 under the low bid,
median overshoot (P80 / low - 1 where P80 >= low), share within 1.00-1.13, P50 median error, mean |ln(P50 / low)|,
the P80 / P50 multiplier, the overshoot at a matched 70 / 75 / 80% not-under rate, the under count per year, and
the line accuracy against the median bidder (lines with at least 3 bidders, covered, priced, in the scope).
Runs in about three minutes on the full working copy."""

import argparse
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import estimate_low_bid as e  # noqa: E402

START = {"municipal": "2024-01-01", "txdot": "2023-01-01"}


def overshoot(p80):
    o = [x - 1 for x in p80 if x >= 1.0]
    return statistics.median(o) if o else float("nan")


def matched(p50, share):
    """Overshoot at a matched not-under share: one multiplier for the whole set so that `share` of the lettings
    are not under."""
    xs = sorted(p50)
    k = min(max(int(math.floor((1 - share) * len(xs))), 0), len(xs) - 1)
    s = 1.0 / xs[k]
    return overshoot([s * x for x in xs])


def metrics(rs):
    p50 = [r["p50"] for r in rs]
    p80 = [r["p80"] for r in rs]
    years = {}
    for r in rs:
        a = years.setdefault(r["date"][:4], [0, 0])
        a[0] += 1
        a[1] += r["p80"] < 1.0
    return {"lettings": len(rs), "under": sum(x < 1.0 for x in p80) / len(rs),
            "overshoot": overshoot(p80), "in_band": sum(1.0 <= x <= 1.13 for x in p80) / len(rs),
            "p50_error": statistics.median(abs(x - 1) for x in p50),
            "mean_abs_ln": sum(abs(math.log(x)) for x in p50) / len(rs),
            "p50_ratio": statistics.median(p50),
            "p80_over_p50": statistics.median(b / a for a, b in zip(p50, p80)),
            "matched_70_75_80": [matched(p50, s) for s in (.70, .75, .80)],
            "under_by_year": {y: v[1] for y, v in sorted(years.items())},
            "lettings_by_year": {y: v[0] for y, v in sorted(years.items())}}


def line_metrics(rs, min_bidders=3):
    err, lnr, med, within = 0.0, [], 0.0, 0
    for r in rs:
        for ln in r.get("lines") or []:
            fam, un, sz, bd, dn, qty, ours, low, mb, nb, pkey, unc, priced = ln
            if unc or not priced or not ours or ours <= 0 or mb is None or mb <= 0 or nb < min_bidders:
                continue
            err += abs(ours - mb)
            med += mb
            lnr.append(abs(math.log(ours / mb)))
            within += 1 / 1.2 <= ours / mb <= 1.2
    if not lnr:
        return None
    return {"lines": len(lnr), "sum_abs_error": err, "sum_median_bid": med,
            "half_of_lines_within": math.exp(statistics.median(lnr)) - 1, "within_20pct": within / len(lnr)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--covered", action="store_true", help="production's covered scope instead")
    ap.add_argument("--json", help="write the per-letting records here")
    a = ap.parse_args(argv)
    e.SCOPE_UNIT_LINES = not a.covered
    e.RECORD_LINES = not a.covered
    pl = []
    try:
        _, cov = e.calibrate_forward(write=False, per_letting=pl)
    finally:
        e.SCOPE_UNIT_LINES = e.RECORD_LINES = False
    out = {"scope": "covered" if a.covered else "unit_lines", "counts": dict(cov)}
    print("scope: %s   counts: %s" % (out["scope"], dict(cov)))
    for mk in ("municipal", "txdot"):
        rs = [r for r in pl if r["market"] == mk and r["date"] >= START[mk] and "p80" in r]
        if not rs:
            continue
        m = metrics(rs)
        m["line_accuracy"] = line_metrics(rs) if not a.covered else None
        out[mk] = m
        print("\n%s, lettings from %s: %d" % (mk, START[mk], m["lettings"]))
        print("  P80 under the low bid  %6.2f%%   by year %s" % (
            100 * m["under"], ", ".join("%s %d of %d" % (y, m["under_by_year"][y], n)
                                       for y, n in m["lettings_by_year"].items())))
        print("  median overshoot       %6.2f%%   within 1.00-1.13: %.1f%%" % (100 * m["overshoot"],
                                                                         100 * m["in_band"]))
        print("  P50 median error       %6.2f%%   mean |ln| %.4f   median P50 / low %.3f   P80 / P50 %.3f" % (
            100 * m["p50_error"], m["mean_abs_ln"], m["p50_ratio"], m["p80_over_p50"]))
        print("  overshoot at 70 / 75 / 80%% not under: %s" % " / ".join(
            "%.1f%%" % (100 * x) for x in m["matched_70_75_80"]))
        la = m["line_accuracy"]
        if la:
            print("  lines (>= 3 bidders): %d, half within %.1f%%, within +-20%%: %.1f%%, "
                  "sum |ours - median bid| $%.1fM of $%.1fM" % (
                      la["lines"], 100 * la["half_of_lines_within"], 100 * la["within_20pct"],
                      la["sum_abs_error"] / 1e6, la["sum_median_bid"] / 1e6))
    if a.json:
        out["per_letting"] = pl
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(out, f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
