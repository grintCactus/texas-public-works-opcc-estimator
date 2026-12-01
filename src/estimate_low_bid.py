"""The estimator: market median -> expected low bid, with a calibrated interval.

Everything else in this project produces a piece of this.  price_reference.csv
gives the market level, price_by_quantity_band_family.csv the quantity shape,
price_time_index.csv / index_by_market.csv the escalation,
competition_discount_municipal.csv and _pooled.csv the competition discount.
This joins them, and the joining is where the mistakes live.

THE DISCOUNT GOES ON THE TOTAL, NOT ON EACH UNIT PRICE.

That is measured, not assumed.  The discount was calibrated as a project-level
order statistic -- the winner's total over the median bidder's total -- so
spreading it across unit prices assumes the winner discounts every line item
alike, and that assumption was tested rather than argued.

Two corrections to how this was first written, both found by adversarial
verification and both worth keeping on the record.  First, the two routes were
NOT given an identical price level: they differed by a median 2.16%, so the
original framing ("holding the price level exact") overstated the test.
Second, the item-level ratios once cited as the mechanism -- 0.24 for mowing
per mile, 0.61 for lump-sum mobilisation, 0.82 for subgrade stabilisation, out
of unbalanced_bidding.csv -- are COMPOSITION ARTEFACTS, not within-letting
discounts.  Measured inside a letting the same three are 0.951 / 0.875 / 0.945.
The dramatic numbers came from comparing a winner's items against a different
mix of other bidders' items.

The conclusion survives both corrections, re-run on the 831 lettings where
both routes are computable and fed the identical per-item price level:

    route                              lettings   est/actual   median |error|
    total x f(n_bidders)                    831       0.9861            6.5%
    unit price x family ratio               831       0.9956            8.4%
    no discount at all                    2,040       1.1560           15.6%

Total placement wins on 517 of those 831 lettings, sign test p = 1.9e-12, and
still wins when route B is re-armed with out-of-fold family ratios.  It also
wins on coverage: route B can fully price only 41% of lettings, and 7 of the
157 municipal ones, because the family ratios are TxDOT-derived and transfer
to municipal work at r = 0.211.  Leaving the discount out is not an option --
it costs a systematic +15.6%.  unbalanced_bidding.csv answers a different
question, which line items a winner loads, and is not an input here.

One thing the placement test cannot show: this advantage is measured with the
price level known.  End to end it is the PRICE LEVEL, not the placement, that
dominates -- see the interval section below.

MUNICIPAL WORK USES THE MUNICIPAL DISCOUNT -- FOR ITS CENTRE, NOT ITS SPREAD.

This claim was published wrong first and the correction is the interesting
part.  The original read: municipal table 0.9973 / 7.1% median error against
pooled 1.0175 / 7.6%, on 157 municipal lettings.  That comparison was circular.
156 of those 157 lettings were in the 278 the municipal table was fitted from,
and the headline was not even a measurement: with f_bin set to the median of
the same ratios it is scored against, median(f_bin / ratio_i) is exactly 1.0000
by construction.  The 0.9973 was a memorised 1.0.

Measured out of fold instead, each test letting removed from the fit:

    discount table                   est/actual   median |error|
    nine-bin municipal                   0.9975            7.09%
    pooled x one municipal shift         1.0016            7.59%
    pooled, unshifted                    1.0230            6.41%

So: the municipal table buys an UNBIASED CENTRE and costs about 0.7 points of
spread.  It does not buy accuracy -- the unshifted pooled table has the lowest
error of the three.  That trade is taken deliberately, because a bid estimate
that runs 2.3% high loses jobs it would have won, while a slightly wider spread
around the right centre does not.

The nine per-bidder-count bins are gone.  Over 400 half-splits the one-shift
version beat them on error in exactly 200 of 400 -- a coin flip -- so the nine
parameters, fitted on as few as 7 lettings each, bought nothing that one
parameter fitted on all 278 does not.  competition_discount_municipal.csv is
now the pooled table times a single measured factor (0.9775), with n=1 forced
to 1.0 because a sole bid has no order statistic to discount.

That the two markets differ at all is separately supported and survives: at
matched bidder counts the municipal ratio is lower in 9 of 9 bins (sign test
p = 0.0039; stratified Wilcoxon over 270 lettings p = 4.4e-07).  Municipal bids
are more dispersed (sigma 0.151 vs 0.143) and the low bid is an order
statistic, so more dispersion pushes the minimum further below the median.

THE INTERVAL IS THE WHOLE PIPELINE'S ERROR, NOT THE DISCOUNT'S.

Not an assembled sigma either: combining a price-level sigma with a discount
sigma would need their correlation and would double-count the part of the price
error that averages out across a schedule.  `calibrate()` measures realised
est/actual quantiles and `estimate()` inverts them, so the interval is
calibrated by construction and moves when the data moves.

The first version of this calibrated on the DISCOUNT ALONE -- it handed each
letting its own median bidder total as the price level, exact, and measured
only what f(n) did to it.  That gave 6.9% median error and an interval to
match, and the interval was wrong, because a real estimate does not know the
letting's own totals.  It substitutes family medians out of price_reference for
every line item, and that substitution carries far more error than the discount
does.  Running the full path on a real 144-item DFW stormwater letting returned
$2,949,114 against an actual winning total of $2,150,000 -- 37% high, outside
the 80% band the discount-only calibration had printed.

So `calibrate()` now runs the whole path: it rebuilds each real letting's
schedule from the panel, prices every item from price_reference exactly as a
user would, totals it, applies f(n), and compares against the identified
winner's total.  `mode="discount_only"` keeps the old measurement, because the
two together say something neither says alone -- the gap between them is the
price-level substitution error, which is where the accuracy is actually lost
and therefore where the next work belongs.

Both are IN-SAMPLE on the price level: a letting's own rows helped form the
family medians it is then priced against, so the full-path number is optimistic
too.  It is reported as a floor on the error, not as the error.

A price already on a winning or contract basis must never be discounted again.
price_reference.csv is built from `comp` in build_master.py, which is 598,326
rows all carrying price_basis='all_bids' -- no contract prices, so the discount
applies.  `assert_all_bids_basis()` re-checks that at load time instead of
trusting this comment.
"""
import bisect
import collections
import contextlib
import csv
import datetime as _dt
import hashlib
import math
import os
import re
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comparables  # noqa: E402
import coverage as coverage_rule  # noqa: E402  (src/coverage.py, the "not covered" rule)
import item_tokens  # noqa: E402
import qty_shape  # noqa: E402
import semantic_embed  # noqa: E402  (src/semantic_embed.py: the local text model of SEMANTIC_SAME)

assert hasattr(coverage_rule, "uncovered_class"), (
    "src/coverage.py is shadowed by another module named 'coverage'")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLEAN = os.path.join(ROOT, "data", "clean")

MUNICIPAL_SOURCES = {"city_bidtab"}
# A bidder count this far from the nearest calibrated bin is not covered.  The
# discount flattens above ~8 bidders, so extrapolating two bins is tolerable
# and extrapolating five is not.
MAX_BIN_DISTANCE = 2
# ROUND 16 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND16.md, queue
# M155): a bidder count ABOVE the table's highest bin is priced off that bin
# (marked extrapolated) instead of refused.  The discount is flat at the
# many-bidder end, and the refusal gave a 17-bidder city letting no estimate
# at all.  The n <= 1 rule and every other refusal -- below the lowest bin,
# a gap of more than MAX_BIN_DISTANCE inside the table, no table -- are
# unchanged.  OFF is production; pricing_rule(clamp_high_bidders=True) or
# its preset round16_c (holdout_eval --compare-switch round16_c) turns it on.
CLAMP_ABOVE_TOP_BIN = True         # C: ON in production since round 18
ROUND16_C = ("clamp_high_bidders",)  # the preset pricing_rule(round16_c=True)

# A letting is scored only when its schedule has at least this many items.  A
# one-line tab is a total-only or lump-sum award, not an item schedule, and the
# estimator's input IS an item schedule: the two public lettings that scored
# 119x and 31x out of fold (Mesquite 2022-062, Collin 2023-138 DRAFT) each
# parsed to a single item (reports/opcc_benchmark.md, section 6, item 14).
MIN_SCHEDULE_ITEMS = 3

# OWNER-SET MONEY: allowances, contingencies, force accounts.  The owner writes
# the amount into the bid form and every bidder copies it, so it is not a price
# anybody bid.  Measured on the public tabs: of 224 allowance-worded items quoted
# by two or more bidders, 200 carry one identical amount (185 of 202 in the
# parser's `contingency` family); most of the rest are percentage contingencies
# or ordinary items that merely say "allow".  Pricing such a line off OTHER
# projects' allowances returns some other owner's figure: one tab writes an
# allowance of N dollars as N x $1 under unit ALLOW, and pricing N units at the
# family median per ALLOW unit (over $11,000) made it hundreds of millions of
# dollars.  So an owner-set amount is taken at face
# value and kept OUT of the competition discount, and an allowance-like line
# with no amount is priced as before but flagged.  No rule reads a quantity as
# dollars: that convention occurs in 0 of the 72 public ALLOW items, so the
# amount has to be given, never guessed.
ALLOWANCE_UNITS = {"ALLOW", "ALLOWANCE", "ALW", "ALLW", "DOL"}
ALLOWANCE_RE = re.compile(
    r"\b(?:allowances?|contingenc\w*|force\s*accounts?|cash\s+allow\w*)\b",
    re.I)


def allowance_like(family, unit, description=""):
    """An item worded or filed as owner-set money."""
    return ((family or "") == "contingency"
            or (unit or "").strip().upper() in ALLOWANCE_UNITS
            or bool(ALLOWANCE_RE.search(description or "")))


def is_owner_fixed(unit_prices, family, unit, description=""):
    """Owner-set money recognised from the bids themselves: two or more bidders
    quoting one identical amount on an allowance-like line.  Used where the
    bids are known (the back-tests); a user's schedule says so by giving the
    amount instead."""
    ps = [p for p in unit_prices if p]
    return (len(ps) >= 2 and max(ps) - min(ps) <= 0.01
            and allowance_like(family, unit, description))


def owner_fixed_amount(item):
    """The face value of an owner-set line in a schedule, or None.

    Taken only when the schedule gives it: an `amount`, or a unit_price on a
    line that is allowance-like (or marked owner_fixed).  A unit price on an
    ordinary line is ignored -- prices are estimated, never read off the input.
    """
    amt = _f(item.get("amount"))
    if amt and amt > 0:
        return float(amt)
    up = _f(item.get("unit_price"))
    q = _f(item.get("quantity"), 0.0) or 0.0
    if up and up > 0 and q > 0 and (
            item.get("owner_fixed")
            or allowance_like(item.get("family"), item.get("unit"),
                              item.get("description") or "")):
        return float(up) * q
    return None


# REMOVAL IDENTITY in the band and family tables (item_tokens.REMOVAL_IDENTITY
# for the token table).  A removal-only row is filed under family + "#rm", so
# removal work and the same family's new work never share a cell: a removal
# line is priced only from removal history and new work only from new work.
# The quantity-shape table is still read by the original family.  A removal-
# only line whose own #rm cells are all empty is not priced as new
# construction: it gets the schedule's typical line amount (estimate()).
# Pre-registered as variant F2 of p50fix round 5 (handoff/scratchpad/p50fix/
# PREREGISTRATION_ROUND5.md, the rule of defects/PREREGISTRATION.md item 1)
# and chosen under its rule on the 2026-11-20 snapshot: municipal 2024-26
# median P80 overshoot 69.0% -> 60.4%, P80 under 15.5% -> 16.1%, mean |ln|
# 0.435 -> 0.420 (90% interval -0.028 to -0.003); TxDOT 2023-26 51.3% ->
# 48.8%, 16.3% -> 16.1%, 0.370 -> 0.362.
REMOVAL_SUFFIX = "#rm"
# ABANDONMENT IDENTITY, AB2 (round 17; item_tokens.ABANDON_FAMILY_KEY with
# ABANDON_IDENTITY, both OFF by default): an abandon-only row is filed under
# family + "#ab", so abandonment and the same family's new work never share a
# band or family cell; a line with no "#ab" cell of its own gets the typical
# line amount, as a removal-only one does.
ABANDON_SUFFIX = "#ab"


def family_key(family, description=""):
    """The family as the band and family tables key it."""
    if item_tokens.REMOVAL_IDENTITY and item_tokens.removal_only(
            description or ""):
        return (family or "") + REMOVAL_SUFFIX
    if item_tokens.ABANDON_IDENTITY and item_tokens.ABANDON_FAMILY_KEY and \
            item_tokens.abandon_only(description or ""):
        return (family or "") + ABANDON_SUFFIX
    return family


def _base_family(fk):
    """family_key() undone: the classifier's own family."""
    return fk.split("#")[0] if fk else fk


# V2+F1+F2 (adopted 2026-11-20).  Selected by p50fix round 5 on data
# snapshot 3 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND5.md with
# addendum R5-1; reports/p50_fix_round5_snap3.md) and confirmed on the locked
# public test set (Registration 3, data/test_holdout/REGISTRATIONS.md): P80
# under the low bid 19.6% (<= 20%), median overshoot 35.9% -> 31.0%, P50
# median error 18.4% -> 13.6%.  Three parts:
#   F2  removal identity (family_key above, item_tokens.REMOVAL_IDENTITY);
#   F1  size fallback (SIZE_FALLBACK, SizeCells, item_market_price);
#   V2  comparables blend (COMPARABLES_BLEND, comparables.py, estimate()).
# The switches exist so the rule before the change can be reproduced (the
# self-tests' control, and holdout_eval's decoy draw); production runs with
# all three on.
SIZE_FALLBACK = True
COMPARABLES_BLEND = True
SIZE_K_MIN_SIZES, SIZE_K_MIN_LETTINGS = 5, 20       # registered (round 5)
SIZE_K_ONE = ("water_pipe", "sanitary_pipe", "storm_pipe")   # k = 1, else 0

# T1 (TxDOT only): round 1's C4 -- an exact word-set cell with >= 5 lettings
# prices a line instead of the weighted median of every match, and
# mobilization is priced as a share of the rest of the schedule -- plus
# round 2's D1, the competition discount by bidder class x the model's own
# pre-discount size, also inside V2's competition adjustment (round 3's
# V2+C4+D1 rules, on top of V2+F1+F2).  Pre-registered and selected by p50fix
# round 6 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND6.md, md5
# ddc945cb...) on data snapshot 4, forward: TxDOT 2023-26 median P80
# overshoot 37.2% -> 31.3%, P80 under 16.7% -> 16.0%, mean |ln| 0.269 ->
# 0.242 (90% interval -0.034 to -0.020); municipal untouched.  The locked
# public test set is municipal only, so T1 has no locked-set confirmation;
# judge it on TxDOT lettings bid after 2026-11-20.  TxDOT bridge
# maintenance (72 lettings) went 20.8% -> 26.4% under.
TXDOT_C4D1 = True
C4_MIN_N = 5                       # exact cell: Jaccard 1 and >= 5 lettings
MOB_MIN_LETTINGS = 20              # mobilization ratio: >= 20 earlier lettings
D1_MIN = 10                        # D1 cell: >= 10 earlier scored lettings
D1_SIZE_EDGES = (250e3, 1e6, 5e6)
T1_FILE = "estimator_t1_txdot.csv"  # D1 records + model totals (calibrate_forward)

# COVERAGE SCOPE (user decision 2026-11-20; the line rule is src/coverage.py,
# md5 5d14769b..., fixed before any scoring under it).  The user:
# "If it is a pump, generator or prefab bridge -- something we have almost nothing comparable for --
# we call it not covered and flag it in the quote ... for those we give a price plus 'not covered', since
# any price for an uncovered item is unreasonable ... when judging ... take the uncovered part out and see how accurate the price is."
# With COVERAGE_SCOPE on, a line coverage.uncovered_class() names is NOT priced:
#   * no line price; it is out of the line total, the bid part, V2's
#     comparables match (the schedule's own lines) and T1's mobilization
#     share (the schedule's base, and the bids MobRatio fits the ratio on);
#   * estimate() lists it under `uncovered` (item no, description, class,
#     quantity, unit, "Not covered -- get a separate quote"), with uncovered_share_lines and a
#     warning put first; P50/P80 cover the other lines only;
#   * an amount the user gives for it (a vendor quote: `quote`, or `amount`
#     as owner_fixed_amount reads it) is taken at face value, outside the
#     discount and the centring; once every uncovered line has one, a
#     COMPLETE total (covered P50/P80 + the quotes) is shown beside them;
#   * an allowance-like line whose amount is given stays owner-set money
#     whatever its words (nobody bids it, so it needs no comparable).
# Back-tests (calibrate_forward, holdout_eval) score the covered estimate
# against the low bid minus the LOW BIDDER's own amounts on the uncovered
# lines (actual_low; the per-line median bidder amount is kept as
# actual_low_med for a sensitivity replay); the 90%-priced rule counts the
# covered lines; centring, P80 divisor and guard are fitted on those covered
# records; a not_covered letting is neither scored nor calibrated on.
#
# NOT COVERED AS A WHOLE -- one rule, fixed 2026-11-20 from the line
# descriptions alone, before any scoring under it.  The estimate is
# not_covered (no P50/P80 at all, only the warning) when
#   (a) the uncovered lines are MORE than half of the schedule's lines, or
#   (b) an uncovered line priced per LS IS the facility: its description
#       names a pump / lift / booster station, a treatment plant or a
#       storage tank (WHOLE_FACILITY_RE), and every other word in it is a
#       completeness or filler word (WHOLE_FACILITY_WORDS: "complete",
#       "in place", "construct", "new", "rehabilitation", "improvements",
#       "upgrade", "and substructure", numbers, ...).  "Lift station
#       complete in place", "complete pump station", "lift station
#       rehabilitation", "ground storage tank 1.0 mg" are the facility;
#       "lift station odor control", "pump station control and scada",
#       "lift station site work", "paint ... elevated storage tank" are not.
# Why: then the covered lines are only the periphery (mobilization, site
# work, bypass pumping) of a job whose core has no comparable, and a P50/P80
# of the periphery would be read as the price of the job -- the quote the
# user calls unreasonable.  (b) is kept narrow on purpose: a miss still
# leaves the covered estimate under the "not covered" list and the warning, while a
# false not_covered withholds a usable estimate; so a line that adds any
# other word (a component, a station's proper name, "site work") is not the
# facility, and specialty BUILDINGS are left out of (b) -- a restroom or an
# electrical building is one structure on a larger site.  On the snapshot-5
# descriptions (prices not read): 19 municipal and 5 TxDOT lettings carry
# uncovered lines; (a) catches none of them, (b) two municipal ones ("lift
# station complete in place", one LS line of 248; "lift station and
# substructure").  The rule counts lines, not dollars (no bid is known when
# a schedule is estimated), so a schedule whose few uncovered lines are most
# of its money stays covered -- with the "not covered" list and the warning.
COVERAGE_SCOPE = True
COVERAGE_STATUS = "Not covered -- get a separate quote"
LS_UNITS_COVERAGE = ("LS", "L.S.", "LUMP SUM")
WHOLE_FACILITY_RE = re.compile(
    r"\b(?:(?:pump|lift|booster(?:\s+pump)?)\s+stations?|"
    r"(?:water\s+|wastewater\s+)?treatment\s+plants?|wwtp|wtp|"
    r"(?:(?:elevated|ground)\s+(?:storage\s+)?|storage\s+)tanks?)\b")
WHOLE_FACILITY_WORDS = frozenset((
    "complete", "completed", "in", "place", "turnkey", "turn", "key", "all",
    "and", "the", "a", "an", "of", "for", "at", "to", "with", "including",
    "incl", "new", "construct", "construction", "constructed", "install",
    "installed", "installation", "furnish", "furnished", "rehabilitate",
    "rehabilitation", "rehab", "improvement", "improvements", "replace",
    "replacement", "upgrade", "upgrades", "existing", "proposed", "no",
    "number", "structure", "substructure", "appurtenances", "appurtenance",
    "mg", "mgd", "gal", "gallon", "gallons", "ls", "lump", "sum"))


def _fold_desc(d):
    """A description folded as the parser's desc_norm ends (lower case,
    a-z 0-9 / only, single spaces); desc_norm itself comes back unchanged."""
    s = re.sub(r"[^a-z0-9 /]", " ", str(d or "").lower())
    return re.sub(r"\s+", " ", s).strip()


_COV_MEMO = {}


def line_coverage(desc, family="", unit=""):
    """coverage.uncovered_class() on a line (its description folded), or
    None when the line is covered or COVERAGE_SCOPE is off.  Memoised."""
    if not COVERAGE_SCOPE:
        return None
    k = (desc or "", family or "", unit or "")
    c = _COV_MEMO.get(k, 0)
    if c == 0:
        c = _COV_MEMO[k] = coverage_rule.uncovered_class(
            _fold_desc(desc), family or "", unit or "")
    return c


# Rule (b) is OFF (main session, 2026-11-20 ~11:00, before the round-10 re-run
# under this scope): in the integration review it voided Mesquite 25-8014 --
# 248 lines, $34M -- for its single "lift station complete in place" line.  The
# user's principle -- price what can be priced, list the uncovered lines, judge
# the covered part -- holds for a facility-centred job too: its covered lines
# are priced, its station is listed as not covered with the warning on top.  Rule (a)
# (uncovered lines are more than half the schedule) stays.  is_whole_facility()
# is kept, and reported per uncovered line as `whole_facility`.
WHOLE_FACILITY_RULE = False


def is_whole_facility(desc, unit=""):
    """Rule (b) of NOT COVERED AS A WHOLE, for an uncovered line: priced
    per LS, names a station / plant / tank, and nothing else but
    completeness and filler words."""
    if (unit or "").upper().strip() not in LS_UNITS_COVERAGE:
        return False
    d = _fold_desc(desc).replace("/", " ")
    if not WHOLE_FACILITY_RE.search(d):
        return False
    rest = WHOLE_FACILITY_RE.sub(" ", d).split()
    return all(w in WHOLE_FACILITY_WORDS or w.isdigit() for w in rest)


def uncovered_quote(item):
    """A user's amount for an uncovered line (a vendor quote): `quote`, else
    what owner_fixed_amount() reads (`amount`, or a unit price on a line
    marked owner_fixed).  None when not given."""
    v = _f(item.get("quote"))
    if v and v > 0:
        return float(v)
    return owner_fixed_amount(item)


# MC, MUNICIPAL REFERENCE CELLS (municipal lines only).  The reference tables
# pool both markets, and per cell the median of per-letting medians follows
# whichever market has more lettings -- usually TxDOT -- so municipal lines
# were priced at TxDOT levels (reports/diag_worst_municipal_2026-11-20.md,
# section 0: seeding SY $0.30 vs municipal $2.50, backfill CY $318 vs $86,
# mobilization LS $120k vs $60k).  A municipal line now walks the same tiers
# in the same order, but wherever a cell is read it takes that key's
# MUNICIPAL-ONLY cell when it has >= MUNI_CELLS_NMIN municipal lettings
# (forward: before the letting's date), else the pooled cell as before.
# Which key a tier uses is still decided on the pooled table; the whole row
# (price, quantity median, vintage, counts) is the municipal one.  F1's
# size_ref and slope stay pooled.  TxDOT lines are untouched.
#
# ROUND 10 "CORE" = MC + E + F1P + T2 + D (municipal lines only; TxDOT
# untouched).  Pre-registered in handoff/scratchpad/p50fix/
# PREREGISTRATION_ROUND10.md (md5 0eccbdc5...); re-run as registered
# (Registration 5) on data snapshot 6 (master_panel ed742d89...) under the
# coverage scope (round10b/): MC, CORE and CORE+LS all passed (a)(b)(c) and
# the tie-break chose CORE.  Forward, municipal 2024-26 (142 lettings both
# score): median P80 overshoot 49.0% -> 42.0%, P80 under 18.3% -> 18.3%,
# P50 median error 24.1% -> 19.8%, mean |ln| -0.029 (90% interval -0.048 to
# -0.011); TxDOT identical.  EVERY SWITCH IS OFF until the locked-set
# confirmation (Registration 5, holdout_eval --compare-switch round10_core)
# passes; pricing_rule(round10_core=True) turns on exactly these five:
#   MC   MUNI_CELLS               municipal-only reference cells (above)
#   E    comparables.MUNI_REMOVAL_IDENTITY  the municipal comparables pool
#        and the municipal schedules carry F2's removal flag: a removal-only
#        line only matches removal lines, and no other line matches one
#   F1P  F1_PIPE_ONLY             on a municipal line F1's size fallback runs
#        only for pipe-like families (F1P_FAMILIES; pipe_fittings only when
#        its size is a diameter, _f1p_diameter); other lines are priced as
#        before F1 existed
#   T2   FAMILY_CELL_T2           on a municipal line a tier-2 family-table
#        cell backed by < T2_MIN lettings is not used (direct cell, unsized
#        fallback, F1 candidates); the line falls through, else stays unpriced
#   D    IDENTICAL_BID_OWNER_SET  back-tests only: a municipal schedule line
#        is owner-set money also when >= D_MIN_BIDDERS distinct bidders quote
#        one identical unit price (max - min <= 0.01) on an LS / allowance-like
#        line (identical_bid_owner_set)
MUNI_CELLS = True                  # MC: ON since round 23 (2026-11-22), see CLOSE_FIRST
MUNI_CELLS_NMIN = 3                # municipal cell: >= 3 municipal lettings
F1_PIPE_ONLY = False               # F1P: OFF until the confirmation passes
F1P_FAMILIES = ("storm_pipe", "water_pipe", "sanitary_pipe", "encasement")
F1P_FITTINGS = "pipe_fittings"
F1P_DIAM_RE = re.compile(r"(?<![\d/.])(\d+(?:\.\d+)?)\s*(?:in\b|inch|\")")
F1P_PIPE_RE = re.compile(r"\b(?:pipe|main|tee|bend|elbow|reducer|cap|plug|"
                         r"cross|wye|sleeve|coupling|fittings?|dia|diameter)\b")
FAMILY_CELL_T2 = False             # T2: OFF until the confirmation passes
T2_MIN = 2                         # a family-table cell needs >= 2 lettings
IDENTICAL_BID_OWNER_SET = False    # D: OFF until the confirmation passes
D_MIN_BIDDERS = 3
# the preset: pricing_rule(round10_core=True) = these five switches on
ROUND10_CORE = ("muni_cells", "cmp_removal_identity", "f1_pipe_only",
                "family_cell_t2", "identical_bid_owner_set")
# ROUND 11 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND11.md, md5
# 2ffee091...): one multi-arm batch on data snapshot 7 (master_panel
# 9b7523eb...) selected P_CORE_noT2/own = round10_core WITHOUT T2 (MC + E +
# F1P + D) with its own forward P80 calibration (the production path).
# Forward, municipal 2024-26, 169 lettings both score: median P80 overshoot
# 51.4% -> 38.2% (90% interval -16.7 to -8.8 points), P80 under 16.6% ->
# 16.6% (2026: 19.0%, limit 20.2%), P50 median error 23.0% -> 19.4%; TxDOT
# identical.  NOT confirmed: the locked set is not reopened; the registered
# prospective check (>= 40 new DFW municipal lettings dated after
# 2026-11-20: P80 under <= 20% and median overshoot below B's on them)
# decides.  Until then the switches stay OFF; pricing_rule(
# round11_core_not2=True) turns on exactly these four
# (holdout_eval --compare-switch round11_core_not2).
ROUND11_CORE_NOT2 = ("muni_cells", "cmp_removal_identity", "f1_pipe_only",
                     "identical_bid_owner_set")
# ROUND 13 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND13.md, md5
# 1710c5e7...): one batch on data snapshot 9 (parser .29, master_panel
# ca92f1f8...) selected P_L/own -- the municipal price level of TxDOT-
# dominated family-keyed cells, with its own forward P80 calibration (the
# production path).  Forward, municipal 2024-26, 186 lettings both score:
# median P80 overshoot 43.1% -> 38.0% (90% interval -7.2 to -1.1 points),
# P80 under 16.1% -> 14.5% (2026: 17.2%, limit 21.8%), P50 median error
# 19.1% -> 19.4%, mean |ln| 0.313 -> 0.311; TxDOT identical.  NOT confirmed
# (own mode; the locked set is not reopened): the registered prospective
# check (>= 40 new DFW municipal lettings dated after 2026-11-20: P80 under
# <= 20% and median overshoot below B's on them) decides.  Until then the
# switch stays OFF; pricing_rule(round13_l=True) turns it on
# (holdout_eval --compare-switch round13_l).
#   P_L  MUNI_TXDOT_LEVEL  a municipal line priced from a band cell, a family
#        cell or F1's nearest sized cell is multiplied by R ** s (token picks
#        are left alone).  s = the TxDOT share of that cell's lettings before
#        D (0 for a municipal-only cell).  R = MarketLevel.ratio: exp(median
#        ln(median municipal entry / median TxDOT entry)) over the family's
#        BOTH-MARKET band cells at D (>= LEVEL_MIN_EACH municipal and >=
#        LEVEL_MIN_EACH TxDOT lettings, same family_key, unit, size bucket
#        and quantity band) when the family has >= LEVEL_MIN_CELLS_FAM of
#        them, else over every family's when >= LEVEL_MIN_CELLS_ALL, else no
#        change.  Not MC: no cell is swapped.
MUNI_TXDOT_LEVEL = False           # P_L: OFF until the prospective check passes
LEVEL_MIN_EACH = 3                 # both-market cell: >= 3 lettings per market
LEVEL_MIN_CELLS_FAM = 3            # a family's own ratio: >= 3 such cells
LEVEL_MIN_CELLS_ALL = 10           # the all-family ratio: >= 10 such cells
ROUND13_L = ("muni_txdot_level",)  # the preset pricing_rule(round13_l=True)

# AGENT CITYLEVEL (batch 7; handoff/scratchpad/p50fix/agent_citylevel/PREREGISTRATION.md): the municipal / TxDOT
# price level of a CITY line's TxDOT references.  Round 13 (P_L, preset round13_l above) found band cells dominated
# by TxDOT lettings pricing city lines at 0.81 of the bid median; since then most city lines are priced from the
# same-item tiers, whose references pool both markets.  CITY_LEVEL multiplies a municipal line's price by R ** s:
# s = the TxDOT share of the lettings behind the price (_cl_line_share), R = CityLevelRatio.ratio(family, D), the
# same item's municipal / TxDOT level from earlier lettings only.  None = off.  Keys: "tiers" (the price keys it
# acts on; "all" = every keyed tier), "k" (the family ratio's shrinkage, in pairs; None = the market's ratio
# only), "min_all" (pairs the market
# median needs), "clip" ([lo, hi] for R).  CITY_LEVEL_RECORD (report only): the share in the trace and each
# municipal forward record's "lines_lv"; prices unchanged.
CITY_LEVEL_SETTINGS = {'tiers': ['token_close', 'token_close_other_band', 'token_near', 'token_near_other_band'], 'k': 20.0, 'min_all': 30, 'clip': [0.5, 2.0]}
CITY_LEVEL = dict(CITY_LEVEL_SETTINGS)   # ON (agent citylevel's form, agent cityql QL_S, batch 8, city only, local; None = off)
CITY_LEVEL_RECORD = False
_CL_DEPTH = [0]
_CL_CLOSE = ("token_close", "token_close_other_band", "token_near", "token_near_other_band")
_CL_SEM = ("semantic_same", "semantic_close")
_CL_CELL = {"token_jaccard": "tok", "family+unit+size+band": "band", "family+unit+size": "fam",
            "f1_nearest_size": "fam"}
# ROUND 17 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND17.md): the
# abandonment identity, both markets (item_tokens.ABANDON_IDENTITY: the token
# flag and similar()'s refusal; item_tokens.ABANDON_FAMILY_KEY: also "#ab" in
# the band and family tables).  OFF is production; the presets
# pricing_rule(round17_ab=True) / (round17_ab2=True) turn them on
# (holdout_eval --compare-switch round17_ab / round17_ab2).  Switching either
# on in production needs the reference tables rebuilt (build_master), as F2's
# removal identity did.
ROUND17_AB = ("abandon_identity",)
ROUND17_AB2 = ("abandon_identity", "abandon_family_key")
# B80 (rounds 13-17's machinery; round 18 merges rounds 16 and 17): the P80
# divisor and the guard's level come from production B at each date
# (production_b(): every round-10/11/13/16/17 switch off, so B is production
# WITHOUT the clamp and the abandonment identity); the P50 and its centring
# stay this pass's own.  OFF is production; pricing_rule(p80_from_b=True), or
# a _b80 preset (round16_c_b80, round17_ab_b80, round18_x1_b80), turns it on.
P80_FROM_B = True                  # B80: ON in production since round 18
# ROUNDS 22-24 (2026-11-22; adoption rule v3, unit prices first): the same item
# first.  An estimator prices a line from earlier bids on the same item.
# CLOSE_FIRST, tried before the token tier: the token cells whose word set
# matches the line's with Jaccard >= jmin (same unit) are the same item; with
# cells in the line's own quantity band, the price is the median of their
# earlier lettings' prices (each letting's median bidder), each escalated from
# its own year; with none there and other_bands, the same item in other bands,
# each price moved by clip((q / q_letting) ** beta, 0.5, 2), beta = the
# comparables' within-item quantity slope.  min_cell_n: earlier lettings a cell
# needs (1: cities reuse their item wording from job to job).
# FALLBACK_CLOSE: the same rule at a lower jmin, tried only for a line that
# CLOSE_FIRST and the token tier cannot price, just before the band tier.
# Measured (forward, unit-line scope, against production of 2026-11-21 with MC
# off): mean capped line |ln| municipal 0.5285 -> 0.4912, TxDOT 0.4225 ->
# 0.3984; P80 under the low bid 31 -> 28 of 227 city lettings, 129 -> 109 of
# 801 TxDOT (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND22-24.md).
CLOSE_FIRST_SETTINGS = {"jmin": 0.8, "min_cell_n": 1, "other_bands": True}
FALLBACK_CLOSE_SETTINGS = {"jmin": 0.6, "min_cell_n": 1, "other_bands": True}
CLOSE_FIRST = dict(CLOSE_FIRST_SETTINGS)
FALLBACK_CLOSE = dict(FALLBACK_CLOSE_SETTINGS)
# Round 29 (2026-11-22): on a CITY line, a CLOSE_FIRST / FALLBACK_CLOSE price on
# n < n_thin earlier lettings becomes exp(w ln p_close + (1 - w) ln p_classic),
# w = n / (n + k), p_classic = the line's price from the tiers with the close
# rules off (the loose word match, the band or the family cell).  TxDOT lines
# are left alone: their same-item history is deep, and round 28 found the
# blend made them worse.  Measured on the unit-priced city lines against FB6:
# mean capped |ln| 0.4914 -> 0.4824, dollar error -5.5%.
BLEND_THIN_SETTINGS = {"n_thin": 5, "k": 1.0, "markets": ("municipal",)}
BLEND_THIN = dict(BLEND_THIN_SETTINGS)
# ROUND 21 (2026-11-22): the project's owner asked for accuracy to be measured
# without the lump-sum and the not-covered lines: lump sums such as
# mobilization and temporary erosion control are set by the engineer by
# convention, so the estimate is judged on the unit-priced lines it prices
# from bids.
# SCOPE_UNIT_LINES (ON in production since round 30, 2026-11-29: the owner's
# rule that P50 / P80 are judged, and every coefficient fitted, on the total of
# the eligible lines): calibrate_forward builds each back-test schedule
# WITHOUT its lump-sum lines (scope_lump_sum: an LS-type unit, or any
# mobilization line) and without owner-set money.  The actual is the low
# bidder's own amount on the remaining covered lines that the pass priced;
# uncovered and unpriced lines are out of both sides.  A letting needs
# MIN_SCHEDULE_ITEMS such lines.  Centring, the P80 divisor and the guard are
# fitted on these records.  src/unit_line_accuracy.py turns it on and scores.
SCOPE_UNIT_LINES = True
SCOPE_LS_UNITS = frozenset(("LS", "L.S.", "LUMP SUM", "LOT", "JOB"))
RECORD_LINES = False       # per-letting line records (unit_line_accuracy.py)
# ROUND 30 (2026-11-29, handoff/scratchpad/p50fix/PREREGISTRATION_ROUND30.md):
# the owner's rule that every fitted coefficient leaves out the lump-sum and
# the not-covered items, and that a coefficient read off a total reads the
# total of the other items only.  ELIGIBLE_FITS names the fits that read
# only ELIGIBLE lines: not scope_lump_sum (an LS-type unit, or mobilization
# in any unit), not line_coverage (not covered) and not owner-set money
# (is_owner_fixed on the letting's bids):
#   disc   the competition discount f(n): low / median of the bidders'
#          eligible subtotals, by bidder count, from the price pool's
#          lettings (was: whole bid totals from the totals files)
#   d1     T1's D1 cells (TxDOT): the same eligible subtotals
#   cmp    the comparables: a candidate's size is its winner's eligible
#          subtotal, its other lines are never matched, beta reads eligible
#          lines only (comparables.ELIGIBLE)
#   index  the escalation index arms: eligible rows only
#   refs   the reference cells (and F1's size cells): eligible rows only
# Production before round 30: none of them.
# ROUND 31 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND31.md): TIER_FACTORS,
# a forward-fitted factor on each pricing tier's line prices (TierFactors).
TIER_FACTORS_SETTINGS = {"level": "letting", "tiers": "all",
                         "markets": ("municipal",), "k": 2.0,
                         "split": ("age", "semage"), "nest": True,
                         "min_w_sub": 10.0}   # agent robust MINW10
# agent tier2b (handoff/scratchpad/p50fix/agent_tier2b/REPORT.txt): S_AGEK2 since 2026-11-30 (local): the
# factors of the word tiers (close / near / tok) and of the semantic tier split by the age of their
# evidence (bid year - vintage year >= 2: "old", else "new"; "na" unknown), each sub-key nested under its tier.
# Before: {"level": "letting", "tiers": "all", "markets": ("municipal",), "k": 5.0}
TIER_FACTORS = dict(TIER_FACTORS_SETTINGS)   # ON since round 31 (TT_A, local)
# AGENT ROBUST (handoff/scratchpad/p50fix/agent_robust/PREREGISTRATION.md): TIER_FACTORS["min_w_sub"] (absent = 0):
# a nested sub-key gets a factor of its own only when its weight (lettings' worth, the unit of k) reaches it; a
# thinner sub-key leaves its lines on their tier's factor (TierFactors.at, so the pass, the published file and the
# as-of notes alike).
# AGENT TIER2 / TIER2B (handoff/scratchpad/p50fix/agent_tier2/PREREGISTRATION.md, agent_tier2b/PREREGISTRATION.md):
# finer tier keys, TIER_FACTORS["split"] (absent = round 31's tiers), ["nest"], ["k2"]; RECORD_LINES_X: report only,
# the per-item tier attributes of each forward record ("lines_x"; needs RECORD_LINES and TIER_FACTORS)
RECORD_LINES_X = False
TF2_SPLITS = ("depth", "age", "cls", "f1dir", "bucket", "qrel", "jac", "semage")
TF2_UNCLASSIFIED = ("other", "needs_review")

# AGENT SIZE (handoff/scratchpad/p50fix/agent_size/PREREGISTRATION.md): SIZE_MATCH, the stated size of a line and
# of the earlier lettings that price it must agree in the word tiers (or be carried across by F1's slope).
SIZE_MATCH_SETTINGS = {"mode": "prefer", "families": None, "markets": ("municipal",),
                       "cmp": True, "bucket": True, "tol": 0.01}   # families set below
SIZE_MATCH = None
# AGENT TXDOT (handoff/scratchpad/p50fix/agent_txdot/PREREGISTRATION.md): CLOSE_RECENT, the newest same-item
# price first.  Inside CLOSE_FIRST (not FALLBACK_CLOSE), on same-band observations only: the first window
# [D - m months, D), m in wins, holding >= min_n distinct lettings prices the line (each price escalated from
# its own year, as before); with none, all history.  Never in skip_bands (the open top quantity band); only
# the listed markets.  None = production.
# {"wins": [12, 24, 36], "min_n": 2, "markets": ["txdot"], "skip_bands": ["25000+"]}
CLOSE_RECENT_SETTINGS = {"wins": (12, 24, 36), "min_n": 1, "markets": ("txdot",), "skip_bands": ("25000+",),
                         "w": 0.5}   # agent txdot's RB1: the window price blended half and half with all history
CLOSE_RECENT = dict(CLOSE_RECENT_SETTINGS)   # ON since 2026-11-29 (TxDOT only, local)
# AGENT CITYRB (handoff/scratchpad/p50fix/agent_cityrb/PREREGISTRATION.md, REPORT.txt): CITY_RECENT, RB1's
# recent-price blend for CITY lines (CLOSE_RECENT stays TxDOT's).  On a municipal CLOSE_FIRST line (same
# quantity band only, never skip_bands): the first window [D - m months, D), m in wins, holding >= min_n
# distinct earlier lettings of the item gives p_window; price = exp(w ln p_window + (1 - w) ln p_all), p_all =
# the item's all-history price.  "n": "all" = BLEND_THIN's thin test keeps the all-history letting count
# ("window": the window's).  "scope": None = any earlier letting fills the window, "muni" = municipal
# lettings only (tab.muni_lets).  D = the tables' date (back-test, as-of), else the schedule's bid date
# (published tables); no date = all history.  Measured (rule v4, city 2024-26, arm CRM): T1 0.2548 -> 0.2523,
# unit E1 0.4686 -> 0.4666; TxDOT identical.  None = off.
CITY_RECENT_SETTINGS = {'wins': (12, 24, 36), 'min_n': 1, 'skip_bands': ('25000+',), 'w': 0.5, 'n': 'all', 'scope': 'muni'}
CITY_RECENT = dict(CITY_RECENT_SETTINGS)   # ON since 2026-11-30 (agent cityrb, city only, local)
# AGENT BAND (handoff/scratchpad/p50fix/agent_band/PREREGISTRATION.md): BAND_WINDOW, the same-item / similar-item
# tiers' references centred on the line's own quantity q instead of its fixed quantity band (the owner, 2026-11-30:
# a band hides references just across its edge that are closer in size).  None = production.  Else {"mode", "F",
# "markets", "tags"}: "union" = the own band's lettings (unadjusted, as now) + the other bands' lettings within a
# factor F of q (|ln(q / q_ref)| <= ln F), each with the other-band factor min(2, max(0.5, (q / q_ref) ** beta)),
# only when the own band has cells; "window" = every band's lettings within a factor F (own band unadjusted, other
# bands adjusted), none there = the band rule; "weight" = as window, each price weighted 1 - |ln(q / q_ref)| / ln F
# in a weighted median.  The recent-price windows (CLOSE_RECENT, CITY_RECENT) run on the centred set.  "tags": the
# tiers ("token_close" = CLOSE_FIRST, "token_near" = FALLBACK_CLOSE).  No fitted constant: nothing new for
# AsOfSource or the published tables (the same observations, cut at D).
BAND_WINDOW_SETTINGS = {"mode": 'weight', "F": 5.0, "markets": ('txdot',),
                        "tags": ('token_close', 'token_near')}   # agent band WTD_TX
BAND_WINDOW = dict(BAND_WINDOW_SETTINGS)   # ON since the install (agent band WTD_TX, local)
SM_SIZE_FAMILIES = ("water_pipe", "sanitary_pipe", "storm_pipe", "encasement", "pipe_bursting", "box_culvert",
                    "water_service", "sewer_service", "valve_hydrant", "valve_assembly", "manhole",
                    "conc_pavement", "asphalt_pavement", "flex_base", "subgrade_stab")
SIZE_MATCH_SETTINGS["families"] = SM_SIZE_FAMILIES
SIZE_MATCH = dict(SIZE_MATCH_SETTINGS)   # ON since 2026-11-29 (agent size's SM_PFB, local)
# AGENT AI / SEM2 (handoff/scratchpad/p50fix/agent_ai/PREREGISTRATION.md, agent_sem2/PREREGISTRATION.md):
# SEMANTIC_SAME, a "semantic same item" tier before the band / family / size tiers (_semantic_same): None = off,
# else a dict {"emb": .npy of L2-normalised description vectors, "index": .json list of the desc_norm they belong
# to (both relative to CLEAN unless absolute), "thr": cosine, "K": descriptions, "guard": "size_method" |
# "size_method_numbers", "qadj": bool, "n_thin": 5, "k": 1.0, "markets": ("municipal",)}
SEMANTIC_SAME_SETTINGS = {"emb": "semantic_desc_vectors.npy", "index": "semantic_desc_index.json",
                          "thr": 0.75, "K": 3, "guard": "size_method", "qadj": True, "n_thin": 5,
                          "k": 1.0, "markets": ("municipal",),
                          "min_muni_lettings": 100}   # agent_sem2 SEM75_H100
SEMANTIC_SAME = dict(SEMANTIC_SAME_SETTINGS)   # ON since 2026-11-29 (owner's decision; agent sem2, local)
# AGENT SEMORDER (handoff/scratchpad/p50fix/agent_semorder/PREREGISTRATION.md, REPORT.txt): SEM_ORDER, the semantic
# tier's place for a city line.  None = off.  "close_thr": a line CLOSE_FIRST cannot price, that the loose word tiers
# (token, FALLBACK_CLOSE) would price, and whose nearest earlier description reaches this cosine, is priced by
# SEMANTIC_SAME instead (its own selection and price, so agent linetail's guards and balance apply), price key
# "semantic_close", tier "close_tier" (default "sem"); "close_on": the loose word tiers whose lines may move
# (default ("tok", "near")); "markets" (default municipal only).  Uses SEMANTIC_SAME's thin blend.
SEM_ORDER_SETTINGS = {'close_thr': 0.8, 'close_tier': 'semc'}
SEM_ORDER = dict(SEM_ORDER_SETTINGS)   # ON since 2026-11-30 (agent semorder A80c, on top of agent linetail A2, local)
# AGENT ROBUST: SEM_ORDER["min_n"] (absent = None): the early step moves a line away from its loose word price only
# when the semantic price rests on at least this many earlier lettings (n_projects); a thinner match keeps the
# word price.
# AGENT SEMTX (handoff/scratchpad/p50fix/agent_semtx/PREREGISTRATION.md): SEMANTIC_TXDOT, the semantic tier for
# TxDOT lines too.  None = off (TxDOT lines never reach the tier); else a dict of overrides of SEMANTIC_SAME's
# settings for TxDOT lines: "thr", "K", "n_thin", "k", "guard", "qadj"; "start": (market, N), the tier prices
# nothing while its description cells hold fewer than N lettings of that market available before D (it replaces
# min_lettings / min_muni_lettings for TxDOT lines; None = no start rule); "same_market": only the neighbour
# descriptions' TxDOT lettings price the line.  Needs SEMANTIC_SAME on: B80 and the thin-price blends turn both off.
SEMANTIC_TXDOT_SETTINGS = {"thr": 0.75, "K": 3, "start": ('txdot', 100), "same_market": False, "words": True}
SEMANTIC_TXDOT = dict(SEMANTIC_TXDOT_SETTINGS)   # ON since 2026-11-30 (agent semtx's TX75W, TxDOT lines, local)
# AGENT LINETAIL (handoff/scratchpad/p50fix/agent_linetail/PREREGISTRATION.md): identity guards for the loose matches
# behind the costliest city lines.  None = production.  Options (each True to turn on; "markets" default municipal):
# sem_word, sem_material, sem_numbers, sem_size_pref, sem_size_strict, sem_balance (SEMANTIC_SAME) and tok_word (the
# token tier): see
# _lt_sem_ok, _semantic_same and item_market_price.  A line whose semantic descriptions are all refused falls through
# to the band / family / size cells; when those have no price either, the unguarded semantic price is kept (no line
# goes unpriced because of LINETAIL).
LINETAIL_SETTINGS = {"markets": ("municipal",), "sem_size_strict": True, "sem_material": True, "sem_balance": True}   # agent linetail A2_SEMID_BAL
LINETAIL = dict(LINETAIL_SETTINGS)   # ON since the install (agent linetail, local)
# AGENT TXSHARE (handoff/scratchpad/p50fix/agent_txshare/PREREGISTRATION.md, REPORT.txt): JOB_SHARE, TxDOT items
# that follow the size of the job rather than their unit (PREPARING ROW per STA, BARRICADES, SIGNS AND TRAFFIC
# HANDLING per MO), priced as a forward-fitted share of the schedule's other eligible lines (JobShare, inside
# T1State).  An item (normalised description, unit) is a share item at D when >= sel_min TxDOT lettings before D
# hold it and the variance of ln(its share of the bids' eligible amount) is below the within-quantity-band variance
# of ln(its unit price) over them.  Its amount is s x S0 / (1 - sum s) (S0: the schedule's priced eligible lines
# that are not share items, market level, before the discount); s = the median share of the earlier lettings in
# the half-decade class of S0 ("classes"; edges in "edges", >= class_min lettings, else all sizes).  "blend": "ivw"
# = ln p = w ln p_share + (1 - w) ln p_unit, w = v_u / (v_u + v_s); "cmp": V2's comparables transfer a share item
# as each comparable's own share of its rest.  None = off.  B80 (production_b) turns it off.
JOB_SHARE_SETTINGS = {'markets': ('txdot',), 'sel_min': 30, 'class_min': 20, 'edges': (1000000.0, 3000000.0, 10000000.0, 30000000.0), 'classes': True, 'blend': 'ivw', 'cmp': 'tiers'}
# AGENT SHAREBIG (handoff/scratchpad/p50fix/agent_sharebig/PREREGISTRATION.md, batch 11): JobShare options for
# the biggest jobs, each off unless named: "wvar": "err" (the blend weight read in the job's size class, the
# unit price's spread there measured around the all-size band centre, so its size bias counts), "knn": k (the
# share, its variance and that weight from the k earlier lettings nearest the job in size), "big_min": x (only
# when the job's base S0 >= x).  See JobShare.share.
JOB_SHARE = dict(JOB_SHARE_SETTINGS, **{'wvar': 'err'})   # agent sharebig arm WERR (batch 11, local); dict(JOB_SHARE_SETTINGS) = SHBL_WS, None = off
# AGENT TXTAIL (handoff/scratchpad/p50fix/agent_txtail/PREREGISTRATION.md): TxDOT line fixes.  None = production.
# Options (each for TXTAIL["markets"] only, default ("txdot",)):
#   ob_near F: a line the same-item / similar-item tiers price from OTHER quantity bands (price key
#     *_other_band) takes only the earlier observations whose quantity lies within a factor F of the observation
#     nearest to its own quantity (|ln(q / q_obs)| <= min + ln F); each is escalated and quantity-adjusted as
#     before.  No fitted constant; nothing new for AsOfSource (it reads the same observations).
#   top_qadj: a line in the open top quantity band (qty_shape.BAND_LABELS[-1], 25000+) priced by those tiers from
#     the SAME band: each observation gets the other-band quantity factor min(2, max(0.5, (q / q_obs) ** beta)),
#     beta = the comparables' within-item quantity slope (_close_beta), because that band has no upper bound.
TXTAIL_SETTINGS = {"markets": ("txdot",), "ob_near": 3.0}   # agent txtail A1_OBN3
TXTAIL = dict(TXTAIL_SETTINGS)   # ON since the install (agent txtail, TxDOT only, local)
# AGENT QSLOPE (handoff/scratchpad/p50fix/agent_qslope/PREREGISTRATION.md): QSLOPE, the within-item quantity slope beta
# that moves an earlier letting's unit price from its quantity q_ref to the line's quantity q by the factor
# clip((q / q_ref) ** beta, lo, hi): CLOSE_FIRST / FALLBACK_CLOSE's other-band references, BAND_WINDOW's other-band
# references and SEMANTIC_SAME's references (the comparables' own line transfer is unchanged).  None = production: one
# beta per market (comparables.BetaGamma: the winner's unit prices of the earlier scorable lettings, one point per item
# and letting, OLS within item over the items seen in >= 2 lettings dated before min(D, 2023-01-01), clamped to
# [-0.5, 0]) and lo, hi = 0.5, 2.  Else a dict:
#   "markets": the markets it acts on;
#   "cut": "dev" = production's min(D, 2023-01-01); "all" = every letting dated before D (the published tables: all);
#   "family": True = the line's FAMILY slope b_f (the same within-item fit on the items of that family; an item's
#       family is the most common family of its winner lines), shrunk toward the market slope b_m by its evidence
#       (empirical Bayes: beta = (b_f / se_f^2 + b_m / tau2) / (1 / se_f^2 + 1 / tau2), tau2 the DerSimonian-Laird
#       between-family variance of the slopes at the same cut; tau2 = 0 gives b_m); a family needs "min_items" items
#       (default 5), else b_m; the result is clamped to [-0.5, 0] as the market's;
#   "wide": None, or {"clip": (lo, hi), "se": s, "paths": ("close", "bw")}: a wider clip for a line whose family slope
#       is well supported (its standard error se_f <= s), on the listed paths ("close": the same / similar item's other
#       bands, "bw": BAND_WINDOW's other-band references, "sem": SEMANTIC_SAME);
#   "by_market": {market: {key: value}} (addendum 1): one market's own settings over the ones above (the registered
#       choice per market: TxDOT the family slope with the wider clip, the city the market slope alone).
# Fitted on the comparables pool the tables carry, at the tables' own D (forward tables, as-of tables; the published
# tables: all history): nothing new is written or read.  The trace carries the line's slope and clip ("qslope").
QSLOPE_SETTINGS = {'cut': 'all', 'family': True, 'min_items': 5, 'markets': ('municipal', 'txdot'), 'wide': {'clip': (0.25, 4.0), 'se': 0.03, 'paths': ('close', 'bw', 'sem')}, 'by_market': {'municipal': {'family': False, 'wide': None}}}
QSLOPE = dict(QSLOPE_SETTINGS)   # ON (agent qslope Q3_TX on TxDOT, batch 7; the city's Q1 by_market, agent cityql QL_S, batch 8; local; None = off)
_QS_LINE = {"family": None}   # agent qslope: the family of the line item_market_price is pricing

# AGENT PIPECURVE (batch 9, handoff/scratchpad/p50fix/agent_pipecurve/PREREGISTRATION.md): a forward-fitted pipe
# price curve (PipeCurve) for the pipe lines of the listed markets that state a diameter (the parser's size_in, as
# SIZE_MATCH reads it).  mode "tier": a line without a same-item close match (token_close*) is priced from the curve
# (price key pipe_curve, its own tier "pipe" in TIER_FACTORS); "blend": a thin same-item price (n < n_thin), a
# semantic, loose-word or cell price is blended in logs with the curve, the weights from the forward error
# variances the fit gives at the tables' date; "bound": such a price more than `factor` away from the curve takes
# the curve (price key pipe_curve_bound).  Only the outermost item_market_price call acts (the thin blends'
# partners are unchanged).  production_b() runs with it off.  None = off.
PIPE_CURVE_SETTINGS = {"markets": ("municipal",),
                       "families": ("water_pipe", "sanitary_pipe", "storm_pipe", "encasement", "pipe_bursting"),
                       "units": ("LF",), "dmin": 2.0, "dmax": 144.0, "min_obs": 200, "min_fam": 30,
                       "k_group": 10.0, "s2_floor": 0.01, "mode": "tier", "factor": 2.0, "n_thin": 5}
PIPE_CURVE = dict(PIPE_CURVE_SETTINGS, **{'mode': 'bound', 'factor': 2.0, 'install_only': True, 'nominal': True, 'rcp_min': 12.0})   # agent pipecurve: ON
SIZE_CURVE_SETTINGS = {"markets": ("municipal",),
                       "families": ("manhole", "box_culvert", "asphalt_pavement", "flex_base", "subgrade_stab"),
                       "min_fam": 30, "k_group": 10.0, "mode": "bound", "factor": 2.0, "n_thin": 5,
                       "close": "thin"}
SIZE_CURVE = dict(SIZE_CURVE_SETTINGS, **{'mode': 'bound', 'factor': 2.0, 'close': 'thin', 'families': ('manhole', 'box_culvert', 'asphalt_pavement', 'flex_base', 'subgrade_stab')})   # agent sizecurve SC5: ON
_PC_DEPTH = [0]
_PC_CLOSE = ("token_close", "token_close_other_band")
_LT_MAT = (("rcp", r"\b(?:rcp|reinforced\s+concrete\s+(?:storm\s+)?pipe|reinforced\s+concrete\s+(?:class|cl)\b|rc\s+pipe)"),
           ("dip", r"\b(?:dip|d\.i\.p|ductile\s*iron|di\s+(?:pipe|water|class|cl|awwa|c151|line|main)|c151)\b"),
           ("pvc", r"\b(?:pvc|c900|c905|sdr\s*\d+|dr\s*\d+)\b"),
           ("hdpe", r"\b(?:hdpe|polyethylene|pe\s*4710)\b"),
           ("steel", r"\b(?:steel\s+(?:pipe|casing|encasement)|casing\s+pipe)\b"),
           ("frp", r"\b(?:frp|fiberglass)\b"),
           ("cmp", r"\b(?:cmp|corrugated\s+metal)\b"),
           ("vcp", r"\b(?:vcp|vitrified)\b"),
           ("cip", r"\b(?:cast\s+iron)\b"))
_LT_MATRX = tuple((m_, re.compile(rx_)) for m_, rx_ in _LT_MAT)
TIER_FILE = "estimator_tier_factors.csv"     # written by calibrate_forward
# the pass's dated tier notes (calibrate_forward): a NEW schedule with a PAST bid date reads the factors as they stood
# that day (AsOfSource; the owner, 2026-11-29: no price from the job's own bids or later ones)
TIER_NOTES_FILE = "estimator_tier_notes.csv"
ELIGIBLE_PARTS = ("disc", "d1", "cmp", "index", "refs")
# The owner (2026-11-29): "lump sums are mine: the model leaves them out, I enter them myself." LS_USER_PRICED:
# estimate() prices no lump-sum line (scope_lump_sum), unless it carries owner-set money; the web app asks for the
# user's price.  Back-tests leave these lines out already (SCOPE_UNIT_LINES), so every forward record is unchanged.
LS_USER_PRICED = True
# The owner (2026-11-29): "no cover and no price stay blank too."  TYPICAL_LINE_FILL: a removal-only (or abandon-only)
# line with no removal cell of its own took this schedule's typical line amount (F2, round 17; AB2) -- a number with
# no bid of that item behind it.  Off: such a line is a no-price line like any other; the user prices it, and the
# back-test leaves it out of both sides (NO_PRICE_OUT).
TYPICAL_LINE_FILL = False
# The owner (2026-11-29): "no price is the same as not covered and lump sums: I cannot give a number, so I treat them
# as not there; my comparisons leave them out."  NO_PRICE_OUT: the comparables half of P50 leaves out the lines the
# line pricing could not price (as it leaves out the not-covered ones).  MIN_PRICED_SHARE: the share of a letting's
# covered scope lines the back-test must price for the letting to be scored (0.9 before 2026-11-29); its unpriced
# lines are out of both sides (scope_actual), so none is dropped for them.
NO_PRICE_OUT = True
MIN_PRICED_SHARE = 0.0
ELIGIBLE_FITS = frozenset(ELIGIBLE_PARTS)   # ON since round 30 (2026-11-29, local)
DISC_ELIGIBLE_FILE = "competition_discount_eligible.csv"   # written by calibrate_forward
INDEX_ELIGIBLE_FILE = "index_eligible.csv"                 # written by calibrate_forward
# FACE_VALUE_FIXED (round 30): P70, P80 and the bands divide only the modelled
# part of P50; owner-set money and the amounts a user enters (lump sums, a
# mobilization share) are added at face value to every figure.
FACE_VALUE_FIXED = True
# P70_RULE (agent p70, batch 4, local): how P70's divisor p30 is fitted.  None = production: element int(0.30 (n - 1))
# of the market's own centred ratios of EVERY earlier letting.  A dict fits it on the recent lettings instead, for the
# markets it names (the others keep production's p30); P50, P80, the centring and every price are untouched:
#   "mode": "window": the earlier lettings dated within `days` before the letting (at least `min_n`: else the latest
#           min_n), element int(alpha (n_w - 1)) of their centred ratios (P50's centring);
#           "ls": location-scale, p30 = exp(m(D) + q), m(t) = the median ln centred ratio of the window before t,
#           q = element int(alpha (n_e - 1)) of e_i = ln cen_i - m(t_i) over the earlier lettings that have at least
#           min_n earlier lettings themselves (fewer than min_n such e: production's p30).
#   "alpha": the aim (0.30 = the nominal 30% under share).
P70_RULE_SETTINGS = {"markets": ("municipal",), "mode": "window", "days": 730, "min_n": 100, "alpha": 0.30}
P70_RULE = dict(P70_RULE_SETTINGS)   # ON (agent p70's W730, city only; local)

# WIDTH_RULE (agent width, batch 5, local): the WIDTH of P80 / P70 by an ordered pre-bid class.  None = production
# (one divisor per market).  On: a letting's divisor is production's (P80: B's guarded p_not_under, B80; P70: p30)
# times exp(delta_c), c = the class of a signal known before the bid with edges from the market's earlier lettings
# (terciles), delta_c = ln(class quantile / pooled quantile) of the same earlier records (P80: B's centred ratios at
# B's level; P70: the model's own at 0.30), shrunk n_c / (n_c + K) and ORDERED (a weaker class never gets a narrower
# bound: adjacent violators merged, pool-adjacent-violators).  Signals (the estimate's own numbers): D = |ln(CMP / the
# line part the blend used)| (no comparables = the weakest class), NE = the effective number of priced lines, WS =
# the share priced from loose or semantic tiers, Z = ln job size, DN = D tercile + NE tercile (five classes).
# "p80" / "p70": {market: {"sig": ..., "src": "B" | "own"}} (src: whose ratios set the P80 offsets).
WIDTH_RULE_SETTINGS = {'p80': {'txdot': {'sig': 'WS', 'src': 'B'}}, 'p70': {'txdot': {'sig': 'WS'}}, 'ncls': 3, 'K': 40.0, 'min_class': 10}
WIDTH_RULE = dict(WIDTH_RULE_SETTINGS)   # ON (agent width; local)
# AGENT MEGAJOB (batch 12, handoff/scratchpad/p50fix/agent_megajob/PREREGISTRATION.md): P50_LEVEL, a forward P50 level
# for a market's most complex schedules.  Line prices are median-type estimates; the median of a sum of many uncertain
# line amounts lies above the sum of their medians, so one market centring (fitted on the typical letting) leaves the
# schedules whose dollars spread over many lines low.  None = production.  Else {"markets", "sig", "edges",
# "from_class", "k"}: a schedule's signal from its own priced, covered, eligible lines (one per schedule key, the lines
# _width_signals reads; no bid is read): "NE" = (sum a)^2 / sum a^2, "NL" = their count, "T" = sum a (market level,
# before the discount); its class = bisect_right(edges, signal); for a class >= from_class the modelled part of P50,
# P70 and P80 is multiplied by g = exp(-n / (n + k) x median ln r) over the market's n earlier scored lettings of that
# class, r = (bid part x lc + owner-set) / actual with the schedule's own centring lc (the centred ratio the P80
# divisor reads); no earlier letting of the class: g = 1.  Divisors, guard, width classes and line prices unchanged.
# A new schedule and the as-of path read the published row's levels (`p50_level_rule`, fitted on every scored
# letting as the centring is); the estimate's level_correction becomes lc x g.  production_b() runs with it off.
P50_LEVEL_SETTINGS = {"markets": ("txdot",), "sig": "NE", "edges": (5.0, 10.0, 20.0, 40.0), "from_class": 3, "k": 20.0}
P50_LEVEL = dict(P50_LEVEL_SETTINGS)   # agent megajob arm LV_NE20 (batch 12, local); None = off
# agent share2 (batch 6, local): the price keys WIDTH_RULE's WS reads as same-item evidence.  A JOB_SHARE line
# ("job_share_blend": the item's close-match unit price blended with the same item's own share of the job;
# "job_share": the item's own share alone) counts as same-item, as the token_close line it replaces.  Without
# JOB_SHARE no line carries a job_share key, so WS is unchanged.
WS_SAME_KEYS = ("token_close", "job_share")
_ELIG_MEMO = {}


def eligible_line(family, unit, description=""):
    """Round 30: a line the fits may read, by its own words: not a lump sum
    (scope_lump_sum) and covered (line_coverage).  Owner-set money is decided
    per letting from its bids (is_owner_fixed)."""
    k = (family or "", unit or "", description or "")
    v = _ELIG_MEMO.get(k)
    if v is None:
        v = _ELIG_MEMO[k] = not (scope_lump_sum(family, unit, description)
                                 or line_coverage(description, family, unit))
    return v


def eligible_subtotals(d):
    """Round 30: (low, median, eligible keys) of a back-test letting's bidder
    subtotals on its eligible lines (d["eu"]: key -> bidder -> amount, filled
    by calibrate_forward's pool loop), owner-set keys out; the low is the
    awarded bidder's.  None without a positive low and median."""
    eu = d.get("eu")
    if not eu or len(d["win"]) != 1:
        return None
    tot = collections.defaultdict(float)
    nk = 0
    for k, by in eu.items():
        if is_owner_fixed(d["prices"].get(k, ()), k[0], k[1], k[4]):
            continue
        nk += 1
        for b, a in by.items():
            tot[b] += a
    low = tot.get(next(iter(d["win"])), 0.0)
    vals = [v for v in tot.values() if v > 0]
    if low <= 0 or not vals:
        return None
    return low, statistics.median(vals), nk
# what production_b() turns off (with comparables.MUNI_REMOVAL_IDENTITY and
# item_tokens.ABANDON_IDENTITY / ABANDON_FAMILY_KEY)
B_RULE_SWITCHES = ("MUNI_CELLS", "F1_PIPE_ONLY", "FAMILY_CELL_T2",
                   "IDENTICAL_BID_OWNER_SET", "MUNI_TXDOT_LEVEL",
                   "CLAMP_ABOVE_TOP_BIN", "P80_FROM_B")
ROUND17_AB_B80 = ("abandon_identity", "p80_from_b")
ROUND17_AB2_B80 = ("abandon_identity", "abandon_family_key", "p80_from_b")
# ROUND 18 (handoff/scratchpad/p50fix/PREREGISTRATION_ROUND18.md): rounds 16
# and 17 merged and re-scored on parser .33 data; the chosen arm X1/B80 =
# round 16's clamp + round 17's abandonment flag (AB) + B80 (P80_FROM_B).  AB
# needs the reference tables rebuilt (build_master: under AB only
# price_reference_tokens.csv changes); the clamp fits nothing.
ROUND16_C_B80 = ("clamp_high_bidders", "p80_from_b")  # round16_c_b80=True
ROUND18_PRESETS = {
    "round18_x1": ("clamp_high_bidders", "abandon_identity"),
    "round18_x1_b80": ("clamp_high_bidders", "abandon_identity",
                       "p80_from_b")}


def _municipal(market):
    return (market or "").strip().lower() == "municipal"


def _f1p_diameter(description, size_in):
    """F1P: pipe_fittings' size is a diameter -- an inch dimension equal to
    the line's parsed size (within 0.01) and a pipe / fitting word."""
    d = (description or "").lower()
    if size_in is None or not F1P_PIPE_RE.search(d):
        return False
    for m in F1P_DIAM_RE.finditer(d):
        try:
            if abs(float(m.group(1)) - size_in) <= 0.01:
                return True
        except ValueError:
            continue
    return False


def _f1p_ok(family, description, size_in):
    """F1P: may F1 price this (municipal) line?"""
    if (family or "") in F1P_FAMILIES:
        return True
    return (family or "") == F1P_FITTINGS and _f1p_diameter(description,
                                                             size_in)


def identical_bid_owner_set(prices, n_bidders, family, unit, description=""):
    """D: owner-set money recognised from >= D_MIN_BIDDERS distinct bidders
    quoting one identical unit price (max - min <= 0.01) on an LS /
    allowance-like line: unit LS or an allowance unit, allowance_like()
    wording or family, or an identical price of exactly 1.00 (a line whose
    quantity is dollars)."""
    ps = [p for p in prices if p]
    if n_bidders < D_MIN_BIDDERS or not ps or max(ps) - min(ps) > 0.01:
        return False
    un = (unit or "").strip().upper()
    return (un == "LS" or un in ALLOWANCE_UNITS
            or allowance_like(family, unit, description)
            or abs(min(ps) - 1.0) <= 0.005)


def schedule_owner_set(d, k):
    """(owner-set, by D) for schedule key k = (family, unit, size, band,
    description) of a back-test letting `d` as calibrate_forward and
    holdout_eval build it: production's is_owner_fixed, plus D's identical
    bids on a municipal letting when IDENTICAL_BID_OWNER_SET is on (d["nb"]:
    the distinct bidders per key, collected only then)."""
    fam, un, sz, bd, dn = k
    ps = d["prices"].get(k, ())
    if is_owner_fixed(ps, fam, un, dn):
        return True, False
    if IDENTICAL_BID_OWNER_SET and d.get("mk") == "municipal" and \
            identical_bid_owner_set(ps, len(d.get("nb", {}).get(k, ())), fam,
                                    un, dn):
        return True, True
    return False, False


class _MktMap:
    """MC: one reference table as a municipal line reads it -- the
    municipal-only cell when it qualifies (its own .get(): >=
    MUNI_CELLS_NMIN lettings), else the pooled cell.  items() is the pooled
    table's, so the tier logic chooses keys exactly as before (a qualifying
    municipal cell exists only where the pooled one does)."""

    def __init__(self, muni, pooled):
        self.muni, self.pooled = muni, pooled

    def get(self, k, default=None):
        r = self.muni.get(k)
        if r is not None:
            return r
        return self.pooled.get(k, default)

    def __getitem__(self, k):
        r = self.muni.get(k)
        if r is not None:
            return r
        return self.pooled[k]

    def items(self):
        return self.pooled.items()

    def __bool__(self):
        return bool(self.pooled)


class _MuniView:
    """MC: the tables a municipal line reads -- every attribute is the
    underlying tables' except the three reference tables."""

    def __init__(self, tab):
        self._tab = tab
        self.ref_tok = _MktMap(tab.ref_tok_m, tab.ref_tok)
        self.ref_band = _MktMap(tab.ref_band_m, tab.ref_band)
        self.ref = _MktMap(tab.ref_m, tab.ref)

    def __getattr__(self, a):
        return getattr(self._tab, a)


def muni_forward_kinds(pool, avail):
    """MC: the municipal-only reference cells of a price pool (the rows that
    may train), read forward like the pooled ones; None when MUNI_CELLS is
    off.  Returns (kinds, cells)."""
    if not MUNI_CELLS:
        return None, None
    cm = _reference_cells([r for r in pool if r[0] == "municipal"])
    return ({kd: _FwdKind(cm[kd], kd, MUNI_CELLS_NMIN, avail,
                          market="municipal") for kd in ("tok", "band", "fam")},
            cm)


@contextlib.contextmanager
def pricing_rule(size_fallback=True, removal_identity=True, comparables=True,
                 txdot_c4d1=True, coverage_scope=True, muni_cells=True,
                 cmp_removal_identity=False, f1_pipe_only=False,
                 family_cell_t2=False, identical_bid_owner_set=False,
                 round10_core=False, round11_core_not2=False,
                 muni_txdot_level=False, round13_l=False,
                 abandon_identity=True, abandon_family_key=False,
                 round17_ab=False, round17_ab2=False,
                 p80_from_b=True, round17_ab_b80=False,
                 round17_ab2_b80=False,
                 clamp_high_bidders=True, round16_c=False,
                 round16_c_b80=False,
                 round18_x1=False, round18_x1_b80=False,
                 close_first=True, fallback_close=True, blend_thin=True,
                 tier_factors=True, semantic_same=True, close_recent=True,
                 city_recent=True):
    """Run a block under another combination of the switches; the defaults
    are production's.
    coverage_scope=False: the full-total scope before 2026-11-20 (every line
    priced, back-tests scored against the whole low bid).
    muni_cells, cmp_removal_identity, f1_pipe_only, family_cell_t2,
    identical_bid_owner_set: round 10's MC, E, F1P, T2, D (default OFF);
    round10_core=True is the preset that turns on exactly those five
    (ROUND10_CORE) -- holdout_eval --compare-switch round10_core.
    round11_core_not2=True: round 11's selected arm, the same without
    family_cell_t2 (ROUND11_CORE_NOT2).
    muni_txdot_level: round 13's P_L (default OFF); round13_l=True is its
    preset (ROUND13_L) -- holdout_eval --compare-switch round13_l.
    abandon_identity, abandon_family_key: round 17's AB flag and AB2's "#ab"
    family key (item_tokens.ABANDON_IDENTITY / ABANDON_FAMILY_KEY, default
    OFF; the family key acts only with the flag); presets round17_ab
    (ROUND17_AB) and round17_ab2 (ROUND17_AB2).
    p80_from_b: B80, the P80 divisor and guard level from production B
    (production_b(), the nested pass in calibrate_forward; default OFF);
    round17_ab_b80=True turns on the abandonment flag and B80 together
    (ROUND17_AB_B80, round 17's chosen change); round17_ab2_b80 the same
    with the family key (ROUND17_AB2_B80).
    clamp_high_bidders: round 16's C, a bidder count above the discount
    table's top bin priced off that bin (default OFF); presets round16_c
    (ROUND16_C) and round16_c_b80 (the clamp and B80, ROUND16_C_B80).
    round18_x1 / round18_x1_b80: round 18's chosen arm (ROUND18_PRESETS):
    the clamp + the abandonment flag, and the same with p80_from_b (THE
    CHANGE: round18_x1_b80).  Since round 18's install the defaults of
    clamp_high_bidders, abandon_identity and p80_from_b are True (production);
    name one False to turn it off."""
    g = globals()
    cmp_mod = g["comparables"]          # the module (the argument shadows it)
    old = (g["SIZE_FALLBACK"], item_tokens.REMOVAL_IDENTITY,
           g["COMPARABLES_BLEND"], g["TXDOT_C4D1"], g["COVERAGE_SCOPE"],
           g["MUNI_CELLS"], cmp_mod.MUNI_REMOVAL_IDENTITY, g["F1_PIPE_ONLY"],
           g["FAMILY_CELL_T2"], g["IDENTICAL_BID_OWNER_SET"])
    old13 = g["MUNI_TXDOT_LEVEL"]
    old17 = (item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY,
             g["P80_FROM_B"])
    old18 = g["CLAMP_ABOVE_TOP_BIN"]
    old22 = (g["CLOSE_FIRST"], g["FALLBACK_CLOSE"], g["BLEND_THIN"])
    old31 = g["TIER_FACTORS"]
    g["TIER_FACTORS"] = dict(TIER_FACTORS_SETTINGS) if tier_factors else None
    old_sem = g["SEMANTIC_SAME"]
    g["SEMANTIC_SAME"] = (dict(SEMANTIC_SAME_SETTINGS) if semantic_same
                          else None)
    old_rc = g["CLOSE_RECENT"]
    g["CLOSE_RECENT"] = (dict(CLOSE_RECENT_SETTINGS) if close_recent
                         else None)
    old_crc = g["CITY_RECENT"]                   # agent cityrb
    g["CITY_RECENT"] = (dict(CITY_RECENT_SETTINGS) if city_recent
                        else None)
    g["BLEND_THIN"] = dict(BLEND_THIN_SETTINGS) if blend_thin else None
    g["CLOSE_FIRST"] = dict(CLOSE_FIRST_SETTINGS) if close_first else None
    g["FALLBACK_CLOSE"] = (dict(FALLBACK_CLOSE_SETTINGS) if fallback_close
                           else None)
    pre = set()                         # the switches the presets name
    for nm, on in (("round18_x1", round18_x1),
                   ("round18_x1_b80", round18_x1_b80)):
        if on:
            pre.update(ROUND18_PRESETS[nm])
    core = bool(round10_core)
    c11 = bool(round11_core_not2)       # round 11: round10_core without T2
    g["SIZE_FALLBACK"], g["COMPARABLES_BLEND"] = size_fallback, comparables
    g["TXDOT_C4D1"] = txdot_c4d1
    g["COVERAGE_SCOPE"] = coverage_scope
    g["MUNI_CELLS"] = bool(muni_cells) or core or c11
    cmp_mod.MUNI_REMOVAL_IDENTITY = bool(cmp_removal_identity) or core or c11
    g["F1_PIPE_ONLY"] = bool(f1_pipe_only) or core or c11
    g["FAMILY_CELL_T2"] = bool(family_cell_t2) or core
    g["IDENTICAL_BID_OWNER_SET"] = bool(identical_bid_owner_set) or core or c11
    g["MUNI_TXDOT_LEVEL"] = bool(muni_txdot_level) or bool(round13_l)
    item_tokens.REMOVAL_IDENTITY = removal_identity
    item_tokens.ABANDON_IDENTITY = (bool(abandon_identity) or bool(round17_ab)
                                    or bool(round17_ab2)
                                    or bool(round17_ab_b80)
                                    or bool(round17_ab2_b80)
                                    or "abandon_identity" in pre)
    item_tokens.ABANDON_FAMILY_KEY = (bool(abandon_family_key)
                                      or bool(round17_ab2)
                                      or bool(round17_ab2_b80))
    g["P80_FROM_B"] = (bool(p80_from_b) or bool(round17_ab_b80)
                       or bool(round17_ab2_b80) or bool(round16_c_b80)
                       or "p80_from_b" in pre)
    g["CLAMP_ABOVE_TOP_BIN"] = (bool(clamp_high_bidders) or bool(round16_c)
                                or bool(round16_c_b80)
                                or "clamp_high_bidders" in pre)
    try:
        yield
    finally:
        g["SIZE_FALLBACK"], item_tokens.REMOVAL_IDENTITY, \
            g["COMPARABLES_BLEND"], g["TXDOT_C4D1"], g["COVERAGE_SCOPE"], \
            g["MUNI_CELLS"], cmp_mod.MUNI_REMOVAL_IDENTITY, \
            g["F1_PIPE_ONLY"], g["FAMILY_CELL_T2"], \
            g["IDENTICAL_BID_OWNER_SET"] = old
        g["MUNI_TXDOT_LEVEL"] = old13
        item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY, \
            g["P80_FROM_B"] = old17
        g["CLAMP_ABOVE_TOP_BIN"] = old18
        g["CLOSE_FIRST"], g["FALLBACK_CLOSE"], g["BLEND_THIN"] = old22
        g["TIER_FACTORS"] = old31
        g["SEMANTIC_SAME"] = old_sem
        g["CLOSE_RECENT"] = old_rc
        g["CITY_RECENT"] = old_crc


class SizeCells:
    """F1's fitted quantities: the size structure of the family table.

    The family table's sized cells are (family_key, unit, size_bucket); a
    bucket is a range, so a line whose own bucket has no band cell used to
    fall back to the UNSIZED cell -- rows whose size did not parse, about
    $45/LF of mostly trench repair and paving -- while still saying "size
    match" (Frisco 2406-104, a 48-inch main, priced at 0.037x).  F1 prices
    such a line from the NEAREST sized cell of its family+unit instead,
    scaled by (size / size_ref) ** k.

      entry          one (cell, letting, year) group, as _reference_cells
                     groups the family table: (median unit price, median
                     size_in of the group's rows)
      size_ref(c, D) median entry size (> 0) of cell c's lettings available
                     strictly before D (production's prefix order)
      k(f, u, D)     OLS slope of ln(entry price) on ln(entry size) over
                     every sized cell of (f, u), lettings before D; used with
                     >= 5 distinct sizes (0.01 in) and >= 20 lettings, else 1
                     for pipes (SIZE_K_ONE, by the classifier's family) and 0

    D = None (the published tables) means every letting.  Built from the
    rows handed to _reference_cells, so whoever decides which rows may train
    the reference cells decides it for these too (external rows only in
    production, training rows only in holdout_eval).  Ported from p50fix
    round5/r5lib.py SizeIndex (the code that was scored and confirmed)."""

    def __init__(self, rows, sizes, avail):
        grp = collections.defaultdict(lambda: ([], []))
        for (mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr), s in zip(rows, sizes):
            if not un or not sz:
                continue
            fk = family_key(fam, dn)
            g = grp[((fk, un, sz), pk, yr)]
            g[0].append(u)
            if s is not None:
                g[1].append(s)
        by = collections.defaultdict(lambda: collections.defaultdict(list))
        for (key, pk, yr), (us, ss) in grp.items():
            by[key][pk].append((statistics.median(us),
                                statistics.median(ss) if ss else None))
        self.cells = {}            # key -> (dates, pks, entries per pk)
        self.sized = collections.defaultdict(list)   # (fam_key, unit) -> keys
        fit = collections.defaultdict(list)
        for key, bp in by.items():
            lst = sorted(bp, key=lambda pk: (avail.get(pk, NEVER), pk))
            self.cells[key] = ([avail.get(pk, NEVER) for pk in lst], lst, bp)
            self.sized[(key[0], key[1])].append(key)
            for pk, ents in bp.items():
                for pr, sm in ents:
                    if pr and pr > 0 and sm and sm > 0:
                        fit[(key[0], key[1])].append(
                            (avail.get(pk, NEVER), pk, math.log(sm),
                             math.log(pr), round(sm, 2)))
        for v in self.sized.values():
            v.sort()
        self.fit = {}              # cumulative sums per (fam_key, unit), date order
        for fu, pts in fit.items():
            pts.sort()
            d, n, sx, sy, sxx, sxy, ns, nl = [], [], [], [], [], [], [], []
            a = [0, 0.0, 0.0, 0.0, 0.0]
            seen_s, seen_l = set(), set()
            for D, pk, x, y, sm in pts:
                a[0] += 1
                a[1] += x
                a[2] += y
                a[3] += x * x
                a[4] += x * y
                seen_s.add(sm)
                seen_l.add(pk)
                d.append(D)
                n.append(a[0]); sx.append(a[1]); sy.append(a[2])  # noqa: E702
                sxx.append(a[3]); sxy.append(a[4])                 # noqa: E702
                ns.append(len(seen_s)); nl.append(len(seen_l))      # noqa: E702
            self.fit[fu] = (d, n, sx, sy, sxx, sxy, ns, nl, [p[1] for p in pts])
        self.memo_ref, self.memo_k = {}, {}

    def lettings(self):
        """Every letting in any size cell (the leak guards' view)."""
        return {pk for _, lst, _ in self.cells.values() for pk in lst}

    def size_ref(self, key, D=None):
        c = self.cells.get(key)
        if c is None:
            return None
        L = len(c[0]) if D is None else bisect.bisect_left(c[0], D)
        if (key, L) not in self.memo_ref:
            ss = [s for pk in c[1][:L] for _, s in c[2][pk]
                  if s is not None and s > 0]
            self.memo_ref[(key, L)] = statistics.median(ss) if ss else None
        return self.memo_ref[(key, L)]

    def ref_lettings(self, key, D=None):
        c = self.cells.get(key)
        if c is None:
            return []
        L = len(c[0]) if D is None else bisect.bisect_left(c[0], D)
        return list(c[1][:L])

    def k_at(self, fam, unit, D=None):
        default = 1.0 if _base_family(fam or "") in SIZE_K_ONE else 0.0
        F = self.fit.get((fam, unit))
        if F is None:
            return default, {"src": "default", "n": 0, "sizes": 0, "lettings": 0}
        i = len(F[0]) if D is None else bisect.bisect_left(F[0], D)
        hit = self.memo_k.get((fam, unit, i))
        if hit is not None:
            return hit
        if i == 0:
            out = (default, {"src": "default", "n": 0, "sizes": 0, "lettings": 0})
        else:
            j = i - 1
            n, sx, sy, sxx, sxy = F[1][j], F[2][j], F[3][j], F[4][j], F[5][j]
            den = n * sxx - sx * sx
            info = {"n": n, "sizes": F[6][j], "lettings": F[7][j]}
            if F[6][j] >= SIZE_K_MIN_SIZES and F[7][j] >= SIZE_K_MIN_LETTINGS \
                    and den > 1e-12:
                info["src"] = "fit"
                out = ((n * sxy - sx * sy) / den, info)
            else:
                info["src"] = "default"
                out = (default, info)
        self.memo_k[(fam, unit, i)] = out
        return out

    def k_lettings(self, fam, unit, D=None):
        F = self.fit.get((fam, unit))
        if F is None:
            return set()
        i = len(F[0]) if D is None else bisect.bisect_left(F[0], D)
        return set(F[8][:i])


def _line_sizes(rows, sizes):
    """A schedule line's own size: the median size_in of the low bidder's
    rows of that schedule key (q > 0), keyed (letting, family, unit, size
    bucket, quantity band, description) -- part of the schedule, like its
    quantities."""
    line = collections.defaultdict(list)
    for (mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr), s in zip(rows, sizes):
        if w and q is not None and q > 0:
            line[(pk, fam, un, sz, qty_shape.band_of(q), dn)].append(s)
    out = {}
    for k, v in line.items():
        v = [x for x in v if x is not None]
        out[k] = statistics.median(v) if v else None
    return out


def _band_has_size(tab, fk, unit, sz):
    """A usable band cell (production's .get(): >= 2 earlier lettings) for
    this size bucket in ANY quantity band."""
    for b in qty_shape.BAND_LABELS:
        if tab.ref_band.get((fk, unit, sz, b)) is not None:
            return True
    return False


def d1_n_class(n):
    """D1's bidder class: 0 = 1-2, 1 = 3-4, 2 = 5-6, 3 = 7+ bidders."""
    return 0 if n <= 2 else 1 if n <= 4 else 2 if n <= 6 else 3


def d1_s_class(x):
    """D1's size class of a pre-discount model total: 0 < 250k, 1 250k-1M,
    2 1M-5M, 3 >= 5M."""
    return bisect.bisect_right(D1_SIZE_EDGES, x)


# LOW-CONFIDENCE LINES (user, 2026-11-20 ~14:2x: "mobilization is a bit of a black art to begin with;
# if it cannot be estimated well, we can say so").  PRESENTATION ONLY: nothing here moves
# market_total, bid_part, expected_low, the P80 or any fitted constant.
# estimate() adds a `low_confidence` block after the estimate is complete,
# run_schedule() prints it, and calibrate_forward() records five report-only
# fields per letting for the "mobilization set aside" scoring view
# (handoff/scratchpad/diag_mob/mob_aside_report.py).
# Lines: mobilization (any unit), and the general-condition LS lines --
# traffic control, site / right-of-way preparation, SWPPP / erosion control,
# bonds / insurance (lowconf_class).  Each class is one line marked "Low confidence",
# with: our amount at the P50 level (line amount x (P50 - owner-set money) /
# market total, so the lines of a schedule add up to its P50); the share of
# their own bid the LOW bidders of earlier lettings of the same market gave
# that class (p25 / median / p75 over lettings dated strictly before the
# schedule's bid date; size class = the rest of the bid, < $0.5M / $0.5-2M /
# > $2M, all sizes when that class has < LOWCONF_MIN_LETTINGS); and the
# dollar range those shares imply for this schedule's rest.
# Why (handoff/scratchpad/diag_mob, 2026-11-20; municipal 2024-26 forward,
# production): a mobilization line's own price is nearly size-blind (median
# $77k / $80k / $84k on jobs < $0.5M / $0.5-2M / > $2M where the low bidders
# gave $13.5k / $38k / $193k), so ours runs a median 4.5x the low bidder's on
# small jobs and 0.43x on large ones; yet the low bidders' share of their own
# bid is steady (median 4.8%, p25-p75 3.6-5.8%), and inside one letting the
# bidders' mobilization amounts vary about as much as any other line (CV
# 0.43 vs 0.45).  Forward, the implied median for mobilization is off the
# low bidder's own amount by a median factor of ~1.5 (|ln| 0.40) against
# ~2.9 (1.06) for our line price, and the low bidder's amount falls inside
# the implied p25-p75 range in about a third of lettings: a guide, not a
# band.  Nothing is priced from it (a share rule did not lower the total
# error: diag_mob decomp.txt).
LOWCONF = True
LOWCONF_LABEL = "Low confidence"
LOWCONF_MIN_LETTINGS = 15          # a history cell needs >= 15 earlier lettings
LOWCONF_SIZE_EDGES = (5e5, 2e6)    # size of the REST of the bid
LOWCONF_SIZE_LABELS = ("< $0.5M", "$0.5-2M", "> $2M")
LOWCONF_CLASSES = (
    ("mobilization", "Mobilization"),
    ("traffic_control", "Traffic control (lump sum)"),
    ("site_prep", "Site / right-of-way preparation (lump sum)"),
    ("swppp_erosion", "SWPPP / erosion control (lump sum)"),
    ("bonds_insurance", "Bonds / insurance (lump sum)"))
_LC_LS = ("LS", "L.S.", "LUMP SUM")
_LC_MOB = re.compile(r"\bmobili[sz]", re.I)
_LC_GC = (
    ("traffic_control", re.compile(
        r"\btraffic\s+(?:control|handling)|\bbarricad|\bmaintenance\s+of\s+"
        r"traffic", re.I)),
    ("site_prep", re.compile(
        r"\bsite\s+prep|\bright\s+of\s+way\s*(?:/\s*easement\s+|and\s+"
        r"easement\s+)?prep|\brow\s+prep|\bclearing\s+and\s+grubbing", re.I)),
    ("swppp_erosion", re.compile(
        r"\bswppp|\bstorm\s*water\s+pollution|\berosion|\bsediment|"
        r"\bpollution\s+prevent", re.I)),
    ("bonds_insurance", re.compile(r"\bbonds?\b|\bbonding|\binsurance",
                                   re.I)))
_LC_FAMS = {"traffic_control": "traffic_control",
            "site_prep_clearing": "site_prep",
            "erosion_control": "swppp_erosion",
            "bonds_insurance": "bonds_insurance"}


def lowconf_class(family, unit, description=""):
    """A line's low-confidence class, or None: "mobilization" (the mobilization
    family, or an unclassified LS line worded mobiliz-), else a general-
    condition LS line by its family or, unclassified, by its words."""
    fam = family or ""
    u = (unit or "").strip().upper()
    d = description or ""
    if fam == "mobilization" or (fam in ("other", "needs_review", "")
                                 and u in _LC_LS and _LC_MOB.search(d)):
        return "mobilization"
    if u not in _LC_LS:
        return None
    if fam in _LC_FAMS:
        return _LC_FAMS[fam]
    if fam in ("other", "needs_review", ""):
        for name, rx in _LC_GC:
            if rx.search(d):
                return name
    return None


def scope_lump_sum(family, unit, description=""):
    """Round 21: a lump-sum line, out of the unit-line scope: an LS-type unit,
    or a mobilization line in any unit."""
    u = (unit or "").strip().upper()
    return (u in SCOPE_LS_UNITS
            or lowconf_class(family, unit, description) == "mobilization")


def lowconf_size_class(x):
    return bisect.bisect_right(LOWCONF_SIZE_EDGES, x)


class LowConfShare:
    """The history behind the low-confidence ranges: for every letting of the pool
    with one identified low bidder, two or more bidders and >=
    MIN_SCHEDULE_ITEMS lines, the LOW bidder's amount on each low-confidence
    class as a share of its own total -- owner-set lines (is_owner_fixed on
    the letting's bids) and uncovered lines (line_coverage) out of both, as
    the P50 leaves them out -- keyed by market, class, the letting's
    available date and the size class of the rest of that bid.  at() reads
    only lettings dated strictly before D.  Fitted on the pool handed in (the
    external price pool), like MobRatio; it prices nothing."""

    def __init__(self, pool, avail):
        per = collections.defaultdict(
            lambda: {"mk": "", "prices": collections.defaultdict(list),
                     "low": collections.defaultdict(float), "win": set(),
                     "bidders": set()})
        for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in pool:
            if q is None or q <= 0:
                continue
            d = per[pk]
            d["mk"] = mk
            k = (fam, un, sz, qty_shape.band_of(q), dn)
            d["prices"][k].append(u)
            d["bidders"].add(b)
            if w:
                d["win"].add(b)
                d["low"][k] += q * u
        hist = collections.defaultdict(list)
        for pk, d in per.items():
            D = avail.get(pk, NEVER)
            if (D == NEVER or len(d["win"]) != 1 or len(d["bidders"]) < 2
                    or len(d["low"]) < MIN_SCHEDULE_ITEMS):
                continue
            tot = 0.0
            cls = collections.defaultdict(float)
            for k, a in d["low"].items():
                if is_owner_fixed(d["prices"][k], k[0], k[1], k[4]):
                    continue
                if COVERAGE_SCOPE and line_coverage(k[4], k[0], k[1]):
                    continue
                tot += a
                c = lowconf_class(k[0], k[1], k[4])
                if c:
                    cls[c] += a
            for c, a in cls.items():
                if 0 < a < tot:
                    hist[(d["mk"], c)].append(
                        (D, lowconf_size_class(tot - a), a / tot))
        self.hist = {}
        for key, v in hist.items():
            v.sort(key=lambda t: t[0])
            self.hist[key] = ([t[0] for t in v], [(t[1], t[2]) for t in v])

    def at(self, market, cls, rest, D=None):
        """{p25, median, p75, n, size_class, scope, before} of the low
        bidders' share for `cls` in lettings before D whose rest is in the
        size class of `rest` (all sizes when that class has fewer than
        LOWCONF_MIN_LETTINGS), or None when even all sizes have fewer."""
        h = self.hist.get((market, cls))
        if not h:
            return None
        dates, vals = h
        k = len(dates) if D is None else bisect.bisect_left(dates, D)
        sc = lowconf_size_class(rest)
        v = sorted(s for c, s in vals[:k] if c == sc)
        scope = "size"
        if len(v) < LOWCONF_MIN_LETTINGS:
            v, scope = sorted(s for _, s in vals[:k]), "all_sizes"
            if len(v) < LOWCONF_MIN_LETTINGS:
                return None
        qq = lambda p: v[int(round(p * (len(v) - 1)))]  # noqa: E731
        return {"p25": qq(.25), "median": qq(.5), "p75": qq(.75),
                "n": len(v), "size_class": sc, "scope": scope, "before": D}


class MobRatio:
    """T1's mobilization ratio for one market: r(D) = the median, over every
    bid of every letting available strictly before D, of (that bid's
    mobilization amount / the same bid's amount on every other line), bids
    with both > 0, owner-set lines (is_owner_fixed on the letting's bids)
    out of both; with the number of such lettings.  Ported from p50fix
    p50_variants.ForwardRatios (round 1, spec "c1", no size classes).
    Coverage scope: uncovered lines (line_coverage) are out of both too, as
    estimate() leaves them out of the base the ratio multiplies."""

    def __init__(self, pool, avail, market="txdot"):
        per = collections.defaultdict(
            lambda: {"rows": [], "prices": collections.defaultdict(list)})
        for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in pool:
            if mk != market or q is None or q <= 0:
                continue
            d = per[pk]
            k = (fam, un, sz, qty_shape.band_of(q), dn)
            d["prices"][k].append(u)
            d["rows"].append((b, k, q * u))
        bids, lets = [], []
        for pk, d in per.items():
            D = avail.get(pk, NEVER)
            if D == NEVER:
                continue
            fixed = {k for k, ps in d["prices"].items()
                     if is_owner_fixed(ps, k[0], k[1], k[4])}
            acc = collections.defaultdict(
                lambda: collections.defaultdict(float))
            for b, k, a in d["rows"]:
                if k in fixed:
                    continue
                if COVERAGE_SCOPE and line_coverage(k[4], k[0], k[1]):
                    continue
                acc[b]["mob" if k[0] == "mobilization" else "base"] += a
            rs = [v["mob"] / v["base"] for v in acc.values()
                  if v.get("mob", 0) > 0 and v.get("base", 0) > 0]
            if not rs:
                continue
            bids.extend((D, x) for x in rs)
            lets.append(D)
        bids.sort(key=lambda t: t[0])
        self.dates = [t[0] for t in bids]
        self.vals = [t[1] for t in bids]
        self.lets = sorted(lets)
        self.memo = {}

    def at(self, D=None):
        """(r, lettings behind it) from the lettings before D (None: all)."""
        k = len(self.dates) if D is None else bisect.bisect_left(self.dates, D)
        nl = len(self.lets) if D is None else bisect.bisect_left(self.lets, D)
        if k not in self.memo:
            self.memo[k] = statistics.median(self.vals[:k]) if k else None
        return self.memo[k], nl

    def lettings(self, D=None):
        return self.lets if D is None else self.lets[:bisect.bisect_left(self.lets, D)]


class JobShare:
    """Agent txshare (JOB_SHARE): TxDOT items that follow the size of the job.  From the price pool (every bid of
    every letting with an availability date, as MobRatio), per letting and item i = (normalised description, unit)
    of an eligible line (eligible_line, not owner-set):
      s  the median over its bids (with an amount on i and a positive rest) of (amount on i / eligible amount),
      x  the median over the same bids of the rest (eligible amount - amount on i): the size class,
      u  per quantity band of i's lines, ln(the median unit price over its bids).
    sel(i, D) -> (v_s, v_u) when i is a share item at D (>= sel_min lettings before D, var ln s < the pooled
    within-band var of ln u over the lettings before D), else None; share(i, D, rest) -> its share at D
    (the median s of the earlier lettings in rest's class with >= class_min of them, else of all), or None."""

    def __init__(self, pool, avail, market="txdot", cfg=None):
        cfg = dict(cfg or JOB_SHARE or JOB_SHARE_SETTINGS)
        self.cfg = cfg
        self.edges = tuple(cfg.get("edges") or ())
        # agent sharebig: each letting's rest and unit-price entries, for "wvar": "err" and "knn" only
        xtra_ = cfg.get("wvar") == "err" or bool(cfg.get("knn"))
        sh2_ = collections.defaultdict(list)
        ue_ = collections.defaultdict(list)
        per = collections.defaultdict(
            lambda: {"rows": [], "prices": collections.defaultdict(list)})
        for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in pool:
            if mk != market or q is None or q <= 0:
                continue
            d = per[pk]
            k = (fam, un, sz, qty_shape.band_of(q), dn)
            d["prices"][k].append(u)
            d["rows"].append((b, k, q * u, u))
        sh = collections.defaultdict(list)
        uv = collections.defaultdict(list)
        for pk, d in per.items():
            D = avail.get(pk, NEVER)
            if D == NEVER:
                continue
            ok = {k: (eligible_line(k[0], k[1], k[4])
                      and not is_owner_fixed(ps, k[0], k[1], k[4]))
                  for k, ps in d["prices"].items()}
            E = collections.defaultdict(float)
            A = collections.defaultdict(lambda: collections.defaultdict(float))
            U = collections.defaultdict(list)
            for b, k, a, u in d["rows"]:
                if not ok[k]:
                    continue
                E[b] += a
                it = (k[4], k[1])
                A[it][b] += a
                U[(it, k[3])].append(u)
            for it, by in A.items():
                ss, xs = [], []
                for b, a in by.items():
                    r = E[b] - a
                    if a > 0 and r > 0:
                        ss.append(a / E[b])
                        xs.append(r)
                if ss:
                    sh[it].append((D, math.log(statistics.median(ss)),
                                   statistics.median(xs)))
                    if xtra_:
                        sh2_[it].append(sh[it][-1] + (pk,))
            for (it, bd), us in U.items():
                uv[it].append((D, bd, math.log(statistics.median(us))))
                if xtra_:
                    ue_[(it, pk)].append((bd, uv[it][-1][2]))
        del per
        self.items = {}
        for it, v in sh.items():
            if len(v) < cfg.get("sel_min", 30):
                continue
            v.sort(key=lambda t: t[0])
            x0 = v[0][1]
            c1, c2 = [0.0], [0.0]
            for _, ls, _ in v:
                c1.append(c1[-1] + (ls - x0))
                c2.append(c2[-1] + (ls - x0) ** 2)
            us = sorted(uv.get(it, ()), key=lambda t: t[0])
            u0 = us[0][2] if us else 0.0
            ub = {}                          # band -> (dates, cumulative sum, cumulative sum of squares)
            for D_, bd, lu in us:
                dd, b1, b2 = ub.setdefault(bd, ([], [0.0], [0.0]))
                dd.append(D_)
                b1.append(b1[-1] + (lu - u0))
                b2.append(b2[-1] + (lu - u0) ** 2)
            self.items[it] = {
                "d": [t[0] for t in v], "ls": [t[1] for t in v],
                "cls": [bisect.bisect_right(self.edges, t[2]) for t in v],
                "c1": c1, "c2": c2, "ud": [t[0] for t in us], "ub": ub}
            if xtra_:                        # agent sharebig: aligned with "d" (the same stable sort by date)
                v2 = sorted(sh2_[it], key=lambda t: t[0])
                assert [t[:3] for t in v2] == v, "JobShare: the extra history must align"
                self.items[it].update({"u0": u0, "lx": [math.log(t[2]) for t in v2],
                                       "ue": [ue_.get((it, t[3]), []) for t in v2]})
        del sh2_, ue_
        self.memo, self.memo_s = {}, {}
        self.memo_e = {}                     # agent sharebig

    def sel(self, it, D=None):
        h = self.items.get(it)
        if h is None:
            return None
        ks = len(h["d"]) if D is None else bisect.bisect_left(h["d"], D)
        if ks < self.cfg.get("sel_min", 30) or ks < 2:
            return None
        ku = len(h["ud"]) if D is None else bisect.bisect_left(h["ud"], D)
        key = (it, ks, ku)
        m = self.memo.get(key)
        if m is None:
            s1, s2 = h["c1"][ks], h["c2"][ks]
            vs = max(0.0, (s2 - s1 * s1 / ks) / (ks - 1))
            ss_u = df_u = 0.0
            for dd, u1, u2 in h["ub"].values():
                n_ = len(dd) if D is None else bisect.bisect_left(dd, D)
                if n_ >= 2:
                    ss_u += max(0.0, u2[n_] - u1[n_] ** 2 / n_)
                    df_u += n_ - 1
            vu = ss_u / df_u if df_u > 0 else None
            m = self.memo[key] = ((vs, vu) if (vu is not None and vs < vu)
                                  else None)
        return m

    def share(self, it, D=None, rest=None):
        """{"share", "n", "n_used", "scope", "class", "v_s", "v_u", "w"} of a share item at D, else None.
        agent share2 (batch 6): cfg "wvar": "class" -> v_s (and so the blend weight w) is the variance of ln s
        over the earlier lettings of the schedule's own size class when that class holds >= class_min of them
        (else the pooled one, as before); cfg "csel": True -> None unless the schedule's size class holds
        >= class_min of the item's earlier lettings and ln s varies less there than the unit price (v_u): the
        selection test read in the job's own size class (otherwise the line keeps its unit price)."""
        m = self.sel(it, D)
        if m is None:
            return None
        h = self.items[it]
        ks = len(h["d"]) if D is None else bisect.bisect_left(h["d"], D)
        c = (bisect.bisect_right(self.edges, rest)
             if (self.cfg.get("classes") and rest is not None) else -1)
        key = (it, ks, c)
        sv = self.memo_s.get(key)
        if sv is None:
            if c >= 0:
                vc = [x for x, cc in zip(h["ls"][:ks], h["cls"][:ks]) if cc == c]
                if len(vc) >= self.cfg.get("class_min", 20):
                    sv = (math.exp(statistics.median(vc)), len(vc), "class", statistics.variance(vc))
            if sv is None:
                sv = (math.exp(statistics.median(h["ls"][:ks])), ks, "all", None)
            self.memo_s[key] = sv
        vs, vu = m
        if self.cfg.get("csel") and (sv[2] != "class" or sv[3] >= vu):   # agent share2: not a share item in
            return None                                     # this size class (too thin, or not steadier)
        if self.cfg.get("wvar") == "class" and sv[3] is not None:   # agent share2: the class's own variance
            vs = sv[3]
        big_ = rest is not None and rest > 0 and rest >= self.cfg.get("big_min", 0)
        if self.cfg.get("knn") and big_:      # agent sharebig: the share from the k nearest in size
            r_ = self._near(it, ks, D, rest, int(self.cfg["knn"]), vu)
            if r_ is not None:
                return dict(r_, n=ks, **{"class": c})
        if self.cfg.get("wvar") == "err" and big_ and c >= 0 and sv[2] == "class":   # agent sharebig
            ke_ = ("err", it, ks, c)
            if ke_ not in self.memo_e:
                self.memo_e[ke_] = self._vu_err(it, D, [j for j in range(ks) if h["cls"][j] == c])
            vue = self.memo_e[ke_]
            if vue is not None and vue[1] >= self.cfg.get("class_min", 20):
                vs, vu = sv[3], vue[0]
        return {"share": sv[0], "n": ks, "n_used": sv[1], "scope": sv[2],
                "class": c, "v_s": vs, "v_u": vu, "w": vu / (vu + vs)}

    def _vu_err(self, it, D, idxs):
        """agent sharebig: (the mean of (ln u - its band's centre) ** 2, the count) over the unit-price entries
        of the item's earlier lettings idxs; a band's centre is the mean ln u of ALL the item's lettings in that
        band before D (bands with >= 2 of them).  The unit price's spread in that group with its size bias
        included (the tiers' price is read from every size).  None when no entry counts."""
        h = self.items[it]
        mb = {}
        for bd, (dd, b1, b2) in h["ub"].items():
            n_ = len(dd) if D is None else bisect.bisect_left(dd, D)
            if n_ >= 2:
                mb[bd] = b1[n_] / n_          # relative to u0, as the entries below
        s_, n_e = 0.0, 0
        for j in idxs:
            for bd, lu in h["ue"][j]:
                m_ = mb.get(bd)
                if m_ is not None:
                    s_ += (lu - h["u0"] - m_) ** 2
                    n_e += 1
        return (s_ / n_e, n_e) if n_e else None

    def _near(self, it, ks, D, rest, k, vu_pool):
        """agent sharebig ("knn"): the k earlier lettings nearest to rest in ln(rest) (ties: the newer first):
        their median share, the variance of their ln(share) v_s, the unit price's squared deviation from the
        all-size band centres over their entries v_u (>= k / 2 entries, else the pooled v_u), w = v_u / (v_u +
        v_s).  None when fewer than k (or 2) earlier lettings."""
        h = self.items[it]
        if ks < k or ks < 2:
            return None
        key = ("knn", it, ks, rest)
        r_ = self.memo_e.get(key)
        if r_ is None:
            lr = math.log(rest)
            nn = sorted(range(ks), key=lambda j: (abs(h["lx"][j] - lr), -j))[:k]
            ls = [h["ls"][j] for j in nn]
            vs = statistics.variance(ls)
            vue = self._vu_err(it, D, nn)
            vu = vue[0] if (vue is not None and 2 * vue[1] >= k) else vu_pool
            r_ = self.memo_e[key] = {"share": math.exp(statistics.median(ls)), "n_used": len(nn),
                                     "scope": "near", "v_s": vs, "v_u": vu,
                                     "w": vu / (vu + vs) if (vu + vs) > 0 else 0.5}
        return r_

    def lettings(self, D=None):
        """Every letting date behind any item (the leak guards' view)."""
        return sorted(d for h in self.items.values() for d in h["d"]
                      if D is None or d < D)
class MarketLevel:
    """P_L (MUNI_TXDOT_LEVEL): the municipal / TxDOT price level of pooled
    reference cells, from the rows that may train.

      share(kind, key, D)  the TxDOT share of the lettings (available
                           strictly before D; D None: all) of the reference
                           cell `key` of table `kind` ("tok", "band", "fam":
                           _reference_cells' keys); None if the cell is empty
      ratio(base_family, D) (R, scope, cells): over the family's BOTH-MARKET
                           band cells at D -- a (family_key, unit, size
                           bucket, quantity band) cell with >= LEVEL_MIN_EACH
                           municipal and >= LEVEL_MIN_EACH TxDOT lettings
                           before D -- R = exp(median over cells of ln(median
                           municipal entry price / median TxDOT entry price)),
                           when >= LEVEL_MIN_CELLS_FAM cells ("family");
                           else the same over every family's both-market
                           cells when >= LEVEL_MIN_CELLS_ALL ("all"); else
                           (None, "none", n).  An entry is one letting's
                           median unit price in the cell (the tables' grain).
    The family of a cell is _base_family(family_key) (a removal-only cell
    counts with its family)."""

    def __init__(self, cells, pkmk, avail):
        self.cells, self.mk, self.av = cells, pkmk, avail
        self.fam = collections.defaultdict(list)
        self.all = []
        for (fk, un, sz, bd), lets in cells["band"].items():
            m, t = [], []
            for pk, es in lets.items():
                a = avail.get(pk, NEVER)
                for e in es:
                    (m if pkmk.get(pk) == "municipal" else t).append(
                        (a, pk, e[0]))
            if len({x[1] for x in m}) >= LEVEL_MIN_EACH and \
                    len({x[1] for x in t}) >= LEVEL_MIN_EACH:
                m.sort()
                t.sort()
                c = (len(self.all), m, [x[0] for x in m], t, [x[0] for x in t])
                self.fam[_base_family(fk or "")].append(c)
                self.all.append(c)
        self.memo_c, self.memo_r, self.memo_a = {}, {}, {}

    def lettings(self):
        """Every letting in a both-market cell (the leak guards' view)."""
        return {x[1] for c in self.all for x in c[1] + c[3]}

    def _lnr(self, c, D):
        cid, m, md, t, td = c
        Lm = len(m) if D is None else bisect.bisect_left(md, D)
        Lt = len(t) if D is None else bisect.bisect_left(td, D)
        hit = self.memo_c.get((cid, Lm, Lt), 0)
        if hit != 0:
            return hit
        mm, tt = m[:Lm], t[:Lt]
        r = None
        if len({x[1] for x in mm}) >= LEVEL_MIN_EACH and \
                len({x[1] for x in tt}) >= LEVEL_MIN_EACH:
            r = (math.log(statistics.median([x[2] for x in mm]))
                 - math.log(statistics.median([x[2] for x in tt])))
        self.memo_c[(cid, Lm, Lt)] = r
        return r

    def _all(self, D):
        if D not in self.memo_a:
            v = [x for x in (self._lnr(c, D) for c in self.all)
                 if x is not None]
            self.memo_a[D] = ((math.exp(statistics.median(v)), "all", len(v))
                              if len(v) >= LEVEL_MIN_CELLS_ALL
                              else (None, "none", len(v)))
        return self.memo_a[D]

    def ratio(self, base_family, D=None):
        key = (base_family, D)
        if key not in self.memo_r:
            v = [x for x in (self._lnr(c, D)
                             for c in self.fam.get(base_family, ()))
                 if x is not None]
            if len(v) >= LEVEL_MIN_CELLS_FAM:
                self.memo_r[key] = (math.exp(statistics.median(v)), "family",
                                    len(v))
            else:
                self.memo_r[key] = self._all(D)
        return self.memo_r[key]

    def share(self, kind, key, D=None):
        by = self.cells.get(kind, {}).get(key)
        if not by:
            return None
        pks = [pk for pk in by if D is None or self.av.get(pk, NEVER) < D]
        if not pks:
            return None
        return sum(1 for pk in pks if self.mk.get(pk) != "municipal") / len(pks)


class T1State:
    """T1's D1 discount, the model totals its comparables adjustment reads,
    and the mobilization ratio, for one pricing pass.

      d1 records  one per forward-scored TxDOT letting (calibrate_forward's
                  population and 90%-priced rule): its date, bidder class,
                  the class of its own pre-discount model total, and low /
                  median bidder total -- fed in date order by the pass
      model       every priced TxDOT letting's pre-discount model total
      d1(n, x, D) the median of the cell's records dated strictly before D
                  when there are >= D1_MIN of them, else None (f(n) stays)

    calibrate_forward feeds it as it prices; for a NEW schedule
    (Tables.attach_v2f1f2) the records come back from T1_FILE, written by
    the last calibrate_forward(write=True).  Ported from p50fix
    round2/p50_round2.D1Table and round3/cmp_port.d1_factory."""

    def __init__(self, pool, avail):
        self.mob = MobRatio(pool, avail, "txdot")
        # agent txshare: the job-share history (None while JOB_SHARE is off)
        self.share = JobShare(pool, avail, "txdot") if JOB_SHARE else None
        self.cells = collections.defaultdict(lambda: ([], []))
        self.model = {}
        self.memo = {}
        self.loaded = None

    def note_priced(self, pk, total):
        self.model[pk] = total

    def note_scored(self, D, n_bidders, total, low, median_total):
        if total <= 0 or median_total <= 0:
            return
        dates, vals = self.cells[(d1_n_class(n_bidders), d1_s_class(total))]
        assert not dates or dates[-1] <= D, "D1 records must come in date order"
        dates.append(D)
        vals.append(low / median_total)

    def d1(self, n_bidders, total, D):
        key = (d1_n_class(n_bidders), d1_s_class(total))
        c = self.cells.get(key)
        if c is None:
            return None
        k = len(c[0]) if D is None else bisect.bisect_left(c[0], D)
        if k < D1_MIN:
            return None
        m = self.memo.get((key, k))
        if m is None:
            m = self.memo[(key, k)] = statistics.median(c[1][:k])
        return m

    def f_candidate(self, tab, D):
        """f(C) for V2's competition adjustment c = f(T) / f(C): C's D1 cell
        at D (C's bidder count, the class of C's own model total), else
        production f(n_C) at D; a letting never priced takes f(n_C)."""
        def f(n, pk):
            m = self.model.get(pk)
            if m is not None and m > 0:
                v = self.d1(n, m, D)
                if v is not None:
                    return v
            dC = discount(tab, n, "txdot")
            return dC["f"] if dC else None
        return f

    def write(self, path):
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["kind", "project_key", "date", "n_class", "s_class",
                         "value"])
            for (nc, sc), (dates, vals) in sorted(self.cells.items()):
                for D, v in zip(dates, vals):
                    wr.writerow(["d1", "", D, nc, sc, repr(v)])
            for pk, m in sorted(self.model.items()):
                wr.writerow(["model", pk, "", "", "", repr(m)])

    def load(self, path):
        self.loaded = os.path.exists(path)
        if not self.loaded:
            return self
        recs = []
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r["kind"] == "d1":
                    recs.append((r["date"], int(r["n_class"]),
                                 int(r["s_class"]), float(r["value"])))
                elif r["kind"] == "model":
                    self.model[r["project_key"]] = float(r["value"])
        for D, nc, sc, v in sorted(recs, key=lambda x: x[0]):
            dates, vals = self.cells[(nc, sc)]
            dates.append(D)
            vals.append(v)
        return self


def _centre(trip):
    """The level correction: the factor on the competitively bid part of each
    estimate that puts the median of (part x factor + owner-set money) / actual
    at exactly 1.  With no owner-set money it is 1 / median ratio, the old
    definition; with it, the face-value amounts are left alone, because no
    correction belongs on money nobody estimated.  `trip` is a list of
    (discounted_estimate, owner_fixed, actual)."""
    lo, hi = 0.05, 20.0
    for _ in range(80):
        mid = math.sqrt(lo * hi)
        m = statistics.median([(c * mid + fx) / w for c, fx, w in trip])
        if m < 1.0:
            lo = mid
        else:
            hi = mid
    return math.sqrt(lo * hi)


@contextlib.contextmanager
def production_b():
    """B80: production B -- every round-10/11/13/16/17 switch off (MC, E, F1P,
    T2, D, P_L, round 16's clamp, round 17's abandonment identity and family
    key, and P80_FROM_B itself), every other switch as it stands.  (Rounds
    13-17's, with the merged list of round 18.)"""
    g = globals()
    cmp_mod = g["comparables"]
    old = tuple(g[n] for n in B_RULE_SWITCHES)
    old_e = cmp_mod.MUNI_REMOVAL_IDENTITY
    old_ab = (item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY)
    old22 = (g["CLOSE_FIRST"], g["FALLBACK_CLOSE"], g["BLEND_THIN"])
    g["CLOSE_FIRST"] = g["FALLBACK_CLOSE"] = None   # rounds 22-24
    g["BLEND_THIN"] = None                          # round 29
    old31 = g["TIER_FACTORS"]
    g["TIER_FACTORS"] = None                        # round 31
    old_ai = g["SEMANTIC_SAME"]
    g["SEMANTIC_SAME"] = None                       # SEMANTIC_SAME
    for n in B_RULE_SWITCHES:
        g[n] = False
    cmp_mod.MUNI_REMOVAL_IDENTITY = False
    item_tokens.ABANDON_IDENTITY = item_tokens.ABANDON_FAMILY_KEY = False
    old32 = item_tokens.SIZE_IDENTITY
    item_tokens.SIZE_IDENTITY = None                # round 32
    old33 = item_tokens.METHOD_IDENTITY
    item_tokens.METHOD_IDENTITY = False             # round 33
    old_sm = (g["SIZE_MATCH"], cmp_mod.SIZE_MATCH)
    g["SIZE_MATCH"] = cmp_mod.SIZE_MATCH = None     # agent size
    old_rc = g["CLOSE_RECENT"]
    g["CLOSE_RECENT"] = None                      # agent txdot
    old_lt = g["LINETAIL"]
    g["LINETAIL"] = None                          # agent linetail
    old_crc = g["CITY_RECENT"]
    g["CITY_RECENT"] = None                       # agent cityrb
    old_js = g["JOB_SHARE"]
    g["JOB_SHARE"] = None                         # agent txshare
    old_tt = g["TXTAIL"]
    g["TXTAIL"] = None                            # agent txtail
    old_wr = g["WIDTH_RULE"]
    g["WIDTH_RULE"] = None                        # agent width
    old_qs = g["QSLOPE"]
    g["QSLOPE"] = None                            # agent qslope
    old_cba = cmp_mod.CMP_BETA_ALL
    cmp_mod.CMP_BETA_ALL = ()                     # agent cityql
    old_cl = (g["CITY_LEVEL"], g["CITY_LEVEL_RECORD"])
    g["CITY_LEVEL"], g["CITY_LEVEL_RECORD"] = None, False   # agent citylevel
    old_pc = g["PIPE_CURVE"]
    g["PIPE_CURVE"] = None                        # agent pipecurve
    old_sc = g["SIZE_CURVE"]
    g["SIZE_CURVE"] = None                        # agent sizecurve
    old_lv = g["P50_LEVEL"]
    g["P50_LEVEL"] = None                         # agent megajob
    try:
        yield
    finally:
        g["P50_LEVEL"] = old_lv
        g["SIZE_CURVE"] = old_sc
        g["PIPE_CURVE"] = old_pc
        g["CITY_LEVEL"], g["CITY_LEVEL_RECORD"] = old_cl
        g["WIDTH_RULE"] = old_wr
        g["QSLOPE"] = old_qs
        cmp_mod.CMP_BETA_ALL = old_cba
        g["TXTAIL"] = old_tt
        g["JOB_SHARE"] = old_js
        g["CITY_RECENT"] = old_crc
        g["LINETAIL"] = old_lt
        g["CLOSE_RECENT"] = old_rc
        g["SIZE_MATCH"], cmp_mod.SIZE_MATCH = old_sm
        item_tokens.SIZE_IDENTITY = old32
        item_tokens.METHOD_IDENTITY = old33
        for n, v in zip(B_RULE_SWITCHES, old):
            g[n] = v
        cmp_mod.MUNI_REMOVAL_IDENTITY = old_e
        item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY = old_ab
        g["CLOSE_FIRST"], g["FALLBACK_CLOSE"], g["BLEND_THIN"] = old22
        g["TIER_FACTORS"] = old31
        g["SEMANTIC_SAME"] = old_ai


class GuardPath:
    """B80: the constants a letting dated D gets from one market's forward
    records (production B's): centring and the P80 divisor from the records
    dated strictly before D (>= FORWARD_MIN_PRIOR of them), the divisor at the
    guard's level as it stood when D opened -- forward_scores()' walk under
    production's rule, remembered per date.  at(D) -> (alpha, divisor,
    centring) or None.  (Round 11-16's GuardPath, unchanged.)"""

    def __init__(self, recs, gamma, guard=True):
        self.trip = sorted((r["date"], r["bid_part"], r["owner_fixed"],
                            r["actual_low"], r["project_key"]) for r in recs)
        self.dates = [t[0] for t in self.trip]
        self.gdates, self.galpha = [], []
        alpha, i, trip = GUARD_TARGET, 0, self.trip
        while i < len(trip):
            D = trip[i][0]
            j = i
            while j < len(trip) and trip[j][0] == D:
                j += 1
            self.gdates.append(D)
            self.galpha.append(alpha)
            if i >= FORWARD_MIN_PRIOR:
                prior = [(c, fx, w) for _, c, fx, w, _ in trip[:i]]
                lc = _centre(prior)
                rs = sorted((c * lc + fx) / w for c, fx, w in prior)
                a = alpha if guard else GUARD_TARGET
                p = rs[int(a * (len(rs) - 1))]
                errs = [(c * lc + fx) / w / p < 1.0
                        for _, c, fx, w, _ in trip[i:j]]
                if guard:
                    alpha = _guard_step(alpha, errs, gamma, GUARD_TARGET)
            i = j
        self.final_alpha, self.guard, self._memo = alpha, guard, {}

    def at(self, D):
        if D in self._memo:
            return self._memo[D]
        i = bisect.bisect_left(self.dates, D)
        out = None
        if i >= FORWARD_MIN_PRIOR:
            g = bisect.bisect_left(self.gdates, D)
            alpha = self.galpha[g] if g < len(self.gdates) else self.final_alpha
            a = alpha if self.guard else GUARD_TARGET
            prior = [(c, fx, w) for _, c, fx, w, _ in self.trip[:i]]
            lc = _centre(prior)
            rs = sorted((c * lc + fx) / w for c, fx, w in prior)
            out = (a, rs[int(a * (len(rs) - 1))], lc)
        self._memo[D] = out
        return out


def _f(v, default=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return x if x == x else default


def _read(path, **kw):
    p = os.path.join(CLEAN, path)
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


class Tables:
    """Everything the estimator reads, loaded once, with what is missing said
    out loud rather than silently defaulted."""

    def __init__(self):
        self.missing = []
        self.notes = []

        self.ref = {}
        for r in _read("price_reference.csv"):
            k = (r["item_family"], r["unit"], r.get("size_bucket") or "")
            self.ref[k] = r
        if not self.ref:
            self.missing.append("price_reference.csv")

        # The band-keyed reference, tried FIRST where it has support.  Measured
        # leave-one-letting-out on the 1,935 lettings both keys can price:
        # median |error| 32.6% -> 28.6% municipal, 50.1% -> 30.8% TxDOT, and on
        # TxDOT the bias goes 1.4231 -> 0.9742.  It is a fallback chain and not
        # a replacement because it costs coverage: municipal lettings that can
        # be fully priced drop from 121 to 88.
        # Token-keyed reference, tried before the band one.  Identity is a
        # word set with a Jaccard threshold, because 84.4% of municipal
        # descriptions appear in exactly one letting and an equality join
        # therefore finds nothing.  Measured leave-one-letting-out: municipal
        # 28.5% -> 23.9%, TxDOT 30.9% -> 24.5%.
        self.ref_tok = {}
        self.tok_inv = collections.defaultdict(
            lambda: collections.defaultdict(list))
        for r in _read("price_reference_tokens.csv"):
            t = frozenset((r.get("tok") or "").split())
            if not t:
                continue
            k = (t, r.get("unit") or "", r.get("qty_band") or "")
            self.ref_tok[k] = r
            for w in t:
                self.tok_inv[k[1]][w].append(k)
        if not self.ref_tok:
            self.notes.append(
                "price_reference_tokens.csv absent -- items will be priced "
                "from family medians, which measured 4.6 points worse on "
                "municipal work and 6.4 on TxDOT")

        self.ref_band = {}
        for r in _read("price_reference_band.csv"):
            k = (r["item_family"], r["unit"], r.get("size_bucket") or "",
                 r.get("qty_band") or "")
            self.ref_band[k] = r
        if not self.ref_band:
            self.notes.append(
                "price_reference_band.csv absent -- every item will be priced "
                "from the pooled family median and scaled by a band shape "
                "multiplier, which measured 4 to 19 points worse")

        self.shape = {}
        for r in _read("price_by_quantity_band_family.csv"):
            self.shape[(r["item_family"], r["unit"], r["qty_band"])] = r
        if not self.shape:
            self.missing.append("price_by_quantity_band_family.csv")

        # Escalation.  index_by_market.csv is preferred because the two markets
        # do not escalate alike -- statewide fell 12.5% in 2025->2026 while DFW
        # municipal fell 7.3% -- but its municipal arm has been missing the
        # recent years, so the fallback is explicit and reported, never silent.
        self.index = collections.defaultdict(dict)
        # index_by_market.csv carries a competition_scope column, written by
        # another script.  Reading it without filtering means two rows can
        # share a (market, to) key and the index becomes whichever one was
        # written last -- silently, and the two arms do not agree.  Prefer the
        # scope that matches the price pool, say which was taken, and never
        # overwrite a key.
        rows_ix = _read("index_by_market.csv")
        scopes = {(r.get("competition_scope") or "") for r in rows_ix}
        pick = next((w for w in ("competitive_only", "competitive", "all", "")
                     if w in scopes), None)
        if pick is None and scopes:
            pick = sorted(scopes)[0]
        self.index_scope = pick
        if len([w for w in scopes if w]) > 1:
            self.notes.append("index_by_market.csv has scopes %r; took %r"
                              % (sorted(scopes), pick))
        for r in rows_ix:
            if (r.get("competition_scope") or "") != pick:
                continue
            y = str(r.get("to") or "").strip()
            v = _f(r.get("index"))
            mk = r.get("market") or "?"
            if not (y and v):
                continue
            if y in self.index[mk] and abs(self.index[mk][y] - v) > 1e-9:
                self.notes.append(
                    "index_by_market.csv: duplicate (%s, %s) with different "
                    "values %.4f and %.4f -- kept the first, the file needs a "
                    "unique key" % (mk, y, self.index[mk][y], v))
                continue
            self.index[mk][y] = v
        for r in _read("price_time_index.csv"):
            y = str(r.get("to") or "").strip()
            v = _f(r.get("index"))
            if y and v:
                self.index["_default"][y] = v
        if not self.index:
            self.missing.append("price_time_index.csv / index_by_market.csv")

        self.disc = {}
        self.disc_muni = {}
        for name, into in (("competition_discount_pooled.csv", self.disc),
                           ("competition_discount_municipal.csv",
                            self.disc_muni)):
            for r in _read(name):
                n = _f(r.get("n_bidders"))
                v = _f(r.get("low_over_median"))
                if n and v:
                    into[int(n)] = {
                        "f": v, "p25": _f(r.get("p25")), "p75": _f(r.get("p75")),
                        "lettings": int(_f(r.get("lettings"), 0) or 0)}
            if not into:
                self.missing.append(name)
        # Round 30 (ELIGIBLE_FITS): the discount and the index refitted on
        # eligible lines only, as calibrate_forward(write=True) wrote them;
        # without the files the published tables stay, and the notes say so
        self.eligible_tables = []
        if "disc" in ELIGIBLE_FITS:
            rows_e = _read(DISC_ELIGIBLE_FILE)
            if rows_e:
                self.disc, self.disc_muni = {}, {}
                for r in rows_e:
                    into = (self.disc_muni if r.get("table") == "municipal"
                            else self.disc)
                    into[int(float(r["n_bidders"]))] = {
                        "f": float(r["f"]), "p25": _f(r.get("p25")),
                        "p75": _f(r.get("p75")),
                        "lettings": int(float(r.get("lettings") or 0))}
                self.eligible_tables.append("disc")
            else:
                self.notes.append("%s absent: the competition discount is "
                                  "the published whole-bid one" %
                                  DISC_ELIGIBLE_FILE)
        if "index" in ELIGIBLE_FITS:
            rows_e = _read(INDEX_ELIGIBLE_FILE)
            if rows_e:
                self.index = collections.defaultdict(dict)
                for r in rows_e:
                    self.index[r["arm"]][str(r["to"]).strip()] = float(
                        r["index"])
                self.eligible_tables.append("index")
            else:
                self.notes.append("%s absent: the escalation index is the "
                                  "published one" % INDEX_ELIGIBLE_FILE)

        self.borrow_sigma = {}
        for r in _read("qty_shape_borrow_sigma.csv"):
            d = _f(r.get("band_distance"))
            s = _f(r.get("sigma_log"))
            if d is not None and s is not None:
                self.borrow_sigma[int(d)] = s

        self.calib = {}
        for r in _read("estimator_calibration.csv"):
            self.calib[r["market"]] = r
        # The optional P70 trial leaves published P50/P80 fields untouched.
        trial = _read("estimator_p70_calibration.csv")
        if trial:
            with open(os.path.join(CLEAN, "estimator_calibration.csv"), "rb") as f:
                base_sha = hashlib.sha256(f.read()).hexdigest()
            for r in trial:
                c = self.calib.get(r.get("market"))
                p30 = _f(r.get("p30"))
                if (c is not None and r.get("base_calibration_sha256") == base_sha
                        and r.get("train_scope") == "public_external_only"
                        and p30 and math.isfinite(p30) and p30 > 0):
                    c["p30"] = p30
                    c["p70_calibration_n"] = r.get("n")
                else:
                    self.notes.append("P70 trial calibration is unavailable or does not match the base tables")

        # F1 / V2 / T1 for a NEW schedule: attach_v2f1f2() loads them
        self.size_cells = None
        self.comparables = None
        self.t1 = None
        self.D = None
        # MC for a NEW schedule: attach_v2f1f2() builds the municipal cells
        self.ref_tok_m = self.ref_band_m = self.ref_m = None

    def attach_v2f1f2(self):
        """F1's size cells and V2's comparables pools for pricing a NEW
        schedule on the published tables, fitted on the external price pool
        as it stands (size cells over every letting, like the published
        reference cells; a comparable must still be dated before the
        schedule's own bid date -- estimate()'s target["date"], else today).
        Reads master_panel.csv once."""
        sizes = [] if SIZE_FALLBACK else None
        pool = _reference_pool(sizes)
        avail = _letting_dates()
        if "refs" in ELIGIBLE_FITS:
            # round 30: every reference cell reads eligible history rows only
            # (the published price_reference*.csv keep every row); the three
            # tiers are rebuilt as ForwardTables reads them, at D = NEVER
            keep_ = [i for i, r in enumerate(pool)
                     if eligible_line(r[2], r[3], r[9])]
            pool_c = [pool[i] for i in keep_]
            sizes_c = [sizes[i] for i in keep_] if sizes is not None else None
            del keep_
            ce = _reference_cells(pool_c, None, avail)
            kinds_e = _forward_kinds(ce, avail)
            self.ref_tok = _FwdMap(kinds_e["tok"], NEVER)
            self.ref_band = _FwdMap(kinds_e["band"], NEVER)
            self.ref = _FwdMap(kinds_e["fam"], NEVER)
            self.tok_inv = ce["tok_inv"]
            self.eligible_tables.append("refs")
        else:
            pool_c, sizes_c = pool, sizes
        self.size_cells = (SizeCells(pool_c, sizes_c, avail)
                           if sizes_c is not None else None)
        self.tok_sz = None
        if SIZE_MATCH and sizes is not None:
            # SIZE_MATCH: the same size maps calibrate_forward builds, before
            # the comparables read them
            self.tok_sz, dsz_ = _sm_sizes(pool, sizes, pool_c, sizes_c)
            comparables.DESC_SIZE = dsz_
            comparables.SIZE_MATCH = SIZE_MATCH
        self.comparables = comparables_pools(pool, avail)
        # CITY_RECENT (agent cityrb): the municipal lettings, for its scope "muni"
        self.muni_lets = frozenset(r[1] for r in pool if r[0] == "municipal")
        # T1: the mobilization ratio from the pool; D1 records and model
        # totals from the last calibrate_forward(write=True)
        self.t1 = (T1State(pool, avail).load(os.path.join(CLEAN, T1_FILE))
                   if TXDOT_C4D1 else None)
        # MC: municipal-only cells over every letting, as the published
        # tables are (a cell counts with >= MUNI_CELLS_NMIN lettings)
        self.ref_tok_m = self.ref_band_m = self.ref_m = None
        if MUNI_CELLS:
            cm = _reference_cells([r for r in pool_c if r[0] == "municipal"])
            self.ref_tok_m = _MuniMap(cm["tok"], None, MUNI_CELLS_NMIN, "tok", {})
            self.ref_band_m = _MuniMap(cm["band"], None, MUNI_CELLS_NMIN,
                                       "band", {})
            self.ref_m = _MuniMap(cm["fam"], None, MUNI_CELLS_NMIN, "fam", {})
        # low confidence: the earlier low bidders' share per class (display only)
        self.lowconf = LowConfShare(pool, avail) if LOWCONF else None
        # round 31: the tier factors at today's data (calibrate_forward wrote them)
        self.tier_factors = None
        if TIER_FACTORS:
            tf_ = TierFactors().load(os.path.join(CLEAN, TIER_FILE))
            if tf_ is None:
                self.notes.append("%s absent: no tier factors (run "
                                  "calibrate_forward(write=True))" % TIER_FILE)
            self.tier_factors = tf_
        # rounds 22-24: the same item first reads every token cell's earlier
        # lettings (no date cut: the published token table has none either)
        self.tok_kind = self.tok_inv_all = None
        if CLOSE_FIRST or FALLBACK_CLOSE:
            cc = _reference_cells(pool_c)
            self.tok_kind = _FwdKind(cc["tok"], "tok", 2, avail)
            self.tok_inv_all = cc["tok_inv_all"]
            self.close_D = "9999-12-31"
        # SEMANTIC_SAME: every description cell's earlier lettings, read
        # like the same-item tier (no date cut)
        self.sem_kind = None
        if SEMANTIC_SAME:
            self.sem_kind = _FwdKind(_desc_cells(pool_c), "desc", 1, avail)
            self.sem_kind.muni = {r[1] for r in pool_c
                                  if r[0] == "municipal"}   # agent_sem2
            if SEMANTIC_TXDOT:                                  # agent semtx
                self.sem_kind.mkt = {r[1]: r[0] for r in pool_c}
            if not getattr(self, "close_D", None):
                self.close_D = "9999-12-31"
            if _sem_index() is None:
                self.notes.append("semantic description vectors absent (%s): "
                                  "no semantic tier" % ", ".join(
                                      os.path.basename(p) for p in _sem_files()))
        # P_L (round 13): the market levels over every letting (forward
        # reads still stop before the schedule's own bid date)
        self.market_level = (MarketLevel(_reference_cells(pool),
                                         {r[1]: r[0] for r in pool}, avail)
                             if MUNI_TXDOT_LEVEL else None)
        # agent citylevel: the municipal / TxDOT level over every letting (read at a date by AsOfSource)
        self.city_level = CityLevelRatio(pool_c, avail) if CITY_LEVEL else None
        # agent pipecurve: the pipe price curve over every letting (read at a date by AsOfSource / the pass)
        self.pipe_curve = (PipeCurve(pool_c, sizes_c, avail)
                           if (PIPE_CURVE and sizes_c is not None) else None)
        # agent sizecurve: the size curves over every letting (read at a date by AsOfSource / the pass)
        self.size_curve = SizeCurve(pool_c, avail) if SIZE_CURVE else None
        return self

    # -- the basis check, run rather than asserted in a comment -------------
    def assert_all_bids_basis(self):
        """price_reference must be built from all-bids rows only.  If a
        contract or winning price got into the pool, the discount below is
        applied to a number that already contains it."""
        seen = collections.Counter()
        p = os.path.join(CLEAN, "master_panel.csv")
        if not os.path.exists(p):
            self.notes.append("master_panel.csv absent; basis unverified")
            return None
        csv.field_size_limit(10 ** 8)
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("source_set") != "external":
                    continue
                if (r.get("is_engineer_estimate") or "").lower() in (
                        "true", "1", "yes"):
                    continue
                if r.get("competition_class") != "competitive":
                    continue
                if r.get("project_kind") != "construction":
                    continue
                if r.get("price_basis") == "uneven_proposal":
                    continue
                seen[r.get("price_basis") or ""] += 1
        bad = {k: v for k, v in seen.items() if k != "all_bids"}
        if bad:
            self.notes.append("PRICE BASIS CONTAMINATED: %r -- the discount "
                              "would be applied twice on those rows" % bad)
        return seen


def discount(tab, n_bidders, market):
    """f(n), with the table chosen by market and the choice reported."""
    table = tab.disc_muni if market == "municipal" and tab.disc_muni else tab.disc
    which = ("municipal" if table is tab.disc_muni else "pooled")
    if not table:
        return None
    if n_bidders is not None and n_bidders <= 1:
        # One bid is not a competition and there is no order statistic to
        # discount.  The municipal table has no 1-bidder row, so letting
        # MAX_BIN_DISTANCE reach the 2-bidder bin invented a 7.4% discount on
        # a sole bid.
        return {"f": 1.0, "p25": 1.0, "p75": 1.0, "bin": 1,
                "table": which, "lettings": 0, "extrapolated": False,
                "note": "single bid: no competition, no discount"}
    k = min(table, key=lambda x: abs(x - n_bidders))
    if abs(k - n_bidders) > MAX_BIN_DISTANCE:
        if not (CLAMP_ABOVE_TOP_BIN and n_bidders > max(table)):
            return None
        k = max(table)          # C: above the top bin -> the top bin
    row = table[k]
    return {"f": row["f"], "p25": row["p25"], "p75": row["p75"],
            "bin": k, "table": which, "lettings": row["lettings"],
            "extrapolated": k != n_bidders}


def _discount_at(tab, n, market, total, D):
    """The competition discount estimate() would use at n bidders on `tab`:
    T1's D1 value on TxDOT when its cell has enough records dated strictly
    before D, else f(n); None where f(n) has no bin."""
    d = discount(tab, n, market)
    if not d:
        return None
    t1 = getattr(tab, "t1", None) if (TXDOT_C4D1 and market == "txdot") \
        else None
    if t1 is not None and total and total > 0:
        fv = t1.d1(n, total, D)
        if fv is not None:
            return fv
    return d["f"]


def expected_discount(tab, counts, market, total, D):
    """Rule EF (agent nbid, 2026-11-29): E[f(N)], the geometric mean of the
    discount at each bidder count in `counts` -- the counts of the earlier
    lettings (dated before D) in the schedule's bidder-count history cell,
    rule N1's own cell -- for a schedule of `market` bid on D whose
    pre-discount model total is `total` (estimate()'s "market_total").
    `tab` is the tables the schedule is priced on (the published Tables, or
    AsOfSource.tables(D) for a past bid date), so the discount and TxDOT's
    D1 records are the ones that request reads.  Pass it to estimate() as
    discount_f when the user gave no bidder count.  None when no count has a
    discount."""
    fs = [_discount_at(tab, c, market, total, D) for c in counts]
    fs = [x for x in fs if x and x > 0]
    if not fs:
        return None
    return math.exp(sum(math.log(x) for x in fs) / len(fs))


def market_index_key(tab, market):
    """Which arm of index_by_market.csv belongs to this market.

    Not a hardcoded "Municipal": the market labels in that file are written by
    another script, and if a label changes, a hardcoded lookup misses silently
    and the estimator borrows the statewide escalation for municipal work.  The
    two are not interchangeable -- statewide fell 12.5% in 2025->2026 while DFW
    municipal fell 7.3% -- so the match is made on the labels actually present
    and a miss is reported rather than absorbed.
    """
    want = "municipal" if market == "municipal" else "txdot"
    for k in tab.index:
        if k.startswith("_"):
            continue
        if k.strip().lower() == want:
            return k
    return None


def _index_at(d, year):
    """The index at a possibly FRACTIONAL year.

    vintage_year is dollar-weighted, so 516 of 761 price_reference rows (67.8%)
    carry a fraction -- 2023.82 means the dollars behind that price sit four
    fifths of the way through 2023.  Truncating it to "2023" escalated every
    such price from the start of its vintage year and so billed it an extra
    fraction of a year of index movement: median +4.06% per row, worst +24.97%,
    and on the full-path back-test over 2,034 real lettings the median
    est/actual sat at 1.1766 instead of 1.1001 and the median error at 35.2%
    instead of 33.4%.  Interpolated geometrically, because an index compounds.
    """
    try:
        # Rounded first: pandas writes a cell whose dollars all sit in 2021
        # as 2020.9999999999998, which floors to 2020 -- and on an arm with
        # no 2020 entry (Municipal) that silently switches the escalation to
        # the _default index.
        y = round(float(year), 6)
    except (TypeError, ValueError):
        return None
    lo = int(math.floor(y))
    frac = y - lo
    a = d.get(str(lo))
    if a is None or a <= 0:
        return None
    if frac <= 1e-9:
        return a
    b = d.get(str(lo + 1))
    if b is None or b <= 0:
        # No next year to interpolate into: use the floor and let the caller
        # see the shortfall rather than inventing a rate.
        return a
    return a * (b / a) ** frac


def _carry_to(d, to_year):
    """The arm `d` with its last level carried FLAT to `to_year` when the
    index stops before that year, plus the last year it really has (None
    when nothing was carried).

    Without this, a year the index has no row for got NO escalation at all:
    every item was priced at its vintage and years of index movement
    silently dropped out.  Replayed forward -- each letting priced only from
    lettings dated before it -- that hit the first TxDOT lettings of every
    January (P50 at 0.68 of the low bid), and it would hit EVERY letting
    priced to 2027 until the index has a 2027 row.  Flat, because a level
    nobody has measured yet is not a trend anybody can defend.  Every arm is
    carried, so municipal work stays on the municipal arm instead of jumping
    to _default the day a statewide letting opens the new year.  Measured
    forward on the 2024-26 lettings: TxDOT P80 misses 21.8% -> 21.4%,
    municipal unchanged (22.4%).

    NARROW since 2026-11-19 (see escalation): it is applied only when NO arm
    of the index has to_year at all.
    """
    try:
        y = int(math.floor(round(float(to_year), 6)))
    except (TypeError, ValueError):
        return d, None
    yrs = [int(k) for k in d if str(k).isdigit()]
    if not yrs or max(yrs) >= y:
        return d, None
    last = max(yrs)
    out = dict(d)
    for yy in range(last + 1, y + 1):
        out[str(yy)] = d[str(last)]
    return out, last


def _carry_note(esc, to_year):
    return ("index carried flat from %s to %s: the %s arm has no later row"
            % (esc["carried_from"], to_year, esc["basis"]))


def _any_arm_has_year(index, to_year):
    try:
        y = str(int(math.floor(round(float(to_year), 6))))
    except (TypeError, ValueError):
        return False
    return any(isinstance(d, dict) and y in d for d in (index or {}).values())


def escalation(tab, from_year, to_year, market):
    """index(to) / index(from), market-specific where the market has it.

    from_year may be fractional; to_year is the calendar year being priced.

    Carrying a year the index lacks (_carry_to) is NARROW: only when no arm of
    the index has to_year at all -- e.g. every letting priced to 2027 before
    the index has a 2027 row, which otherwise got no escalation whatsoever.
    When any arm has the year, the arms are used as they are (the market arm
    if it has the year, else _default), exactly as before the carry existed.
    Why narrow (forward-floor verification, 2026-11-19): carrying every arm
    that stops early, which the pre-registered remedy did, cost 4.0 points of
    in-band share against the guard alone on the same 2024-26 municipal
    lettings (90% CI -8.0 to -0.8) without improving the floor; on those
    lettings the narrow carry changes only one letting and scores exactly as
    the guard alone (19.2% under, 8.8% in band), and it changes the same 12
    TxDOT lettings as the full carry.  It was proposed AFTER seeing those
    results, so it is registered for an out-of-sample check on lettings from
    2027-01 on (reports/forward_floor_integration.md).  The result says when
    it carried, in `carried_from`.
    """
    if from_year in (None, "") or not to_year:
        return None
    key = market_index_key(tab, market)
    carry = not _any_arm_has_year(tab.index, to_year)
    tried = []
    for src in ([key] if key else []) + ["_default"]:
        if carry:
            d, carried = _carry_to(tab.index.get(src) or {}, to_year)
        else:
            d, carried = tab.index.get(src) or {}, None
        a = _index_at(d, from_year)
        b = _index_at(d, to_year)
        if a and b and a > 0:
            return {"factor": b / a, "basis": src, "borrowed": src != key,
                    "market_arm_found": key is not None,
                    "from_year": from_year, "carried_from": carried}
        tried.append(src)
    return {"factor": None, "basis": None, "borrowed": None,
            "market_arm_found": key is not None, "tried": tried,
            "available_markets": sorted(k for k in tab.index
                                        if not k.startswith("_"))}


def _blend_thin(cf, tab, family, unit, quantity, size_bucket, to_year, market,
                description, size_in):
    """Round 29 (BLEND_THIN): blend a thin close price (cf, in place) with the
    price the tiers give the line with the close rules off."""
    n = cf["out"].get("n_projects") or 0
    if n >= BLEND_THIN.get("n_thin", 5):
        return
    mks = BLEND_THIN.get("markets")
    if mks and (market or "").strip().lower() not in mks:
        return
    g = globals()
    old = (g["CLOSE_FIRST"], g["FALLBACK_CLOSE"], g["BLEND_THIN"],
           g["SEMANTIC_SAME"])
    g["CLOSE_FIRST"] = g["FALLBACK_CLOSE"] = g["BLEND_THIN"] = None
    g["SEMANTIC_SAME"] = None                  # SEMANTIC_SAME: classic stays production's
    try:
        cls = item_market_price(tab, family, unit, quantity, size_bucket,
                                to_year, market, description, size_in)
    finally:
        (g["CLOSE_FIRST"], g["FALLBACK_CLOSE"], g["BLEND_THIN"],
         g["SEMANTIC_SAME"]) = old
    pc = cls.get("price")
    p0 = cf["out"].get("price")
    if not pc or pc <= 0 or not p0 or p0 <= 0:
        return
    k = BLEND_THIN.get("k", 1.0)
    w = n / (n + k)
    cf["out"]["price"] = math.exp(w * math.log(p0) + (1 - w) * math.log(pc))
    cf["out"]["blend"] = {"w_close": w, "close_price": p0, "classic_price": pc,
                           "classic_key": cls.get("price_key"),
                           "classic_n": cls.get("n_projects")}
    if cls.get("city_level") is not None:        # agent citylevel
        cf["out"]["blend"]["classic_cl"] = cls["city_level"]
    cf["why"] += "; blended with the %s price (weight %.2f)" % (
        cls.get("price_key"), 1 - w)


def _sm_cfg(family, market, size_in):
    """SIZE_MATCH's settings when they apply to this line, else None."""
    cf = SIZE_MATCH
    if not cf or not size_in or size_in <= 0:
        return None
    if (market or "").strip().lower() not in cf.get("markets", ("municipal",)):
        return None
    fams = cf.get("families")
    if fams is not None and _base_family(family or "") not in fams:
        return None
    return cf


def _sm_class(s_t, s_o, tol):
    """0: the same or an unknown size; 1: another size."""
    if not s_o or s_o <= 0:
        return 0
    return 0 if abs(math.log(s_o / s_t)) <= tol else 1


def _sm_k(tab, family, unit, description):
    """SIZE_MATCH's exponent: F1's forward size slope of the line's family + unit at the tables' date."""
    si = getattr(tab, "size_cells", None)
    if si is None:
        return 1.0 if _base_family(family or "") in SIZE_K_ONE else 0.0
    return si.k_at(family_key(family, description), unit, getattr(tab, "D", None))[0]


def _sm_line(tab, family, unit, description, market, size_in):
    """(settings, line size, exponent) for a line SIZE_MATCH applies to, else None."""
    cf = _sm_cfg(family, market, size_in)
    if cf is None:
        return None
    return (cf, size_in, _sm_k(tab, family, unit, description))


def _sm_obs(tab, sm, lst, mn):
    """SIZE_MATCH in the close tiers.  lst = [(j, cell, obs)] -> (kept, scaled, n_other): kept = each cell's
    same- or unknown-size observations (cells keeping >= mn lettings), scaled = every observation with its size
    factor appended (1 for the same or an unknown size)."""
    cf, s_t, kx = sm
    tsz = getattr(tab, "tok_sz", None) or {}
    tol = cf.get("tol", 0.01)
    kept, scaled, nd = [], [], 0
    for j, k, obs in lst:
        by = tsz.get(k) or {}
        ko, so = [], []
        for o in obs:
            s_o = by.get(o[1])
            if _sm_class(s_t, s_o, tol):
                nd += 1
                so.append(o + ((s_t / s_o) ** kx,))
            else:
                ko.append(o + (1.0,))
                so.append(o + (1.0,))
        if ko and len({o[1] for o in ko}) >= mn:
            kept.append((j, k, ko))
        scaled.append((j, k, so))
    return kept, scaled, nd


def _sm_cell_size(tab, k):
    """A word-match cell's size: the median of its lettings' sizes, lettings before the tables' date D."""
    by = (getattr(tab, "tok_sz", None) or {}).get(k)
    if not by:
        return None
    kind, D = getattr(tab, "tok_kind", None), getattr(tab, "D", None)
    if kind is None or D is None:
        ss = [s for s in by.values() if s]
    else:
        av = kind.av
        ss = [s for pk, s in by.items() if s and av.get(pk, NEVER) < D]
    return statistics.median(ss) if ss else None


def _sm_hits(tab, sm, hits, hk):
    """SIZE_MATCH in the word-match tier: hits [(j, price, row)] of cells hk -> the hits to use."""
    cf, s_t, kx = sm
    tol = cf.get("tol", 0.01)
    cls = []
    for h, k in zip(hits, hk):
        s_c = _sm_cell_size(tab, k)
        cls.append((_sm_class(s_t, s_c, tol), s_c))
    if not any(c for c, _ in cls):
        return hits, 0
    keep = [h for h, (c, _) in zip(hits, cls) if not c]
    if cf.get("mode") == "refuse" or keep:
        return keep, 1
    return [(h[0], h[1] * (s_t / s_c) ** kx, h[2]) for h, (c, s_c) in zip(hits, cls)], 2


def _sm_bucket(tab, sm, out, p, fk, unit, bucket):
    """SIZE_MATCH "bucket": a band or family cell's price x (line size / the cell's median size) ** k."""
    cf, s_t, kx = sm
    si = getattr(tab, "size_cells", None)
    if not cf.get("bucket") or si is None or not bucket or not kx:
        return p
    s_c = si.size_ref((fk, unit, bucket), getattr(tab, "D", None))
    if not s_c or s_c <= 0 or not _sm_class(s_t, s_c, cf.get("tol", 0.01)):
        return p
    fct = (s_t / s_c) ** kx
    out["size_match"] = {"bucket_size": s_c, "k": kx, "factor": fct}
    out["why"].append("size %g against the cell's median %g: x (%g/%g)^%.3f" % (s_t, s_c, s_t, s_c, kx))
    return p * fct


def _rc_months_back(D, m):
    """CLOSE_RECENT: the ISO date m months before the ISO date D (day clipped to the month; round 21's)."""
    y, mo, dd = int(D[:4]), int(D[5:7]), int(D[8:10])
    mo -= m
    while mo <= 0:
        mo += 12
        y -= 1
    last = (29 if (y % 4 == 0 and (y % 100 or y % 400 == 0)) else 28) \
        if mo == 2 else 30 if mo in (4, 6, 9, 11) else 31
    return "%04d-%02d-%02d" % (y, mo, min(dd, last))


def _close_recent(sel, D, market, qb0):
    """CLOSE_RECENT (agent txdot): sel [(j, cell, obs)] of CLOSE_FIRST's same-band cells -> (the cells' obs in
    the first window holding >= min_n lettings, months, lettings), or None (all history)."""
    cf = CLOSE_RECENT
    if (market or "").strip().lower() not in cf.get("markets", ("txdot",)):
        return None
    if qb0 in cf.get("skip_bands", ()):
        return None
    if not D or len(D) < 10:
        return None
    mn = cf.get("min_n", 2)
    for m in cf.get("wins", (12, 24, 36)):
        lo = _rc_months_back(D, m)
        # RB1 fix (batch 4, agent integrator): the window is [lo, D), as CITY_RECENT's (o[0] < D)
        lets = {o[1] for _, _, obs in sel for o in obs if lo <= o[0] < D}
        if len(lets) >= mn:
            kept = []
            for j, k, obs in sel:
                ob = [o for o in obs if lo <= o[0] < D]
                if ob:
                    kept.append((j, k, ob))
            return kept, m, len(lets)
    return None


def _city_recent(tab, sel, D, qb0):
    """CITY_RECENT (agent cityrb): sel [(j, cell, obs)] of CLOSE_FIRST's same-band cells -> (the cells' obs
    in the first window [D - m months, D) holding >= min_n lettings, months, lettings), or None (all
    history).  Scope "muni": only municipal lettings (tab.muni_lets) count and stay in the window."""
    cf = CITY_RECENT
    if qb0 in cf.get("skip_bands", ()):
        return None
    if not D or len(D) < 10:
        return None
    muni = None
    if cf.get("scope") == "muni":
        muni = getattr(tab, "muni_lets", None)
        if not muni:
            return None
    mn = cf.get("min_n", 1)
    for m in cf.get("wins", (12, 24, 36)):
        lo = _rc_months_back(D, m)
        kept, lets = [], set()
        for j, k, obs in sel:
            ob = [o for o in obs if lo <= o[0] < D and (muni is None or o[1] in muni)]
            if ob:
                kept.append((j, k, ob))
                lets.update(o[1] for o in ob)
        if len(lets) >= mn:
            return kept, m, len(lets)
    return None


def _bw_cfg(market, tag):
    """BAND_WINDOW's settings for this market and tier (tag), else None."""
    cf = BAND_WINDOW
    if not cf:
        return None
    if (market or "").strip().lower() not in cf.get("markets", ("municipal", "txdot")):
        return None
    if tag not in cf.get("tags", ("token_close", "token_near")):
        return None
    return cf


def _bw_select(tab, cf, same, other, quantity, qb0, market):
    """BAND_WINDOW (agent band): the same-item references centred on the line's quantity -> (sel, note), or None
    (the band rule as now).  sel [(j, cell, obs)]: an observation kept from ANOTHER band carries the other-band
    factor min(2, max(0.5, (q / q_ref) ** beta)) multiplied into its size-factor slot o[5] (so the price loop
    applies it once); in mode "weight" o[6] is its weight 1 - |ln(q / q_ref)| / ln F."""
    mode = cf.get("mode", "union")
    F = float(cf.get("F", 5 ** 0.5))
    if not quantity or quantity <= 0 or F <= 1.0:
        return None
    if mode == "union" and not same:
        return None
    lnF = math.log(F)
    lim = lnF + 1e-12
    beta = None
    out, n_own, n_oth = [], 0, 0
    if mode == "union":
        out = list(same)                  # the own band: every observation, as now
        n_own = sum(len(obs) for _, _, obs in same)
        src = other
    else:
        src = list(same) + list(other)
    for j, k, obs in src:
        own = (k[2] == qb0)
        ob = []
        for o in obs:
            q_ = o[3]
            if q_ is None or q_ <= 0:
                continue
            dq = abs(math.log(quantity / q_))
            if dq > lim:
                continue
            if mode == "weight":
                w_ = 1.0 - dq / lnF
                if w_ <= 1e-9:
                    continue
            if own and mode != "weight":
                ob.append(o)
                continue
            f_ = o[5] if len(o) > 5 else 1.0
            if not own:
                if beta is None:
                    beta = _close_beta(tab, market)
                f_ *= _qs_f(quantity, q_, beta, tab, market, "bw")   # agent qslope (else 0.5..2)
            ob.append(tuple(o[:5]) + (f_, w_) if mode == "weight" else tuple(o[:5]) + (f_,))
        if ob:
            out.append((j, k, ob))
            if own:
                n_own += len(ob)
            else:
                n_oth += len(ob)
    if not n_oth and mode == "union":
        return None                       # nothing across the edge within reach: exactly as now
    if not out:
        return None
    return out, {"mode": mode, "F": F, "own_obs": n_own, "other_obs": n_oth, "beta": beta, "band": qb0}


def _bw_median(vals, sel, note):
    """BAND_WINDOW: the median of vals (built from sel's observations in order, skipping non-positive prices); in
    mode "weight" the weighted median with the observations' weights o[6] (equal weights = statistics.median)."""
    if note is None or note.get("mode") != "weight":
        return statistics.median(vals)
    ws = [(o[6] if len(o) > 6 else 1.0) for _, _, obs in sel for o in obs if o[2] and o[2] > 0]
    assert len(ws) == len(vals), (len(ws), len(vals))
    pr = sorted(zip(vals, ws))
    W = math.fsum(ws)
    acc, half, eps = 0.0, W / 2.0, 1e-12 * W
    for i, (v, w) in enumerate(pr):
        acc += w
        if acc >= half - eps:
            if abs(acc - half) <= eps and i + 1 < len(pr):
                return (v + pr[i + 1][0]) / 2.0
            return v
    return pr[-1][0]


_QS_BM = {}   # agent qslope addendum 1: market -> (QSLOPE, its settings for that market)


def _qs_cfg(market):
    """agent qslope: QSLOPE's settings for this market (with its "by_market" overrides), else None."""
    cf = QSLOPE
    if not cf:
        return None
    mk = (market or "").strip().lower()
    if mk not in cf.get("markets", ("municipal", "txdot")):
        return None
    bm = cf.get("by_market")
    if bm and mk in bm:                         # addendum 1
        c_ = _QS_BM.get(mk)
        if c_ is None or c_[0] is not cf:
            c_ = _QS_BM[mk] = (cf, dict(cf, **bm[mk]))
        return c_[1]
    return cf


def _qs_points(p):
    """agent qslope: the pool's slope points (BetaGamma.bq: one per winner line), reduced to one per item and letting
    (the medians of ln q and ln u, as BetaGamma.at does), sorted by date, and each item's family."""
    pts = p.__dict__.get("_qs_pts")
    if pts is None:
        by = collections.defaultdict(list)
        for d, iid, pk, lq, lu in p.bg.bq:
            by[(d, iid, pk)].append((lq, lu))
        pts = sorted((d, iid, pk, statistics.median(x for x, _ in v), statistics.median(y for _, y in v))
                     for (d, iid, pk), v in by.items())
        cnt = collections.defaultdict(collections.Counter)
        for Lr in p.ctx.L:
            for ln in Lr["lines"]:
                if ln["iid"] >= 0:
                    cnt[ln["iid"]][ln.get("fam") or ""] += 1
        p._qs_fam = {iid: c.most_common(1)[0][0] for iid, c in cnt.items()}
        p._qs_pts = pts
        p._qs_dates = [t[0] for t in pts]
        p._qs_memo = {}
    return pts


def _qs_fit(p, cut, min_items):
    """agent qslope: the within-item slope of ln u on ln q by family at a cut (the lettings dated before it) ->
    {"m": b_m (BetaGamma's raw market slope), fam: (b_f, se_f, items), "_tau2": the DerSimonian-Laird
    between-family variance}; memoised per pool and cut."""
    pts = _qs_points(p)
    k = bisect.bisect_left(p._qs_dates, cut)
    key = (k, min_items)
    if key in p._qs_memo:
        return p._qs_memo[key]
    acc = {}
    for d, iid, pk, x, y in pts[:k]:
        a = acc.get(iid)
        if a is None:
            a = acc[iid] = [0, 0.0, 0.0, 0.0, 0.0, 0.0]
        a[0] += 1
        a[1] += x
        a[2] += y
        a[3] += x * x
        a[4] += x * y
        a[5] += y * y
    fam = p._qs_fam
    fs = {}
    for iid in sorted(acc):
        n, sx, sy, sxx, sxy, syy = acc[iid]
        if n < 2:
            continue
        f = fs.setdefault(fam.get(iid, ""), [0.0, 0.0, 0.0, 0, 0])
        f[0] += sxy - sx * sy / n
        f[1] += sxx - sx * sx / n
        f[2] += syy - sy * sy / n
        f[3] += n
        f[4] += 1
    bg = p.bg.at(cut)
    res = {"m": bg[2] if bg[2] is not None else 0.0}
    est = []
    for f in sorted(fs):
        sxy, sxx, syy, n, ni = fs[f]
        if not f or ni < min_items or sxx <= 1e-12:
            continue
        b = sxy / sxx
        s2 = max(0.0, syy - b * sxy) / max(1, n - ni - 1)
        se = math.sqrt(s2 / sxx)
        if se <= 0:
            continue
        res[f] = (b, se, ni)
        est.append((b, se))
    tau2 = 0.0
    if len(est) >= 2:
        w = [1.0 / se ** 2 for _, se in est]
        W = math.fsum(w)
        bw = math.fsum(wi * b for wi, (b, _) in zip(w, est)) / W
        Q = math.fsum(wi * (b - bw) ** 2 for wi, (b, _) in zip(w, est))
        den = W - math.fsum(wi * wi for wi in w) / W
        tau2 = max(0.0, (Q - (len(est) - 1)) / den) if den > 0 else 0.0
    res["_tau2"] = tau2
    p._qs_memo[key] = res
    return res


def _qs_line(tab, market):
    """agent qslope: (beta, wide clip or None, paths, note) for the line being priced (its family: _QS_LINE), or None
    (QSLOPE off for this market, or no comparables pool: production's beta and clip)."""
    cf = _qs_cfg(market)
    if cf is None:
        return None
    pools = getattr(tab, "comparables", None) or {}
    p = pools.get(market) if hasattr(pools, "get") else None
    if p is None:
        return None
    D = getattr(tab, "D", None) or "9999-12-31"
    cut = min(D, comparables.DEV_END) if cf.get("cut", "dev") == "dev" else D
    fam = _QS_LINE.get("family") or ""
    mi = int(cf.get("min_items", 5))
    fit = _qs_fit(p, cut, mi)
    b_m = fit["m"]
    beta, se, src = b_m, None, "market"
    if cf.get("family") and fam in fit:
        b_f, se, ni = fit[fam]
        t2 = fit["_tau2"]
        if t2 > 0:
            beta = (b_f / se ** 2 + b_m / t2) / (1.0 / se ** 2 + 1.0 / t2)
            src = "family"
    beta = min(0.0, max(-0.5, beta))
    wd = cf.get("wide")
    wide = None
    if wd and src == "family" and se is not None and se <= float(wd.get("se", 0.0)):
        wide = (float(wd["clip"][0]), float(wd["clip"][1]))
    paths = tuple(wd.get("paths", ("close", "bw"))) if wide else ()
    note = {"beta": beta, "family": fam if src == "family" else None, "cut": cut,
            "se": se, "clip": list(wide) if wide else [0.5, 2.0], "clip_paths": list(paths)}
    return beta, wide, paths, note


def _qs_f(quantity, q, beta, tab=None, market=None, path="close"):
    """The quantity factor clip((quantity / q) ** beta, lo, hi): production's 0.5..2, or the wider clip QSLOPE gives
    this line's well-supported family slope on this path (agent qslope)."""
    if QSLOPE:
        l_ = _qs_line(tab, market)
        if l_ is not None and l_[1] is not None and path in l_[2]:
            return min(l_[1][1], max(l_[1][0], (quantity / q) ** beta))
    return min(2.0, max(0.5, (quantity / q) ** beta))


def _close_beta(tab, market):
    """Rounds 22-24: the comparables' within-item quantity slope for a market."""
    pools = getattr(tab, "comparables", None) or {}
    p = pools.get(market) if hasattr(pools, "get") else None
    if p is None:
        return -0.18
    qs_ = _qs_line(tab, market) if QSLOPE else None     # agent qslope
    if qs_ is not None:
        return qs_[0]
    cut = min(getattr(tab, "D", None) or "9999-12-31", comparables.DEV_END)
    return p.bg.at(cut)[0]


def _close_first(tab, t, unit, qb0, quantity, to_year, market, cfg=None,
                 tag="token_close", label="same item", sm=None, bid_date=None):
    """Rounds 22-24 (CLOSE_FIRST, FALLBACK_CLOSE): {out, why} pricing a line from
    the same (or a similar) item's earlier lettings, or None (the tiers).
    Forward tables cut at their date D; published tables at close_D (none)."""
    kind = getattr(tab, "tok_kind", None)
    inv = getattr(tab, "tok_inv_all", None)
    D = getattr(tab, "D", None) or getattr(tab, "close_D", None)
    if kind is None or inv is None or not D or not to_year:
        return None
    cf = cfg or CLOSE_FIRST
    jmin, mn = cf.get("jmin", 0.8), cf.get("min_cell_n", 2)
    cand = set()
    for w in t:
        for k in inv.get(unit, {}).get(w, ()):
            cand.add(k)
    same, other = [], []
    for k in sorted(cand, key=lambda k: (k[2], sorted(k[0]))):
        j = item_tokens.similar(t, k[0])
        if j < jmin or j <= 0:
            continue
        obs = kind.obs(k, D)
        if len({o[1] for o in obs}) < mn:
            continue
        (same if k[2] == qb0 else other).append((j, k, obs))
    sm_note = None
    if sm is not None:                          # agent size: SIZE_MATCH
        ks_, ss_, n1_ = _sm_obs(tab, sm, same, mn)
        ko_, so_, n2_ = _sm_obs(tab, sm, other, mn)
        if n1_ + n2_:
            if sm[0].get("mode") == "refuse" or ks_ or (ko_ and cf.get("other_bands")):
                same, other = ks_, ko_
                sm_note = {"other_size_obs": n1_ + n2_, "rule": "dropped"}
            else:
                same, other = ss_, so_
                sm_note = {"other_size_obs": n1_ + n2_, "rule": "scaled", "k": sm[2]}
    sel, qadj = same, False
    if not sel and cf.get("other_bands"):
        sel, qadj = other, True
    if not sel:
        return None
    tt_ob = None
    if qadj and _tt_cfg(market, "ob_near"):       # agent txtail: the nearest quantities
        sel, nk_, na_ = _tt_ob_near(sel, quantity, float(TXTAIL["ob_near"]))
        tt_ob = {"factor": float(TXTAIL["ob_near"]), "kept": nk_, "of": na_}
        if not sel:
            return None
    bw_note = None
    bw_cf = _bw_cfg(market, tag) if BAND_WINDOW else None
    if bw_cf is not None:                       # agent band: BAND_WINDOW
        bw_ = _bw_select(tab, bw_cf, same, other, quantity, qb0, market)
        if bw_ is not None:
            sel, bw_note = bw_
            qadj = False                        # each other-band observation carries its own factor (o[5])
    rcn = None
    rc_all = sel
    if CLOSE_RECENT and not qadj and tag == "token_close":     # agent txdot: CLOSE_RECENT
        # RB1 fix (batch 4, agent integrator; agent cityrb's REPORT 7a): the window ends at the tables' date
        # (back-test, as-of), else at the schedule's bid date (the PUBLISHED tables: their close_D 9999-12-31
        # left every window empty, so a new TxDOT schedule never got RB1), else at close_D (no bid date)
        rcn = _close_recent(sel, getattr(tab, "D", None) or (str(bid_date)[:10] if bid_date else D), market, qb0)
        if rcn is not None:
            sel = rcn[0]
    crc = None
    if CITY_RECENT and rcn is None and not qadj and tag == "token_close" \
            and (market or "").strip().lower() == "municipal":   # agent cityrb: CITY_RECENT
        # the window ends at the tables' date (back-test, as-of), else at the schedule's bid date
        D_cr = getattr(tab, "D", None) or (str(bid_date)[:10] if bid_date else None)
        rcn = _city_recent(tab, sel, D_cr, qb0)
        if rcn is not None:
            sel, crc = rcn[0], CITY_RECENT
    beta = _close_beta(tab, market) if qadj else 0.0
    tt_top = (not qadj and qb0 == qty_shape.BAND_LABELS[-1]
              and _tt_cfg(market, "top_qadj") is not None)   # agent txtail: the open top band
    if tt_top:
        beta = _close_beta(tab, market)
    vals, ys, lets = [], [], set()
    jm = min(j for j, _, _ in sel)
    for j, k, obs in sel:
        for o_ in obs:
            dt, pk, pr, q, yr = o_[:5]
            if not pr or pr <= 0:
                continue
            esc = escalation(tab, yr, to_year, market) if yr else None
            f = (esc or {}).get("factor") or 1.0
            if len(o_) > 5:                     # agent size: the size factor
                f *= o_[5]
            if (qadj or tt_top) and q and q > 0 and quantity and quantity > 0:
                f *= _qs_f(quantity, q, beta, tab, market, "close")   # agent qslope (else 0.5..2)
            vals.append(pr * f)
            lets.add(pk)
            if yr:
                ys.append(yr)
    if not vals:
        return None
    n = len(lets)
    p_med = _bw_median(vals, sel, bw_note)       # agent band: statistics.median unless "weight"
    p_blend = None
    rc_cf = crc if crc is not None else CLOSE_RECENT       # agent cityrb: a city line's own settings
    if rcn is not None and rc_cf.get("w") is not None:   # agent txdot: with all history
        va = []
        for j_, k_, obs_ in rc_all:
            for o_ in obs_:
                pr_, yr_ = o_[2], o_[4]
                if not pr_ or pr_ <= 0:
                    continue
                esc_ = escalation(tab, yr_, to_year, market) if yr_ else None
                f_ = (esc_ or {}).get("factor") or 1.0
                if len(o_) > 5:                 # agent size: the size factor
                    f_ *= o_[5]
                va.append(pr_ * f_)
        if va:
            w_ = float(rc_cf["w"])
            p_all = _bw_median(va, rc_all, bw_note)   # agent band: statistics.median unless "weight"
            p_blend = {"window_price": p_med, "all_price": p_all, "w": w_,
                       # the page reproduces the all-history price from these
                       "all_cells": [[sorted(k_[0]), k_[1], k_[2]]
                                     for _, k_, _ in rc_all],
                       "all_lets": sorted({o_[1] for _, _, ob_ in rc_all
                                           for o_ in ob_})}
            p_med = math.exp(w_ * math.log(p_med) + (1.0 - w_) * math.log(p_all))
    if crc is not None and crc.get("n") == "all":      # agent cityrb: the all-history count
        n = len({o_[1] for _, _, ob_ in rc_all for o_ in ob_ if o_[2] and o_[2] > 0})
    if sm_note is not None:
        cf_sm = {"size_match": sm_note}
    else:
        cf_sm = {}
    if tt_ob is not None:                       # agent txtail
        cf_sm["ob_near"] = tt_ob
    if tt_top:                                  # agent txtail: the open top band
        cf_sm["top_qadj"] = True
    if bw_note is not None:                     # agent band: BAND_WINDOW
        cf_sm["band_window"] = bw_note
    if QSLOPE and (qadj or tt_top or (bw_note is not None and bw_note.get("other_obs"))):   # agent qslope
        qn_ = _qs_line(tab, market)
        if qn_ is not None:
            cf_sm["qslope"] = qn_[3]
    if rcn is not None:                         # agent txdot: CLOSE_RECENT
        cf_sm["close_recent"] = {"months": rcn[1], "lettings": rcn[2]}
        if crc is not None:                     # agent cityrb: the city's rule
            cf_sm["close_recent"].update(rule="city", scope=crc.get("scope"))
        if p_blend is not None:
            cf_sm["close_recent"].update(p_blend)
    return {"out": dict({"price_key": (tag + "_other_band" if (qadj or (bw_note is not None and not bw_note["own_obs"])) else tag),
                    "price": p_med, "n_projects": n,
                    "usable": ("yes" if n >= 5 else "thin" if n >= 3
                               else "no"),
                    "token_match_jaccard": round(jm, 4),
                    "token_candidates": len(sel), "qty_band": qb0,
                    "vintage_year": (sum(ys) / len(ys)) if ys else None,
                    "close_jmin": jmin, "close_beta": beta if (qadj or tt_top) else None,
                    "close_cells": [[sorted(k[0]), k[1], k[2]]
                                    for _, k, _ in sel],
                    "close_lets": sorted(lets)}, **cf_sm),
            "why": (label + " (Jaccard >= %.2f): %d earlier letting(s)%s, "
                    "each escalated from its own year"
                    % (jmin, n, " in other quantity bands, quantity-adjusted"
                       if qadj else ""))
                   + ("; references centred on the quantity (%s, within x%.2f): %d of this band, %d of other bands (quantity-adjusted)" % (bw_note["mode"], bw_note["F"], bw_note["own_obs"], bw_note["other_obs"])
                      if bw_note is not None else "")}


_SEM = {}


def _sem_files():
    cfg = SEMANTIC_SAME
    return tuple(p if os.path.isabs(p) else os.path.join(CLEAN, p)
                 for p in (cfg["emb"], cfg["index"]))


def _sem_index():
    """SEMANTIC_SAME: the description vectors and their index, loaded once
    per file pair (None when either file is missing: the tier is off);
    per-unit matrices and guards memoised."""
    key = _sem_files()
    if key in _SEM:
        return _SEM[key]
    if not (os.path.exists(key[0]) and os.path.exists(key[1])):
        _SEM[key] = None
        return None
    import json as _json
    import numpy as _np
    with open(key[1], encoding="utf-8") as f_:
        descs = _json.load(f_)
    E_ = _np.load(key[0])
    assert E_.shape[0] == len(descs), (E_.shape, len(descs))
    si = _SEM[key] = {"np": _np, "E": E_,
                      "row": {d_: i_ for i_, d_ in enumerate(descs)},
                      "unit": {}, "guard": {}}
    return si


def _sem_guard(si, d):
    g_ = si["guard"].get(d)
    if g_ is None:
        g_ = si["guard"][d] = (
            item_tokens.removal_only(d), item_tokens.abandon_only(d),
            item_tokens.sizes(d, "in_ft"), item_tokens.method(d),
            item_tokens.numbers(item_tokens.tokens(d)))
    return g_


def _sem_ok(a, b, numbers=False):
    """The identity guards: removal / abandonment flags equal; stated sizes
    share one; stated methods agree; (numbers) dimension numbers share one."""
    if a[0] != b[0] or a[1] != b[1]:
        return False
    if a[2] and b[2] and not (a[2] & b[2]):
        return False
    if a[3] and b[3] and a[3] != b[3]:
        return False
    if numbers and a[4] and b[4] and not (a[4] & b[4]):
        return False
    return True


def _tt_cfg(market, opt):
    """TXTAIL's settings when option opt is on for this market, else None."""
    cf = TXTAIL
    if not cf or not cf.get(opt):
        return None
    if (market or "").strip().lower() not in cf.get("markets", ("txdot",)):
        return None
    return cf


def _tt_ob_near(sel, quantity, fac):
    """TXTAIL ob_near: sel [(j, cell, obs)] of the other quantity bands -> (the cells with only the observations
    whose quantity lies within a factor fac of the observation nearest to the line's quantity, kept, of)."""
    nall = sum(len(obs) for _, _, obs in sel)
    if not quantity or quantity <= 0:
        return sel, nall, nall
    ds = [abs(math.log(quantity / o[3])) for _, _, obs in sel for o in obs
          if o[3] is not None and o[3] > 0]
    if not ds:
        return sel, nall, nall
    lim = min(ds) + math.log(fac) + 1e-12
    out = []
    for j, k, obs in sel:
        ob = [o for o in obs if o[3] is not None and o[3] > 0
              and abs(math.log(quantity / o[3])) <= lim]
        if ob:
            out.append((j, k, ob))
    return out, sum(len(obs) for _, _, obs in out), nall


def _lt_cfg(market, opt):
    """LINETAIL's settings when option opt is on for this market, else None."""
    cf = LINETAIL
    if not cf or not cf.get(opt):
        return None
    if (market or "").strip().lower() not in cf.get("markets", ("municipal",)):
        return None
    return cf


def _lt_words(t):
    """LINETAIL: the content words of a token set (no numbers, no identity flags)."""
    return frozenset(x for x in t if not item_tokens._NUM.match(x) and not x.startswith("zz"))


def _lt_mats(d):
    """LINETAIL sem_material: the pipe materials a description states."""
    s = (d or "").lower()
    return frozenset(m_ for m_, rx_ in _LT_MATRX if rx_.search(s))


def _lt_sem_ok(market, a, b):
    """LINETAIL: may description b price line description a in the semantic tier (word / material guards)?"""
    if _lt_cfg(market, "sem_word") and not (
            _lt_words(item_tokens.tokens(a)) & _lt_words(item_tokens.tokens(b))):
        return False
    if _lt_cfg(market, "sem_material"):
        ma, mb = _lt_mats(a), _lt_mats(b)
        if ma and mb and not (ma & mb):
            return False
    return True


def _desc_cells(rows):
    """SEMANTIC_SAME: per (desc_norm, unit), per letting: (median price,
    median quantity, year, owner), grouped by (cell, letting, year) as
    _reference_cells groups."""
    st = {}
    for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in rows:
        if not un or not dn:
            continue
        g_ = st.get(((dn, un), pk, yr))
        if g_ is None:
            g_ = st[((dn, un), pk, yr)] = ([], [], ow)
        g_[0].append(u)
        if q is not None:
            g_[1].append(q)
    out = {}
    for (key, pk, yr), (us, qs, ow) in st.items():
        out.setdefault(key, {}).setdefault(pk, []).append(
            (statistics.median(us), statistics.median(qs) if qs else None,
             _year(yr), ow))
    return out


def _semantic_same(tab, description, unit, quantity, to_year, market, thr=None, K=None):
    """SEMANTIC_SAME: {out, why} pricing a line from the K most similar
    earlier descriptions of its unit, or None (the tiers).  Forward tables
    cut at their date D; published tables at close_D (none).  A description
    the stored index lacks (a NEW schedule's, as written) is folded as the
    parser's desc_norm ends; if the index still lacks it the local model
    embeds it, and without the model the tier is skipped."""
    cfg = SEMANTIC_SAME
    kind = getattr(tab, "sem_kind", None)
    D = getattr(tab, "D", None) or getattr(tab, "close_D", None)
    if kind is None or not D or not to_year:
        return None
    tx = _sem_tx(market)                     # agent semtx: a TxDOT line
    if tx is not None:
        cfg = tx
        st = cfg.get("start")
        if st and _sem_history_mk(kind, D, st[0]) < st[1]:
            return None              # agent semtx: too little history yet
    else:
        nmin, nmun = cfg.get("min_lettings"), cfg.get("min_muni_lettings")
        if (nmin and _sem_history(kind, D) < nmin) or (
                nmun and _sem_history(kind, D, True) < nmun):
            return None                  # agent_sem2: too little history yet
    si = _sem_index()
    if si is None:
        return None
    np_ = si["np"]
    dn = (description or "").strip()
    i = si["row"].get(dn)
    if i is None:
        dn = _fold_desc(description)
        i = si["row"].get(dn)
    if i is not None:
        v_ = si["E"][i]
    else:
        v_ = semantic_embed.vectors_for([dn]).get(dn) if dn else None
        if v_ is None:
            return None
    u_ = si["unit"].get(unit)
    if u_ is None:
        lst = sorted(k[0] for k in kind.c if k[1] == unit and k[0] in si["row"])
        u_ = si["unit"][unit] = (
            lst, si["E"][[si["row"][x] for x in lst]] if lst else None)
    lst, M = u_
    if not lst:
        return None
    sv = M @ v_
    thr = cfg.get("thr", 0.80) if thr is None else thr      # agent semorder: SEM_ORDER's gate
    idx = np_.nonzero(sv >= thr)[0]
    idx = idx[np_.argsort(-sv[idx], kind="stable")]
    ga = _sem_guard(si, dn)
    nums = cfg.get("guard") == "size_method_numbers"
    K = cfg.get("K", 3) if K is None else K
    wd = (_sem_words(dn) if tx is not None and tx.get("words")
          else None)                 # agent semtx addendum 1: content words
    if wd is not None and not wd:
        return None
    sel = []
    lt_ = LINETAIL if (LINETAIL and (market or "").strip().lower()
                       in LINETAIL.get("markets", ("municipal",))) else None
    lt_g = lt_ is not None and any(lt_.get(o_) for o_ in (
        "sem_word", "sem_material", "sem_numbers", "sem_size_pref", "sem_size_strict"))
    plain = []
    for j in idx:
        c = lst[j]
        if not _sem_ok(ga, _sem_guard(si, c), nums):
            continue
        if wd is not None and not (wd & _sem_words(c)):
            continue                 # agent semtx addendum 1: no shared word
        obs = kind.obs((c, unit), D)
        if obs and tx is not None and tx.get("same_market"):
            mk_ = getattr(kind, "mkt", None) or {}
            obs = [o for o in obs if mk_.get(o[1]) == "txdot"]   # agent semtx
        if not obs:
            continue
        plain.append((float(sv[j]), c, obs))
        if len(plain) >= K:
            break
    if not lt_g:
        sel = plain
    else:                                        # agent linetail: the guarded selection
        nums_lt = nums or bool(lt_.get("sem_numbers"))
        ssz = ga[2] if (lt_.get("sem_size_pref") or lt_.get("sem_size_strict")) else frozenset()
        strict_ = bool(ssz) and bool(lt_.get("sem_size_strict"))
        pref, rest = [], []
        for j in idx:
            if len(pref) >= K or (len(rest) >= K and not ssz):
                break
            c = lst[j]
            gc = _sem_guard(si, c)
            if not _sem_ok(ga, gc, nums_lt) or not _lt_sem_ok(market, dn, c):
                continue
            if wd is not None and not (wd & _sem_words(c)):
                continue                 # agent semtx addendum 1: no shared word
            hit = bool(ssz and gc[2] and (gc[2] & ssz))
            if not hit and (strict_ or len(rest) >= K):
                continue
            obs = kind.obs((c, unit), D)
            if obs and tx is not None and tx.get("same_market"):
                mk_ = getattr(kind, "mkt", None) or {}
                obs = [o for o in obs if mk_.get(o[1]) == "txdot"]   # agent semtx
            if not obs:
                continue
            (pref if hit else rest).append((float(sv[j]), c, obs))
        sel = pref[:K] if pref else rest[:K]
    if not sel and not plain:
        return None
    qadj = cfg.get("qadj", True)
    beta = _close_beta(tab, market) if qadj else 0.0
    if not sel:                                  # agent linetail: every description refused by the guards
        return {"lt_refused": True, "plain": _sem_price(
            tab, plain, quantity, to_year, market, cfg, qadj, beta, False)}
    return _sem_price(tab, sel, quantity, to_year, market, cfg, qadj, beta,
                      bool(lt_ is not None and lt_.get("sem_balance")))


def _sem_price(tab, sel, quantity, to_year, market, cfg, qadj, beta, balance):
    """SEMANTIC_SAME's price from the selected descriptions sel [(cos, desc, obs)]: the median of their earlier
    lettings' prices (each escalated from its own year, quantity-adjusted); balance (agent linetail): the median of
    each description's own median.  None without a positive price."""
    thr = cfg.get("thr", 0.80)
    vals, ys, lets, dmed = [], [], set(), []
    for sc, c, obs in sel:
        dv = []
        for dt, pk, pr, q, yr in obs:
            if not pr or pr <= 0:
                continue
            esc = escalation(tab, yr, to_year, market) if yr else None
            f = (esc or {}).get("factor") or 1.0
            if qadj and q and q > 0 and quantity and quantity > 0:
                f *= _qs_f(quantity, q, beta, tab, market, "sem")   # agent qslope (else 0.5..2)
            vals.append(pr * f)
            dv.append(pr * f)
            lets.add(pk)
            if yr:
                ys.append(yr)
        if dv:
            dmed.append(statistics.median(dv))
    if not vals:
        return None
    n = len(lets)
    return {"out": {"price_key": "semantic_same",
                    "price": (statistics.median(dmed) if balance
                              else statistics.median(vals)), "n_projects": n,
                    "usable": ("yes" if n >= 5 else "thin" if n >= 3
                               else "no"),
                    "semantic_min_cos": round(sel[-1][0], 4),
                    "semantic_cells": [[c, round(sc, 4)] for sc, c, _ in sel],
                    "qty_band": qty_shape.band_of(quantity),
                    "vintage_year": (sum(ys) / len(ys)) if ys else None,
                    "semantic_beta": beta if qadj else None,
                    **({"semantic_qslope": _qs_line(tab, market)[3]}
                       if (QSLOPE and qadj and _qs_line(tab, market) is not None) else {}),   # agent qslope
                    "semantic_lets": sorted(lets)},
            "why": ("semantic same item (description cosine >= %.2f, %d "
                    "description(s)): %d earlier letting(s), each escalated "
                    "from its own year%s" % (
                        thr, len(sel), n,
                        ", quantity-adjusted" if qadj else ""))}


def _sem_where(tab, qb0, unit, market):
    """agent semorder: True where SEMANTIC_SAME itself would run for a line (on, a quantity band, a unit, the
    description cells attached, a listed market)."""
    return bool(SEMANTIC_SAME and qb0 and unit and getattr(tab, "sem_kind", None) is not None
                and (market or "").strip().lower() in SEMANTIC_SAME.get("markets", ("municipal",)))


def _sem_order_close(tab, family, unit, quantity, size_bucket, to_year, market, description, size_in, qb0):
    """agent semorder (SEM_ORDER "close_thr"): {out, why} from a very close semantic match, tried after
    CLOSE_FIRST and before the loose word tiers, or None.  Only a line the loose word tiers (the token tier,
    FALLBACK_CLOSE) would price moves: any other line keeps the tiers' usual order.  Both lookups are the tree's own
    _semantic_same (the gate at close_thr with K = 1, then the tier's own selection), so agent linetail's guarded
    selection and balanced price apply exactly as in the regular semantic tier; a gate whose close descriptions are
    all refused by those guards ({"lt_refused": ...}) moves nothing.  Thin evidence (n < n_thin) is blended with
    the line's price with SEMANTIC_SAME off (_blend_sem), i.e. the loose word price."""
    cfg = SEM_ORDER
    if not cfg or not cfg.get("close_thr") or not _sem_where(tab, qb0, unit, market) \
            or (market or "").strip().lower() not in cfg.get("markets", ("municipal",)):
        return None
    g0 = _semantic_same(tab, description, unit, quantity, to_year, market, thr=cfg["close_thr"], K=1)
    if g0 is None or g0.get("lt_refused"):
        return None                                  # no earlier description that close (and accepted)
    g = globals()
    old = g["SEMANTIC_SAME"]
    g["SEMANTIC_SAME"] = None
    try:
        cls = item_market_price(tab, family, unit, quantity, size_bucket, to_year, market, description, size_in)
    finally:
        g["SEMANTIC_SAME"] = old
    if tier_of(cls.get("price_key")) not in cfg.get("close_on", ("tok", "near")):
        return None                                  # not a loose word match: the usual order
    sm = _semantic_same(tab, description, unit, quantity, to_year, market)
    if sm is None or sm.get("lt_refused"):
        return None
    mn_ = cfg.get("min_n")                           # agent robust: the early step needs non-thin evidence
    if mn_ and (sm["out"].get("n_projects") or 0) < mn_:
        return None                                  # a thin match keeps the loose word price
    sm["out"]["price_key"] = "semantic_close"
    _blend_sem(sm, tab, family, unit, quantity, size_bucket, to_year, market, description, size_in)
    sm["why"] = "very close " + sm["why"] + "; tried before the loose word match"
    return sm


def _sem_history(kind, D, muni=False):
    """agent_sem2 (SEMANTIC_SAME "min_lettings" / "min_muni_lettings"): the
    number of distinct (municipal) lettings in the description cells
    available before D.  A kind without its municipal set (kind.muni) counts
    as having enough municipal history: the rule never blocks blindly."""
    h = getattr(kind, "_sem_hist", None)
    if h is None:
        pks = set()
        for by in kind.c.values():
            pks.update(by)
        mun = getattr(kind, "muni", None)
        h = kind._sem_hist = (
            sorted(kind.av.get(pk, NEVER) for pk in pks),
            None if mun is None else
            sorted(kind.av.get(pk, NEVER) for pk in pks if pk in mun))
    if muni and h[1] is None:
        return float("inf")
    return bisect.bisect_left(h[1] if muni else h[0], D)


_SEM_WORDS = {}


def _sem_words(d):
    """agent semtx addendum 1 (SEMANTIC_TXDOT "words"): a description's
    content words -- its identity tokens (item_tokens.tokens, no removal
    flag) without bare numbers and without the "zz" flags.  Memoised."""
    w_ = _SEM_WORDS.get(d)
    if w_ is None:
        w_ = _SEM_WORDS[d] = frozenset(
            t for t in item_tokens.tokens(d, removal=False)
            if not t.startswith("zz") and not t.replace(".", "", 1).isdigit())
    return w_


def _sem_tx(market):
    """agent semtx (SEMANTIC_TXDOT): SEMANTIC_SAME's settings updated by
    SEMANTIC_TXDOT's for a TxDOT line, or None (not a TxDOT line, or a
    switch off).  Municipal lines never read SEMANTIC_TXDOT."""
    if not SEMANTIC_TXDOT or not SEMANTIC_SAME \
            or (market or "").strip().lower() != "txdot":
        return None
    cfg = dict(SEMANTIC_SAME)
    cfg.update(SEMANTIC_TXDOT)
    return cfg


def _sem_history_mk(kind, D, mk):
    """agent semtx (SEMANTIC_TXDOT "start"): the number of distinct lettings
    of market mk in the description cells available before D.  A kind
    without its letting -> market map (kind.mkt) never blocks."""
    mkt = getattr(kind, "mkt", None)
    if mkt is None:
        return float("inf")
    h = getattr(kind, "_sem_hist_mk", None)
    if h is None:
        h = kind._sem_hist_mk = {}
    lst = h.get(mk)
    if lst is None:
        pks = set()
        for by in kind.c.values():
            pks.update(by)
        lst = h[mk] = sorted(kind.av.get(pk, NEVER) for pk in pks
                             if mkt.get(pk) == mk)
    return bisect.bisect_left(lst, D)


def _blend_sem(sm, tab, family, unit, quantity, size_bucket, to_year,
               market, description, size_in):
    """SEMANTIC_SAME: a thin semantic price (n < n_thin) blended with the
    price the tiers give the line with SEMANTIC_SAME off (BLEND_THIN's rule)."""
    cfg = _sem_tx(market) or SEMANTIC_SAME      # agent semtx
    n = sm["out"].get("n_projects") or 0
    if n >= cfg.get("n_thin", 5):
        return
    g = globals()
    old = g["SEMANTIC_SAME"]
    g["SEMANTIC_SAME"] = None
    try:
        cls = item_market_price(tab, family, unit, quantity, size_bucket,
                                to_year, market, description, size_in)
    finally:
        g["SEMANTIC_SAME"] = old
    pc, p0 = cls.get("price"), sm["out"].get("price")
    if not pc or pc <= 0 or not p0 or p0 <= 0:
        return
    k = cfg.get("k", 1.0)
    w = n / (n + k)
    sm["out"]["price"] = math.exp(w * math.log(p0) + (1 - w) * math.log(pc))
    sm["out"]["blend"] = {"w_semantic": w, "semantic_price": p0,
                          "classic_price": pc,
                          "classic_key": cls.get("price_key"),
                          "classic_n": cls.get("n_projects")}
    if cls.get("city_level") is not None:        # agent citylevel
        sm["out"]["blend"]["classic_cl"] = cls["city_level"]
    sm["why"] += "; blended with the %s price (weight %.2f)" % (
        cls.get("price_key"), 1 - w)


def _r13_level(tab, out, kind, key, fk, market):
    """P_L (MUNI_TXDOT_LEVEL; round 13): a priced municipal line from a
    "band" cell or a "fam" cell (the family cell, the substituted or unsized
    bucket, or F1's nearest sized cell) x R ** s (MarketLevel): s = that
    cell's TxDOT share at D, 0 for a municipal-only (MC) cell; R = the
    municipal / TxDOT level of the line's family.  Token picks are not
    passed here.  Writes txdot_level into the line's trace."""
    if not _municipal(market) or not out.get("price"):
        return
    ml = getattr(tab, "market_level", None)
    if ml is None:
        return
    D = getattr(tab, "D", None)
    sc = 0.0 if out.get("muni_cell") else ml.share(kind, key, D)
    if not sc:
        return
    R, scope, nc = ml.ratio(_base_family(fk or ""), D)
    if R is None:
        return
    fct = R ** sc
    out["price"] *= fct
    out["txdot_level"] = {"share": sc, "R": R, "scope": scope, "cells": nc,
                          "factor": fct}
    out["why"].append(
        "P_L: TxDOT share %.2f of the cell's lettings; municipal/TxDOT level "
        "%.4f (%s, %d cells): x %.4f" % (sc, R, scope, nc, fct))


class CityLevelRatio:
    """agent citylevel (CITY_LEVEL): the municipal / TxDOT price level of the same item, from the rows that may
    train.  A pair is (token cell, year): the token cell is (the description's identity tokens, unit, quantity
    band), the token and same-item tiers' key; a pair needs >= 1 municipal and >= 1 TxDOT letting of that year
    in the cell available strictly before the cut; its value is ln(median of the municipal lettings' prices) -
    ln(median of the TxDOT lettings' prices), a letting's price being the median of its bidders' unit prices in
    the cell (the tables' grain).  ratio(family, D, k, min_all) -> (R, info): the median value over the family's
    pairs m_f (n_f pairs; a cell's family = its rows' most common item_family), shrunk to the median over every
    pair m_all: ln R = (n_f m_f + k m_all) / (n_f + k) (k None: ln R = m_all); None when fewer than min_all pairs
    exist.  The cut is the
    first day of D's month (a pair as it stood then; forward, one fit per month); D None = every letting (the
    published tables)."""

    def __init__(self, rows, avail):
        self.av = avail
        g = {}
        famc = {}
        tokc = {}
        for mk_, pk, fam, un, sz, q, u, w, b, dn, ow, yr in rows:
            if not un or q is None:
                continue
            bd = qty_shape.band_of(q)
            if not bd:
                continue
            t = tokc.get(dn)
            if t is None:
                t = tokc[dn] = item_tokens.tokens(dn)
            if not t:
                continue
            key = (t, un, bd)
            e = g.get((key, pk, yr))
            if e is None:
                e = g[(key, pk, yr)] = [mk_, []]
            e[1].append(u)
            c = famc.get(key)
            if c is None:
                c = famc[key] = collections.Counter()
            c[fam or ""] += 1
        grp = {}
        for (key, pk, yr), (mk_, us) in g.items():
            if not us:
                continue
            s = grp.get((key, yr))
            if s is None:
                s = grp[(key, yr)] = ([], [])
            s[0 if mk_ == "municipal" else 1].append(
                (avail.get(pk, NEVER), statistics.median(us)))
        self.pairs = []
        for (key, yr), (m, t) in grp.items():
            if m and t:
                m.sort()
                t.sort()
                f = sorted(famc[key].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
                self.pairs.append((f, [x[0] for x in m], [x[1] for x in m],
                                   [x[0] for x in t], [x[1] for x in t]))
        self.memo = {}

    @staticmethod
    def cut_of(D):
        if not D or D == NEVER or len(str(D)) < 7:
            return NEVER
        return str(D)[:7] + "-01"

    def fit(self, C):
        r = self.memo.get(C)
        if r is not None:
            return r
        byf = collections.defaultdict(list)
        allv = []
        for f, ma, mp, ta, tp in self.pairs:
            Lm = bisect.bisect_left(ma, C)
            Lt = bisect.bisect_left(ta, C)
            if not Lm or not Lt:
                continue
            x = (math.log(statistics.median(sorted(mp[:Lm])))
                 - math.log(statistics.median(sorted(tp[:Lt]))))
            byf[f].append(x)
            allv.append(x)
        r = self.memo[C] = ({f: (len(v), statistics.median(v)) for f, v in byf.items()},
                            (len(allv), statistics.median(allv) if allv else 0.0))
        return r

    def ratio(self, family, D, k=20.0, min_all=30, clip=None):
        C = self.cut_of(D)
        byf, (n_all, m_all) = self.fit(C)
        if n_all < min_all:
            return None, {"cut": C, "pairs_all": n_all}
        n_f, m_f = byf.get(family or "", (0, 0.0))
        if k is None:                    # the market's ratio only
            lr = m_all
        else:
            lr = (n_f * m_f + k * m_all) / (n_f + k) if (n_f + k) > 0 else m_all
        R = math.exp(lr)
        if clip:
            R = min(float(clip[1]), max(float(clip[0]), R))
        return R, {"cut": C, "pairs_family": n_f, "m_family": m_f, "pairs_all": n_all,
                   "m_all": m_all, "k": k}


def _cl_on():
    return bool(CITY_LEVEL) or bool(CITY_LEVEL_RECORD)


def _cl_share_of(tab, lets):
    """agent citylevel: (TxDOT share, TxDOT lettings, lettings) of a set of letting keys, or None."""
    mu = getattr(tab, "muni_lets", None)
    if mu is None:
        return None
    ls = set(lets or ())
    if not ls:
        return None
    t = sum(1 for pk in ls if pk not in mu)
    return (t / float(len(ls)), t, len(ls))


def _cl_cell_lets(tab, ref):
    """agent citylevel: the letting keys of the pooled reference cell ref = (kind, key) at the tables' date."""
    kind, key = ref
    mp = getattr(tab, {"tok": "ref_tok", "band": "ref_band", "fam": "ref"}[kind], None)
    mp = getattr(mp, "pooled", mp)               # MC's _MktMap: the pooled map
    fk_ = getattr(mp, "fk", None)
    if fk_ is None:
        return None
    return [o[1] for o in fk_.obs(key, getattr(mp, "D", None) or NEVER)]


def _cl_line_share(tab, out, ref=None):
    """agent citylevel: {"s", "t", "n", "src"[, "classic_s", "w"]} for a priced municipal line -- s = the TxDOT
    share of the lettings behind its price (a thin blend's classic price enters by its weight) -- or None.
    ref: the (kind, key) of the token / band / family cell behind a cell-tier price."""
    if not out.get("price"):
        return None
    pk_ = out.get("price_key")
    bl, wk = None, None
    if pk_ in _CL_CLOSE:
        a = _cl_share_of(tab, out.get("close_lets"))
        if a is None:
            return None
        res = {"s": a[0], "t": a[1], "n": a[2], "src": "close"}
        cr = out.get("close_recent") or {}
        if cr.get("all_lets") is not None and cr.get("w") is not None:
            b = _cl_share_of(tab, cr.get("all_lets"))
            if b is not None:
                w_ = float(cr["w"])
                res = {"s": w_ * a[0] + (1.0 - w_) * b[0], "t": b[1], "n": b[2], "src": "close_recent"}
        bl, wk = out.get("blend"), "w_close"
    elif pk_ in _CL_SEM:
        a = _cl_share_of(tab, out.get("semantic_lets"))
        if a is None:
            return None
        res = {"s": a[0], "t": a[1], "n": a[2], "src": "semantic"}
        bl, wk = out.get("blend"), "w_semantic"
    elif pk_ in _CL_CELL:
        if out.get("muni_cell"):
            n_ = int(out.get("n_projects") or 0)
            res = {"s": 0.0, "t": 0, "n": n_, "src": "muni_cell"}
        else:
            lets = _cl_cell_lets(tab, ref) if ref is not None else None
            a = _cl_share_of(tab, lets)
            if a is None:
                return None
            res = {"s": a[0], "t": a[1], "n": a[2], "src": ref[0]}
    else:
        return None
    if bl and wk and bl.get(wk) is not None:
        w_ = float(bl[wk])
        c_ = bl.get("classic_cl")
        cs = c_.get("s") if c_ else None
        res["classic_s"] = cs
        res["w"] = w_
        res["s"] = w_ * res["s"] + (1.0 - w_) * (cs if cs is not None else 0.0)
    return res


def _cl_apply(tab, out, family, c):
    """agent citylevel (CITY_LEVEL): x R ** s on a municipal line of a listed tier."""
    cf = CITY_LEVEL
    tiers = cf.get("tiers", "all")
    if tiers != "all" and out.get("price_key") not in tiers:
        return
    if not c.get("s"):
        return
    cl = getattr(tab, "city_level", None)
    if cl is None:
        return
    D = getattr(tab, "D", None)
    k_ = cf.get("k", 20.0)
    R, info = cl.ratio(family, D, None if k_ is None else float(k_), int(cf.get("min_all", 30)), cf.get("clip"))
    if R is None:
        return
    fct = R ** c["s"]
    out["price"] *= fct
    c.update({"R": R, "factor": fct, "ratio": info})
    out["why"].append("CITY_LEVEL: TxDOT share %.2f of the lettings behind the price; municipal / TxDOT level "
                      "%.4f (%s, %d pairs, shrunk to %d): x %.4f" % (
                          c["s"], R, family or "-", info.get("pairs_family") or 0, info.get("pairs_all") or 0,
                          fct))


# agent pipecurve addendum 1 (PREREGISTRATION_ADDENDUM1.md): "install_only" -- the curve prices pipe INSTALLATION;
# a line or history observation of the encasement / pipe_bursting families, or naming inspection or other work on an
# existing pipe, lining or bursting, or a casing / encasement, is left out (the bare word "line" names a pipe and is
# not in the list).  "nominal" -- the size the curve reads must be a stated nominal diameter: an inch size the
# description states (not a fraction, not followed by thick / thk / wall), and >= rcp_min for storm pipe or RCP.
_PC_WORK_RX = re.compile(r"\b(?:tv|televis\w*|cctv|video\w*|inspect\w*|clean\w*|flush\w*|test\w*|cipp|"
                         r"cured\s*-?\s*in\s*-?\s*place|(?:re)?lin(?:ing|er|ers)|re-?line\w*|slip\s*-?\s*lin\w*|"
                         r"burst\w*|pipeburst\w*|abandon\w*|plug\w*|grout\w*|fill\w*|remov\w*|casing\w*|encase\w*)\b")
_PC_NOT_INSTALL_FAMS = ("encasement", "pipe_bursting")
_PC_SIZE_RX = re.compile(r"(?<![\d/.])(\d+(?:\.\d+)?)\s*-?\s*(?:inches|inch|in\b|\")(?!\s*-?\s*(?:thick|thk|wall))")


def _pc_install(family, description):
    """agent pipecurve addendum 1 ("install_only"): True for a pipe installation description."""
    if family in _PC_NOT_INSTALL_FAMS:
        return False
    return not _PC_WORK_RX.search((description or "").lower())


def _pc_nominal(family, description, size_in, rcp_min=12.0):
    """agent pipecurve addendum 1 ("nominal"): True when size_in is a nominal diameter the description states."""
    if size_in is None:
        return False
    st = [float(m) for m in _PC_SIZE_RX.findall((description or "").lower())]
    if not any(abs(size_in - x) <= 1e-6 for x in st):
        return False
    if (family == "storm_pipe" or "rcp" in _lt_mats(description)) and size_in < float(rcp_min):
        return False
    return True


def _pc_guards_ok(cf, family, description, size_in):
    """agent pipecurve addendum 1: both guards as the settings cf turn them on (none on: True)."""
    if cf.get("install_only") and not _pc_install(family, description):
        return False
    if cf.get("nominal") and not _pc_nominal(family, description, size_in, cf.get("rcp_min", 12.0)):
        return False
    return True


def _pc_group(family, description):
    """agent pipecurve: (family, stated pipe material, stated installation method) of a description; the material
    is LINETAIL's table (_LT_MAT): one stated material, "multi" for several, "none"; the method item_tokens.method."""
    m_ = _lt_mats(description)
    mat = sorted(m_)[0] if len(m_) == 1 else ("multi" if m_ else "none")
    return (family, mat, item_tokens.method(description) or "none")


class PipeCurve:
    """agent pipecurve (PIPE_CURVE): ln(unit price per LF) of a pipe line = a family intercept + a family slope x
    ln(diameter) + one quantity slope x ln(quantity) + a municipal level + the shrunk offset of its (family, stated
    material, stated method) group, fitted by least squares on the eligible history rows of BOTH markets.  One
    observation per (letting, description, unit): the median of its bidders' unit prices, their median quantity and
    median size_in (the parser's diameter, as SIZE_MATCH reads it), escalated from its year to the bid year exactly as
    a tier escalates a reference (escalation(tab, year, to_year, market): the line's market arm at the tables' date).
    fit() reads only the lettings available strictly before the tables' date D (the published tables: every dated
    letting) and is memoised per (D, bid year, market).  Removal-only and abandon-only descriptions are not pipe
    work and stay out (and are never priced from the curve).  Group offset = sum of its residuals / (n + k_group).
    Variances by family (forward, from the same rows): s2_res = the residual variance after the offsets, s2_let =
    the pooled variance of one description's residuals across its lettings (descriptions seen in >= 2 lettings; the
    all-family value when a family has < 10 degrees of freedom), s2_item = max(s2_res - s2_let, s2_floor)."""

    def __init__(self, rows, sizes, avail, cfg=None):
        cf = dict(cfg or PIPE_CURVE or PIPE_CURVE_SETTINGS)
        self.cfg = cf
        self.fams = tuple(cf.get("families", ()))
        self.units = tuple(cf.get("units", ("LF",)))
        self.lo, self.hi = float(cf.get("dmin", 2.0)), float(cf.get("dmax", 144.0))
        g = {}
        for r, s_ in zip(rows, sizes):
            mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr = r
            if fam not in self.fams or un not in self.units or s_ is None or not (self.lo <= s_ <= self.hi):
                continue
            if q is None or q <= 0 or not u or u <= 0 or not dn:
                continue
            k = (pk, dn, un)
            x = g.get(k)
            if x is None:
                if item_tokens.removal_only(dn) or item_tokens.abandon_only(dn):
                    continue
                x = g[k] = [mk, collections.Counter(), [], [], [], yr]
            x[1][fam] += 1
            x[2].append(u)
            x[3].append(q)
            x[4].append(s_)
        obs = []
        for (pk, dn, un), (mk, fc, us, qs, ss, yr) in g.items():
            y_ = _year(yr)
            if y_ is None:
                continue
            fam = sorted(fc.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            if not _pc_guards_ok(cf, fam, dn, statistics.median(ss)):
                continue                          # agent pipecurve addendum 1
            obs.append((avail.get(pk, NEVER), pk, dn, fam, _pc_group(fam, dn), mk == "municipal",
                        math.log(statistics.median(us)), math.log(statistics.median(qs)),
                        math.log(statistics.median(ss)), y_))
        obs.sort(key=lambda o: (o[0], o[1], o[2]))
        self.obs = obs
        self.dates = [o[0] for o in obs]
        self.memo = {}

    def fit(self, tab, D, to_year, market):
        import numpy as _np
        D = D or NEVER
        key = (D, str(to_year), market)
        if key in self.memo:
            return self.memo[key]
        cf = self.cfg
        L = bisect.bisect_left(self.dates, D)
        fy = {}
        use = []
        for o in self.obs[:L]:
            y_ = o[9]
            if y_ not in fy:
                esc = escalation(tab, y_, to_year, market) if to_year else None
                fy[y_] = math.log(esc["factor"]) if (esc and esc.get("factor")) else None
            if fy[y_] is not None:
                use.append(o)
        cnt = collections.Counter(o[3] for o in use)
        fams = [f for f in self.fams if cnt[f] >= int(cf.get("min_fam", 30))]
        fs_ = set(fams)
        use = [o for o in use if o[3] in fs_]
        if not fams or len(use) < int(cf.get("min_obs", 200)):
            self.memo[key] = None
            return None
        fi = {f: i for i, f in enumerate(fams)}
        nf = len(fams)
        A = _np.zeros((len(use), 2 * nf + 2))
        y = _np.empty(len(use))
        for i, o in enumerate(use):
            j = fi[o[3]]
            A[i, j] = 1.0
            A[i, nf + j] = o[8]
            A[i, 2 * nf] = o[7]
            A[i, 2 * nf + 1] = 1.0 if o[5] else 0.0
            y[i] = o[6] + fy[o[9]]
        beta = _np.linalg.lstsq(A, y, rcond=None)[0]
        res = y - A @ beta
        k = float(cf.get("k_group", 10.0))
        gs, gn = collections.defaultdict(float), collections.Counter()
        for o, r_ in zip(use, res):
            gs[o[4]] += float(r_)
            gn[o[4]] += 1
        off = {g_: gs[g_] / (gn[g_] + k) for g_ in gn}
        r2, nr = collections.defaultdict(float), collections.Counter()
        byd = collections.defaultdict(list)
        lets = collections.defaultdict(set)
        for o, r_ in zip(use, res):
            rr = float(r_) - off[o[4]]
            r2[o[3]] += rr * rr
            nr[o[3]] += 1
            byd[(o[3], o[2])].append(rr)
            lets[o[3]].add(o[1])
        ln_, ld_ = collections.defaultdict(float), collections.Counter()
        for (f, dn), v in byd.items():
            if len(v) >= 2:
                m_ = sum(v) / len(v)
                ln_[f] += sum((x - m_) ** 2 for x in v)
                ld_[f] += len(v) - 1
        all_l = (sum(ln_.values()) / sum(ld_.values())) if sum(ld_.values()) else None
        fl = float(cf.get("s2_floor", 0.01))
        s2 = {}
        for f in fams:
            s2r = r2[f] / nr[f]
            s2l = ln_[f] / ld_[f] if ld_[f] >= 10 else all_l
            if s2l is None:
                s2l = s2r / 2.0
            s2[f] = (s2r, s2l, max(s2r - s2l, fl))
        F = {"beta": [float(x) for x in beta], "fi": fi, "nf": nf, "off": off, "gn": dict(gn), "s2": s2,
             "n": len(use), "n_fam": dict(cnt), "lets": {f: len(v) for f, v in lets.items()}, "cut": D}
        self.memo[key] = F
        return F

    def in_scope(self, family, unit, quantity, size_in, description):
        if family not in self.fams or unit not in self.units:
            return False
        if size_in is None or not (self.lo <= size_in <= self.hi) or not quantity or quantity <= 0:
            return False
        if not description or item_tokens.removal_only(description) or item_tokens.abandon_only(description):
            return False
        return _pc_guards_ok(self.cfg, family, description, size_in)   # agent pipecurve addendum 1

    def price(self, tab, family, unit, quantity, size_in, description, to_year, market):
        """(price per unit, info) from the curve at the tables' date, or None (out of scope, or too little
        history)."""
        if not self.in_scope(family, unit, quantity, size_in, description):
            return None
        F = self.fit(tab, getattr(tab, "D", None) or NEVER, to_year, market)
        if F is None or family not in F["fi"]:
            return None
        b, nf, j = F["beta"], F["nf"], F["fi"][family]
        g_ = _pc_group(family, description)
        muni = (market or "").strip().lower() == "municipal"
        d_ = F["off"].get(g_, 0.0)
        lp = (b[j] + b[nf + j] * math.log(size_in) + b[2 * nf] * math.log(quantity)
              + (b[2 * nf + 1] if muni else 0.0) + d_)
        s2r, s2l, s2i = F["s2"][family]
        return math.exp(lp), {"a": b[j], "b_diam": b[nf + j], "c_qty": b[2 * nf], "muni": b[2 * nf + 1],
                              "group": list(g_), "offset": d_, "n_group": F["gn"].get(g_, 0),
                              "n_obs": F["n"], "n_family": F["n_fam"].get(family, 0),
                              "lettings_family": F["lets"].get(family, 0), "size_in": size_in,
                              "s2_res": s2r, "s2_let": s2l, "s2_item": s2i, "cut": F["cut"]}


def _pc_apply(tab, out, family, unit, quantity, size_in, description, to_year, market):
    """agent pipecurve (PIPE_CURVE): the curve's use on the outermost price of a pipe line (out, in place)."""
    cf = PIPE_CURVE
    if (market or "").strip().lower() not in cf.get("markets", ("municipal",)):
        return
    pc = getattr(tab, "pipe_curve", None)
    if pc is None:
        return
    r = pc.price(tab, family, unit, quantity, size_in, description, to_year, market)
    if r is None:
        return
    pcv, info = r
    pk = out.get("price_key") or ""
    p0 = out.get("price")
    n = int(out.get("n_projects") or 0)
    nthin = int(cf.get("n_thin", 5))
    mode = cf.get("mode", "tier")
    close = pk in _PC_CLOSE and bool(p0)
    info.update({"curve_price": pcv, "tier_key": pk or None, "tier_price": p0, "tier_n": n, "mode": mode})
    if mode == "tier":
        if close:
            return                                # a same-item close match keeps its price
        out["price"] = pcv
        out["price_key"] = "pipe_curve"
        out["usable"] = "yes"
        out["n_projects"] = info["lettings_family"]
        out["vintage_year"] = None
        out["pipe_curve"] = info
        out["why"].append("PIPE_CURVE: no same-item close match; priced from the pipe price curve (%s, %g in, "
                          "%d earlier observations): %.2f%s" % (
                              "/".join(info["group"]), size_in, info["n_obs"], pcv,
                              (" (the %s price was %.2f)" % (pk, p0)) if p0 else ""))
        return
    if not p0 or p0 <= 0:
        return
    if close and n >= nthin:
        return                                    # a deep same-item match keeps its price
    if mode == "blend":
        s2l, s2i = info["s2_let"], info["s2_item"]
        nn = max(n, 1)
        v_t = (s2l / nn) if (close and n < nthin) else (s2i + s2l / nn)
        w = s2i / (s2i + v_t)                     # the tier price's weight (inverse variances)
        out["price"] = math.exp(w * math.log(p0) + (1.0 - w) * math.log(pcv))
        info["w_tier"] = w
        out["pipe_curve"] = info
        out["why"].append("PIPE_CURVE: blended with the pipe price curve %.2f (%s, %g in), weight %.2f on the %s "
                          "price %.2f" % (pcv, "/".join(info["group"]), size_in, w, pk, p0))
        return
    if mode == "bound":
        fac = float(cf.get("factor", 2.0))
        if abs(math.log(p0 / pcv)) > math.log(fac):
            out["price"] = pcv
            out["price_key"] = "pipe_curve_bound"
            out["usable"] = "yes"
            out["pipe_curve"] = info
            out["why"].append("PIPE_CURVE: the %s price %.2f is more than x%g away from the pipe price curve %.2f "
                              "(%s, %g in); the curve's price is used" % (pk, p0, fac, pcv,
                                                                          "/".join(info["group"]), size_in))
        return


# AGENT SIZECURVE (batch 10, handoff/scratchpad/p50fix/agent_sizecurve/PREREGISTRATION.md): the pipe bound's idea
# (PIPE_CURVE, batch 9) for other city families whose price follows a STATED size.  SizeCurve fits, forward on the
# eligible history rows of both markets and separately for each family, ln(unit price) = a + b ln(the stated size)
# + c ln(quantity) + g [municipal] + the shrunk offset of the line's (family, kind) group.  The size is read from the
# description by the family's reader (_SC_FAMS): "ft_diam" a manhole's stated diameter in feet (or a stated inch
# diameter of 36 in or more, / 12); "valve" a valve's one stated inch size; "box" a single box culvert's one stated
# span x rise in feet (size = span + rise); "thick" a pavement layer's one stated thickness in inches.  Installation
# lines only (each family's work words leave a line, and its history, out), a stated nominal size only (none, an
# ambiguous or an implausible reading leaves it out).  mode "bound": a city line of an in-scope family priced from a
# thin same-item history (n < n_thin), the semantic tier, a loose word match or a cell, whose price is more than
# `factor` away from the curve, takes the curve (price key size_curve_bound, its own tier "sizec" in TIER_FACTORS).
# Only the outermost item_market_price call acts.  production_b() runs with it off.  None = off.
_SC_NUM = r"(?<![\d/.])(\d+(?:\.\d+)?)"
_SC_IN_RX = re.compile(_SC_NUM + r"\s*-?\s*(?:inches|inch|in\b|\"|'')(?!\s*-?\s*(?:wall|sch\b|schedule))")
_SC_VAULT = re.compile(r"\b(?:vaults?|vlt|manholes?|mh|pit)\b")
_SC_IN_DIAM_RX = re.compile(_SC_NUM + r"\s*-?\s*(?:inches|inch|in\b|\"|'')\s*-?\s*(?:i\.?d\.?\b|dia\w*|manhole|mh\b)")
_SC_FT_DIA_RX = re.compile(_SC_NUM + r"\s*(?:'|ft\b\.?|foot\b|feet\b)?\s*-?\s*(?:i\.?d\.?\b|dia\b\.?|diam\w*)")
_SC_FT_RX = re.compile(_SC_NUM + r"\s*(?:'|ft\b\.?|foot\b|feet\b)(?!\s*-?\s*(?:deep|depth|tall|high|vert\w*|vf\b|x\b|"
                       r"x\d|by\b|of\s+depth|extra|additional|long|lf\b|wide|width|dia))")
_SC_BOX_RX = re.compile(_SC_NUM + r"\s*(?:'|ft\b\.?|foot\b|feet\b)?\s*-?\s*(?:x|by)\s*-?\s*(\d+(?:\.\d+)?)\s*"
                        r"(?:'|ft\b\.?|foot\b|feet\b)?(?!\s*-?\s*(?:in\b|inch|\"|\d))")
_SC_BOX_WORD = re.compile(r"\b(?:box|rcb|cbc|mbc|rcbc|culv\w*)\b")
_SC_BARRELS = re.compile(r"\b(?:double|dual|twin|triple|quad\w*|multi\w*|(?:[2-9]|two|three|four)\s*-?\s*"
                         r"(?:barrel|bbl|cell|box)\w*)\b|^\s*\(?[2-9]\)?\s*-?\s*(?:@|at\b)?\s*\d+(?:\.\d+)?\s*"
                         r"(?:'|ft\b\.?)?\s*-?\s*(?:x|by)\b|\b[2-9]\s*-\s*\d+\s*(?:'|ft\b\.?)?\s*x|"
                         r"\b[2-9]\s+\d+(?:\.\d+)?\s*(?:'|ft\b\.?)?\s*x")
# work on an existing item, or not the item's own installation (as PIPE_CURVE's addendum 1, without the casing words)
_SC_WORK_RX = re.compile(r"\b(?:tv|televis\w*|cctv|video\w*|inspect\w*|clean\w*|flush\w*|test\w*|cipp|"
                         r"cured\s*-?\s*in\s*-?\s*place|(?:re)?lin(?:ing|er|ers)|re-?line\w*|slip\s*-?\s*lin\w*|"
                         r"burst\w*|abandon\w*|plug\w*|grout\w*|fill\w*|remov\w*|demo\w*|salvag\w*|relocat\w*|"
                         r"adjust\w*|raise\w*|raising|reset\w*|rehab\w*|repair\w*|rebuild\w*|recondition\w*|"
                         r"coat\w*|epoxy|seal\w*|patch\w*|temporary|temp\b|additional|extra|upsize\w*|modif\w*|"
                         r"convert\w*|connect\w*|tie\s*-?\s*in|extension\w*|exten[dt]\w*|riser\w*|scarif\w*|remix\w*|"
                         r"pulveriz\w*|reclaim\w*|reclamation|recycl\w*|replac\w*\s+(?:top|cone|lid|cover|frame|ring)\w*)\b")
_SC_FAM_WORK = {
    "manhole": re.compile(r"\b(?:valve\w*|vlv|cav|arv|air\s*(?:rel\w*|vac\w*|valve)|blow\s*-?\s*off\w*|meter\w*|vault\w*|"
                          r"lids?|covers?\s+only|ring\s+and\s+cover|frames?\s+and\s+(?:lid|cover)s?\s+only|vent\w*|"
                          r"cone\w*|chimney\w*|invert\w*|bench\w*|stub\w*|insert\w*|inflow|dish\w*|doghouse|"
                          r"inlet\w*|junction|wye|depth\s+over|over\s+\d|vertical|vf\b|per\s+(?:vf|foot|ft))\b"),
    "valve_hydrant": re.compile(r"\b(?:stack\w*|butt\s*-?\s*strap\w*|hydrant\w*|marker\w*|pad\w*|"
                                r"operator\w*|actuat\w*|motor\w*|electric\w*|exercis\w*|key\w*|can\b|riser\w*|meter\w*|stem\w*)\b"),
    "valve_assembly": re.compile(r"\b(?:stack\w*|hydrant\w*|marker\w*|pad\w*|operator\w*|actuat\w*|motor\w*|"
                                 r"exercis\w*|meter\w*)\b"),
    "box_culvert": re.compile(r"\b(?:head\s*-?\s*walls?|wing\s*-?\s*walls?|aprons?|collars?|safety\s+ends?|"
                              r"end\s+treat\w*|toe\s*walls?|cut\s*-?\s*off|parapet\w*|transition\w*|junction\w*|"
                              r"inlet\w*|outlet\w*|bridge\w*|wall\w*|slab\w*|joint\w*|plates?|"
                              r"precast\s+(?:end|section)s?\s+only)\b"),
    "asphalt_pavement": re.compile(r"\b(?:saw\w*|mill\w*|level\w*|joint\w*|crack\w*|curbs?|gutters?|sidewalks?|"
                                   r"walks?|driveways?|drive\s+approach\w*|ramps?|trail\w*|path\w*|tack\w*|prime\w*|"
                                   r"chip\w*|surface\s+treat\w*|slurry|fog|rejuv\w*|micro\w*|scrub\w*|wedge\w*)\b"),
    "flex_base": re.compile(r"\b(?:saw\w*|mill\w*|level\w*|curbs?|gutters?|sidewalks?|walks?|driveways?|ramps?|"
                            r"trail\w*|path\w*|shoulder\w*|reinforc\w*|edge\w*)\b"),
    "subgrade_stab": re.compile(r"\b(?:saw\w*|mill\w*|level\w*|curbs?|gutters?|sidewalks?|walks?|driveways?|ramps?|"
                                r"trail\w*|path\w*|shoulder\w*|reinforc\w*|edge\w*)\b"),
}
# a valve box (or its cover / pad) alone is not a valve installation; "gate valve and box" is
_SC_VBOX = re.compile(r"\b(?:box|boxes|covers?|lids?)\b")
_SC_VBOX_OK = re.compile(r"\b(?:valves?|vlvs?)(?:\s+assembl\w*)?\s+(?:and|&|w/|with|including|incl\.?|includes|plus)\s+(?:a\s+|the\s+)?"
                         r"(?:valve\s+)?(?:box|boxes|cover)\b")
_SC_FAMS = {"manhole": ("ft_diam", ("EA",), 3.0, 12.0),
            "valve_hydrant": ("valve", ("EA",), 2.0, 72.0),
            "valve_assembly": ("valve", ("EA",), 1.0, 48.0),
            "box_culvert": ("box", ("LF",), 4.0, 40.0),
            "asphalt_pavement": ("thick", ("SY",), 1.0, 12.0),
            "flex_base": ("thick", ("SY",), 3.0, 24.0),
            "subgrade_stab": ("thick", ("SY",), 4.0, 24.0)}
_SC_KIND = {
    "manhole": ((r"\b(?:storm\w*|drain\w*|sd\b|sdmh)", "storm"), (r"\b(?:sanit\w*|sewer\w*|ssmh|waste\s*water\w*|ww\b|wwmh)", "san")),
    "valve_hydrant": ((r"\b(?:butterfly|bfv)\b", "bfly"), (r"\binsert\w*|\bcut\s*-?\s*in\b", "insert"), (r"\b(?:pressure\s+reduc\w*|prv)\b", "prv"),
                      (r"\bcheck\b", "check"), (r"\bplug\s+valve", "plugv"), (r"\b(?:air|cav|arv|vacuum)\b", "air"),
                      (r"\bblow\s*-?\s*off", "blowoff"), (r"\btapping|\btap\b", "tap"), (r"\b(?:gate|rsgv|resilient)\b", "gate"),
                      (r"\bball\b", "ball")),
    "valve_assembly": ((r"\b(?:air|cav|arv|vacuum)\b", "air"), (r"\bblow\s*-?\s*off", "blowoff"), (r"\btapping|\btap\b", "tap"),
                       (r"\b(?:pressure\s+reduc\w*|prv)\b", "prv")),
    "box_culvert": ((r"\bprecast|\bpc\b", "precast"), (r"\bcast\s*-?\s*in\s*-?\s*place|\bcip\b|\bc\.i\.p", "cip")),
    "asphalt_pavement": ((r"\btype\s*-?\s*['\"]?a\b|\bty\s*a\b", "ta"), (r"\btype\s*-?\s*['\"]?b\b|\bty\s*b\b", "tb"),
                         (r"\btype\s*-?\s*['\"]?c\b|\bty\s*c\b", "tc"), (r"\btype\s*-?\s*['\"]?d\b|\bty\s*d\b", "td")),
    "flex_base": (),
    "subgrade_stab": ((r"\blime\b", "lime"), (r"\bcement\b", "cement"), (r"\bfly\s*-?\s*ash\b", "flyash")),
}
_SC_KINDRX = {f: tuple((re.compile(rx_), k_) for rx_, k_ in v) for f, v in _SC_KIND.items()}


def _sc_vals(rx, low):
    return sorted({round(float(m), 2) for m in rx.findall(low)})


def _sc_size(family, description):
    """agent sizecurve: the family's stated nominal size of a description (None: no, an ambiguous or an implausible
    reading)."""
    spec = _SC_FAMS.get(family)
    if spec is None or not description:
        return None
    reader, _u, lo, hi = spec
    low = description.lower()
    v = None
    if reader == "ft_diam":
        a = set(_sc_vals(_SC_FT_DIA_RX, low)) | set(_sc_vals(_SC_FT_RX, low))
        a |= {round(x / 12.0, 2) for x in _sc_vals(_SC_IN_DIAM_RX, low) if x >= 36}
        a = {x for x in a if x < 36}
        if len(a) == 1:
            v = a.pop()
    elif reader == "valve":
        if not re.search(r"\b(?:valves?|vlvs?|bfv|prv|cav|arv)\b", low):
            return None
        a = _sc_vals(_SC_IN_RX, low)
        if len(a) == 1:
            v = a[0]
    elif reader == "box":
        if not _SC_BOX_WORD.search(low) or _SC_BARRELS.search(low):
            return None
        a = {(float(s), float(r_)) for s, r_ in _SC_BOX_RX.findall(low)}
        if len(a) == 1:
            s, r_ = a.pop()
            if 2.0 <= s <= 20.0 and 1.0 <= r_ <= 20.0:
                v = s + r_
    elif reader == "thick":
        a = _sc_vals(_SC_IN_RX, low)
        if len(a) == 1:
            v = a[0]
    if v is None or not (lo <= v <= hi):
        return None
    return v


def _sc_install(family, description):
    """agent sizecurve: True for an installation description of the family (no work word)."""
    low = (description or "").lower()
    if _SC_WORK_RX.search(low):
        return False
    fr = _SC_FAM_WORK.get(family)
    if fr is not None and fr.search(low):
        return False
    if family in ("valve_hydrant", "valve_assembly") and _SC_VBOX.search(low) and not _SC_VBOX_OK.search(low):
        return False
    return True


def _sc_group(family, description):
    """agent sizecurve: (family, kind) of a description: the first of the family's kind words, else "none"."""
    low = (description or "").lower()
    k = "none"
    for rx_, k_ in _SC_KINDRX.get(family, ()):
        if rx_.search(low):
            k = k_
            break
    if family in ("valve_hydrant", "valve_assembly") and _SC_VAULT.search(low):
        k += "_vault"
    return (family, k)


class SizeCurve:
    """agent sizecurve (SIZE_CURVE): per family, ln(unit price) = a + b ln(stated size) + c ln(quantity) + g
    [municipal] + the shrunk offset of its (family, kind) group, least squares on the eligible history rows of BOTH
    markets.  One observation per (letting, description, unit): the median of its bidders' unit prices and their
    median quantity; the size read from the description (_sc_size), escalated from its year to the bid year exactly
    as a tier escalates a reference (escalation(tab, year, to_year, market)).  fit() reads only the lettings
    available strictly before the tables' date D (the published tables: every dated letting), memoised per (D, bid
    year, market).  Removal-only / abandon-only descriptions and work words (_sc_install) stay out.  Group offset =
    sum of its residuals / (n + k_group).  A family needs min_fam observations."""

    def __init__(self, rows, avail, cfg=None):
        cf = dict(cfg or SIZE_CURVE or SIZE_CURVE_SETTINGS)
        self.cfg = cf
        self.fams = tuple(f for f in cf.get("families", ()) if f in _SC_FAMS)
        g = {}
        szc = {}
        for r in rows:
            mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr = r
            if fam not in self.fams or un not in _SC_FAMS[fam][1]:
                continue
            if q is None or q <= 0 or not u or u <= 0 or not dn:
                continue
            k = (pk, dn, un, fam)
            x = g.get(k)
            if x is None:
                kk = (fam, dn)
                if kk not in szc:
                    ok_ = (not item_tokens.removal_only(dn) and not item_tokens.abandon_only(dn)
                           and _sc_install(fam, dn))
                    szc[kk] = _sc_size(fam, dn) if ok_ else None
                if szc[kk] is None:
                    continue
                x = g[k] = [mk, [], [], yr]
            x[1].append(u)
            x[2].append(q)
        obs = []
        for (pk, dn, un, fam), (mk, us, qs, yr) in g.items():
            y_ = _year(yr)
            if y_ is None:
                continue
            obs.append((avail.get(pk, NEVER), pk, dn, fam, _sc_group(fam, dn), mk == "municipal",
                        math.log(statistics.median(us)), math.log(statistics.median(qs)),
                        math.log(szc[(fam, dn)]), y_))
        obs.sort(key=lambda o: (o[0], o[1], o[2]))
        self.obs = obs
        self.dates = [o[0] for o in obs]
        self.memo = {}

    def fit(self, tab, D, to_year, market):
        import numpy as _np
        D = D or NEVER
        key = (D, str(to_year), market)
        if key in self.memo:
            return self.memo[key]
        cf = self.cfg
        L = bisect.bisect_left(self.dates, D)
        fy = {}
        by = collections.defaultdict(list)
        for o in self.obs[:L]:
            y_ = o[9]
            if y_ not in fy:
                esc = escalation(tab, y_, to_year, market) if to_year else None
                fy[y_] = math.log(esc["factor"]) if (esc and esc.get("factor")) else None
            if fy[y_] is not None:
                by[o[3]].append(o)
        k = float(cf.get("k_group", 10.0))
        out = {}
        for fam, use in by.items():
            if len(use) < int(cf.get("min_fam", 30)):
                continue
            nm = sum(1 for o in use if o[5])
            mcol = 0 < nm < len(use)
            A = _np.zeros((len(use), 4 if mcol else 3))
            y = _np.empty(len(use))
            for i, o in enumerate(use):
                A[i, 0] = 1.0
                A[i, 1] = o[8]
                A[i, 2] = o[7]
                if mcol:
                    A[i, 3] = 1.0 if o[5] else 0.0
                y[i] = o[6] + fy[o[9]]
            beta = _np.linalg.lstsq(A, y, rcond=None)[0]
            res = y - A @ beta
            gs, gn = collections.defaultdict(float), collections.Counter()
            for o, r_ in zip(use, res):
                gs[o[4]] += float(r_)
                gn[o[4]] += 1
            off = {g_: gs[g_] / (gn[g_] + k) for g_ in gn}
            rr = [float(r_) - off[o[4]] for o, r_ in zip(use, res)]
            s2 = sum(x * x for x in rr) / max(1, len(rr) - A.shape[1])
            lsz = [o[8] for o in use]
            out[fam] = {"a": float(beta[0]), "b": float(beta[1]), "c": float(beta[2]),
                        "g": float(beta[3]) if mcol else 0.0, "g_fit": bool(mcol), "off": off, "gn": dict(gn),
                        "n": len(use), "n_muni": nm, "s2": s2, "lets": len({o[1] for o in use}),
                        "size_lo": math.exp(min(lsz)), "size_hi": math.exp(max(lsz)), "cut": D}
        F = out or None
        self.memo[key] = F
        return F

    def in_scope(self, family, unit, quantity, description):
        if family not in self.fams or unit not in _SC_FAMS[family][1]:
            return None
        if not quantity or quantity <= 0 or not description:
            return None
        if item_tokens.removal_only(description) or item_tokens.abandon_only(description):
            return None
        if not _sc_install(family, description):
            return None
        return _sc_size(family, description)

    def price(self, tab, family, unit, quantity, description, to_year, market):
        """(price per unit, info) from the curve at the tables' date, or None (out of scope, too little history,
        or a size outside the family's fitted range)."""
        s_ = self.in_scope(family, unit, quantity, description)
        if s_ is None:
            return None
        F = self.fit(tab, getattr(tab, "D", None) or NEVER, to_year, market)
        if not F or family not in F:
            return None
        f = F[family]
        if not (f["size_lo"] * (1.0 - 1e-9) <= s_ <= f["size_hi"] * (1.0 + 1e-9)):
            return None                            # no extrapolation beyond the history's sizes
        g_ = _sc_group(family, description)
        muni = (market or "").strip().lower() == "municipal"
        d_ = f["off"].get(g_, 0.0)
        lp = f["a"] + f["b"] * math.log(s_) + f["c"] * math.log(quantity) + (f["g"] if muni else 0.0) + d_
        return math.exp(lp), {"a": f["a"], "b_size": f["b"], "c_qty": f["c"], "muni": f["g"], "group": list(g_),
                              "offset": d_, "n_group": f["gn"].get(g_, 0), "n_family": f["n"],
                              "lettings_family": f["lets"], "size": s_, "reader": _SC_FAMS[family][0],
                              "s2": f["s2"], "cut": f["cut"]}


def _sc_apply(tab, out, family, unit, quantity, description, to_year, market):
    """agent sizecurve (SIZE_CURVE): the bound on the outermost price of an in-scope line (out, in place)."""
    cf = SIZE_CURVE
    if (market or "").strip().lower() not in cf.get("markets", ("municipal",)):
        return
    sc = getattr(tab, "size_curve", None)
    if sc is None:
        return
    pk = out.get("price_key") or ""
    p0 = out.get("price")
    if not p0 or p0 <= 0 or pk.startswith("pipe_curve"):
        return
    n = int(out.get("n_projects") or 0)
    if pk in _PC_CLOSE and (cf.get("close", "thin") != "thin" or n >= int(cf.get("n_thin", 5))):
        return                                    # a deep (or, close "none", any) same-item match keeps its price
    r = sc.price(tab, family, unit, quantity, description, to_year, market)
    if r is None:
        return
    scv, info = r
    fac = float(cf.get("factor", 2.0))
    if abs(math.log(p0 / scv)) > math.log(fac):
        info.update({"curve_price": scv, "tier_key": pk or None, "tier_price": p0, "tier_n": n, "mode": "bound"})
        out["price"] = scv
        out["price_key"] = "size_curve_bound"
        out["usable"] = "yes"
        out["size_curve"] = info
        out["why"].append("SIZE_CURVE: the %s price %.2f is more than x%g away from the %s size curve %.2f (%s %g); "
                          "the curve's price is used" % (pk, p0, fac, family, scv, info["reader"], info["size"]))


def item_market_price(tab, family, unit, quantity, size_bucket="",
                      to_year=None, market="municipal",
                      description="", size_in=None, bid_date=None):
    """agent pipecurve: _item_market_price_cl (the tiers, CITY_LEVEL); under PIPE_CURVE the outermost call's price
    of a pipe line goes through _pc_apply (recursive calls of the thin blends and the semantic gate are left
    alone)."""
    if not PIPE_CURVE and not SIZE_CURVE:
        return _item_market_price_cl(tab, family, unit, quantity, size_bucket, to_year, market, description,
                                     size_in, bid_date=bid_date)
    _PC_DEPTH[0] += 1
    try:
        out = _item_market_price_cl(tab, family, unit, quantity, size_bucket, to_year, market, description,
                                    size_in, bid_date=bid_date)
    finally:
        _PC_DEPTH[0] -= 1
    if _PC_DEPTH[0] == 0:
        if PIPE_CURVE:
            _pc_apply(tab, out, family, unit, quantity, _f(size_in), description, to_year, market)
        if SIZE_CURVE:                                   # agent sizecurve
            _sc_apply(tab, out, family, unit, quantity, description, to_year, market)
    return out


def _item_market_price_cl(tab, family, unit, quantity, size_bucket="",
                          to_year=None, market="municipal",
                          description="", size_in=None, bid_date=None):
    """agent citylevel: _item_market_price0 (the tiers); for a municipal line under CITY_LEVEL or
    CITY_LEVEL_RECORD the TxDOT share of the lettings behind its price goes into the trace ("city_level"), and
    under CITY_LEVEL the outermost call (not a thin blend's classic price) multiplies the price by R ** s."""
    if not _cl_on() or (market or "").strip().lower() != "municipal":
        return _item_market_price0(tab, family, unit, quantity, size_bucket, to_year, market, description,
                                   size_in, bid_date=bid_date)
    _CL_DEPTH[0] += 1
    try:
        out = _item_market_price0(tab, family, unit, quantity, size_bucket, to_year, market, description,
                                  size_in, bid_date=bid_date)
    finally:
        _CL_DEPTH[0] -= 1
    ref = out.pop("_cl_ref", None)               # never left in a trace (it holds a frozenset)
    c = _cl_line_share(tab, out, ref)
    if c is None and out.get("city_level") is not None:
        c = out["city_level"]                    # LINETAIL's refusal path returns an inner call's out
    if c is not None:
        out["city_level"] = c
        if CITY_LEVEL and _CL_DEPTH[0] == 0:
            _cl_apply(tab, out, family, c)
    return out


def _item_market_price0(tab, family, unit, quantity, size_bucket="",
                        to_year=None, market="municipal",
                        description="", size_in=None, bid_date=None):
    """The ALL-BIDS market unit price for one pay item, escalated and
    quantity-adjusted.  No discount here -- that belongs on the total.
    size_in: the line's own parsed size (F1, see SizeCells).  bid_date: the
    schedule's bid date (CITY_RECENT's window end on the published tables)."""
    out = {"family": family, "unit": unit, "quantity": quantity,
           "price": None, "why": [], "usable": None, "price_key": None}
    _QS_LINE["family"] = family                 # agent qslope: the family slope of this line
    # the band and family tables key a removal-only line apart (family_key)
    fk = family_key(family, description)

    # Tier 0: token identity.  Jaccard-weighted median over the reference
    # cells whose words match this item's, in the same unit and quantity band,
    # with dimensions as a hard constraint (18-inch pipe is not 24-inch pipe
    # however many trade words they share).
    qb0 = qty_shape.band_of(quantity) if quantity and quantity > 0 else ""
    smx = (_sm_line(tab, family, unit, description, market, size_in)
           if SIZE_MATCH else None)             # agent size
    if qb0 and unit and tab.ref_tok:
        t = item_tokens.tokens(description or "")
        if t:
            if CLOSE_FIRST:                      # rounds 22-23: the same item
                cf = _close_first(tab, t, unit, qb0, quantity, to_year,
                                  market, sm=smx, bid_date=bid_date)
                if cf is not None and BLEND_THIN:   # round 29
                    _blend_thin(cf, tab, family, unit, quantity, size_bucket,
                                to_year, market, description, size_in)
                if cf is not None:
                    out.update(cf["out"])
                    out["why"].append(cf["why"])
                    return out
            if SEM_ORDER and SEM_ORDER.get("close_thr"):   # agent semorder: a very close semantic match
                sm = _sem_order_close(tab, family, unit, quantity, size_bucket, to_year, market,
                                      description, size_in, qb0)
                if sm is not None:
                    out.update(sm["out"])
                    out["why"].append(sm["why"])
                    return out
            cand = set()
            for w in t:
                for k in tab.tok_inv.get(unit, {}).get(w, ()):
                    if k[2] == qb0:
                        cand.add(k)
            hits, hk_ = [], []
            lt_tw = _lt_words(t) if _lt_cfg(market, "tok_word") else None
            for k in cand:
                j = item_tokens.similar(t, k[0])
                if j <= 0:
                    continue
                if lt_tw is not None and not (lt_tw & _lt_words(k[0])):
                    continue                     # agent linetail: a numbers-only match
                row = tab.ref_tok[k]
                pv = _f(row.get("price_median"))
                np_ = _f(row.get("n_projects")) or 0
                if pv and pv > 0 and np_ >= 2:
                    hits.append((j, pv, row))
                    hk_.append(k)
            sm_tok = 0
            if smx is not None and hits:         # agent size: SIZE_MATCH
                hits, sm_tok = _sm_hits(tab, smx, hits, hk_)
            if hits:
                # T1 (C4, TxDOT): an exact word-set cell (Jaccard 1; at most
                # one: the cells are keyed by word set, unit and band) with
                # >= C4_MIN_N lettings prices the line by itself
                exact = None
                if TXDOT_C4D1 and (market or "").strip().lower() == "txdot":
                    ex = [h for h in hits if h[0] >= 1.0 and
                          (_f(h[2].get("n_projects")) or 0) >= C4_MIN_N]
                    exact = ex[0] if ex else None
                # Equal-price cells can carry different vintages, and a sort
                # on price alone left the pick to the candidate SET's order,
                # which moves with PYTHONHASHSEED: 37-38 of 241 public
                # municipal lettings changed total between runs with another
                # hash seed, by up to 0.85%.
                hits.sort(key=lambda x: (x[1],
                                         _f(x[2].get("vintage_year")) or 0.0,
                                         x[2].get("tok") or ""))
                tw = sum(h[0] for h in hits)
                acc = 0.0
                pick = hits[len(hits) // 2]
                for h in hits:
                    acc += h[0]
                    if acc >= tw / 2:
                        pick = h
                        break
                if exact is not None:
                    pick = exact
                    out["token_exact_rule"] = True
                p = pick[1]
                row = pick[2]
                if row.get("cell_market") == "municipal":
                    out["muni_cell"] = True        # MC
                out["price_key"] = "token_jaccard"
                if sm_tok:
                    out["size_match"] = {"rule": "dropped" if sm_tok == 1
                                         else "scaled", "k": smx[2]}
                out["token_match_jaccard"] = round(pick[0], 4)
                out["token_candidates"] = len(hits)
                out["usable"] = row.get("usable")
                out["n_projects"] = _f(row.get("n_projects"))
                out["n_owners"] = _f(row.get("n_owners"))
                out["qty_band"] = qb0
                v = row.get("vintage_year")
                esc = escalation(tab, v, to_year, market) if to_year else None
                if esc and esc.get("factor"):
                    p *= esc["factor"]
                    out["escalation"] = esc["factor"]
                    out["escalation_basis"] = esc["basis"]
                    if esc.get("borrowed"):
                        out["why"].append("escalation BORROWED from %s"
                                          % esc["basis"])
                    if esc.get("carried_from"):
                        out["why"].append(_carry_note(esc, to_year))
                elif to_year:
                    out["why"].append("no index path %s -> %s" % (v, to_year))
                out["vintage_year"] = v
                out["price"] = p
                out["why"].append(
                    "matched on item words, Jaccard %.2f over %d candidate "
                    "cells" % (pick[0], len(hits)))
                if _cl_on():                     # agent citylevel: the cell behind the price
                    out["_cl_ref"] = ("tok", (frozenset((row.get("tok") or "").split()), unit, qb0))
                return out

    # Round 24 (FALLBACK_CLOSE): a wider word match before the family tables.
    if FALLBACK_CLOSE and qb0 and unit and tab.ref_tok:
        t_fb = item_tokens.tokens(description or "")
        if t_fb:
            cf = _close_first(tab, t_fb, unit, qb0, quantity, to_year, market,
                              cfg=FALLBACK_CLOSE, tag="token_near",
                              label="similar item", sm=smx)
            if cf is not None and BLEND_THIN:       # round 29
                _blend_thin(cf, tab, family, unit, quantity, size_bucket,
                            to_year, market, description, size_in)
            if cf is not None:
                out.update(cf["out"])
                out["why"].append(cf["why"])
                return out

    # SEMANTIC_SAME: the semantic same item, before the family-based tiers
    # (band / family / size)
    if SEMANTIC_SAME and qb0 and unit \
            and getattr(tab, "sem_kind", None) is not None \
            and ((market or "").strip().lower() in SEMANTIC_SAME.get(
                "markets", ("municipal",)) or _sem_tx(market) is not None):
        sm = _semantic_same(tab, description, unit, quantity, to_year, market)
        if sm is not None and sm.get("lt_refused"):     # agent linetail
            g_ = globals()
            old_ = g_["SEMANTIC_SAME"]
            g_["SEMANTIC_SAME"] = None
            try:
                cls_ = item_market_price(tab, family, unit, quantity, size_bucket,
                                         to_year, market, description, size_in)
            finally:
                g_["SEMANTIC_SAME"] = old_
            if cls_.get("price"):
                cls_["lt_sem_refused"] = True
                cls_["why"].append("LINETAIL: every semantic description refused by "
                                   "the identity guards; priced by the tiers below")
                return cls_
            sm = sm["plain"]
            if sm is not None:
                sm["out"]["lt_sem_kept"] = True
        if sm is not None:
            _blend_sem(sm, tab, family, unit, quantity, size_bucket, to_year,
                       market, description, size_in)
            out.update(sm["out"])
            out["why"].append(sm["why"])
            return out

    # Tier 1: the band-keyed reference, where it has >= 2 lettings behind it.
    # Priced from other lettings' items in the SAME quantity band rather than
    # from a pooled median scaled into that band -- measured 4 points better on
    # municipal and 19 on TxDOT, matched population, leave-one-letting-out.
    # F1 trigger: a sized line whose family+unit has NO usable band cell for
    # its size bucket in any quantity band never takes the unsized cell.
    f1 = False
    si = getattr(tab, "size_cells", None) if SIZE_FALLBACK else None
    if si is not None and size_bucket and unit and family:
        if size_in is not None and size_in > 0 \
                and not _band_has_size(tab, fk, unit, size_bucket):
            if F1_PIPE_ONLY and _municipal(market) \
                    and not _f1p_ok(family, description, size_in):
                out["f1p_blocked"] = True           # F1P: not pipe-like
            else:
                f1 = True
                out["f1"] = {"size": size_in}
    qb = qty_shape.band_of(quantity) if quantity and quantity > 0 else ""
    rb_row = None
    if qb and tab.ref_band:
        rb_row = tab.ref_band.get((fk, unit, size_bucket, qb))
        _kb13 = (fk, unit, size_bucket, qb)
        if rb_row is None and not f1:          # F1: never the unsized cell
            rb_row = tab.ref_band.get((fk, unit, "", qb))
            _kb13 = (fk, unit, "", qb)
        if rb_row is not None and (_f(rb_row.get("n_projects")) or 0) < 2:
            rb_row = None
    if rb_row is not None:
        p = _f(rb_row.get("price_median"))
        if p and p > 0:
            if rb_row.get("cell_market") == "municipal":
                out["muni_cell"] = True            # MC
            out["price_key"] = "family+unit+size+band"
            out["usable"] = rb_row.get("usable")
            out["n_projects"] = _f(rb_row.get("n_projects"))
            out["n_owners"] = _f(rb_row.get("n_owners"))
            out["qty_band"] = qb
            v = rb_row.get("vintage_year")
            esc = escalation(tab, v, to_year, market) \
                if to_year else None
            if esc and esc.get("factor"):
                p *= esc["factor"]
                out["escalation"] = esc["factor"]
                out["escalation_basis"] = esc["basis"]
                if esc.get("borrowed"):
                    out["why"].append("escalation BORROWED from %s"
                                      % esc["basis"])
                if esc.get("carried_from"):
                    out["why"].append(_carry_note(esc, to_year))
            elif to_year:
                out["why"].append("no index path %s -> %s" % (v, to_year))
            out["vintage_year"] = v
            if smx is not None:                  # agent size: SIZE_MATCH bucket
                p = _sm_bucket(tab, smx, out, p, _kb13[0], unit, _kb13[2])
            out["price"] = p
            # No band shape adjustment here, on purpose: the band is already
            # in the key, so applying a multiplier on top would move the price
            # out of the band it was just measured in.
            if MUNI_TXDOT_LEVEL:
                _r13_level(tab, out, "band", _kb13, fk, market)
            if _cl_on():                         # agent citylevel: the cell behind the price
                out["_cl_ref"] = ("band", _kb13)
            return out

    # Tier 2: the pooled family median, scaled into this item's band.
    if not unit:
        # Distinguish a parse failure from a coverage gap: "no price_reference
        # entry" sends the reader hunting for missing data when the line item
        # simply has no unit on it.
        out["why"].append("no unit on this line item -- cannot be priced")
        return out
    if not family:
        out["why"].append("no item_family on this line item -- cannot be "
                          "priced")
        return out
    f1_factor = None
    if f1:
        # F1: the nearest sized cell of the same family+unit, nearest in
        # |ln(size / size_ref)| (ties: more lettings, then bucket label),
        # scaled by (size / size_ref) ** k; then quantity shape and
        # escalation exactly as below.
        D = getattr(tab, "D", None)
        # chosen on the pooled table; MC takes the chosen cell's municipal
        # row below when it qualifies; T2 drops cells under T2_MIN lettings
        sel = getattr(tab.ref, "pooled", tab.ref)
        t2 = FAMILY_CELL_T2 and _municipal(market)
        cands, t2_drop = [], []
        for key in si.sized.get((fk, unit), ()):
            r_ = sel.get(key)
            if r_ is None:
                continue
            sr = si.size_ref(key, D)
            if not sr or sr <= 0:
                continue
            pm = _f(r_.get("price_median"))
            if not pm or pm <= 0:
                continue
            c_ = (abs(math.log(size_in / sr)),
                  -(_f(r_.get("n_projects")) or 0), key[2], key, r_, sr)
            if t2 and (_f(r_.get("n_projects")) or 0) < T2_MIN:
                t2_drop.append(c_)                  # T2: under 2 lettings
                continue
            cands.append(c_)
        if t2_drop and (not cands or min(t2_drop) < min(cands)):
            out["t2_skipped"] = True
        if not cands:
            # no sized cell: the unsized cell is not used, and the token tier
            # (tried first) found nothing -- the line stays unpriced
            out["f1"]["no_sized_cell"] = True
            out["why"].append("F1: no sized cell of this family+unit; the "
                              "unsized cell is not used and the token tier "
                              "found nothing")
            if fk != family and tab.ref.get((fk, unit, "")) is None:
                out["removal_no_cell"] = True
                if fk.endswith(ABANDON_SUFFIX):
                    out["abandon_no_cell"] = True        # AB2 (round 17)
            return out
        c = min(cands)
        _k13 = c[3]
        row, sr = c[4], c[5]
        row = tab.ref.get(c[3], row)          # MC: municipal row if it qualifies
        k, kinfo = si.k_at(fk, unit, D)
        f1_factor = (size_in / sr) ** k
        out["f1"].update({"ref_key": c[3], "size_ref": sr, "k": k,
                          "k_src": kinfo["src"], "k_n": kinfo.get("n"),
                          "k_sizes": kinfo.get("sizes"),
                          "k_lettings": kinfo.get("lettings"),
                          "factor": f1_factor})
        out["why"].append("F1: size %g not in any band; nearest sized cell %r "
                          "(size %.3g) x (%g/%.3g)^%.3f" % (
                              size_in, c[3][2], sr, size_in, sr, k))
    else:
        row = tab.ref.get((fk, unit, size_bucket))
        _k13 = (fk, unit, size_bucket)
        if row is not None and FAMILY_CELL_T2 and _municipal(market) \
                and (_f(row.get("n_projects")) or 0) < T2_MIN:
            row = None                              # T2: fall through
            out["t2_skipped"] = True
    if row is None and not f1:
        # "" is not a neutral bucket, it is the leftovers: rows whose size was
        # not parsed. Prefer the best-evidenced vetted bucket for this
        # family+unit over it, and say which was substituted.
        cands = [(k, v) for k, v in tab.ref.items()
                 if k[0] == fk and k[1] == unit]
        vetted = [(k, v) for k, v in cands
                  if (v.get("usable") == "yes" and k[2])]
        pick = max(vetted, key=lambda kv: _f(kv[1].get("n_projects")) or 0)             if vetted else None
        if pick is not None:
            row = tab.ref.get(pick[0], pick[1])   # MC: municipal row if it qualifies
            _k13 = pick[0]
            out["why"].append("size_bucket %r not in the reference; "
                              "substituted the best-evidenced bucket %r (%s "
                              "projects)" % (size_bucket, pick[0][2],
                                             pick[1].get("n_projects")))
        else:
            row = tab.ref.get((fk, unit, ""))
            _k13 = (fk, unit, "")
            if row is not None and FAMILY_CELL_T2 and _municipal(market) \
                    and (_f(row.get("n_projects")) or 0) < T2_MIN:
                row = None                          # T2: fall through
                out["t2_skipped"] = True
            if row is not None:
                out["why"].append(
                    "size_bucket %r not in the reference; fell back to the "
                    "UNSIZED bucket, which is the rows whose size could not "
                    "be parsed" % (size_bucket,))
    if row is None:
        out["why"].append("no price_reference entry")
        if fk != family:
            # a removal-only line with no removal cell: estimate() gives it
            # the schedule's typical line, never a new-work price
            out["removal_no_cell"] = True
            if fk.endswith(ABANDON_SUFFIX):
                out["abandon_no_cell"] = True            # AB2 (round 17)
        return out
    out["price_key"] = "f1_nearest_size" if f1 else "family+unit+size"
    if row.get("cell_market") == "municipal":
        out["muni_cell"] = True                    # MC
    base = _f(row.get("price_median"))
    if not base or base <= 0:
        out["why"].append("price_median missing")
        return out
    out["usable"] = row.get("usable")
    out["n_projects"] = _f(row.get("n_projects"))
    out["n_owners"] = _f(row.get("n_owners"))
    p = base
    if f1_factor is not None:
        p *= f1_factor
    elif smx is not None:                        # agent size: SIZE_MATCH bucket
        p = _sm_bucket(tab, smx, out, p, _k13[0], unit, _k13[2])

    # quantity shape, relative to the band the reference price sits in
    ref_qty = _f(row.get("qty_median"))
    if TIER_FACTORS and ("qrel" in (TIER_FACTORS.get("split") or ()) or RECORD_LINES_X):
        out["tf2_ref_qty"] = ref_qty               # agent tier2
    rb = qty_shape.band_of(ref_qty) if ref_qty and ref_qty > 0 else ""
    if qb and rb and qb != rb:
        a = tab.shape.get((family, unit, qb))
        b = tab.shape.get((family, unit, rb))
        ma, mb = _f(a.get("shape_multiplier")) if a else None, \
            _f(b.get("shape_multiplier")) if b else None
        if ma and mb and mb > 0:
            p *= ma / mb
            out["qty_factor"] = ma / mb
            dist = abs(qty_shape.BAND_INDEX.get(qb, 0)
                       - qty_shape.BAND_INDEX.get(rb, 0))
            out["qty_sigma"] = tab.borrow_sigma.get(dist)
            out["why"].append("quantity band %s vs reference %s" % (qb, rb))
        else:
            out["why"].append("no shape multiplier for band %s; quantity "
                              "effect NOT applied" % qb)
    out["qty_band"] = qb

    v = row.get("vintage_year")
    esc = escalation(tab, v, to_year, market) if to_year else None
    if esc and esc.get("factor"):
        p *= esc["factor"]
        out["escalation"] = esc["factor"]
        out["escalation_basis"] = esc["basis"]
        if esc.get("borrowed"):
            # Loud, because the two markets do not escalate alike and this is
            # the step that silently substitutes one for the other.
            out["why"].append(
                "escalation BORROWED from %s%s -- DFW municipal and statewide "
                "do not move together" % (esc["basis"],
                                          "" if esc.get("market_arm_found")
                                          else "; no municipal arm in the "
                                               "index at all"))
        if esc.get("carried_from"):
            out["why"].append(_carry_note(esc, to_year))
    elif to_year:
        extra = ""
        if esc and not esc.get("market_arm_found"):
            extra = " (index has arms %r, none matching this market)" % (
                esc.get("available_markets"),)
        out["why"].append("no index path %s -> %s; price left at vintage%s"
                          % (v, to_year, extra))
    out["vintage_year"] = v
    out["price"] = p
    if MUNI_TXDOT_LEVEL:
        _r13_level(tab, out, "fam", _k13, fk, market)
    if _cl_on():                                 # agent citylevel: the cell behind the price
        out["_cl_ref"] = ("fam", _k13)
    return out


def estimate(tab, items, n_bidders, market="municipal", to_year=None,
             target=None, discount_f=None):
    """items: [{family, unit, quantity, size_bucket?}]  ->  expected low bid.

    Returns the market total, the discount actually used, the point estimate
    and a calibrated interval -- plus a per-item trace, because an estimate
    nobody can take apart is an estimate nobody can defend in a bid review.

    Coverage scope (COVERAGE_SCOPE): lines coverage.py names are not priced
    and come back under `uncovered`; P50/P80 cover the rest; not_covered
    (the rule above COVERAGE_SCOPE) gives no estimate at all.  An item may
    carry `desc_norm` (else its description is folded) and `quote`.

    discount_f (rule EF): the competition discount to use instead of f(n)
    (and TxDOT's D1 value), for both halves -- the web app passes
    expected_discount() when the user gives no bidder count.  None: f(n).
    """
    # The market argument picks the discount table, so a typo in it silently
    # swaps DFW municipal work onto the statewide highway discount.  Validate
    # rather than default.
    mk = (market or "").strip().lower()
    if mk not in ("municipal", "txdot"):
        raise ValueError(
            "market must be 'municipal' or 'txdot', got %r -- it selects the "
            "competition discount table and a wrong value changes the "
            "estimate" % (market,))
    market = mk
    # MC: a municipal line reads the municipal-only cells first
    ptab = (_MuniView(tab) if (MUNI_CELLS and market == "municipal"
                               and getattr(tab, "ref_m", None) is not None)
            else tab)

    # coverage: which lines are not covered (an allowance-like line whose
    # amount is given stays owner-set money), and is the whole schedule?
    ucls = [None] * len(items)
    if COVERAGE_SCOPE:
        for i, it in enumerate(items):
            dn = it.get("desc_norm")
            c = line_coverage(it.get("description") if dn is None else dn,
                              it.get("family"), it.get("unit"))
            if c and owner_fixed_amount(it) and allowance_like(
                    it.get("family"), it.get("unit"),
                    it.get("description") or ""):
                c = None
            ucls[i] = c
    n_unc = sum(1 for c in ucls if c)
    whole = [i for i, c in enumerate(ucls) if c and is_whole_facility(
        items[i].get("description") if items[i].get("desc_norm") is None
        else items[i].get("desc_norm"), items[i].get("unit"))]
    not_covered = bool(n_unc) and (n_unc > len(items) / 2.0
                                   or (WHOLE_FACILITY_RULE and bool(whole)))
    uncov, uidx, quoted = [], {}, 0.0
    for i, it in enumerate(items):
        if not ucls[i]:
            continue
        qa = uncovered_quote(it)
        uidx[i] = {"item": it.get("item_no") or "",
                   "description": it.get("description") or "",
                   "class": ucls[i], "quantity": _f(it.get("quantity")),
                   "unit": it.get("unit") or "", "status": COVERAGE_STATUS,
                   "quote": qa, "whole_facility": i in whole}
        uncov.append(uidx[i])
        quoted += qa or 0.0

    trace = []
    total = 0.0
    fixed_total = 0.0
    priced = unpriced = n_fixed = 0
    for i, it in enumerate(items):
        q = _f(it.get("quantity"), 0.0) or 0.0
        if ucls[i] or not_covered:
            u = uidx.get(i)
            trace.append({
                "item": it.get("item_no") or it.get("description") or "",
                "family": it.get("family") or "", "unit": it.get("unit") or "",
                "quantity": q, "price": None,
                "price_key": "uncovered" if ucls[i] else "not_covered",
                "uncovered": ucls[i], "quote": u["quote"] if u else None,
                "usable": "uncovered", "allowance_like": False,
                "why": [("%s (%s): no comparable history, not priced%s"
                         % (COVERAGE_STATUS, ucls[i],
                            "; quote %.2f at face value" % u["quote"]
                            if u and u["quote"] else ""))
                        if ucls[i] else
                        "not priced: the schedule as a whole is not covered"]})
            continue
        fx = owner_fixed_amount(it)
        if fx:
            # Owner-set money is copied into every bid, not bid: face value,
            # outside the competition discount (see ALLOWANCE_UNITS).
            trace.append({
                "item": it.get("item_no") or it.get("description") or "",
                "family": it.get("family") or "", "unit": it.get("unit") or "",
                "quantity": q, "price": None, "fixed_amount": fx,
                "price_key": "owner_fixed", "usable": "yes",
                "allowance_like": True,
                "why": ["owner-set amount %.2f taken at face value; not "
                        "estimated and not discounted" % fx]})
            if it.get("identical_bids"):
                trace[-1]["identical_bids"] = True  # D (back-tests)
            fixed_total += fx
            priced += 1
            n_fixed += 1
            continue
        if LS_USER_PRICED and scope_lump_sum(it.get("family"), it.get("unit"),
                                             it.get("description") or ""):
            # a lump sum is the user's price, never the model's (the owner,
            # 2026-11-29): no tier, no typical-line rule, no T1 share
            trace.append({
                "item": it.get("item_no") or it.get("description") or "",
                "family": it.get("family") or "", "unit": it.get("unit") or "",
                "quantity": q, "price": None, "price_key": None,
                "usable": "no", "n_projects": 0, "lump_sum_user": True,
                "allowance_like": allowance_like(it.get("family"), it.get("unit"),
                                                 it.get("description") or ""),
                "why": ["lump sum"]})
            unpriced += 1
            continue
        r = item_market_price(ptab, it["family"], it["unit"], q,
                              it.get("size_bucket") or "", to_year, market,
                              it.get("description") or "",
                              _f(it.get("size_in")),
                              bid_date=(target or {}).get("date"))
        r["item"] = it.get("item_no") or it.get("description") or ""
        r["allowance_like"] = allowance_like(it.get("family"), it.get("unit"),
                                             it.get("description") or "")
        trace.append(r)
        if r["price"] and q > 0:
            total += r["price"] * q
            priced += 1
        else:
            unpriced += 1

    # A removal-only line whose own (#rm) cells are all empty gets this
    # schedule's TYPICAL line amount: the median market-level amount of its
    # directly priced, non-LS, non-owner-set lines (the rule registered with
    # the removal identity; see family_key).  Pre-bid: it uses only this
    # schedule's own estimated lines.
    if not_covered:
        return _not_covered_out(items, trace, uncov, quoted, n_unc, whole)
    todo = [t for t in trace if TYPICAL_LINE_FILL and t.get("removal_no_cell")
            and not t.get("price") and (t.get("quantity") or 0) > 0]
    if todo:
        amts = [t["price"] * t["quantity"] for t in trace
                if t.get("price") and (t.get("quantity") or 0) > 0
                and not t.get("fixed_amount")
                and not t.get("typical_line_imputed")
                and (t.get("unit") or "").strip().upper() != "LS"]
        if amts:
            a = statistics.median(amts)
            for t in todo:
                t["price"] = a / t["quantity"]
                t["typical_line_imputed"] = True
                t["price_key"] = "removal_typical_line"
                t["why"].append("%s line with no %s reference "
                                "cell: priced at this schedule's typical line "
                                "amount %.2f" % ((
                                    ("abandon-only", "abandonment")
                                    if t.get("abandon_no_cell") else
                                    ("removal-only", "removal")) + (a,)))
                priced += 1
                unpriced -= 1
            total = 0.0
            for t in trace:
                if t.get("fixed_amount"):
                    continue
                if t.get("price") and (t.get("quantity") or 0) > 0:
                    total += t["price"] * t["quantity"]

    # T1 (C4, TxDOT): mobilization priced as a share of the rest of the
    # schedule: r(D) x S split evenly over the mobilization lines, S = the
    # priced non-owner-set, non-mobilization lines (all-bids level,
    # escalated, before the discount), r from >= MOB_MIN_LETTINGS lettings
    # before D.  D = the schedule's bid date (target["date"]), else the
    # tables' date, else today -- the date the comparables use.
    t1 = getattr(tab, "t1", None) if (TXDOT_C4D1 and market == "txdot") \
        else None
    D_t1 = ((target or {}).get("date") or getattr(tab, "D", None)
            or _dt.date.today().isoformat())
    if t1 is not None:
        S, mob = 0.0, []
        for i, (it, t) in enumerate(zip(items, trace)):
            if t.get("fixed_amount") or t.get("uncovered"):
                continue
            if t.get("lump_sum_user"):
                continue                   # the user's price (LS_USER_PRICED)
            if it.get("family") == "mobilization":
                mob.append(i)
                continue
            q = _f(it.get("quantity"), 0.0) or 0.0
            if t.get("price") and q > 0:
                S += t["price"] * q
        rv, nl = t1.mob.at(D_t1) if (S > 0 and mob) else (None, 0)
        if rv is not None and nl >= MOB_MIN_LETTINGS:
            amt = rv * S / len(mob)
            for i in mob:
                q = _f(items[i].get("quantity"), 0.0) or 0.0
                qe = q if q > 0 else 1.0
                t = trace[i]
                if not (t.get("price") and q > 0):
                    priced += 1
                    unpriced -= 1
                t["price_before_ratio"] = t.get("price")
                t["price"] = amt / qe
                t["quantity_effective"] = qe
                t["price_key"] = "mobilization_ratio"
                t["mobilization_ratio"] = rv
                t["mobilization_base"] = S
                t["why"].append("T1: mobilization = %.4f x %.2f (the rest of "
                                "the schedule) over %d line(s); ratio from %d "
                                "earlier lettings" % (rv, S, len(mob), nl))
            total = 0.0
            for it, t in zip(items, trace):
                if t.get("fixed_amount"):
                    continue
                q = t.get("quantity_effective") or (
                    _f(it.get("quantity"), 0.0) or 0.0)
                if t.get("price") and q > 0:
                    total += t["price"] * q

    # AGENT TXSHARE (JOB_SHARE, TxDOT): a share item's lines priced as its share of the schedule's other eligible
    # lines: S0 = the priced eligible lines that are not share items (market level, before the discount), each
    # share item present gets s_i (JobShare at D_t1, the class of S0), T = S0 / (1 - sum s_i), its amount
    # s_i x T spread over its lines by quantity ("blend": "ivw" -- blended with the tiers' unit price).
    js_ = (getattr(t1, "share", None)
           if (t1 is not None and JOB_SHARE and market in JOB_SHARE.get("markets", ()))
           else None)
    if js_ is not None:
        grp_ = collections.OrderedDict()
        rest_ = []
        for i, (it, t) in enumerate(zip(items, trace)):
            if t.get("fixed_amount") or t.get("uncovered") or t.get("lump_sum_user"):
                continue
            q_ = _f(it.get("quantity"), 0.0) or 0.0
            if q_ <= 0:
                continue
            dn_ = (it.get("desc_norm") if it.get("desc_norm") is not None
                   else (it.get("description") or "")).strip()
            k_ = (dn_, it.get("unit") or "")
            if js_.sel(k_, D_t1) is not None:
                grp_.setdefault(k_, []).append((i, q_))
            elif t.get("price"):
                rest_.append(t["price"] * q_)
        S0_ = sum(rest_)
        if grp_ and S0_ > 0:
            inf_ = {k: js_.share(k, D_t1, S0_) for k in grp_}
            # agent share2 ("csel"): a selected item without a share in its own size class keeps its unit price
            # and its amount joins the job's base (0 under SHBL, where every selected item has a share)
            A0_ = sum(trace[i_]["price"] * q_ for k, v in inf_.items() if not v for i_, q_ in grp_[k]
                      if trace[i_].get("price"))
            inf_ = {k: v for k, v in inf_.items() if v}
            ssum_ = sum(v["share"] for v in inf_.values())
            if inf_ and ssum_ < 0.5:
                S0_ = S0_ + A0_
                T_ = S0_ / (1.0 - ssum_)
                bl_ = JOB_SHARE.get("blend") == "ivw"
                for k, v in inf_.items():
                    Q_ = sum(q for _, q in grp_[k])
                    p_sh = v["share"] * T_ / Q_
                    for i, q_ in grp_[k]:
                        t = trace[i]
                        p0 = t.get("price")
                        pn = (math.exp(v["w"] * math.log(p_sh) + (1.0 - v["w"]) * math.log(p0))
                              if (bl_ and p0) else p_sh)
                        if not p0:
                            priced += 1
                            unpriced -= 1
                        t["price_before_share"] = p0
                        t["price"] = pn
                        t["price_key"] = "job_share_blend" if (bl_ and p0) else "job_share"
                        t["usable"] = "yes"
                        t["job_share"] = {"item": list(k), "share": v["share"], "base": S0_,
                                          "total": T_, "n": v["n"], "n_used": v["n_used"],
                                          "scope": v["scope"], "class": v["class"],
                                          "w": v["w"] if (bl_ and p0) else 1.0,
                                          "unit_price_share": p_sh, "unit_price_tiers": p0}
                        t.setdefault("why", []).append(
                            "job share (TxDOT): %.2f%% of the job (%s lettings%s before %s); the other "
                            "eligible lines %.2f, the job %.2f -> %.2f over %g %s%s"
                            % (100 * v["share"], v["n_used"],
                               (" in its size class" if v["scope"] == "class" else
                                (" nearest in size" if v["scope"] == "near" else "")), D_t1,
                               S0_, T_, v["share"] * T_, Q_, it_unit_(items[i]),
                               ("; blended with the tiers' %.2f/unit at weight %.2f" % (p0, v["w"]))
                               if (bl_ and p0) else ""))
                total = 0.0
                for it, t in zip(items, trace):
                    if t.get("fixed_amount"):
                        continue
                    q_ = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
                    if t.get("price") and q_ > 0:
                        total += t["price"] * q_

    tf_cfg = TIER_FACTORS if (TIER_FACTORS and market in
                              TIER_FACTORS.get("markets", ())) else None
    tf_scale = None
    if tf_cfg is not None and getattr(tab, "tier_factors", None) is not None:
        D_tf = ((target or {}).get("date") or getattr(tab, "D", None)
                or _dt.date.today().isoformat())
        if tf_cfg.get("split"):                  # agents tier2 / tier2b
            g_tf = tab.tier_factors.at(D_tf, market, tf_cfg.get("k", 5.0),
                                       tf_cfg.get("nest", False), tf_cfg.get("k2"))
            ty_tf = _tf2_year(to_year, D_tf)     # the evidence's age is counted to this year
        else:
            g_tf = tab.tier_factors.at(D_tf, market, tf_cfg.get("k", 5.0))
        want = tf_cfg.get("tiers", "all")
        num_ = den_ = 0.0
        for it, t in zip(items, trace):
            if t.get("fixed_amount") or t.get("uncovered") or not t.get("price"):
                continue
            q_ = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
            if q_ <= 0:
                continue
            tr_ = tier_of(t.get("price_key"))
            if tf_cfg.get("split"):              # agents tier2 / tier2b: the finer key, else its tier
                kk_ = _tf2_key(t, it, tf_cfg, ty_tf)
                lg = (g_tf.get(kk_, g_tf.get(tr_, 0.0))
                      if (want == "all" or tr_ in want) else 0.0)
            else:
                lg = g_tf.get(tr_, 0.0) if (want == "all" or tr_ in want) else 0.0
            a_ = t["price"] * q_
            num_ += a_ * math.exp(lg)
            den_ += a_
            if tf_cfg.get("level") == "line" and lg:
                t["price_before_tier_factor"] = t["price"]
                t["price"] *= math.exp(lg)
                t["tier_factor"] = math.exp(lg)
        if tf_cfg.get("level") == "line":
            total = 0.0
            for it, t in zip(items, trace):
                if t.get("fixed_amount"):
                    continue
                q_ = t.get("quantity_effective") or (
                    _f(it.get("quantity"), 0.0) or 0.0)
                if t.get("price") and q_ > 0:
                    total += t["price"] * q_
        elif den_ > 0:
            tf_scale = num_ / den_

    out = {"market_total": total, "fixed_total": fixed_total,
           "n_fixed": n_fixed, "n_items": len(items), "priced": priced,
           "unpriced": unpriced, "trace": trace, "expected_low": None,
           "warnings": []}
    if COVERAGE_SCOPE:
        out.update({"not_covered": False, "uncovered": uncov,
                    "uncovered_share_lines": (n_unc / len(items)
                                              if items else 0.0),
                    "uncovered_quoted_total": quoted})
        if uncov:
            out["warnings"].append(_uncovered_warning(uncov, len(items)))
    # Nothing priced is a refusal, not a bid of zero.  A total of 0.00 printed
    # under "EXPECTED LOW BID" is the worst possible failure mode here.  Owner-
    # set amounts alone are not an estimate either: nobody bid them.
    if total <= 0:
        out["warnings"].append(
            "NOT A SINGLE item could be priced -- there is no estimate here, "
            "and the market total of %.2f is not one%s"
            % (total, (" (owner-set amounts of %.2f alone are not a bid)"
                       % fixed_total) if fixed_total else ""))
        return out
    if unpriced:
        out["warnings"].append(
            "%d of %d %sitems could not be priced; the total covers only the "
            "rest and is NOT a project estimate"
            % (unpriced, len(items) - n_unc, "covered " if n_unc else ""))

    # EVERY per-item degradation has to reach the caller.  `usable` was being
    # recorded in the trace and never checked, and the trace's own `why` notes
    # never reached `warnings`: over the 2,034-letting back-test, 1,972
    # lettings returned warnings == [] while 37.9% of the estimated dollars
    # came off reference rows the file itself flags thin / no / unclassified.
    # An estimate that looks clean while a third of its money rests on rows
    # marked unusable is worse than one that refuses.
    def _share(pred):
        d = sum((t["price"] or 0) * (t["quantity"] or 0)
                for t in trace if t.get("price") and pred(t))
        return d, (100.0 * d / total if total > 0 else 0.0)

    bad_d, bad_p = _share(lambda t: t.get("usable") != "yes")
    if bad_d > 0:
        n_bad = sum(1 for t in trace
                    if t.get("price") and t.get("usable") != "yes")
        out["warnings"].append(
            "%d items / %.1f%% of the money (%.2f) is priced off reference "
            "rows marked %s -- not usable='yes'. Treat this as an order of "
            "magnitude, not a bid."
            % (n_bad, bad_p, bad_d,
               "/".join(sorted({str(t.get("usable")) for t in trace
                                if t.get("price")
                                and t.get("usable") != "yes"}))))
    noshape_d, noshape_p = _share(
        lambda t: any("quantity effect NOT applied" in w or
                      "no shape multiplier" in w for w in t["why"]))
    if noshape_p >= 1.0:
        out["warnings"].append(
            "%.1f%% of the money had NO quantity adjustment applied -- the "
            "family has no band table, and unit price moves with quantity by "
            "more than it moves with anything else here" % noshape_p)
    noesc_d, noesc_p = _share(
        lambda t: any(w.startswith("no index path") for w in t["why"]))
    if noesc_p >= 1.0:
        out["warnings"].append(
            "%.1f%% of the money was NOT escalated -- no index path from its "
            "vintage to %s, so it is priced at its vintage"
            % (noesc_p, to_year))
    carry_d, carry_p = _share(
        lambda t: any(w.startswith("index carried flat") for w in t["why"]))
    if carry_p >= 1.0:
        out["warnings"].append(
            "%.1f%% of the money was escalated to %s on an index whose last "
            "row is earlier; that level was carried flat, so any move since "
            "is NOT in this estimate" % (carry_p, to_year))
    borrow_d, borrow_p = _share(
        lambda t: any("BORROWED" in w for w in t["why"]))
    if borrow_p >= 1.0:
        out["warnings"].append(
            "%.1f%% of the money was escalated on ANOTHER market's index; "
            "DFW municipal and statewide do not move together" % borrow_p)
    sub_d, sub_p = _share(
        lambda t: any("UNSIZED bucket" in w or "substituted the best" in w
                      for w in t["why"]))
    if sub_p >= 1.0:
        out["warnings"].append(
            "%.1f%% of the money is priced from a different size bucket than "
            "the item's own" % sub_p)
    out["degraded_dollar_share"] = round(bad_p / 100.0, 4)
    al_d, al_p = _share(lambda t: t.get("allowance_like"))
    if al_d > 0:
        n_al = sum(1 for t in trace
                   if t.get("price") and t.get("allowance_like"))
        out["warnings"].append(
            "%d item(s), %.1f%% of the money (%.2f), look like owner-set "
            "allowances or contingencies and were priced off OTHER projects' "
            "amounts -- give each one's amount (an 'amount' column, or the "
            "unit price on the line) so it is taken at face value"
            % (n_al, al_p, al_d))
    d = discount(tab, n_bidders, market)
    if not d:
        out["warnings"].append(
            "no competition discount within %d bins of %s bidders -- refusing "
            "to extrapolate; the market total above has NO discount in it"
            % (MAX_BIN_DISTANCE, n_bidders))
        return out
    if t1 is not None and total > 0:
        # T1 (D1, TxDOT): the discount of the earlier scored lettings with
        # this bidder class and this model size class, >= D1_MIN of them
        fv = t1.d1(n_bidders, total, D_t1)
        if fv is not None:
            d = dict(d, f=fv, d1=True)
        elif t1.loaded is False:
            out["warnings"].append(
                "T1: no D1 records (%s missing; calibrate_forward(write=True) "
                "writes it) -- the production f(n) is used" % T1_FILE)
    if discount_f is not None:
        # rule EF (agent nbid): no bidder count was given -- the expected
        # discount over the bidder counts of the schedule's history cell
        # (expected_discount), not f of the one count shown; the bin notes
        # below describe f(n)'s bin and do not apply to it
        d = dict(d, f=discount_f, expected=True, extrapolated=False)
    out["discount"] = d
    if d["extrapolated"]:
        out["warnings"].append("bidder count %s priced off the %d-bidder bin"
                               % (n_bidders, d["bin"]))
    if d["lettings"] < 20 and not d.get("expected"):
        out["warnings"].append("that discount bin rests on %d lettings"
                               % d["lettings"])
    # V2: the P50 bid part is the geometric mean of the comparables price
    # and the line-priced bid part; owner-set money still goes on last.
    out["bid_part_lines"] = total * d["f"]
    if tf_scale is not None:                 # round 31, letting level
        out["bid_part_lines"] *= tf_scale
        out["tier_factor_scale"] = tf_scale
    out["bid_part"] = out["bid_part_lines"]
    with sm_desc_sizes((it.get("description"), it.get("size_in"))
                       for it in items):
        cm = _cmp_call(tab, items, trace, n_unc, n_bidders, market, to_year,
                       d, target)
    if cm is not None:
        out["comparables"] = cm
        out["bid_part"] = math.sqrt(cm["cmp"] * out["bid_part_lines"])
        if not cm["n_comps"]:
            out["warnings"].append(
                "no comparable earlier letting (overlap >= %.2f) -- the bid "
                "part is the line-priced one" % comparables.O_MIN)
    out["expected_low"] = out["bid_part"]

    c = tab.calib.get(market) or tab.calib.get("all")
    if c:
        lc = _f(c.get("level_correction"))
        if lc and lc > 0 and abs(lc - 1.0) > 1e-9:
            out["expected_low"] *= lc
            out["level_correction"] = lc
            out["warnings"].append(
                "centred by x%.4f, a factor measured out of fold because the "
                "uncorrected path runs %s on this market; it moves the centre "
                "only and does not narrow the interval"
                % (lc, "low" if lc > 1 else "high"))
        if P50_LEVEL:                        # P50_LEVEL (agent megajob): the schedule's class level
            g_lv = _lvl_live(c, market, items, trace, out)
            if g_lv is not None and abs(g_lv - 1.0) > 1e-12:
                out["expected_low"] *= g_lv
                out["level_correction"] = (out.get("level_correction") or 1.0) * g_lv
                out["warnings"].append(_lvl_words(out["p50_level"], market))
    # Owner-set money goes on last: no discount and no centring belong on an
    # amount nobody estimated or bid.
    if fixed_total:
        out["expected_low"] += fixed_total
    # FACE_VALUE_FIXED (round 30): what a quantile divides -- the modelled part
    # only; owner-set and entered amounts go on at face value after it
    fv_ = fixed_total if FACE_VALUE_FIXED else 0.0
    mod_ = out["expected_low"] - fv_
    if c and total > 0:
        # calibration holds quantiles of est/actual, so actual = est / ratio
        for lo_k, hi_k, name in (("p25", "p75", "p50_band"),
                                 ("p10", "p90", "p80_band")):
            lo, hi = _f(c.get(lo_k)), _f(c.get(hi_k))
            if lo and hi and lo > 0 and hi > 0:
                if c.get("quantiles_basis") == "centred":
                    # quantiles of the centred ratio, the one the estimate
                    # above actually has: invert them directly
                    out[name] = (mod_ / hi + fv_, mod_ / lo + fv_)
                else:
                    # older files hold quantiles of the UNCORRECTED ratio, so
                    # the centring factor has to come back out of them or the
                    # band would be shifted twice
                    lcf = out.get("level_correction") or 1.0
                    out[name] = (out["expected_low"] / (hi * lcf),
                                 out["expected_low"] / (lo * lcf))
        # "Better high than low": the user's rule is that an estimate must not come in under
        # the low bid -- at least 80% of the time -- and should stay close when
        # over.  The figure that meets the first half is the estimate divided
        # by a low quantile of the centred est/actual ratio.  A file written by
        # calibrate_forward() carries that quantile as p_not_under, at the
        # level its not-under guard chose (never above the 20th percentile);
        # an older file has only p20.  How close it stays is the calibration's
        # spread, reported beside it, not hidden in it.
        wd_ = (_width_live(c, market, items, trace, out)
               if WIDTH_RULE else {})         # WIDTH_RULE (agent width)
        p20 = _f(c.get("p_not_under")) or _f(c.get("p20"))
        if p20 and wd_.get("p80") is not None:
            p20 *= math.exp(wd_["p80"])
        if c.get("quantiles_basis") == "centred" and p20 and p20 > 0:
            out["p80_multiplier"] = 1.0 / p20
            out["expected_low_p80"] = mod_ / p20 + fv_
            lvl = _f(c.get("not_under_level"))
            if lvl:
                out["not_under_level"] = lvl
        # P70 uses the empirical p30, never a blend of P50/P80 amounts.
        # The nominal 30% under target does not use the P80 guard.
        p30 = _f(c.get("p30"))
        if p30 and wd_.get("p70") is not None:
            p30 *= math.exp(wd_["p70"])
        if (c.get("quantiles_basis") == "centred" and p30
                and math.isfinite(p30) and p30 > 0):
            out["p70_multiplier"] = 1.0 / p30
            out["expected_low_p70"] = mod_ / p30 + fv_
            out["p70_calibration_n"] = _f(c.get("p70_calibration_n") or c.get("p70_n")
                                          or c.get("n"))
        out["calibration_n"] = _f(c.get("n"))
        out["calibration_market"] = c.get("market")
    else:
        out["warnings"].append("no calibration for market %r; point estimate "
                               "only, no interval" % market)
    if uncov and out.get("expected_low") is not None:
        # the uncovered lines' quotes, at face value, beside the covered
        # P50/P80 -- a complete total only when every one of them has one
        n_q = sum(1 for u in uncov if u["quote"])
        out["uncovered_quoted_n"] = n_q
        if n_q == len(uncov):
            out["complete_total"] = out["expected_low"] + quoted
            if out.get("expected_low_p70"):
                out["complete_total_p70"] = out["expected_low_p70"] + quoted
            if out.get("expected_low_p80"):
                out["complete_total_p80"] = out["expected_low_p80"] + quoted
        elif n_q:
            out["warnings"].append(
                "only %d of %d uncovered lines have a quote (%.2f) -- no "
                "complete total until every one has" % (n_q, len(uncov),
                                                        quoted))
    if LOWCONF:                # low confidence: presentation only, reads `out`
        _attach_low_confidence(out, tab, items, market, target)
    return out


def _attach_low_confidence(out, tab, items, market, target):
    """estimate()'s low-confidence block (LOWCONF).  Presentation only: it reads the
    finished estimate and writes out["low_confidence"], never a figure the
    estimate already has.  One entry per low-confidence class present in the
    covered, non-owner-set lines: our amount (market level, P50 level = x
    (P50 - owner-set) / market total, P80 level), its share of the P50, the
    earlier low bidders' share of contract for that class (tab.lowconf, a
    LowConfShare; absent on bare Tables, then no range) and the dollar range
    it implies for the rest of this schedule's P50, with where ours sits."""
    trace = out.get("trace") or []
    tot = out.get("market_total") or 0.0
    el = out.get("expected_low")
    fx = out.get("fixed_total") or 0.0
    labels = dict(LOWCONF_CLASSES)
    groups = collections.OrderedDict()
    for it, t in zip(items, trace):
        if (t.get("uncovered") or t.get("fixed_amount")
                or t.get("price_key") == "not_covered"):
            continue
        dn = it.get("desc_norm")
        c = lowconf_class(it.get("family"), it.get("unit"),
                          it.get("description") if dn is None else dn)
        if not c:
            continue
        q = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0)
                                            or 0.0)
        g = groups.setdefault(c, {
            "class": c, "label": labels[c], "status": LOWCONF_LABEL,
            "items": [], "descriptions": [], "ours_market": 0.0,
            "unpriced": 0})
        g["items"].append(it.get("item_no") or "")
        g["descriptions"].append(it.get("description") or "")
        if t.get("price") and q > 0:
            g["ours_market"] += t["price"] * q
        else:
            g["unpriced"] += 1
    s50 = (el - fx) / tot if (el is not None and tot > 0) else None
    m80 = out.get("p80_multiplier")
    hist = getattr(tab, "lowconf", None)
    D = ((target or {}).get("date") or getattr(tab, "D", None)
         or _dt.date.today().isoformat())
    for g in groups.values():
        if s50 is None:
            continue
        # no line of the class priced by the model (LS_USER_PRICED: a lump
        # sum is the user's price): ours stays blank, with no position; the
        # history range stays as the user's guide
        g["user_priced"] = not g["ours_market"] > 0
        if g["user_priced"]:
            g["ours_p50"] = g["ours_p80"] = g["share_of_p50"] = None
            rest = el - fx
        else:
            g["ours_p50"] = g["ours_market"] * s50
            g["ours_p80"] = g["ours_p50"] * m80 if m80 else None
            g["share_of_p50"] = g["ours_p50"] / el if el else None
            rest = el - fx - g["ours_p50"]
        g["rest_p50"] = rest
        h = (hist.at(market, g["class"], rest, D)
             if (hist is not None and rest > 0) else None)
        g["history"] = h
        if h:
            rng = tuple(rest * x / (1.0 - x)
                        for x in (h["p25"], h["median"], h["p75"]))
            g["implied_p50_range"] = (rng[0], rng[2])
            g["implied_p50_median"] = rng[1]
            if not g["user_priced"]:
                g["position"] = ("above" if g["ours_p50"] > rng[2] else
                                 "below" if g["ours_p50"] < rng[0] else
                                 "within")
    out["low_confidence"] = {
        "label": LOWCONF_LABEL, "headline_unchanged": True,
        "history": ("low bidders of %s lettings before %s"
                    % (market, D)) if hist is not None else None,
        "lines": list(groups.values())}


def _uncovered_warning(uncov, n_items):
    """The warning an estimate with uncovered lines leads with."""
    cls = sorted({u["class"] for u in uncov})
    q = sum(u["quote"] or 0.0 for u in uncov)
    return ("%s: %d of %d lines (%s) are specialty items with almost no "
            "comparable bid history -- NOT priced and NOT in P50/P80, which "
            "cover the other lines only; price them separately (vendor "
            "quotes) and add them: %s%s"
            % (COVERAGE_STATUS, len(uncov), n_items, ", ".join(cls),
               "; ".join("%s %s" % (u["item"] or "-", u["description"][:60])
                         for u in uncov[:8])
               + (" ..." if len(uncov) > 8 else ""),
               ("  [quotes given: %.2f]" % q) if q else ""))


def _not_covered_out(items, trace, uncov, quoted, n_unc, whole):
    """estimate()'s answer for a schedule that is not covered as a whole:
    no market total, no P50/P80 -- the uncovered list and the warning."""
    why = []
    if n_unc > len(items) / 2.0:
        why.append("%d of its %d lines are uncovered (more than half)"
                   % (n_unc, len(items)))
    if whole:
        why.append("line %s describes the whole facility (%r, LS)"
                   % (items[whole[0]].get("item_no") or whole[0] + 1,
                      (items[whole[0]].get("description") or "")[:60]))
    w = ("%s AS A WHOLE (not_covered): %s -- the covered lines are only the "
         "periphery of a job we have no comparable for, so NO P50/P80 is "
         "given; price the job from vendor / specialty quotes. Uncovered: %s"
         % (COVERAGE_STATUS, " and ".join(why),
            "; ".join("%s %s" % (u["item"] or "-", u["description"][:60])
                      for u in uncov[:8]) + (" ..." if len(uncov) > 8 else "")))
    return {"market_total": 0.0, "fixed_total": 0.0, "n_fixed": 0,
            "n_items": len(items), "priced": 0, "unpriced": 0, "trace": trace,
            "expected_low": None, "warnings": [w], "not_covered": True,
            "not_covered_why": why, "uncovered": uncov,
            "uncovered_share_lines": n_unc / len(items) if items else 0.0,
            "uncovered_quoted_total": quoted}


@contextlib.contextmanager
def sm_desc_sizes(pairs):
    """SIZE_MATCH: a schedule line's own size for the comparables while one
    call prices it (the web app passes raw descriptions, unknown to the
    panel's map); only descriptions the map lacks, removed afterwards, so
    no request leaves state behind."""
    added = []
    if SIZE_MATCH and SIZE_MATCH.get("cmp"):
        for dsc_, sz_ in pairs:
            sz_ = _f(sz_)
            if (dsc_ and sz_ and sz_ > 0
                    and dsc_ not in comparables.DESC_SIZE):
                comparables.DESC_SIZE[dsc_] = sz_
                added.append(dsc_)
    try:
        yield
    finally:
        for dsc_ in added:
            comparables.DESC_SIZE.pop(dsc_, None)


def it_unit_(it):
    """agent txshare: a line's unit for the trace's words."""
    return it.get("unit") or "units"


def _js_cmp_price(t):
    """agent txshare: the price V2's comparables price reads for a line -- its own price, or, with JOB_SHARE's
    "cmp": "tiers" (addendum 1), a share-priced line's price before the share (the comparables price then sees
    the schedule exactly as without JOB_SHARE)."""
    if JOB_SHARE and JOB_SHARE.get("cmp") == "tiers" and "price_before_share" in t:
        return t["price_before_share"]
    return t.get("price")


def _cmp_call(tab, items, trace, n_unc, n_bidders, market, to_year, d,
              target):
    """V2's comparables price for estimate(): the uncovered lines stay out,
    and (NO_PRICE_OUT) so do the lines the line pricing could not price."""
    if n_unc or NO_PRICE_OUT:  # coverage: the uncovered lines stay out of V2
        keep = [i for i, t in enumerate(trace) if not t.get("uncovered")
                and (not NO_PRICE_OUT or _js_cmp_price(t)
                     or t.get("fixed_amount"))]
        return _comparables_price(tab, [items[i] for i in keep],
                                  [trace[i] for i in keep], n_bidders, market,
                                  to_year, d, target)
    return _comparables_price(tab, items, trace, n_bidders, market, to_year,
                              d, target)


def _comparables_price(tab, items, trace, n_bidders, market, to_year, d,
                       target):
    """CMP for this schedule (comparables.py), or None when the blend is off
    or the tables carry no comparables pool for this market.  `target`:
    {"key": the letting's key if it is in the pool, "date": its bid date
    (default: the tables' date D, else today), "owner", "work_type"}."""
    if not COMPARABLES_BLEND:
        return None
    pools = getattr(tab, "comparables", None)
    if callable(pools):
        pools = pools()
    pool = pools.get(market) if pools else None
    if pool is None:
        return None
    tgt = target or {}
    D = tgt.get("date") or getattr(tab, "D", None) \
        or _dt.date.today().isoformat()
    keys, kidx, lines = [], {}, []
    for it, t in zip(items, trace):
        q = _f(it.get("quantity"), 0.0) or 0.0
        k = it.get("key")
        if k is None:
            k = (it.get("family") or "", it.get("unit") or "",
                 it.get("size_bucket") or "",
                 qty_shape.band_of(q) if q > 0 else "",
                 it.get("description") or "")
        k = tuple(k)
        ki = kidx.get(k)
        if ki is None:
            ki = kidx[k] = len(keys)
            keys.append(k)
        lines.append({"ki": ki, "q": q, "p": _js_cmp_price(t),
                      "fx": t.get("fixed_amount") or 0.0})
        if JOB_SHARE and JOB_SHARE.get("cmp") is True and t.get("job_share"):
            lines[-1]["sh"] = tuple(t["job_share"]["item"])   # agent txshare (SHCM)
    rec = {"key": tgt.get("key"), "date": D, "year": to_year or "",
           "n_bidders": n_bidders, "f": d["f"], "lines": lines}
    t1 = getattr(tab, "t1", None) if (TXDOT_C4D1 and market == "txdot") \
        else None
    r = pool.price(rec, keys, tab, tgt.get("owner"), tgt.get("work_type") or "",
                   t1.f_candidate(tab, D) if t1 is not None else None)
    r["date"] = D
    return r


# ---------------------------------------------------------------------------
def _letting_totals(keep_items=False):
    """Real lettings with an identified winner: (market, n, winner_total,
    median_total[, schedule]).  The back-test population.

    With keep_items, each letting also carries the winner's own schedule --
    family, unit, size_bucket, quantity and the bid year -- so the full
    estimator path can be run against it.
    """
    csv.field_size_limit(10 ** 8)
    rows = collections.defaultdict(list)
    sched = collections.defaultdict(dict)
    # every bidder's unit price per item, to recognise owner-set money, and
    # the winner's own amount on each item, to take it at face value
    prices = collections.defaultdict(lambda: collections.defaultdict(list))
    win_amt = collections.defaultdict(dict)
    years = {}
    p = os.path.join(CLEAN, "master_panel.csv")
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("source_set") != "external":
                continue
            if (r.get("is_engineer_estimate") or "").lower() in (
                    "true", "1", "yes"):
                continue
            if r.get("competition_class") != "competitive":
                continue
            if r.get("project_kind") != "construction":
                continue
            if r.get("price_basis") == "uneven_proposal":
                continue
            if r.get("is_low_bidder") not in ("True", "False"):
                continue
            q, u = _f(r.get("quantity")), _f(r.get("unit_price"))
            if not q or not u or q <= 0 or u <= 0:
                continue
            mk = ("municipal" if r.get("source") in MUNICIPAL_SOURCES
                  else "txdot")
            key = (mk, r.get("project_key"))
            rows[key].append(
                (r.get("bidder_norm") or r.get("bidder"), q * u,
                 r.get("is_low_bidder") == "True"))
            if keep_items:
                ik = (r.get("item_key") or "", r.get("item_family") or "",
                      r.get("unit") or "", r.get("size_bucket") or "",
                      (r.get("desc_norm") or "").strip())
                prices[key][ik].append(u)
            if keep_items and r.get("is_low_bidder") == "True":
                # The winner's schedule IS the letting's schedule; one row per
                # item key so a repeated item number does not double the
                # quantity.
                sched[key][ik] = sched[key].get(ik, 0.0) + q
                win_amt[key][ik] = win_amt[key].get(ik, 0.0) + q * u
                years[key] = str(r.get("bid_date") or "")[:4]
    out = []
    for (mk, pk), rs in rows.items():
        bt = collections.defaultdict(float)
        win = set()
        for b, v, w in rs:
            bt[b] += v
            if w:
                win.add(b)
        if len(win) != 1 or len(bt) < 2:
            continue
        w = next(iter(win))
        if bt.get(w, 0.0) <= 0:
            continue
        med = statistics.median(bt.values())
        if med <= 0:
            continue
        if keep_items:
            items = []
            for ik, q in sched[(mk, pk)].items():
                _, f_, u_, sb, dn = ik
                it = {"family": f_, "unit": u_, "size_bucket": sb,
                      "quantity": q, "description": dn}
                # owner-set money is known before the bids open, so passing
                # its face value in is what a user's schedule would do too
                if is_owner_fixed(prices[(mk, pk)].get(ik, ()), f_, u_, dn):
                    it["amount"] = win_amt[(mk, pk)].get(ik, 0.0)
                items.append(it)
            out.append((mk, len(bt), bt[w], med, items,
                        years.get((mk, pk), "")))
        else:
            out.append((mk, len(bt), bt[w], med))
    return out


def calibrate_full_path(write=True, to_year=None, limit=None):
    """The honest calibration: run the WHOLE estimator against real lettings.

    Each letting's schedule is rebuilt from the winner's own line items, every
    item is priced out of price_reference exactly as a user's schedule would
    be, the total is discounted by f(n), and the result is compared with the
    winner's actual total.  This is what the estimator's error really is; the
    discount-only figure is what it would be if the price level were known.

    Escalation is deliberately run to each letting's OWN year, not to today:
    the question is whether the estimator reproduces that letting's price, and
    escalating it to 2026 would be scoring it against a market it never saw.
    """
    tab = Tables()
    tab.calib = {}                      # no interval needed while calibrating
    lets = _letting_totals(keep_items=True)
    if limit:
        lets = lets[:limit]
    per = collections.defaultdict(list)
    cov = collections.Counter()
    for mk, n, wt, med, items, yr in lets:
        if not items:
            continue
        if len(items) < MIN_SCHEDULE_ITEMS:
            cov["under_%d_items" % MIN_SCHEDULE_ITEMS] += 1
            continue
        r = estimate(tab, items, n, mk, to_year or yr or None)
        if not r.get("expected_low"):
            cov["no_estimate"] += 1
            continue
        # A schedule we could only half price cannot be scored against a full
        # total -- that would read as the estimator being cheap.
        if r["priced"] < 0.9 * max(r["n_items"], 1):
            cov["under_90pct_priced"] += 1
            continue
        cov["scored"] += 1
        per[mk].append(r["expected_low"] / wt)
        per["all"].append(r["expected_low"] / wt)
    rows = []
    for mk, v in sorted(per.items()):
        if len(v) < 30:
            continue
        v.sort()
        q = lambda p: v[int(p * (len(v) - 1))]
        err = sorted(abs(x - 1) for x in v)
        rows.append({"market": mk, "n": len(v),
                     "median_ratio": round(statistics.median(v), 6),
                     "median_abs_error": round(statistics.median(err), 6),
                     "p10": round(q(.10), 6), "p25": round(q(.25), 6),
                     "p75": round(q(.75), 6), "p90": round(q(.90), 6),
                     "discount_table": ("municipal" if mk == "municipal"
                                        and tab.disc_muni else "pooled"),
                     "mode": "full_path",
                     # _letting_totals admits source_set == 'external' only,
                     # so the company's eight tabulations are not in this
                     # calibration -- they are what it will be scored against.
                     "train_scope": "public_external_only"})
    if write and rows:
        with open(os.path.join(CLEAN, "estimator_calibration.csv"), "w",
                  encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=list(rows[0]))
            wr.writeheader()
            wr.writerows(rows)
    return rows, cov


def calibrate_out_of_fold(write=True, per_letting=None):
    """The interval, measured with every letting held out of its own price.

    calibrate_full_path() still reads price_reference.csv, which was built from
    all the lettings including the one being scored, so its quantiles are
    optimistic -- measured: the stated 50% band actually holds 45.5% of
    held-out lettings and the 80% band 76.9%, and median absolute error runs
    32.4% in-sample against 34.6% leave-one-out.  A band that claims 50% and
    delivers 45% is the kind of number a bid gets lost on.

    So the three reference tables are rebuilt here at their stage-1 grain
    from exactly build_master's pool, the letting under test is left out of
    every cell, and the letting is priced by estimate() ITSELF on those
    held-out tables (HeldOutTables).  It used to be priced by a re-written
    three-tier rule that differed from item_market_price in four places --
    token hits counted per letting instead of per cell, no unsized-band
    fallback, a 2-letting floor and no size substitution or shape on the
    family tier, and NO ESCALATION -- plus a held-out discount instead of the
    table and a slightly different row pool (q > 0 only, unit-less rows
    kept).  Measured on the 216 public municipal lettings (reports/
    segment_and_company_test.md, section 3): the missing escalation alone
    moved the centring factor from 1.06 to 1.10, so the published constants
    put production's own P50 about 4% high and its P80 under the low bid on
    14% of held-out lettings, not 20%.  The index and the discount table are
    fitted on all lettings; one letting barely moves either, and escalating
    on the TxDOT arm, which no municipal letting helped fit, keeps most of
    the escalation's gain.
    """
    tab = Tables()
    pool = _reference_pool()
    cells = _reference_cells(pool)
    cov = collections.Counter()
    cov["reference_rebuild_mismatch"] = _check_reference_cells(tab, cells)
    if cov["reference_rebuild_mismatch"]:
        print("WARNING: %d published reference rows are not reproduced by "
              "the held-out builder -- build_master and _reference_cells "
              "have drifted, and this calibration no longer measures the "
              "tables estimate() reads" % cov["reference_rebuild_mismatch"])

    # The scored population is unchanged: q > 0 rows, one identified
    # winner, at least two bidders.  The winner's schedule keeps each row's
    # own quantity, because item_market_price bands on the line's quantity.
    lets = collections.defaultdict(
        lambda: {"bt": collections.defaultdict(float), "win": set(),
                 "sched": {}, "mk": "", "rows": collections.defaultdict(list),
                 "prices": collections.defaultdict(list), "wamt": {},
                 "yr": collections.Counter()})
    for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in pool:
        if q is None or q <= 0:
            continue
        d = lets[pk]
        d["mk"] = mk
        d["bt"][b] += q * u
        k = (fam, un, sz, qty_shape.band_of(q), dn)
        d["prices"][k].append(u)
        if w:
            d["win"].add(b)
            d["sched"][k] = d["sched"].get(k, 0.0) + q
            d["rows"][k].append(q)
            d["wamt"][k] = d["wamt"].get(k, 0.0) + q * u
            d["yr"][yr] += 1
    del pool

    trips = collections.defaultdict(list)
    for pk, d in lets.items():
        if len(d["win"]) != 1 or len(d["bt"]) < 2 or not d["sched"]:
            continue
        wt = d["bt"].get(next(iter(d["win"])), 0.0)
        if wt <= 0 or statistics.median(d["bt"].values()) <= 0:
            continue
        mk, n, sched = d["mk"], len(d["bt"]), d["sched"]
        if len(sched) < MIN_SCHEDULE_ITEMS:
            cov["under_%d_items" % MIN_SCHEDULE_ITEMS] += 1
            continue
        items, keys = [], []
        for k in sched:
            fam, un, sz, bd, dn = k
            if is_owner_fixed(d["prices"].get(k, ()), fam, un, dn):
                # known before the bids open: face value, as a user's
                # schedule passes it
                items.append({"family": fam, "unit": un, "size_bucket": sz,
                              "quantity": sched[k], "description": dn,
                              "amount": d["wamt"].get(k, 0.0)})
                keys.append(k)
                cov["owner_fixed_items"] += 1
                continue
            for qr in d["rows"][k]:
                items.append({"family": fam, "unit": un, "size_bucket": sz,
                              "quantity": qr, "description": dn})
                keys.append(k)
        yr = d["yr"].most_common(1)[0][0] if d["yr"] else ""
        # THE production path, on tables that never saw this letting:
        # same tiers, same fallbacks, same escalation to the letting's own
        # year, same discount table
        r = estimate(HeldOutTables(tab, cells, pk), items, n, mk, yr or None)
        if r.get("expected_low") is None:
            cov["no_estimate"] += 1
            continue
        ok = collections.defaultdict(lambda: True)
        for k, t in zip(keys, r["trace"]):
            if not (t.get("fixed_amount") or t.get("price")):
                ok[k] = False
        pr = sum(1 for k in sched if ok[k])
        tot, fixed = r["market_total"], r["fixed_total"]
        if pr < 0.9 * len(sched) or tot <= 0:
            cov["under_90pct_priced"] += 1
            continue
        fa = r["discount"]["f"]
        cov["scored"] += 1
        if fixed:
            cov["lettings_with_owner_fixed"] += 1
        trips[mk].append((tot * fa, fixed, wt))
        trips["all"].append((tot * fa, fixed, wt))
        # optional per-letting record for analysis (the user's target is
        # scored per letting); pass a list to receive it
        if per_letting is not None:
            per_letting.append({"project_key": pk, "market": mk,
                                "n_bidders": n, "bid_part": tot * fa,
                                "owner_fixed": fixed, "actual_low": wt,
                                "n_items": len(sched)})

    rows_out = []
    for mk, trip in sorted(trips.items()):
        if len(trip) < 30:
            continue
        raw = sorted((c + fx) / w for c, fx, w in trip)
        med = statistics.median(raw)
        # One measured parameter that moves the CENTRE and nothing else.  Out
        # of fold the uncorrected path runs low on municipal work and about
        # right on TxDOT, and a bid estimate that is systematically low wins
        # jobs at a loss -- the mirror of the +2.3% problem the discount shift
        # fixes.  Fitted on held-out lettings, so it is not the estimator
        # marking its own homework; it does NOT make the estimate more
        # accurate.  It is solved on the bid part only (_centre), so owner-set
        # money stays at face value.
        lc = _centre(trip)
        cen = sorted((c * lc + fx) / w for c, fx, w in trip)
        q = lambda pp: cen[int(pp * (len(cen) - 1))]
        rows_out.append({"market": mk, "n": len(trip),
                         "median_ratio": round(med, 6),
                         # error of the UNcentred path, comparable with the
                         # figures published before centring existed
                         "median_abs_error": round(statistics.median(
                             [abs(x - 1) for x in raw]), 6),
                         # error of what estimate() actually prints
                         "median_abs_error_centred": round(statistics.median(
                             [abs(x - 1) for x in cen]), 6),
                         "over_share_centred": round(
                             sum(1 for x in cen if x >= 1.0) / len(cen), 6),
                         "p10": round(q(.10), 6), "p20": round(q(.20), 6),
                         "p25": round(q(.25), 6), "p75": round(q(.75), 6),
                         "p80": round(q(.80), 6), "p90": round(q(.90), 6),
                         # estimate() inverts p10..p90 directly when they are
                         # quantiles of the centred ratio
                         "quantiles_basis": "centred",
                         "level_correction": round(lc, 6),
                         "lettings_with_owner_fixed": sum(
                             1 for _, fx, _ in trip if fx),
                         "min_schedule_items": MIN_SCHEDULE_ITEMS,
                         "discount_table": "production_table",
                         "mode": "out_of_fold_production_path",
                         "train_scope": "public_external_only"})
    if write and rows_out:
        with open(os.path.join(CLEAN, "estimator_calibration.csv"), "w",
                  encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=list(rows_out[0]))
            wr.writeheader()
            wr.writerows(rows_out)
    return rows_out, cov


_UNCLASSIFIED = ("other", "", "trm", "needs_review")


def _year(v):
    y = _f(v)
    return y if y is not None and 1990 <= y <= 2100 else None


def _reference_pool(sizes=None):
    """build_master's `comp`, read back from the panel: the rows every
    published reference table is built from.  Quantity is NOT filtered (the
    family table keeps rows without one) and a row without a unit is dropped,
    as pandas drops a NaN group key.  `sizes` (a list): each kept row's
    size_in is appended to it, aligned with the rows (F1)."""
    csv.field_size_limit(10 ** 8)
    seen = {}
    intern = lambda x: seen.setdefault(x, x)  # noqa: E731
    rows = []
    with open(os.path.join(CLEAN, "master_panel.csv"), encoding="utf-8-sig",
              newline="") as f:
        for r in csv.DictReader(f):
            if r.get("source_set") != "external":
                continue
            if (r.get("is_engineer_estimate") or "").lower() in (
                    "true", "1", "yes"):
                continue
            if r.get("competition_class") != "competitive":
                continue
            if r.get("project_kind") != "construction":
                continue
            if r.get("price_basis") == "uneven_proposal":
                continue
            u = _f(r.get("unit_price"))
            if not u or u <= 0:
                continue
            rows.append((
                "municipal" if r.get("source") in MUNICIPAL_SOURCES
                else "txdot", intern(r.get("project_key")),
                intern(r.get("item_family") or ""), intern(r.get("unit") or ""),
                intern(r.get("size_bucket") or ""), _f(r.get("quantity")), u,
                r.get("is_low_bidder") == "True",
                intern(r.get("bidder_norm") or r.get("bidder")),
                intern((r.get("desc_norm") or "").strip()),
                intern(r.get("owner") or ""), intern(str(r.get("year") or ""))))
            if sizes is not None:
                sizes.append(_f(r.get("size_in")))
    return rows


def _reference_cells(rows, sizes=None, avail=None):
    """The three published tables at their stage-1 grain -- per cell, per
    letting: (median price, median quantity, year, owner), grouped by (cell,
    letting, year) as build_master groups -- so any one letting can be left
    out of every cell."""
    s1 = {"fam": {}, "band": {}, "tok": {}}
    tokc = {}
    for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in rows:
        if not un:
            continue
        bd = qty_shape.band_of(q) if q is not None else ""
        t = tokc.get(dn)
        if t is None:
            t = tokc[dn] = item_tokens.tokens(dn)
        fk = family_key(fam, dn)
        for name, key, ok in (("fam", (fk, un, sz), True),
                              ("band", (fk, un, sz, bd), bool(bd)),
                              ("tok", (t, un, bd), bool(t and bd))):
            if not ok:
                continue
            g = s1[name].get((key, pk, yr))
            if g is None:
                g = s1[name][(key, pk, yr)] = ([], [], ow)
            g[0].append(u)
            if q is not None:
                g[1].append(q)
    cells = {}
    for name, st in s1.items():
        out = cells[name] = {}
        for (key, pk, yr), (us, qs, ow) in st.items():
            out.setdefault(key, {}).setdefault(pk, []).append(
                (statistics.median(us),
                 statistics.median(qs) if qs else None, _year(yr), ow))
    inv = collections.defaultdict(lambda: collections.defaultdict(list))
    for k, by in cells["tok"].items():
        if len(by) >= 2:             # fewer can never reach the table
            for w in k[0]:
                inv[k[1]][w].append(k)
    cells["tok_inv"] = inv
    inv_all = collections.defaultdict(lambda: collections.defaultdict(list))
    for k in cells["tok"]:
        for w in k[0]:
            inv_all[k[1]][w].append(k)
    cells["tok_inv_all"] = inv_all    # rounds 22-24: every token cell
    # F1's size cells, from the same rows (None without sizes)
    cells["size"] = (SizeCells(rows, sizes, avail or {})
                     if sizes is not None else None)
    return cells


def _held_out_row(by, drop, family=None, tok=None):
    """One table row, as build_master would write it without `drop`."""
    es = [e for pk, v in by.items() if pk != drop for e in v]
    if not es:
        return None
    n = len(by) - (1 if drop in by else 0)
    yw = [(e[2], e[1] * e[0]) for e in es
          if e[2] is not None and e[1] is not None and e[1] * e[0] > 0]
    vint = None
    if yw:
        # dollar-weighted (src/vintage.py), exact when the years agree
        y0 = min(y for y, _ in yw)
        vint = y0 + (math.fsum((y - y0) * w for y, w in yw)
                     / math.fsum(w for _, w in yw))
    qs = [e[1] for e in es if e[1] is not None]
    return {"n_projects": n, "n_owners": len({e[3] for e in es}),
            "price_median": statistics.median([e[0] for e in es]),
            "qty_median": statistics.median(qs) if qs else None,
            "vintage_year": vint, "tok": tok or "",
            "usable": ("unclassified" if _base_family(family) in _UNCLASSIFIED
                       else "yes" if n >= 5 else "thin" if n >= 3 else "no")}


class _HeldOutMap:
    """A reference table without one letting: .get() answers as the
    published table would (a cell under `minn` lettings is absent), [k]
    returns the row whatever its count (item_market_price indexes token
    cells directly and checks n_projects itself)."""

    def __init__(self, cells, drop, minn, kind, full):
        self._c, self._d, self._m, self._kind = cells, drop, minn, kind
        self._full = full               # rows with nothing held out, shared
        self._memo = {}

    def __getitem__(self, k):
        by = self._c.get(k)
        if by is None:
            raise KeyError(k)
        memo = self._full if self._d not in by else self._memo
        r = memo.get(k)
        if r is None and k not in memo:
            r = memo[k] = _held_out_row(
                by, self._d,
                family=None if self._kind == "tok" else k[0],
                tok=" ".join(sorted(k[0])) if self._kind == "tok" else None)
        if r is None:
            raise KeyError(k)
        return r

    def get(self, k, default=None):
        try:
            r = self[k]
        except KeyError:
            return default
        return r if r["n_projects"] >= self._m else default

    def items(self):
        rows = []
        for k in self._c:
            r = self.get(k)
            if r is not None:
                rows.append((k, r))
        # the published CSV's order (usable, then n_projects descending),
        # with the key as a stable last resort
        rows.sort(key=lambda kv: (kv[1]["usable"], -kv[1]["n_projects"],
                                  tuple(map(str, kv[0]))))
        return rows

    def __bool__(self):
        return bool(self._c)


class _MuniMap(_HeldOutMap):
    """MC on the published tables (Tables.attach_v2f1f2): a municipal-only
    table over every letting, rows marked as municipal."""

    def __getitem__(self, k):
        r = _HeldOutMap.__getitem__(self, k)
        r["cell_market"] = "municipal"
        return r


class HeldOutTables:
    """Tables, with one letting left out of every reference cell.  estimate()
    and item_market_price() run on it UNCHANGED, so the calibration prices
    each item by exactly the rule production uses -- tiers, fallbacks,
    shape, escalation and the discount table included."""

    def __init__(self, tab, cells, drop):
        self.missing, self.notes = [], []
        for a in ("shape", "index", "disc", "disc_muni", "borrow_sigma",
                  "index_scope"):
            setattr(self, a, getattr(tab, a, None))
        self.calib = {}                 # no interval while calibrating
        full = cells.setdefault("_full", {"tok": {}, "band": {}, "fam": {}})
        self.ref_tok = _HeldOutMap(cells["tok"], drop, 2, "tok", full["tok"])
        self.ref_band = _HeldOutMap(cells["band"], drop, 2, "band",
                                    full["band"])
        self.ref = _HeldOutMap(cells["fam"], drop, 1, "fam", full["fam"])
        self.tok_inv = cells["tok_inv"]


def _check_reference_cells(tab, cells):
    """Nothing held out, the rebuilt cells must BE the published tables;
    if build_master's grouping drifts from this copy, say so."""
    view = HeldOutTables(tab, cells, None)
    bad = 0
    for pub, mine in ((tab.ref_tok, view.ref_tok),
                      (tab.ref_band, view.ref_band), (tab.ref, view.ref)):
        for k, r in pub.items():
            m = mine.get(k)
            if m is None or int(_f(r.get("n_projects"), 0)) != m["n_projects"] \
                    or abs(_f(r.get("price_median")) / m["price_median"]
                           - 1) > 1e-9:
                bad += 1
    return bad


# ---------------------------------------------------------------------------
# FORWARD CALIBRATION AND THE NOT-UNDER GUARD
#
# calibrate_out_of_fold() prices each letting on tables that hold every OTHER
# letting -- including the ones bid AFTER it -- with an index and a discount
# fitted on all years.  A new letting is never priced that way: everything it
# is priced from is older than it.  Replayed honestly forward (reference
# cells, all three index arms and the discount table refitted on lettings
# dated strictly before each letting, constants fitted on the earlier
# forward-scored lettings only), the 125 public municipal lettings of
# 2024-26 came out (stage-2 remedies, pre-registered, fwd/remedies/):
#
#   constants                              P80 under low   P80/low in [1,1.13]
#   fixed 20th percentile, expanding            22.4%             13.6%
#   + not-under guard                           19.2%              8.8%
#   + guard + flat carry (_carry_to)            19.2%              4.8%
#   (TxDOT, 632 lettings: 21.8% / 12.0% -> 18.8% / 12.0% with both)
#
# The fixed 20th percentile let 22.4% of new lettings come in over the
# not-under figure; holding the floor costs in-band share, and no fixed level
# did it more cheaply (the 17th percentile was the first to hold, at 6.4%).
# The carry costs the guarded rule 4 points of in-band share here: it moved
# five January 2025 municipal lettings from the _default arm to the
# municipal arm (4-13% lower), one P80 from 1.07 to 0.93 of its low bid, and
# that miss lowered the guard's level for the rest of 2025.  Leaving any one
# other letting out of the guard's updates does not close the gap (4.0-8.8%
# against 7.2-9.6%).  It stays because without it every letting priced to
# 2027 gets NO escalation until the index has a 2027 row; carrying only
# where no arm has the year is the narrower fix, not yet tested.

NEVER = "9999-12-31"
FORWARD_MIN_PRIOR = 40       # constants need this many earlier lettings
FORWARD_MIN_PAIRS = 10       # index_by_market.MIN_PAIRS_YOY; build_master's
                             # price_time_index uses 10 as well
NOT_UNDER_FLOOR = 0.20       # the user's floor: P80 under the low bid on <= 20% of lettings
# What the guard AIMS at, below the floor.  An adaptive rule aimed exactly at
# 20% sits on the line and is over it about half the time: on the final Mac
# data (2026-11-19 20:19 rebuild) it gave municipal 2024-26 21.0% under (2026:
# 25.0%) after 19.1% on the data an hour earlier.  Aiming at 16% leaves a
# margin of about one year's sampling error (n ~ 60, se ~ 5 points).  Chosen
# AFTER seeing that run -- the first level at which every year of both
# markets stayed at or under 20% -- so it is registered for a check on the
# 2027 lettings (reports/forward_floor_integration.md).
GUARD_TARGET = 0.16
GUARD_GAMMA = {"municipal": 0.02, "txdot": 0.004}   # ~1 / scored lettings
GUARD_ALPHA_MIN = 0.02                               # per year


def _avail_date(dates, precs):
    """One date per letting key: when it could first have been seen.

    The LATEST bid_date it carries (a key is complete only once all its parts
    are bid, and the later date can only withhold data, never leak it); an
    'approx' YYYY-01-01 is a year-only placeholder and counts as mid-year,
    YYYY-07-01; no date -> NEVER (never a reference, never scored)."""
    ds = sorted(d for d in dates if d and len(d) == 10)
    if not ds:
        return NEVER
    d = ds[-1]
    if "approx" in precs and "precise" not in precs and d[5:] == "01-01":
        return d[:4] + "-07-01"
    return d


def _letting_dates():
    """_avail_date of every external key, one streamed pass."""
    csv.field_size_limit(10 ** 8)
    dates = collections.defaultdict(set)
    precs = collections.defaultdict(set)
    with open(os.path.join(CLEAN, "master_panel.csv"), encoding="utf-8-sig",
              newline="") as f:
        rd = csv.reader(f)
        h = next(rd)
        i_s, i_k, i_d, i_p = (h.index(k) for k in (
            "source_set", "project_key", "bid_date", "date_precision"))
        for row in rd:
            if row[i_s] != "external":
                continue
            dates[row[i_k]].add(row[i_d])
            precs[row[i_k]].add(row[i_p])
    return {pk: _avail_date(dates[pk], precs[pk]) for pk in dates}


def _chain(s1f, adjacent):
    """Stage 2 of index_by_market.chained_index (adjacent=True) and of
    build_master's price_time_index (False), on stage-1 project medians."""
    if not len(s1f):
        return {}
    yr = (s1f.groupby(["item_key", "year"])
          .agg(price=("p", "median"), n=("project_key", "nunique"))
          .reset_index())
    if yr.empty:
        return {}
    piv = yr.pivot(index="item_key", columns="year", values="price")
    years = sorted(c for c in piv.columns if str(c).isdigit())
    out, lvl = {}, 100.0
    for a, b in zip(years, years[1:]):
        if adjacent and int(b) != int(a) + 1:
            continue
        pair = piv[[a, b]].dropna()
        pair = pair[(pair[a] > 0) & (pair[b] > 0)]
        if len(pair) < FORWARD_MIN_PAIRS:
            out[str(b)] = lvl
            continue
        lvl *= float((pair[b] / pair[a]).median())
        out[str(b)] = lvl
    return out


class _ForwardIndex:
    """The three escalation arms Tables loads, refitted on the lettings
    dated strictly before D: Municipal and TxDOT as index_by_market.py
    builds them, _default as build_master.py builds price_time_index.csv.
    Stage 1 is a per-(item, year, project) median and a project is wholly
    before D or not, so it is computed once and cut per date.  Checked
    against the published files on all data and against chained_index() on
    a truncated panel (fwd/build/s2_index_disc.py)."""

    ARMS = ("Municipal", "TxDOT", "_default")

    def __init__(self, avail, eligible=False):
        import numpy as np
        import pandas as pd
        self.np = np
        use = ["source", "source_set", "project_key", "year", "item_key",
               "unit_price", "competition_class", "project_kind",
               "date_precision", "is_engineer_estimate", "price_basis"]
        if eligible:                         # round 30: the line's own words
            use += ["item_family", "unit", "desc_norm"]
        m = pd.read_csv(os.path.join(CLEAN, "master_panel.csv"),
                        encoding="utf-8-sig", low_memory=False,
                        usecols=lambda c: c in use,
                        dtype={"year": str, "item_key": str,
                               "project_key": str})
        if eligible:
            # ELIGIBLE_FITS "index": lump sums, not-covered lines and owner-
            # set money (an allowance-like item bid at one identical amount
            # within its letting) never enter an index arm
            fu = m.item_family.fillna("").astype(str)
            uu = m.unit.fillna("").astype(str)
            du = m.desc_norm.fillna("").astype(str).str.strip()
            memo_e, memo_a = {}, {}
            el, al = [], []
            for f_, u_, d_ in zip(fu, uu, du):
                k_ = (f_, u_, d_)
                v = memo_e.get(k_)
                if v is None:
                    v = memo_e[k_] = eligible_line(f_, u_, d_)
                    memo_a[k_] = allowance_like(f_, u_, d_)
                el.append(v)
                al.append(memo_a[k_])
            el = np.array(el)
            al = np.array(al)
            if al.any():
                g = m.loc[al].groupby(["project_key", "item_key"]).unit_price
                fixed = ((g.transform("count") >= 2)
                         & ((g.transform("max") - g.transform("min")) <= 0.01))
                pos = m.index.get_indexer(fixed.index[fixed.values])
                el[pos] = False
            m = m.loc[el].drop(columns=["item_family", "unit", "desc_norm"])
            del fu, uu, du, el, al
        ee = m.is_engineer_estimate.fillna(False).astype(bool)
        precise = m.date_precision == "precise"
        cols = ["item_key", "year", "project_key", "unit_price"]
        # index_by_market.main()'s filters
        yr = m.year.fillna("").astype(str).str.replace(r"\.0$", "",
                                                         regex=True)
        im = (yr.str.match(r"^20\d\d$", na=False) & (m.unit_price > 0)
              & ~ee & (m.project_kind == "construction")
              & (m.price_basis == "all_bids"))
        is_tx = m.source.isin(["txdot", "txdot_archive"])
        muni = m.loc[im & ~is_tx & precise & (m.source_set == "external"),
                     cols].assign(year=yr)
        tx = m.loc[im & is_tx & precise, cols].assign(year=yr)
        # build_master's price_time_index base
        bm = (~ee & (m.unit_price > 0) & (m.source_set == "external")
              & (m.competition_class == "competitive")
              & (m.project_kind == "construction")
              & (m.price_basis != "uneven_proposal"))
        pkeys = set(m.loc[bm & precise, "project_key"].unique())
        base = m.loc[bm & m.project_key.isin(pkeys)
                     & m.year.str.match(r"^20\d\d$", na=False)
                     & (m.item_key.astype(str) != ""), cols]
        del m, ee, precise, yr, im, is_tx, bm
        self.S1, self.SD = {}, {}
        for arm, df in (("Municipal", muni), ("TxDOT", tx),
                        ("_default", base)):
            s1 = (df.groupby(["item_key", "year", "project_key"])
                  .agg(p=("unit_price", "median")).reset_index())
            s1["D"] = s1.project_key.map(avail).fillna(NEVER)
            s1.sort_values("D", inplace=True, kind="mergesort")
            s1.reset_index(drop=True, inplace=True)
            self.S1[arm], self.SD[arm] = s1, s1.D.values
        self._sig, self._res = None, None

    def at(self, D):
        """{arm: {to_year: level}} from projects dated strictly before D."""
        sig = tuple(int(self.np.searchsorted(self.SD[a], D, side="left"))
                    for a in self.ARMS)
        if sig != self._sig:
            res = {}
            for arm, k in zip(self.ARMS, sig):
                o = _chain(self.S1[arm].iloc[:k], adjacent=(arm != "_default"))
                if o:
                    res[arm] = o
            self._sig, self._res = sig, res
        return self._res


def _parse_totals(s):
    out = []
    for part in str(s).split(";"):
        if ":" not in part:
            continue
        try:
            f = float(part.split(":", 1)[1])
        except ValueError:
            continue
        if f > 0:
            out.append(f)
    return out


class _ForwardDiscount:
    """competition_and_crosswalk.py's two discount tables, refitted on the
    lettings dated strictly before D: the pooled low/median by bidder count
    (bins with >= 10 lettings) and the municipal table = pooled x one shift
    (median municipal ratio over the nearest pooled bin within 2; n = 1
    forced to 1.0; only once >= 20 municipal and >= 20 TxDOT lettings exist).
    Checked against both published CSVs on all data."""

    def __init__(self, avail):
        import numpy as np
        import pandas as pd
        self.np = np
        lr = []
        a = pd.read_csv(os.path.join(CLEAN, "txdot_archive_project_totals.csv"),
                        encoding="utf-8-sig")
        for r in a.itertuples(index=False):
            b = _parse_totals(r.bidder_totals)
            if len(b) < 1:
                continue
            lr.append(("archive", str(r.bid_date)[:10], len(b), min(b),
                       float(np.median(b))))
        c = pd.read_csv(os.path.join(CLEAN, "txdot_letting_spread.csv"),
                        encoding="utf-8-sig")
        for r in c.itertuples(index=False):
            lr.append(("current", str(r.bid_date)[:10], int(r.n_bidders),
                       float(r.low), float(r.median)))
        mm = pd.read_csv(os.path.join(CLEAN, "municipal_letting_totals.csv"),
                         encoding="utf-8-sig",
                         dtype={"year": str, "source_set": str})
        mm = mm[mm.source_set == "external"]
        mm = mm[(mm.low > 0) & (mm["median"] > 0) & (mm.n_bidders >= 2)]
        for r in mm.itertuples(index=False):
            d = avail.get(r.letting_id)
            if d is None:
                d = (str(r.bid_date)[:10] if isinstance(r.bid_date, str)
                     and len(str(r.bid_date)) >= 10 else NEVER)
            lr.append(("municipal", d, int(r.n_bidders), float(r.low),
                       float(getattr(r, "median"))))
        ld = pd.DataFrame(lr, columns=["src", "D", "n_bidders", "low",
                                       "median"])
        ld["D"] = ld.D.where(ld.D.str.match(r"^\d{4}-\d\d-\d\d$"), NEVER)
        ld["lom"] = ld.low / ld["median"]
        self.LD = ld.sort_values("D", kind="mergesort").reset_index(drop=True)
        self.LDD = self.LD.D.values
        self._k, self._res = None, None

    def at(self, D):
        """(pooled, municipal) tables from lettings dated strictly before D."""
        k = int(self.np.searchsorted(self.LDD, D, side="left"))
        if k != self._k:
            self._k, self._res = k, self._fit(self.LD.iloc[:k])
        return self._res

    def _fit(self, d):
        np = self.np
        pooled = {}
        for n, g in d.groupby("n_bidders"):
            if len(g) < 10:
                continue
            v = g.lom.values
            pooled[int(n)] = {"f": float(np.median(v)),
                              "p25": float(np.quantile(v, .25)),
                              "p75": float(np.quantile(v, .75)),
                              "lettings": int(len(g))}
        mu = d[d.src == "municipal"]
        t = d[d.src != "municipal"]
        muni = {}
        if len(mu) >= 20 and len(t) >= 20 and pooled:
            def fp(n):
                kk = min(pooled, key=lambda x: abs(x - n))
                return pooled[kk]["f"] if abs(kk - n) <= 2 else None
            rel = [r.lom / fp(r.n_bidders) for r in mu.itertuples(index=False)
                   if fp(r.n_bidders)]
            shift = float(np.median(rel)) if rel else 1.0
            for n, row in pooled.items():
                if n <= 1:
                    muni[n] = {"f": 1.0, "p25": 1.0, "p75": 1.0,
                               "lettings": row["lettings"]}
                else:
                    muni[n] = {"f": row["f"] * shift,
                               "p25": row["p25"] * shift,
                               "p75": row["p75"] * shift,
                               "lettings": row["lettings"]}
        return pooled, muni


def tier_of(price_key):
    """Round 31: the pricing tier of a line's price key."""
    pk = price_key or ""
    if pk.startswith("size_curve"):                     # agent sizecurve
        return "sizec"
    if pk.startswith("pipe_curve"):                     # agent pipecurve
        return "pipe"
    if pk.startswith("semantic_close") and SEM_ORDER:     # agent semorder
        return SEM_ORDER.get("close_tier", "sem")
    if pk.startswith("semantic"):
        return "sem"                         # SEMANTIC_SAME
    if pk.startswith("token_close"):
        return "close"
    if pk.startswith("token_near"):
        return "near"
    if pk.startswith("token"):
        return "tok"
    if "band" in pk:
        return "band"
    if pk.startswith("family"):
        return "fam"
    if "size" in pk:
        return "size"
    return "other"


def _tf2_attrs(t, it):
    """agent tier2: [n_projects, vintage_year, token_match_jaccard, F1 factor, size-match bucket factor, the
    family/size cell's median quantity, family] of one priced line (trace t, item it)."""
    f1 = t.get("f1") or {}
    sm = t.get("size_match") or {}
    return [_f(t.get("n_projects")), _f(t.get("vintage_year")), _f(t.get("token_match_jaccard")),
            _f(f1.get("factor")), (_f(sm.get("factor")) if "bucket_size" in sm else None),
            _f(t.get("tf2_ref_qty")), it.get("family") or ""]


def tf2_key(price_key, q, a, splits, to_year):
    """agent tier2: the finer tier key of a line: tier_of(price_key) + one "|sub" per split that applies."""
    tr = tier_of(price_key)
    if not splits:
        return tr
    n, vy, jac, f1f, bk, rq, fam = a
    sub = []
    for sp in splits:
        if sp == "depth" and tr in ("close", "near", "tok"):
            sub.append("n5+" if (n or 0) >= 5 else "n<5")
        elif sp == "age" and tr in ("close", "near", "tok"):
            ty = _f(to_year)
            sub.append("na" if (vy is None or ty is None) else ("old" if ty - vy >= 2 else "new"))
        elif sp == "cls" and tr in ("band", "fam"):
            sub.append("uncl" if fam in TF2_UNCLASSIFIED else "cls")
        elif sp == "f1dir" and tr == "size":
            sub.append("up" if (f1f or 1.0) > 1.0 else "dn")
        elif sp == "bucket" and tr in ("band", "fam"):
            sub.append("bk" if (bk is not None and bk != 1.0) else "nb")
        elif sp == "qrel" and tr in ("fam", "size"):
            sub.append("qna" if not (rq and rq > 0 and q and q > 0) else ("qhi" if q > 2.0 * rq else "qlo"))
        elif sp == "jac" and tr == "tok":
            sub.append("loose" if (jac is not None and jac < 0.5) else "firm")
        elif sp == "semage" and tr == "sem":      # agent tier2b: the semantic tier's age
            ty = _f(to_year)
            sub.append("na" if (vy is None or ty is None) else ("old" if ty - vy >= 2 else "new"))
    return "|".join([tr] + sub)


def _tf2_year(to_year, D):
    """agent tier2b: the year a line's evidence age is counted to: the schedule's own year (a back-test letting's
    year; a NEW schedule's bid year), else the year of the date it is priced on (its bid date, else today)."""
    if to_year:
        return to_year
    D = str(D or "")
    return D[:4] if (D[:4].isdigit() and D != NEVER) else None


def _tf2_key(t, it, cfg, to_year):
    q = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
    return tf2_key(t.get("price_key"), q, _tf2_attrs(t, it), cfg.get("split"), to_year)


def _line_records_lv(keys, items, trace):
    """agent citylevel (CITY_LEVEL_RECORD, report only): per priced item [index of its key in the record's
    lines, our amount, price key, quantity, s, TxDOT lettings, lettings, source, factor, R]."""
    idx, out = {}, []
    for k in keys:
        idx.setdefault(k, len(idx))
    for k, it, t in zip(keys, items, trace):
        if t.get("fixed_amount") or t.get("uncovered") or not t.get("price"):
            continue
        q = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
        if q <= 0:
            continue
        c = t.get("city_level") or {}
        out.append([idx[k], t["price"] * q, t.get("price_key") or "", q, c.get("s"), c.get("t"), c.get("n"),
                    c.get("src"), c.get("factor"), c.get("R")])
    return out


def _line_records_x(keys, items, trace):
    """agent tier2 (RECORD_LINES_X, report only): per priced item [index of its key in the record's lines, our
    amount, price key, quantity] + _tf2_attrs."""
    idx, out = {}, []
    for k in keys:
        idx.setdefault(k, len(idx))
    for k, it, t in zip(keys, items, trace):
        if t.get("fixed_amount") or t.get("uncovered") or not t.get("price"):
            continue
        q = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
        if q <= 0:
            continue
        out.append([idx[k], t["price"] * q, t.get("price_key") or "", q] + _tf2_attrs(t, it))
    return out


class TierFactors:
    """Round 31 (TIER_FACTORS): per market, the running sums of each tier's
    letting-weighted ln(median bid / ours), fed in date order by the pass;
    at(D, market) reads the lettings dated strictly before D."""

    def __init__(self):
        self.pending = []            # (date, market, tier, weight, x)
        self.sums = {}               # market -> [W_t, S_t dicts, W, S]
        self.upto = None
        self.final = None            # loaded from a file (a NEW schedule)
        self.log = []                # every note, for TIER_NOTES_FILE

    def note(self, D, market, obs):
        for t, w, x in obs:
            self.pending.append((D, market, t, w, x))
            self.log.append((D, market, t, w, x))

    def write_notes(self, path):
        """Every note of the pass, dated: TierFactors.at_notes reads the
        factors as they stood on any date from them."""
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["date", "market", "tier", "weight", "x"])
            for D, mk, t, w, x in self.log:
                wr.writerow([D, mk, t, repr(w), repr(x)])

    @staticmethod
    def read_notes(path):
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8-sig", newline="") as f:
            return [(r["date"], r["market"], r["tier"], float(r["weight"]),
                     float(r["x"])) for r in csv.DictReader(f)]

    @classmethod
    def at_notes(cls, notes):
        """A fresh state fed with dated notes: at(D, ...) reads the notes
        dated strictly before D (any D, in any order: one state per D)."""
        tf = cls()
        tf.pending = list(notes)
        return tf

    def _advance(self, D):
        keep = []
        for o in self.pending:
            if o[0] < D:
                st = self.sums.setdefault(o[1], [{}, {}, 0.0, 0.0])
                st[0][o[2]] = st[0].get(o[2], 0.0) + o[3]
                st[1][o[2]] = st[1].get(o[2], 0.0) + o[3] * o[4]
                st[2] += o[3]
                st[3] += o[3] * o[4]
            else:
                keep.append(o)
        self.pending = keep

    def write(self, path, markets, k):
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["market", "tier", "ln_factor", "factor", "k"])
            for mk in markets:
                cf_ = TIER_FACTORS or {}             # agents tier2 / tier2b: the finer keys
                g_ = (self.at(NEVER, mk, k, cf_.get("nest", False), cf_.get("k2"))
                      if cf_.get("split") else self.at(NEVER, mk, k))
                for t, lg in sorted(g_.items()):
                    wr.writerow([mk, t, repr(lg), repr(math.exp(lg)), k])

    def load(self, path):
        self.final = {}
        if not os.path.exists(path):
            self.final = None
            return None
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                self.final.setdefault(r["market"], {})[r["tier"]] = float(
                    r["ln_factor"])
        return self

    def at(self, D, market, k, nest=False, k2=None):
        if self.final is not None:
            return self.final.get(market, {})
        self._advance(D)
        st = self.sums.get(market)
        if not st or st[2] <= 0:
            return {}
        m = st[3] / st[2]
        cfg_ = TIER_FACTORS or {}
        kt_, mw_ = cfg_.get("k_tier") or {}, cfg_.get("min_w") or {}
        if kt_ or mw_:                      # agent_sem2 (default: neither)
            return {t: (0.0 if st[0][t] < mw_.get(t, 0.0) else
                        (st[1][t] + kt_.get(t, k) * m) / (st[0][t] + kt_.get(t, k))
                        - m) for t in st[0]}
        if not nest and (cfg_.get("split") or not any("|" in g for g in st[0])):
            return {t: (st[1][t] + k * m) / (st[0][t] + k) - m for t in st[0]}
        # agents tier2 / tier2b: each tier's sums over its sub-keys "tier|..."; nested, a sub-key is shrunk with k2
        # toward its tier's shrunk mean.  Notes written with a split and read with none: each sub-key counts toward
        # its tier only (the tiers' factors).
        k2 = k if k2 is None else k2
        Wt, St = {}, {}
        for g in st[0]:
            p_ = g.split("|", 1)[0]
            Wt[p_] = Wt.get(p_, 0.0) + st[0][g]
            St[p_] = St.get(p_, 0.0) + st[1][g]
        mt = {p_: (St[p_] + k * m) / (Wt[p_] + k) for p_ in Wt}
        out = {p_: mt[p_] - m for p_ in mt}
        if nest:
            mws_ = cfg_.get("min_w_sub") or 0.0     # agent robust: a sub-key needs this much evidence of its own
            for g in st[0]:
                if "|" in g:
                    if st[0][g] < mws_:
                        continue                   # too little evidence: its lines take their tier's factor
                    p_ = g.split("|", 1)[0]
                    out[g] = (st[1][g] + k2 * mt[p_]) / (st[0][g] + k2) - m
        return out


class _ForwardDiscountE(_ForwardDiscount):
    """Round 30 (ELIGIBLE_FITS "disc"): the two discount tables refitted the
    same way (_ForwardDiscount._fit) on the price pool's lettings, from the
    low / median of the bidders' ELIGIBLE subtotals (eligible_subtotals) in
    place of the whole bid totals.  A letting needs >= MIN_SCHEDULE_ITEMS
    eligible keys; a municipal one >= 2 bidders (as the municipal totals
    file required)."""

    def __init__(self, lets, avail):
        import numpy as np
        import pandas as pd
        self.np = np
        lr = []
        for pk, d in lets.items():
            st = eligible_subtotals(d)
            if st is None or st[2] < MIN_SCHEDULE_ITEMS:
                continue
            n = len(d["bt"])
            if d["mk"] == "municipal" and n < 2:
                continue
            lr.append(("municipal" if d["mk"] == "municipal" else "txdot",
                       avail.get(pk, NEVER), n, st[0], st[1]))
        ld = pd.DataFrame(lr, columns=["src", "D", "n_bidders", "low",
                                       "median"])
        ld["D"] = ld.D.where(ld.D.str.match(r"^\d{4}-\d\d-\d\d$"), NEVER)
        ld["lom"] = ld.low / ld["median"]
        self.LD = ld.sort_values("D", kind="mergesort").reset_index(drop=True)
        self.LDD = self.LD.D.values
        self._k, self._res = None, None


_FWD_HEAVY = frozenset(("price_median", "qty_median", "vintage_year",
                        "n_owners"))
_FWD_EMPTY = {"n_projects": 0, "n_owners": 0, "price_median": None,
              "qty_median": None, "vintage_year": None, "tok": "",
              "usable": "no"}


class _LazyRow(dict):
    """A reference row whose cheap fields exist at once and whose medians are
    computed on first access: the family-table scan (size substitution) reads
    only n_projects/usable of every row."""
    __slots__ = ("_fill",)

    def __init__(self, cheap, fill):
        super().__init__(cheap)
        self._fill = fill

    def _ensure(self):
        f = self._fill
        if f is not None:
            self._fill = None
            dict.update(self, f())

    def get(self, k, default=None):
        if k in _FWD_HEAVY:
            self._ensure()
        return dict.get(self, k, default)

    def __getitem__(self, k):
        if k in _FWD_HEAVY:
            self._ensure()
        return dict.__getitem__(self, k)


def _fwd_heavy(by, pks):
    """_held_out_row's medians, owners and vintage over the lettings pks."""
    es = [e for pk in pks for e in by[pk]]
    yw = [(e[2], e[1] * e[0]) for e in es
          if e[2] is not None and e[1] is not None and e[1] * e[0] > 0]
    vint = None
    if yw:
        y0 = min(y for y, _ in yw)
        vint = y0 + (math.fsum((y - y0) * w for y, w in yw)
                     / math.fsum(w for _, w in yw))
    qs = [e[1] for e in es if e[1] is not None]
    return {"n_owners": len({e[3] for e in es}),
            "price_median": statistics.median([e[0] for e in es]),
            "qty_median": statistics.median(qs) if qs else None,
            "vintage_year": vint}


class _FwdKind:
    """One reference table over all cutoffs: per cell the lettings sorted by
    availability date, so the cell at D is a prefix (the last prefix per
    cell is memoised; cutoffs are visited in date order)."""

    def __init__(self, cells_kind, kind, minn, avail, market=None):
        self.c, self.kind, self.minn, self.av = cells_kind, kind, minn, avail
        self.order, self.last = {}, {}
        self.market = market        # MC: "municipal" marks its rows

    def row(self, k, D):
        by = self.c.get(k)
        if by is None:
            raise KeyError(k)
        o = self.order.get(k)
        if o is None:
            lst = sorted(by, key=lambda pk: (self.av.get(pk, NEVER), pk))
            o = self.order[k] = ([self.av.get(pk, NEVER) for pk in lst], lst)
        L = bisect.bisect_left(o[0], D)
        hit = self.last.get(k)
        if hit is not None and hit[0] == L:
            return hit[1]
        if L == 0:
            r = None
        else:
            fam = None if self.kind == "tok" else _base_family(k[0])
            tok = " ".join(sorted(k[0])) if self.kind == "tok" else None
            cheap = {"n_projects": L, "tok": tok or "",
                     "usable": ("unclassified" if fam in _UNCLASSIFIED
                                else "yes" if L >= 5 else "thin" if L >= 3
                                else "no")}
            if self.market:
                cheap["cell_market"] = self.market
            r = _LazyRow(cheap, (lambda by=by, o=o, L=L:
                                 _fwd_heavy(by, o[1][:L])))
        self.last[k] = (L, r)
        return r

    def obs(self, k, D):
        """Rounds 22-24: (availability date, letting, median price, median
        quantity, year) of cell k's lettings available before D."""
        by = self.c.get(k)
        if by is None:
            return []
        o = self.order.get(k)
        if o is None:
            lst = sorted(by, key=lambda pk: (self.av.get(pk, NEVER), pk))
            o = self.order[k] = ([self.av.get(pk, NEVER) for pk in lst], lst)
        L = bisect.bisect_left(o[0], D)
        return [(o[0][i], o[1][i], e[0], e[1], e[2])
                for i in range(L) for e in by[o[1][i]]]


class _FwdMap:
    """One _FwdKind at one cutoff, with _HeldOutMap's interface."""

    def __init__(self, fk, D):
        self.fk, self.D = fk, D
        self._items = None

    def __getitem__(self, k):
        r = self.fk.row(k, self.D)
        return _FWD_EMPTY if r is None else r

    def get(self, k, default=None):
        try:
            r = self.fk.row(k, self.D)
        except KeyError:
            return default
        if r is None or r["n_projects"] < self.fk.minn:
            return default
        return r

    def __iter__(self):
        return iter([k for k, _ in self.items()])

    def __contains__(self, k):
        return self.get(k) is not None

    def keys(self):
        return [k for k, _ in self.items()]

    def items(self):
        if self._items is None:
            rows = []
            for k in self.fk.c:
                r = self.get(k)
                if r is not None:
                    rows.append((k, r))
            rows.sort(key=lambda kv: (kv[1]["usable"], -kv[1]["n_projects"],
                                      tuple(map(str, kv[0]))))
            self._items = rows
        return self._items

    def __bool__(self):
        return bool(self.fk.c)


def _forward_kinds(cells, avail):
    return {"tok": _FwdKind(cells["tok"], "tok", 2, avail),
            "band": _FwdKind(cells["band"], "band", 2, avail),
            "fam": _FwdKind(cells["fam"], "fam", 1, avail)}


class ForwardTables:
    """Tables as they stood on date D: reference cells holding only lettings
    available strictly before D (the letting under test, dated D, is out of
    its own cells, and so is everything after it), the escalation index and
    the discount refitted the same way.  The quantity-shape table stays the
    published one (it moves no 2022-26 municipal dollar).  estimate() runs
    on it unchanged."""

    def __init__(self, tab, kinds, tok_inv, D, index, disc_pooled,
                 disc_muni, size_cells=None, comparables=None, t1=None,
                 muni_kinds=None):
        self.missing, self.notes = [], []
        self.shape = getattr(tab, "shape", None) or {}
        self.borrow_sigma = getattr(tab, "borrow_sigma", None) or {}
        self.index_scope = getattr(tab, "index_scope", None)
        self.index = {k: dict(v) for k, v in index.items()}
        self.disc = dict(disc_pooled)
        self.disc_muni = dict(disc_muni)
        self.calib = {}
        self.ref_tok = _FwdMap(kinds["tok"], D)
        self.ref_band = _FwdMap(kinds["band"], D)
        self.ref = _FwdMap(kinds["fam"], D)
        self.tok_inv = tok_inv
        self.D = D
        self.size_cells = size_cells      # F1 (SizeCells), read at D
        self.comparables = comparables    # V2: {market: comparables.Pool}
        self.t1 = t1                      # T1 (T1State), fed by the pass
        # MC: the municipal-only cells at D (muni_forward_kinds)
        self.ref_tok_m = self.ref_band_m = self.ref_m = None
        if muni_kinds is not None:
            self.ref_tok_m = _FwdMap(muni_kinds["tok"], D)
            self.ref_band_m = _FwdMap(muni_kinds["band"], D)
            self.ref_m = _FwdMap(muni_kinds["fam"], D)


class AsOfSource:
    """A NEW schedule with a PAST bid date, priced as the back-test prices a
    letting (the owner, 2026-11-29: a past job priced from its own bids is "an
    estimate made with the answer in hand"; a line with no earlier history has
    no price and is the user's).  calibrate_forward's own setup, built once
    over the published pool; tables(D) is ForwardTables at D, configured as
    the pass configures it: every reference cell (word, band, family and the
    municipal-only ones), the size cells, the same-item and semantic tiers,
    the escalation index, the discount, TxDOT's D1 and the tier factors read
    only lettings dated strictly before D.  The published calibration (the
    P50 level and the P70/P80 divisors, fitted over the whole history) stays.
    `tab` is the published Tables (attach_v2f1f2 done): its comparables pools,
    T1 records, size maps and low-confidence history are shared."""

    def __init__(self, tab):
        import time as _time
        t0 = _time.time()
        self.tab = tab
        avail = _letting_dates()
        self.avail = avail
        dates = [v for v in avail.values() if v != NEVER]
        self.latest = max(dates) if dates else None
        self.findex = _ForwardIndex(avail, eligible="index" in ELIGIBLE_FITS)
        sizes = [] if SIZE_FALLBACK else None
        pool = _reference_pool(sizes)
        if "refs" in ELIGIBLE_FITS:
            keep_ = [i for i, r in enumerate(pool)
                     if eligible_line(r[2], r[3], r[9])]
            pool_c = [pool[i] for i in keep_]
            sizes_c = [sizes[i] for i in keep_] if sizes is not None else None
            del keep_
        else:
            pool_c, sizes_c = pool, sizes
        self.cells = _reference_cells(pool_c, sizes_c, avail)
        self.tok_sz = getattr(tab, "tok_sz", None)
        if SIZE_MATCH and self.tok_sz is None:
            self.tok_sz, _ = _sm_sizes(pool, sizes, pool_c, sizes_c)
        self.kinds = _forward_kinds(self.cells, avail)
        self.kinds_m, _ = muni_forward_kinds(pool_c, avail)
        self.pipe_curve = (PipeCurve(pool_c, sizes_c, avail)
                           if (PIPE_CURVE and sizes_c is not None) else None)   # agent pipecurve
        self.size_curve = SizeCurve(pool_c, avail) if SIZE_CURVE else None     # agent sizecurve
        # CITY_RECENT (agent cityrb): the municipal lettings, for its scope "muni"
        self.muni_lets = frozenset(r[1] for r in pool if r[0] == "municipal")
        self.sem_kind = None
        if SEMANTIC_SAME:
            self.sem_kind = _FwdKind(_desc_cells(pool_c), "desc", 1, avail)
            self.sem_kind.muni = {r[1] for r in pool_c if r[0] == "municipal"}
            if SEMANTIC_TXDOT:                     # agent semtx: TxDOT's start rule
                self.sem_kind.mkt = {r[1]: r[0] for r in pool_c}
        if "disc" in ELIGIBLE_FITS:
            # the per-letting totals calibrate_forward's discount refit reads
            lets = collections.defaultdict(
                lambda: {"bt": collections.defaultdict(float), "win": set(),
                         "mk": "", "prices": collections.defaultdict(list)})
            _eu_on = bool(ELIGIBLE_FITS & {"disc", "d1"})
            for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in pool:
                if q is None or q <= 0:
                    continue
                d = lets[pk]
                d["mk"] = mk
                d["bt"][b] += q * u
                k = (fam, un, sz, qty_shape.band_of(q), dn)
                d["prices"][k].append(u)
                if _eu_on and eligible_line(fam, un, dn):
                    eu_ = d.setdefault("eu", {}).setdefault(
                        k, collections.defaultdict(float))
                    eu_[b] += q * u
                if w:
                    d["win"].add(b)
            self.fdisc = _ForwardDiscountE(lets, avail)
            del lets
        else:
            self.fdisc = _ForwardDiscount(avail)
        del pool, pool_c
        self.tier_notes = (TierFactors.read_notes(os.path.join(
            CLEAN, TIER_NOTES_FILE)) if TIER_FACTORS else None)
        self.seconds = _time.time() - t0

    def past(self, D):
        """True when some letting of the history is dated on or after D: the
        published tables would then price from bids at or after the bid
        date."""
        return bool(D and self.latest and D <= self.latest)

    def tables(self, D):
        tab = self.tab
        pooled, muni = self.fdisc.at(D)
        ft = ForwardTables(tab, self.kinds, self.cells["tok_inv"], D,
                           self.findex.at(D), pooled, muni, self.cells["size"],
                           getattr(tab, "comparables", None),
                           getattr(tab, "t1", None), muni_kinds=self.kinds_m)
        ft.lowconf = getattr(tab, "lowconf", None)
        if self.tier_notes is not None:
            ft.tier_factors = TierFactors.at_notes(self.tier_notes)
        else:
            ft.tier_factors = getattr(tab, "tier_factors", None)
        ft.tok_kind = self.kinds["tok"]
        ft.tok_sz = self.tok_sz
        ft.tok_inv_all = self.cells.get("tok_inv_all")
        ft.sem_kind = self.sem_kind
        ft.muni_lets = self.muni_lets           # CITY_RECENT (agent cityrb)
        ft.market_level = (getattr(tab, "market_level", None)
                           if MUNI_TXDOT_LEVEL else None)
        ft.city_level = (getattr(tab, "city_level", None)
                         if CITY_LEVEL else None)   # agent citylevel
        ft.pipe_curve = self.pipe_curve            # agent pipecurve (None when off)
        ft.size_curve = self.size_curve            # agent sizecurve (None when off)
        ft.calib = tab.calib
        ft.as_of = D
        return ft


_ASOF_SOURCE = None


def as_of_source(tab):
    """This process's one AsOfSource, built on first use (the history files
    do not change while it runs; `tab` lends its comparables pools, T1
    records, size maps and calibration)."""
    global _ASOF_SOURCE
    if _ASOF_SOURCE is None:
        _ASOF_SOURCE = AsOfSource(tab)
    return _ASOF_SOURCE


def tables_for(tab, D):
    """The tables a NEW schedule bid on D is priced from (the owner,
    2026-11-29: a past job is never priced from its own bids or later ones):
    the published `tab` when every letting of the history is dated before D
    (or no date is given), else the tables as they stood on D."""
    if not D:
        return tab
    if _ASOF_SOURCE is not None:
        latest = _ASOF_SOURCE.latest
    else:
        dates = [v for v in _letting_dates().values() if v != NEVER]
        latest = max(dates) if dates else None
    if latest is None or D > latest:
        return tab
    return as_of_source(tab).tables(D)


def _guard_step(alpha, errs, gamma, target=GUARD_TARGET,
                lo=GUARD_ALPHA_MIN, hi=NOT_UNDER_FLOOR):
    """One update of the not-under guard after a letting date closes: down
    by gamma x (1 - target) per letting the P80 came in under, up by
    gamma x target per letting it did not, kept in [lo, hi].

    It AIMS at `target` (16%) but may relax back up to the plain 20th
    percentile (`hi`), never beyond: the not-under figure is never narrower
    than the plain P80.  Capping at the target as well cost 6.8 points of
    in-band share on the 2026-11-19 Mac data (municipal 2024-26 8.0% against
    14.8%) for under-shares of 16.5% against 17.0%, both inside the floor."""
    s = 0.0
    for e in errs:
        s += target - (1.0 if e else 0.0)
    return min(hi, max(lo, alpha + gamma * s))


def _not_under_guard(trip, gamma, target=GUARD_TARGET):
    """The quantile level the not-under figure divides by, chosen online.

    Adaptive conformal inference (Gibbs & Candes 2021), one-sided: walking
    the forward-scored lettings in date order, each date's lettings get
    P80 = P50 / (the alpha-quantile of the centred ratios of every earlier
    letting), centring fitted on those same earlier lettings; after the date
    closes, alpha moves down for each P80 that came in under the low bid and
    back up for each that did not (_guard_step).  Capped at the 20th
    percentile, so the guard only ever WIDENS the fixed rule, and only after
    misses.  Uncapped (two-sided), the low-miss year 2023 narrowed it and
    2024 then missed 25.5%.  gamma ~ 1 / lettings scored per year, so a
    year running one point over the floor moves alpha about one point.
    `trip`: (date, discounted bid part, owner-set money, actual low) sorted
    by date.  Returns the level after the last letting, and what it did."""
    alpha = target
    n = under = 0
    i = 0
    while i < len(trip):
        D = trip[i][0]
        j = i
        while j < len(trip) and trip[j][0] == D:
            j += 1
        if i >= FORWARD_MIN_PRIOR:
            prior = [(c, fx, w) for _, c, fx, w in trip[:i]]
            lc = _centre(prior)
            rs = sorted((c * lc + fx) / w for c, fx, w in prior)
            p = rs[int(alpha * (len(rs) - 1))]
            errs = [(c * lc + fx) / w / p < 1.0 for _, c, fx, w in trip[i:j]]
            n += len(errs)
            under += sum(errs)
            alpha = _guard_step(alpha, errs, gamma, target)
        i = j
    return {"alpha": alpha, "n_scored": n,
            "under_share": (under / n) if n else None}


def _p70_window_lo(dates, D, days, min_n):
    """P70_RULE: the index of the first earlier letting inside the window before D (`dates` sorted, all < D):
    dated on or after D - days, but at least the latest min_n."""
    lo = bisect.bisect_left(dates, (_dt.date.fromisoformat(D[:10])
                                    - _dt.timedelta(days=days)).isoformat())
    return min(lo, max(0, len(dates) - min_n))


def _p70_divisor(prior, lc, D, rule=None):
    """P70's divisor for a letting dated D: `prior` = the market's earlier lettings, (date, part, owner-set money,
    actual, ...) sorted by date, all dated before D; lc = P50's centring at D.  Returns (p30, n used).  rule None:
    production's pooled 30th percentile; else P70_RULE's window or location-scale fit."""
    cen = [(t[1] * lc + t[2]) / t[3] for t in prior]
    if not rule:
        rs = sorted(cen)
        return rs[int(0.30 * (len(rs) - 1))], len(rs)
    dates = [t[0] for t in prior]
    a, days, mn = rule["alpha"], rule["days"], rule["min_n"]
    lo = _p70_window_lo(dates, D, days, mn)
    if rule["mode"] == "window":
        rs = sorted(cen[lo:])
        return rs[int(a * (len(rs) - 1))], len(rs)
    if rule["mode"] != "ls":
        raise ValueError(rule["mode"])
    lg = [math.log(x) for x in cen]
    e = []
    for i in range(len(prior)):
        hi_i = bisect.bisect_left(dates, dates[i])     # letting i's own earlier lettings
        if hi_i < mn:
            continue
        lo_i = _p70_window_lo(dates[:hi_i], dates[i], days, mn)
        e.append(lg[i] - statistics.median(lg[lo_i:hi_i]))
    if len(e) < mn:
        rs = sorted(cen)
        return rs[int(0.30 * (len(rs) - 1))], len(rs)
    e.sort()
    return (math.exp(statistics.median(lg[lo:]) + e[int(a * (len(e) - 1))]),
            len(cen) - lo)


def _p70_next(trip):
    """P70_RULE: the date a NEW schedule's published p30 is fitted for, the day after the market's last letting."""
    return (_dt.date.fromisoformat(trip[-1][0][:10]) + _dt.timedelta(days=1)).isoformat()


# ---------------------------------------------------------------- WIDTH_RULE (agent width)
_WIDTH_RISK = {"D": 1, "WS": 1, "NE": -1, "Z": -1}     # +1: a larger value is weaker evidence


def _width_signals(lines, cmp_, n_comps, bid_part):
    """WIDTH_RULE: a letting's pre-bid signals from its line records ([family, unit, size, band, description,
    quantity, ours (market level, before the discount), ..., price key, uncovered, priced], _line_records' layout)
    and its comparables: no actual and no bid amount is read."""
    a = [(z[6], z[10] or "") for z in lines or () if z[12] and not z[11] and z[6] and z[6] > 0]
    tot = sum(x for x, _ in a)
    d_ = (2.0 * abs(math.log(cmp_ / bid_part))
          if (n_comps and cmp_ and cmp_ > 0 and bid_part and bid_part > 0) else None)
    return {"D": d_,
            "NE": (tot * tot / sum(x * x for x, _ in a)) if tot > 0 else None,
            "WS": (sum(x for x, k in a if not k.startswith(WS_SAME_KEYS)) / tot) if tot > 0 else None,
            "Z": math.log(tot) if tot > 0 else None}


def _width_edges(vals, ncls):
    v = sorted(x for x in vals if x is not None)
    if len(v) < ncls:
        return None
    return [v[int(k * (len(v) - 1) / ncls)] for k in range(1, ncls)]


def _width_cls1(sig, x, edges, ncls):
    """class 0 = the strongest evidence ... ncls - 1 = the weakest; a missing value (D without comparables) is
    the weakest"""
    if x is None:
        return ncls - 1
    above = sum(1 for t in edges if x > t)
    return above if _WIDTH_RISK[sig] > 0 else ncls - 1 - above


def _width_classer(sig, prior_sigs, ncls):
    """(edges, class function of a signal dict) from the earlier lettings' signal dicts; edges None -> no class"""
    if sig == "DN":
        e_d, e_n = _width_edges([s["D"] for s in prior_sigs], 3), _width_edges([s["NE"] for s in prior_sigs], 3)
        if e_d is None or e_n is None:
            return None, None
        return ({"D": e_d, "NE": e_n},
                lambda s: _width_cls1("D", s["D"], e_d, 3) + _width_cls1("NE", s["NE"], e_n, 3))
    e_ = _width_edges([s[sig] for s in prior_sigs], ncls)
    if e_ is None:
        return None, None
    return {sig: e_}, (lambda s: _width_cls1(sig, s[sig], e_, ncls))


def _width_classer_from(edges, sig, ncls):
    """the class function of published edges (a NEW schedule)"""
    if sig == "DN":
        return lambda s: (_width_cls1("D", s["D"], edges["D"], 3) + _width_cls1("NE", s["NE"], edges["NE"], 3))
    return lambda s: _width_cls1(sig, s[sig], edges[sig], ncls)


def _width_offsets(cls, ncls, ratios, sigs, level, K, min_class):
    """{class: delta}: ln(the class's level-quantile / the pooled one) of `ratios` (sigs: each ratio's signal dict,
    None = pooled only), shrunk n / (n + K), < min_class records -> 0, ordered (pool-adjacent-violators: a weaker
    class never gets a larger delta, i.e. a narrower bound)."""
    srt = sorted(ratios)
    q_all = srt[int(level * (len(srt) - 1))]
    members = [[] for _ in range(ncls)]
    for v, s in zip(ratios, sigs):
        if s is not None:
            members[cls(s)].append(v)

    def val(block):
        vs = sorted(v for c in block for v in members[c])
        n = len(vs)
        if n < min_class:
            return 0.0
        return math.log(vs[int(level * (n - 1))] / q_all) * n / (n + K)
    blocks = [[c] for c in range(ncls)]
    vals = [val(b) for b in blocks]
    changed = True
    while changed:
        changed = False
        for x in range(len(blocks) - 1):
            if vals[x] < vals[x + 1] - 1e-15:
                blocks[x:x + 2] = [blocks[x] + blocks[x + 1]]
                vals[x:x + 2] = [val(blocks[x])]
                changed = True
                break
    out = {}
    for b, v in zip(blocks, vals):
        for c in b:
            out[c] = v
    return out


def _width_ncls(sig):
    return 5 if sig == "DN" else int((WIDTH_RULE or WIDTH_RULE_SETTINGS).get("ncls", 3))


def _width_live_signals(items, trace, out):
    """WIDTH_RULE, a NEW schedule: the signals of _width_signals from estimate()'s own trace -- its priced, covered,
    non-owner-set lines out of the lump-sum scope, one line per schedule key (family, unit, size, quantity band,
    description) as the back-test's line records, and its comparables."""
    agg = collections.OrderedDict()
    for it, t in zip(items, trace):
        if t.get("uncovered") or t.get("fixed_amount") or not t.get("price"):
            continue
        fam, un = it.get("family"), it.get("unit")
        dn = it.get("description") or ""
        if scope_lump_sum(fam, un, dn):
            continue
        q = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
        if q <= 0:
            continue
        k = (fam, un, it.get("size_bucket"), qty_shape.band_of(_f(it.get("quantity"), 0.0) or 0.0), dn)
        a = agg.setdefault(k, [0.0, collections.Counter()])
        a[0] += t["price"] * q
        a[1][t.get("price_key") or ""] += 1
    lines = [[None] * 6 + [v[0], None, None, None, v[1].most_common(1)[0][0], False, True] for v in agg.values()]
    cm = out.get("comparables") or {}
    return _width_signals(lines, cm.get("cmp"), cm.get("n_comps"), out.get("bid_part"))


def _width_published(mk, recs, b_recs, lvl80):
    """WIDTH_RULE: a market's published edges and offsets (calibrate_forward(write=True); a NEW schedule reads
    them): recs = the market's scored lettings (date, part, owner-set, actual, key, signals) in date order, b_recs
    production B's records of the market, lvl80 B's final guard level.  Returns the JSON string of the row's
    `width_rule` column ("" when the market has no rule)."""
    import json as _json
    W = WIDTH_RULE
    out = {}
    if not recs:
        return ""
    lc = _centre([(c, fx, w) for _, c, fx, w, _, _ in recs])
    own = [(c * lc + fx) / w for _, c, fx, w, _, _ in recs]
    sig_by = {k: s for _, _, _, _, k, s in recs}
    for lvl_name in ("p80", "p70"):
        cfg = (W.get(lvl_name) or {}).get(mk)
        if not cfg:
            continue
        sig, ncls = cfg["sig"], _width_ncls(cfg["sig"])
        edges, cls = _width_classer(sig, [s for *_, s in recs], ncls)
        if edges is None:
            continue
        if lvl_name == "p70":
            dl = _width_offsets(cls, ncls, own, [s for *_, s in recs], 0.30, W["K"], W["min_class"])
        elif cfg.get("src", "B") == "B" and b_recs:
            bt = sorted((r["date"], r["bid_part"], r["owner_fixed"], r["actual_low"], r["project_key"])
                        for r in b_recs)
            lcb = _centre([(c, fx, w) for _, c, fx, w, _ in bt])
            dl = _width_offsets(cls, ncls, [(c * lcb + fx) / w for _, c, fx, w, _ in bt],
                                [sig_by.get(k) for *_, k in bt], lvl80, W["K"], W["min_class"])
        else:
            dl = _width_offsets(cls, ncls, own, [s for *_, s in recs], lvl80, W["K"], W["min_class"])
        out[lvl_name] = {"sig": sig, "ncls": ncls, "edges": edges,
                         "delta": [round(dl[c], 9) for c in range(ncls)]}
    return _json.dumps(out, sort_keys=True) if out else ""


def _width_columns(js):
    """WIDTH_RULE: the published row's numeric mirror of its `width_rule` JSON -- every fitted number as its own
    column (width_p80_d0..d4 the class offsets, width_p80_e0..e3 the edges; the same for p70; "" where unused), so
    train_test_guard's cell-by-cell check of estimator_calibration.csv sees them.  The same columns on every row."""
    import json as _json
    pub = _json.loads(js) if js else {}
    out = {}
    for lvl_name in ("p80", "p70"):
        pb = pub.get(lvl_name) or {}
        dl = pb.get("delta") or []
        ed = [x for k in sorted(pb.get("edges") or {}) for x in pb["edges"][k]]
        for c in range(5):
            out["width_%s_d%d" % (lvl_name, c)] = dl[c] if c < len(dl) else ""
        for c in range(4):
            out["width_%s_e%d" % (lvl_name, c)] = ed[c] if c < len(ed) else ""
    return out


def _width_at(market, D, trip, i, lc, rs, bc, bp_, sig_w):
    """WIDTH_RULE, forward_scores at a letting date D of `market`: {level: (class function, {class: delta})} from
    the market's earlier lettings trip[:i] (own centring lc, rs their sorted centred ratios) and production B's
    records before D (bc = B's (alpha, divisor, centring) at D; bp_ B's GuardPath)."""
    W = WIDTH_RULE
    res = {}
    prior = trip[:i]
    ps = [sig_w.get(t[4]) for t in prior]
    if any(s_ is None for s_ in ps):
        return res
    own = None
    for lvl_name in ("p80", "p70"):
        cfg = (W.get(lvl_name) or {}).get(market)
        if not cfg:
            continue
        sig = cfg["sig"]
        ncls = _width_ncls(sig)
        edges, cls = _width_classer(sig, ps, ncls)
        if edges is None:
            continue
        if lvl_name == "p80" and cfg.get("src", "B") == "B":
            if bp_ is None:
                continue
            bt = bp_.trip[:bisect.bisect_left(bp_.dates, D)]
            dl = _width_offsets(cls, ncls, [(c * bc[2] + fx) / w for _, c, fx, w, _ in bt],
                                [sig_w.get(t[4]) for t in bt], bc[0], W["K"], W["min_class"])
        else:
            if own is None:
                own = [(c * lc + fx) / w for _, c, fx, w, _ in prior]
            dl = _width_offsets(cls, ncls, own, ps, 0.30 if lvl_name == "p70" else bc[0], W["K"],
                                W["min_class"])
        res[lvl_name] = (cls, dl)
    return res


def _width_apply(rec, wr_, s_k, c, lc, fx, w, p, p70r, rs):
    """WIDTH_RULE: one forward record's class divisors -- P80: B's divisor p x exp(delta), P70: production's p30
    (P70_RULE's, else the pooled 30th percentile of rs) x exp(delta)."""
    if s_k is None:
        return
    if "p80" in wr_:
        k80 = wr_["p80"][0](s_k)
        d80 = wr_["p80"][1].get(k80, 0.0)
        q80 = p * math.exp(d80)
        rec.update({"p80": ((c * lc / q80 + fx) / w if FACE_VALUE_FIXED else (c * lc + fx) / w / q80),
                    "width80_class": k80, "width80_delta": d80, "width80_divisor": q80})
    if "p70" in wr_:
        base = p70r[0] if p70r is not None else rs[int(0.30 * (len(rs) - 1))]
        k70 = wr_["p70"][0](s_k)
        d70 = wr_["p70"][1].get(k70, 0.0)
        q70 = base * math.exp(d70)
        rec.update({"p70": (c * lc / q70 + fx) / w, "p70_divisor": q70,
                    "p70_n": p70r[1] if p70r is not None else len(rs),
                    "width70_class": k70, "width70_delta": d70})


def _width_live(c, market, items, trace, out):
    """WIDTH_RULE, estimate(): a schedule's class and its offsets {"p80": delta, "p70": delta} from the published
    calibration row's `width_rule` (edges and offsets fitted by calibrate_forward(write=True) on every scored
    letting); out["width"] says which class and why.  The as-of path reads the same published row (ft.calib)."""
    import json as _json
    raw = c.get("width_rule")
    if not raw:
        return {}
    try:
        pub = _json.loads(raw)
    except ValueError:
        return {}
    s = _width_live_signals(items, trace, out)
    res, info = {}, {}
    for lvl_name in ("p80", "p70"):
        cfg = (WIDTH_RULE.get(lvl_name) or {}).get(market)
        pb = pub.get(lvl_name)
        if not cfg or not pb or pb.get("sig") != cfg["sig"]:
            continue
        k = _width_classer_from(pb["edges"], pb["sig"], int(pb["ncls"]))(s)
        res[lvl_name] = float(pb["delta"][k])
        info[lvl_name] = {"signal": pb["sig"], "class": k, "of": int(pb["ncls"]),
                          "factor": math.exp(-res[lvl_name])}
    if info:
        out["width"] = dict(info, signals={k_: v_ for k_, v_ in s.items()})
    return res


def _lvl_cfg(market):
    """P50_LEVEL's settings when it is on for this market, else None."""
    cf = P50_LEVEL
    if not cf or (market or "").strip().lower() not in cf.get("markets", ("txdot",)):
        return None
    return cf


def _lvl_signals(lines):
    """P50_LEVEL: a schedule's signals from its line records (_line_records' layout; the lines _width_signals reads):
    NE, NL and T of its priced, covered, eligible line amounts at market level.  No bid is read."""
    a = [z[6] for z in lines or () if z[12] and not z[11] and z[6] and z[6] > 0]
    t = sum(a)
    if t <= 0:
        return {"NE": None, "NL": None, "T": None}
    return {"NE": t * t / sum(x * x for x in a), "NL": float(len(a)), "T": t}


def _lvl_class(cf, s):
    """P50_LEVEL: the class of a signal dict (-1: no signal)."""
    x = (s or {}).get(cf["sig"])
    return -1 if x is None else bisect.bisect_right(cf["edges"], x)


def _lvl_factor(lratios, k):
    """P50_LEVEL: exp(-n / (n + k) x the median of a class's ln centred ratios); 1 without any."""
    n = len(lratios)
    if not n:
        return 1.0
    return math.exp(-statistics.median(lratios) * n / (n + k))


def _lvl_published(mk, recs):
    """P50_LEVEL: a market's published class levels (calibrate_forward(write=True); a NEW schedule and the as-of path
    read them): recs = the market's scored lettings (date, part, owner-set, actual, key, signals), the centring the
    published one (all of them).  The JSON string of the row's `p50_level_rule` ("" without the rule)."""
    import json as _json
    cf = _lvl_cfg(mk)
    if not cf or not recs:
        return ""
    lc = _centre([(c, fx, w) for _, c, fx, w, _, _ in recs])
    ncls = len(cf["edges"]) + 1
    by = collections.defaultdict(list)
    for _, c, fx, w, _, s in recs:
        by[_lvl_class(cf, s)].append(math.log((c * lc + fx) / w))
    g = [(_lvl_factor(by.get(c_, []), float(cf["k"])) if c_ >= int(cf["from_class"]) else 1.0)
         for c_ in range(ncls)]
    return _json.dumps({"sig": cf["sig"], "edges": [float(x) for x in cf["edges"]],
                        "from_class": int(cf["from_class"]), "k": float(cf["k"]),
                        "g": [round(x, 9) for x in g], "n": [len(by.get(c_, [])) for c_ in range(ncls)]},
                       sort_keys=True)


def _lvl_columns(js):
    """P50_LEVEL: the published row's numeric mirror of its `p50_level_rule` (p50_level_g0..g4 the class levels,
    p50_level_e0..e3 the edges; "" where unused), for train_test_guard's cell-by-cell check.  The same columns on
    every row."""
    import json as _json
    pub = _json.loads(js) if js else {}
    g, e = pub.get("g") or [], pub.get("edges") or []
    out = {}
    for c in range(5):
        out["p50_level_g%d" % c] = g[c] if c < len(g) else ""
    for c in range(4):
        out["p50_level_e%d" % c] = e[c] if c < len(e) else ""
    return out


def _lvl_live(c, market, items, trace, out):
    """P50_LEVEL, estimate(): the schedule's class level from the published calibration row's `p50_level_rule`
    (None without it); out["p50_level"] says which class and why.  The signals are read from the lines
    _width_live_signals reads (one per schedule key).  The as-of path reads the same published row (ft.calib)."""
    import json as _json
    cf = _lvl_cfg(market)
    raw = c.get("p50_level_rule") if cf else None
    if not raw:
        return None
    try:
        pub = _json.loads(raw)
    except ValueError:
        return None
    if pub.get("sig") != cf["sig"]:
        return None
    agg = collections.OrderedDict()
    for it, t in zip(items, trace):
        if t.get("uncovered") or t.get("fixed_amount") or not t.get("price"):
            continue
        fam, un = it.get("family"), it.get("unit")
        dn = it.get("description") or ""
        if scope_lump_sum(fam, un, dn):
            continue
        q = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
        if q <= 0:
            continue
        k = (fam, un, it.get("size_bucket"), qty_shape.band_of(_f(it.get("quantity"), 0.0) or 0.0), dn)
        agg[k] = agg.get(k, 0.0) + t["price"] * q
    s = _lvl_signals([[None] * 6 + [v, None, None, None, "", False, True] for v in agg.values()])
    x = s.get(pub["sig"])
    cls = -1 if x is None else bisect.bisect_right(pub["edges"], x)
    ok = 0 <= cls < len(pub["g"])
    g = float(pub["g"][cls]) if ok else 1.0
    out["p50_level"] = {"signal": pub["sig"], "value": x, "class": cls, "of": len(pub["g"]), "factor": g,
                        "lettings": (pub.get("n") or [None] * len(pub["g"]))[cls] if ok else None}
    return g


def _lvl_words(pl, market):
    """P50_LEVEL: the estimate's one-sentence note on the class level."""
    sig, x = pl.get("signal"), pl.get("value") or 0.0
    what = ({"NE": "whose cost spreads over many lines (about %.0f lines' worth)" % x,
             "NL": "with many priced lines (%.0f)" % x,
             "T": "this large ($%.1fM at market prices)" % (x / 1e6)}).get(sig, "of this kind")
    return ("P50, P70 and P80 x%.4f: earlier %s jobs %s came in above the market's centre (%s earlier jobs)"
            % (pl.get("factor") or 1.0, "TxDOT" if (market or "").strip().lower() == "txdot" else "city", what,
               pl.get("lettings")))


def calibrate_forward(write=True, per_letting=None, fitted=None):
    """The interval, measured as a NEW letting meets it: every letting priced
    by estimate() itself on ForwardTables at its own date (reference cells,
    index and discount from lettings dated strictly before it), centring and
    quantiles fitted on all of those forward-scored lettings, and the
    not-under figure's quantile chosen by the guard.  The population and the
    filters are calibrate_out_of_fold's, line for line.  This is what main()
    writes to estimator_calibration.csv.

    V2+F1+F2: the line prices carry F1 and F2, the bid part of every letting
    is the comparables blend (estimate(), from the lettings before it), and
    the centring, quantiles and guard are fitted on those blended records.
    per_letting also gets each letting's forward P50/P80 (forward_scores).
    fitted (a dict): receives F1's size cells, the comparables pools, T1's
    state (its mobilization ratio) and MC's municipal-only cells, for the
    leak guards.

    MC: municipal lines read the municipal-only cells (muni_forward_kinds)
    where they have >= MUNI_CELLS_NMIN earlier municipal lettings.

    Coverage scope (COVERAGE_SCOPE): estimate() leaves the uncovered lines
    unpriced; the record's actual_low is the low bid minus the low bidder's
    own amounts on them (actual_low_full keeps the whole low bid,
    actual_low_med deducts each line's median bidder amount instead -- the
    sensitivity version); >= 90% of the COVERED lines must be priced; a
    not_covered letting is not scored and the constants never see it.  T1's
    D1 records keep the whole low / median bid (the competition discount is
    the bids' order statistic, not a scope)."""
    tab = Tables()
    avail = _letting_dates()
    findex = _ForwardIndex(avail, eligible="index" in ELIGIBLE_FITS)
    fdisc = _ForwardDiscount(avail)
    sizes = [] if SIZE_FALLBACK else None
    pool = _reference_pool(sizes)
    if "refs" in ELIGIBLE_FITS:
        # round 30: the reference cells read eligible history rows only
        keep_ = [i for i, r in enumerate(pool)
                 if eligible_line(r[2], r[3], r[9])]
        pool_c = [pool[i] for i in keep_]
        sizes_c = [sizes[i] for i in keep_] if sizes is not None else None
        del keep_
    else:
        pool_c, sizes_c = pool, sizes
    cells = _reference_cells(pool_c, sizes_c, avail)
    lsz = _line_sizes(pool, sizes) if sizes is not None else {}
    tok_sz = None
    if SIZE_MATCH:                               # agent size: SIZE_MATCH
        assert sizes is not None, "SIZE_MATCH needs SIZE_FALLBACK's sizes"
        tok_sz, dsz = _sm_sizes(pool, sizes, pool_c, sizes_c)
        comparables.DESC_SIZE = dsz
        comparables.SIZE_MATCH = SIZE_MATCH
    # P_L (round 13): the market levels from the training rows; built for
    # the leak guards whenever `fitted` is asked for, priced from only when
    # MUNI_TXDOT_LEVEL is on
    ml13 = (MarketLevel(cells, {r[1]: r[0] for r in pool}, avail)
            if (MUNI_TXDOT_LEVEL or fitted is not None) else None)
    cl7 = CityLevelRatio(pool_c, avail) if CITY_LEVEL else None   # agent citylevel
    pc9 = (PipeCurve(pool_c, sizes_c, avail)
           if (PIPE_CURVE and sizes_c is not None) else None)     # agent pipecurve
    sc10 = SizeCurve(pool_c, avail) if SIZE_CURVE else None      # agent sizecurve
    pools = comparables_pools(pool, avail)
    t1 = T1State(pool, avail) if TXDOT_C4D1 else None
    kinds_m, cells_m = muni_forward_kinds(pool_c, avail)    # MC
    lch = LowConfShare(pool, avail) if LOWCONF else None   # low confidence (display)
    tfs = TierFactors() if TIER_FACTORS else None          # round 31
    muni_lets = frozenset(r[1] for r in pool if r[0] == "municipal")   # CITY_RECENT
    if fitted is not None:
        if cells_m is None:
            # the leak guards check MC's cells even while MUNI_CELLS is off
            # (nothing is priced from them then)
            cells_m = _reference_cells([r for r in pool_c if r[0] == "municipal"])
        fitted.update({"size_cells": cells["size"], "comparables": pools,
                       "t1": t1, "muni_cells": cells_m, "market_level": ml13})
    cov = collections.Counter()
    cov["reference_rebuild_mismatch"] = _check_reference_cells(tab, cells)
    kinds = _forward_kinds(cells, avail)
    sem_kind = (_FwdKind(_desc_cells(pool_c), "desc", 1, avail)
                if SEMANTIC_SAME else None)          # SEMANTIC_SAME
    if sem_kind is not None:                         # agent_sem2: min history
        sem_kind.muni = {r[1] for r in pool_c if r[0] == "municipal"}
        if SEMANTIC_TXDOT:                           # agent semtx
            sem_kind.mkt = {r[1]: r[0] for r in pool_c}
    lets = collections.defaultdict(
        lambda: {"bt": collections.defaultdict(float), "win": set(),
                 "sched": {}, "mk": "", "rows": collections.defaultdict(list),
                 "prices": collections.defaultdict(list), "wamt": {},
                 "yr": collections.Counter(), "bamt": {},
                 "nb": collections.defaultdict(set)})
    _eu_on = bool(ELIGIBLE_FITS & {"disc", "d1"})
    for mk, pk, fam, un, sz, q, u, w, b, dn, ow, yr in pool:
        if q is None or q <= 0:
            continue
        d = lets[pk]
        d["mk"] = mk
        d["bt"][b] += q * u
        k = (fam, un, sz, qty_shape.band_of(q), dn)
        d["prices"][k].append(u)
        if RECORD_LINES or TIER_FACTORS:       # round 21: every bidder's amount
            ba_ = d.setdefault("bamt_all", {}).setdefault(
                k, collections.defaultdict(float))
            ba_[b] += q * u
        if IDENTICAL_BID_OWNER_SET:
            d["nb"][k].add(b)                  # D: distinct bidders per key
        if COVERAGE_SCOPE and line_coverage(dn, fam, un):
            ba = d["bamt"].setdefault(k, collections.defaultdict(float))
            ba[b] += q * u                 # every bidder's amount (sensitivity)
        if _eu_on and eligible_line(fam, un, dn):    # round 30
            eu_ = d.setdefault("eu", {}).setdefault(
                k, collections.defaultdict(float))
            eu_[b] += q * u
        if w:
            d["win"].add(b)
            d["sched"][k] = d["sched"].get(k, 0.0) + q
            d["rows"][k].append(q)
            d["wamt"][k] = d["wamt"].get(k, 0.0) + q * u
            d["yr"][yr] += 1
    del pool, pool_c
    if "disc" in ELIGIBLE_FITS:
        fdisc = _ForwardDiscountE(lets, avail)       # round 30
    todo = []
    for pk, d in lets.items():
        if len(d["win"]) != 1 or len(d["bt"]) < 2 or not d["sched"]:
            continue
        wt = d["bt"].get(next(iter(d["win"])), 0.0)
        if wt <= 0 or statistics.median(d["bt"].values()) <= 0:
            continue
        if len(d["sched"]) < MIN_SCHEDULE_ITEMS:
            cov["under_%d_items" % MIN_SCHEDULE_ITEMS] += 1
            continue
        todo.append(pk)
    todo.sort(key=lambda pk: (avail.get(pk, NEVER), pk))
    trips = collections.defaultdict(list)
    unc_mk, nc_mk = collections.Counter(), collections.Counter()  # coverage
    wtrips = collections.defaultdict(list)       # WIDTH_RULE (agent width)
    ltrips = collections.defaultdict(list)       # P50_LEVEL (agent megajob)
    ft_d, ft = None, None
    for pk in todo:
        D = avail.get(pk, NEVER)
        if D == NEVER:
            cov["no_date"] += 1
            continue
        d = lets[pk]
        mk, n, sched = d["mk"], len(d["bt"]), d["sched"]
        wt = d["bt"][next(iter(d["win"]))]
        items, keys = [], []
        for k in sched:
            fam, un, sz, bd, dn = k
            fx_k, by_d = schedule_owner_set(d, k)
            if SCOPE_UNIT_LINES and (fx_k or scope_lump_sum(fam, un, dn)):
                continue                       # round 21: out of the scope
            if fx_k:
                items.append({"family": fam, "unit": un, "size_bucket": sz,
                              "quantity": sched[k], "description": dn,
                              "amount": d["wamt"].get(k, 0.0), "key": k})
                if by_d:
                    items[-1]["identical_bids"] = True
                keys.append(k)
                continue
            for qr in d["rows"][k]:
                items.append({"family": fam, "unit": un, "size_bucket": sz,
                              "quantity": qr, "description": dn, "key": k,
                              "size_in": lsz.get((pk,) + k)})
                keys.append(k)
        if SCOPE_UNIT_LINES and len(set(keys)) < MIN_SCHEDULE_ITEMS:
            cov["scope_under_%d_lines" % MIN_SCHEDULE_ITEMS] += 1
            continue
        yr = d["yr"].most_common(1)[0][0] if d["yr"] else ""
        if D != ft_d:
            pooled, muni = fdisc.at(D)
            ft_d, ft = D, ForwardTables(tab, kinds, cells["tok_inv"], D,
                                        findex.at(D), pooled, muni,
                                        cells["size"], pools, t1,
                                        muni_kinds=kinds_m)
            ft.lowconf = lch
            ft.tier_factors = tfs                # round 31
            ft.tok_kind = kinds["tok"]          # rounds 22-24: _close_first
            ft.tok_sz = tok_sz                  # agent size: SIZE_MATCH
            ft.tok_inv_all = cells.get("tok_inv_all")
            ft.sem_kind = sem_kind               # SEMANTIC_SAME
            ft.muni_lets = muni_lets             # CITY_RECENT (agent cityrb)
            ft.market_level = ml13 if MUNI_TXDOT_LEVEL else None   # P_L
            ft.city_level = cl7                  # agent citylevel (None when off)
            ft.pipe_curve = pc9                  # agent pipecurve (None when off)
            ft.size_curve = sc10                 # agent sizecurve (None when off)
        r = estimate(ft, items, n, mk, yr or None, target={"key": pk})
        if r.get("not_covered"):
            cov["not_covered"] += 1
            nc_mk[mk] += 1
            continue
        if r.get("expected_low") is None:
            cov["no_estimate"] += 1
            continue
        if t1 is not None and mk == "txdot":
            t1.note_priced(pk, r["market_total"])
        ok = collections.defaultdict(lambda: True)
        unc = set()
        for k, t in zip(keys, r["trace"]):
            if t.get("uncovered"):
                unc.add(k)
                continue
            if not (t.get("fixed_amount") or t.get("price")):
                ok[k] = False
        ck = [k for k in sched if k not in unc]      # the covered lines
        if SCOPE_UNIT_LINES:
            sk_ = set(keys)
            ck = [k for k in ck if k in sk_]         # round 21: in the scope
        pr = sum(1 for k in ck if ok[k])
        tot, fixed = r["market_total"], r["fixed_total"]
        if pr < MIN_PRICED_SHARE * len(ck) or pr < MIN_SCHEDULE_ITEMS or tot <= 0:
            cov["under_90pct_priced"] += 1
            continue
        cv = (scope_actual(d, ck, ok, unc, wt) if SCOPE_UNIT_LINES
              else covered_actual(d, unc, wt))
        if cv is None:
            cov["no_covered_low"] += 1
            continue
        fa = r["discount"]["f"]
        bp = r["bid_part"]                 # V2: the blend (= tot * fa without it)
        cov["scored"] += 1
        if unc:
            cov["scored_with_uncovered"] += 1
            unc_mk[mk] += 1
        if t1 is not None and mk == "txdot":
            if "d1" in ELIGIBLE_FITS:          # round 30: eligible subtotals
                st_ = eligible_subtotals(d)
                if st_ is not None:
                    t1.note_scored(D, n, tot, st_[0], st_[1])
            else:
                t1.note_scored(D, n, tot, wt,
                               statistics.median(d["bt"].values()))
        trips[mk].append((D, bp, fixed, cv["actual_low"]))
        trips["all"].append((D, bp, fixed, cv["actual_low"]))
        wsig_ = None
        if WIDTH_RULE:                       # WIDTH_RULE (agent width): the pre-bid signals
            cm_ = r.get("comparables") or {}
            wsig_ = _width_signals(_line_records(d, sched, items, keys, r["trace"], unc,
                                                 collections.defaultdict(lambda: True, ok)),
                                   cm_.get("cmp"), cm_.get("n_comps"), bp)
            wtrips[mk].append((D, bp, fixed, cv["actual_low"], pk, wsig_))
        lsig_ = None
        if _lvl_cfg(mk):                     # P50_LEVEL (agent megajob): the pre-bid signals
            lsig_ = _lvl_signals(_line_records(d, sched, items, keys, r["trace"], unc,
                                               collections.defaultdict(lambda: True, ok)))
            ltrips[mk].append((D, bp, fixed, cv["actual_low"], pk, lsig_))
        if tfs is not None:
            # round 31: this letting's eligible priced lines, ln(median bid /
            # ours) by tier, weighted by their share of our amount (ours
            # before any tier factor)
            agg_ = collections.OrderedDict()
            for k_, it_, t_ in zip(keys, items, r["trace"]):
                if t_.get("uncovered") or t_.get("fixed_amount") or k_ not in ck:
                    continue
                q_ = t_.get("quantity_effective") or (
                    _f(it_.get("quantity"), 0.0) or 0.0)
                p_ = t_.get("price_before_tier_factor") or t_.get("price")
                if not p_ or q_ <= 0:
                    continue
                a_ = agg_.setdefault(k_, [0.0, collections.Counter()])
                a_[0] += p_ * q_
                if TIER_FACTORS.get("split"):     # agents tier2 / tier2b: the finer key
                    a_[1][_tf2_key(t_, it_, TIER_FACTORS, _tf2_year(yr, D))] += 1
                else:
                    a_[1][tier_of(t_.get("price_key"))] += 1
            ba_ = d.get("bamt_all") or {}
            obs_, tot_ = [], sum(v[0] for v in agg_.values())
            for k_, (ours_, tc_) in agg_.items():
                v_ = [x for x in (ba_.get(k_) or {}).values() if x > 0]
                if ours_ <= 0 or len(v_) < 2 or tot_ <= 0:
                    continue
                obs_.append((tc_.most_common(1)[0][0], ours_ / tot_,
                             math.log(statistics.median(v_) / ours_)))
            tfs.note(D, mk, obs_)
        if per_letting is not None:
            cm = r.get("comparables") or {}
            rec = {"project_key": pk, "market": mk, "date": D,
                   "n_bidders": n, "bid_part": bp,
                   "owner_fixed": fixed, "actual_low": cv["actual_low"],
                   "n_items": len(sched),
                   "bid_part_lines": tot * fa,
                   "cmp": cm.get("cmp"),
                   "n_comps": cm.get("n_comps"),
                   "comps": cm.get("comps")}
            if LOWCONF:
                # report-only (the "mobilization set aside" view): our
                # market-level amounts and the low bidder's own amounts on
                # the covered, non-owner-set low-confidence lines
                lcl = (r.get("low_confidence") or {}).get("lines") or []
                fk = {k for k, it in zip(keys, items) if it.get("amount")}
                ml = gl = 0.0
                for k in sched:
                    if k in unc or k in fk:
                        continue
                    c = lowconf_class(k[0], k[1], k[4])
                    if c == "mobilization":
                        ml += d["wamt"].get(k, 0.0)
                    elif c:
                        gl += d["wamt"].get(k, 0.0)
                rec.update({
                    "market_total": tot,
                    "mob_market": sum(g["ours_market"] for g in lcl
                                      if g["class"] == "mobilization"),
                    "gc_ls_market": sum(g["ours_market"] for g in lcl
                                        if g["class"] != "mobilization"),
                    "mob_low": ml, "gc_ls_low": gl})
            if COVERAGE_SCOPE:
                rec.update(cv)
            if RECORD_LINES:
                if RECORD_LINES_X and TIER_FACTORS:   # agent tier2 (report only)
                    rec["lines_x"] = _line_records_x(keys, items, r["trace"])
                    rec["to_year_x"] = yr or None
                if CITY_LEVEL_RECORD and mk == "municipal":   # agent citylevel (report only)
                    rec["lines_lv"] = _line_records_lv(keys, items, r["trace"])
                rec["lines"] = _line_records(d, sched, items, keys,
                                             r["trace"], unc, ok)
            if wsig_ is not None:            # WIDTH_RULE (agent width)
                rec["width_sig"] = wsig_
            if lsig_ is not None:            # P50_LEVEL (agent megajob)
                rec["lvl_sig"] = lsig_
            per_letting.append(rec)

    rows_out = []
    for mk, trip in sorted(trips.items()):
        if len(trip) < 30:
            continue
        trip.sort(key=lambda t: t[0])           # stable: (date, key) order
        plain = [(c, fx, w) for _, c, fx, w in trip]
        raw = sorted((c + fx) / w for c, fx, w in plain)
        lc = _centre(plain)
        cen = sorted((c * lc + fx) / w for c, fx, w in plain)
        q = lambda pp: cen[int(pp * (len(cen) - 1))]
        p70r_ = (_p70_divisor(trip, lc, _p70_next(trip), P70_RULE)
                 if P70_RULE and mk in P70_RULE["markets"] else None)
        g = (_not_under_guard(trip, GUARD_GAMMA[mk]) if mk in GUARD_GAMMA
             else None)
        lvl = g["alpha"] if g else GUARD_TARGET
        rows_out.append({"market": mk, "n": len(trip),
                         "median_ratio": round(statistics.median(raw), 6),
                         "median_abs_error": round(statistics.median(
                             [abs(x - 1) for x in raw]), 6),
                         "median_abs_error_centred": round(statistics.median(
                             [abs(x - 1) for x in cen]), 6),
                         "over_share_centred": round(
                             sum(1 for x in cen if x >= 1.0) / len(cen), 6),
                         "p10": round(q(.10), 6), "p20": round(q(.20), 6),
                         "p25": round(q(.25), 6),
                         "p30": round(p70r_[0] if p70r_ else q(.30), 6),
                         "p75": round(q(.75), 6),
                         "p80": round(q(.80), 6), "p90": round(q(.90), 6),
                         "quantiles_basis": "centred",
                         "level_correction": round(lc, 6),
                         # the not-under figure divides by this
                         "p_not_under": round(q(lvl), 6),
                         "not_under_level": round(lvl, 6),
                         "not_under_rule": "guard" if g else "fixed_p20",
                         "guard_gamma": GUARD_GAMMA.get(mk, ""),
                         "guard_scored": g["n_scored"] if g else "",
                         "guard_under_share": (round(g["under_share"], 6)
                                               if g and g["under_share"]
                                               is not None else ""),
                         "first_date": trip[0][0], "last_date": trip[-1][0],
                         "lettings_with_owner_fixed": sum(
                             1 for _, _, fx, _ in trip if fx),
                         "min_schedule_items": MIN_SCHEDULE_ITEMS,
                         "discount_table": "forward_refit",
                         "mode": "forward_production_path",
                         "train_scope": "public_external_only"})
        if P70_RULE:            # which p30 rule, on how many lettings
            rows_out[-1].update({
                "p70_rule": ("%s%d_a%.2f_min%d" % (P70_RULE["mode"], P70_RULE["days"],
                                                    P70_RULE["alpha"], P70_RULE["min_n"])
                             if p70r_ else "pooled_a0.30"),
                "p70_n": p70r_[1] if p70r_ else len(cen)})
        if COVERAGE_SCOPE:
            # the actual is the covered low bid (COVERAGE_SCOPE); how many
            # lettings it moved and how many it dropped as not covered
            rows_out[-1].update({
                "scope": "covered_lines",
                "lettings_with_uncovered": (sum(unc_mk.values())
                                            if mk == "all" else unc_mk[mk]),
                "lettings_not_covered": (sum(nc_mk.values())
                                         if mk == "all" else nc_mk[mk])})
    b_pl = None
    if P80_FROM_B:
        # B80: production B's own forward pass gives the P80 divisor and the
        # guard's level (per date for the records; its final ones for the
        # file); the centring stays this pass's
        b_pl = []
        with production_b():
            b_rows, _ = calibrate_forward(write=False, per_letting=b_pl)
        bmk = {r["market"]: r for r in b_rows}
        for row in rows_out:
            br = bmk.get(row["market"])
            if br is None:
                continue
            for f_ in ("p_not_under", "not_under_level", "not_under_rule",
                       "guard_gamma", "guard_scored", "guard_under_share"):
                row[f_] = br[f_]
            row["p80_rule"] = "p80_from_b"
    if WIDTH_RULE:                           # WIDTH_RULE (agent width): a NEW schedule's classes
        for row in rows_out:
            mk_ = row["market"]
            row["width_rule"] = _width_published(
                mk_, sorted(wtrips.get(mk_, []), key=lambda t: t[0]),
                [r_ for r_ in (b_pl or []) if r_["market"] == mk_],
                _f(row.get("not_under_level")) or GUARD_TARGET)
            row.update(_width_columns(row["width_rule"]))
    if P50_LEVEL:                            # P50_LEVEL (agent megajob): a NEW schedule's class levels
        for row in rows_out:
            mk_ = row["market"]
            row["p50_level_rule"] = _lvl_published(mk_, ltrips.get(mk_, []))
            row.update(_lvl_columns(row["p50_level_rule"]))
    if per_letting is not None:
        forward_scores(per_letting, b_records=b_pl)
    if write and t1 is not None:
        t1.write(os.path.join(CLEAN, T1_FILE))
    if write and tfs is not None:            # round 31: a NEW schedule's factors
        tfs.write(os.path.join(CLEAN, TIER_FILE), TIER_FACTORS["markets"],
                  TIER_FACTORS.get("k", 5.0))
        tfs.write_notes(os.path.join(CLEAN, TIER_NOTES_FILE))   # AsOfSource
    if write and "disc" in ELIGIBLE_FITS:
        # round 30: the discount tables a NEW schedule reads (Tables)
        pooled_, muni_ = fdisc.at(NEVER)
        with open(os.path.join(CLEAN, DISC_ELIGIBLE_FILE), "w",
                  encoding="utf-8-sig", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["table", "n_bidders", "f", "p25", "p75", "lettings",
                         "basis"])
            for name_, tb_ in (("pooled", pooled_), ("municipal", muni_)):
                for n_, row_ in sorted(tb_.items()):
                    wr.writerow([name_, n_, repr(row_["f"]), repr(row_["p25"]),
                                 repr(row_["p75"]), row_["lettings"],
                                 "eligible_subtotals"])
    if write and "index" in ELIGIBLE_FITS:
        # round 30: the escalation arms a NEW schedule reads (Tables)
        with open(os.path.join(CLEAN, INDEX_ELIGIBLE_FILE), "w",
                  encoding="utf-8-sig", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["arm", "to", "index", "basis"])
            for arm_, lv_ in sorted(findex.at(NEVER).items()):
                for y_, v_ in sorted(lv_.items()):
                    wr.writerow([arm_, y_, repr(v_), "eligible_rows"])
    if write and rows_out:
        with open(os.path.join(CLEAN, "estimator_calibration.csv"), "w",
                  encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=list(rows_out[0]))
            wr.writeheader()
            wr.writerows(rows_out)
    return rows_out, cov


def _sm_sizes(pool, sizes, pool_c, sizes_c):
    """SIZE_MATCH: (word cell -> letting -> median size of its rows, description -> size).  The size is the
    parser's size_in, a function of the description (the most common value of its rows)."""
    cnt = collections.defaultdict(collections.Counter)
    for r, s in zip(pool, sizes):
        if s is not None and s > 0:
            cnt[r[9]][s] += 1
    dsz = {dn: c.most_common(1)[0][0] for dn, c in cnt.items()}
    del cnt
    tokc, grp = {}, collections.defaultdict(lambda: collections.defaultdict(list))
    for r in pool_c:
        un, q, dn = r[3], r[5], r[9]
        if not un or q is None:
            continue
        s = dsz.get(dn)
        if s is None:
            continue
        bd = qty_shape.band_of(q)
        if not bd:
            continue
        t = tokc.get(dn)
        if t is None:
            t = tokc[dn] = item_tokens.tokens(dn)
        if not t:
            continue
        grp[(t, un, bd)][r[1]].append(s)
    tsz = {k: {pk: statistics.median(v) for pk, v in by.items()} for k, by in grp.items()}
    return tsz, dsz


def scope_actual(d, ck, ok, unc, low):
    """Round 21 (SCOPE_UNIT_LINES): the low bidder's own amount on the
    scope's covered lines ck that the pass priced.  Lump sums, owner-set
    money, uncovered and unpriced lines are out of both sides.  None when
    nothing positive is left."""
    act = sum(d["wamt"].get(k, 0.0) for k in ck if ok[k])
    if act <= 0:
        return None
    unp = sum(d["wamt"].get(k, 0.0) for k in ck if not ok[k])
    unc_amt = sum(d["wamt"].get(k, 0.0) for k in unc)
    return {"actual_low": act, "actual_low_full": low,
            "uncovered_low": unc_amt, "scope_unpriced_low": unp,
            "scope_out_low": low - act - unp - unc_amt,
            "n_scope_lines": sum(1 for k in ck if ok[k]),
            "n_uncovered_lines": len(unc)}


def _line_records(d, sched, items, keys, trace, unc, ok):
    """Round 21 (RECORD_LINES): per schedule key passed to estimate():
    [family, unit, size, band, description, quantity, ours (market level,
    before the discount), low bidder's amount, median bidder's amount,
    bidders, price key, uncovered, priced]."""
    agg = collections.OrderedDict()
    for k, it, t in zip(keys, items, trace):
        a = agg.setdefault(k, [0.0, collections.Counter(), False])
        if t.get("uncovered"):
            a[2] = True
            continue
        q = t.get("quantity_effective") or (_f(it.get("quantity"), 0.0) or 0.0)
        if t.get("price") and q > 0:
            a[0] += t["price"] * q
            a[1][t.get("price_key") or ""] += 1
    out = []
    ba = d.get("bamt_all") or {}
    for k, (ours, pkc, un_) in agg.items():
        v = [x for x in (ba.get(k) or {}).values() if x > 0]
        out.append(list(k) + [sched.get(k), ours, d["wamt"].get(k, 0.0),
                              statistics.median(v) if v else None, len(v),
                              pkc.most_common(1)[0][0] if pkc else "",
                              un_, bool(ok[k]) and not un_])
    return out


def covered_actual(d, unc, low):
    """The covered actual of one letting (`d` as calibrate_forward builds
    it, `unc` its uncovered schedule keys, `low` its low bid): low minus the
    low bidder's own amounts on those keys; the sensitivity version deducts
    each key's median amount over the bidders who priced it.  With
    COVERAGE_SCOPE off (or nothing uncovered) the actual is the low bid.
    None when nothing positive is left."""
    if not COVERAGE_SCOPE:
        return {"actual_low": low}
    ded = sum(d["wamt"].get(k, 0.0) for k in unc)
    med = 0.0
    for k in unc:
        v = [a for a in d.get("bamt", {}).get(k, {}).values() if a > 0]
        med += statistics.median(v) if v else d["wamt"].get(k, 0.0)
    if low - ded <= 0:
        return None
    return {"actual_low": low - ded, "actual_low_full": low,
            "uncovered_low": ded, "uncovered_med": med,
            "actual_low_med": (low - med) if low - med > 0 else None,
            "n_uncovered_lines": len(unc)}


def comparables_pools(pool, avail, markets=("municipal", "txdot")):
    """V2's comparables pool per market, from a price pool (the rows that may
    train: the external rows here, training rows in holdout_eval)."""
    if not COMPARABLES_BLEND:
        return None
    me = sys.modules[__name__]
    comparables.ELIGIBLE = "cmp" in ELIGIBLE_FITS     # round 30
    return {mk: comparables.Pool(pool, avail, mk, CLEAN, me) for mk in markets}


def forward_scores(per_letting, guard=True, b_records=None):
    """Each forward-scored letting's P50 and P80 as ratios to its low bid,
    with the constants a NEW letting dated D gets: centring and the P80
    divisor fitted on the same market's lettings dated before D (at least
    FORWARD_MIN_PRIOR of them), the divisor at the guard's level as it stood
    when D opened.  The replay every forward score of the project uses
    (handoff/scratchpad/fwd/mac_recheck/score_new_data.py replay(), same
    order).  Adds p50, p80, alpha, centring, divisor and n_prior to each
    record that has constants; returns {market: [records with them]}.
    b_records (B80): production B's records -- the divisor and the guard's
    level at D are B's (GuardPath), the centring stays these records'."""
    out = {}
    bpath = None
    if b_records is not None:
        bpath = {mk: GuardPath([r for r in b_records if r["market"] == mk],
                               GUARD_GAMMA.get(mk, GUARD_GAMMA["municipal"]),
                               guard)
                 for mk in {r["market"] for r in b_records}}
    sig_w = ({r["project_key"]: r.get("width_sig") for r in per_letting}
             if WIDTH_RULE else None)          # WIDTH_RULE (agent width)
    sig_l = ({r["project_key"]: r.get("lvl_sig") for r in per_letting}
             if P50_LEVEL else None)           # P50_LEVEL (agent megajob)
    for market in sorted({r["market"] for r in per_letting}):
        by = {r["project_key"]: r for r in per_letting if r["market"] == market}
        trip = sorted((r["date"], r["bid_part"], r["owner_fixed"],
                       r["actual_low"], r["project_key"]) for r in by.values())
        gamma = GUARD_GAMMA.get(market, GUARD_GAMMA["municipal"])
        alpha, i, got = GUARD_TARGET, 0, []
        while i < len(trip):
            D = trip[i][0]
            j = i
            while j < len(trip) and trip[j][0] == D:
                j += 1
            if i >= FORWARD_MIN_PRIOR:
                prior = [(c, fx, w) for _, c, fx, w, _ in trip[:i]]
                lc = _centre(prior)
                rs = sorted((c * lc + fx) / w for c, fx, w in prior)
                a = alpha if guard else GUARD_TARGET
                p = rs[int(a * (len(rs) - 1))]
                bc = None
                if bpath is not None:
                    bp_ = bpath.get(market)
                    bc = bp_.at(D) if bp_ is not None else None
                    if bc is None:          # B80: B has no constants at D
                        i = j
                        continue
                    a, p = bc[0], bc[1]
                errs = []
                p70r = (_p70_divisor(trip[:i], lc, D, P70_RULE)
                        if P70_RULE and market in P70_RULE["markets"] else None)
                wr_ = (_width_at(market, D, trip, i, lc, rs, bc, bpath.get(market), sig_w)
                       if (WIDTH_RULE and bc is not None) else {})   # WIDTH_RULE (agent width)
                lv_cf = _lvl_cfg(market) if sig_l is not None else None
                lv_by = None
                if lv_cf is not None:            # P50_LEVEL (agent megajob): the earlier lettings' ratios by class
                    lv_by = collections.defaultdict(list)
                    for _, c0_, fx0_, w0_, k0_ in trip[:i]:
                        lv_by[_lvl_class(lv_cf, sig_l.get(k0_))].append(math.log((c0_ * lc + fx0_) / w0_))
                for d, c, fx, w, k in trip[i:j]:
                    lv_g = lv_c = None
                    if lv_by is not None:        # P50_LEVEL: the class level on the modelled part
                        lv_c = _lvl_class(lv_cf, sig_l.get(k))
                        if lv_c >= int(lv_cf["from_class"]):
                            lv_g = _lvl_factor(lv_by.get(lv_c, []), float(lv_cf["k"]))
                            c = c * lv_g
                    p50 = (c * lc + fx) / w
                    p80_ = ((c * lc / p + fx) / w if FACE_VALUE_FIXED
                            else p50 / p)
                    by[k].update({"p50": p50, "p80": p80_, "alpha": a,
                                  "centring": lc, "divisor": p, "n_prior": i})
                    if p70r is not None:        # P70_RULE: P70 / actual
                        by[k].update({"p70": (c * lc / p70r[0] + fx) / w,
                                      "p70_divisor": p70r[0], "p70_n": p70r[1]})
                    if wr_:                     # WIDTH_RULE: the class divisors
                        _width_apply(by[k], wr_, sig_w.get(k), c, lc, fx, w, p, p70r, rs)
                    if bc is not None:
                        by[k]["p80_from_b"] = True
                    if lv_g is not None:        # P50_LEVEL (agent megajob)
                        by[k].update({"lvl_class": lv_c, "lvl_g": lv_g, "lvl_n": len(lv_by.get(lv_c, []))})
                    got.append(by[k])
                    errs.append(p80_ < 1.0)
                if guard:
                    alpha = _guard_step(alpha, errs, gamma, GUARD_TARGET)
            i = j
        out[market] = got
    return out


def calibrate(write=True):
    """Measure the realised est/actual distribution and write the interval
    table the estimator inverts.

    The price level is held EXACT here -- the letting's own median bidder total
    stands in for the market median -- so what is being calibrated is the
    discount's own spread, which is the part that does not average out over a
    schedule.  An estimate built from price_reference instead would fold in
    family-level reference error and make the interval market-specific in a way
    none of this data supports.
    """
    tab = Tables()
    lets = _letting_totals()
    per = collections.defaultdict(list)
    for mk, n, wt, med in lets:
        d = discount(tab, n, mk)
        if not d:
            continue
        per[mk].append((med * d["f"]) / wt)
        per["all"].append((med * d["f"]) / wt)
    rows = []
    for mk, v in sorted(per.items()):
        if len(v) < 30:
            continue
        v.sort()
        q = lambda p: v[int(p * (len(v) - 1))]
        err = sorted(abs(x - 1) for x in v)
        rows.append({"market": mk, "n": len(v),
                     "median_ratio": round(statistics.median(v), 6),
                     "median_abs_error": round(statistics.median(err), 6),
                     "p10": round(q(.10), 6), "p25": round(q(.25), 6),
                     "p75": round(q(.75), 6), "p90": round(q(.90), 6),
                     "discount_table": ("municipal" if mk == "municipal"
                                        and tab.disc_muni else "pooled")})
    if write and rows:
        with open(os.path.join(CLEAN, "estimator_calibration.csv"), "w",
                  encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=list(rows[0]))
            wr.writeheader()
            wr.writerows(rows)
    return rows


def _selftest():
    ok = True

    def chk(name, got, want):
        nonlocal ok
        if got != want:
            ok = False
            print("FAIL %-44s got %r want %r" % (name, got, want))
        else:
            print("pass %-44s %r" % (name, got))

    t = Tables.__new__(Tables)
    t.missing, t.notes = [], []
    t.ref = {("gabion_wall", "CY", ""): {
        "price_median": "400", "qty_median": "245", "vintage_year": "2025",
        "usable": "yes", "n_projects": "9", "n_owners": "4"}}
    t.shape = {("gabion_wall", "CY", "200-1000"): {"shape_multiplier": "1.0"},
               ("gabion_wall", "CY", "1000-5000"): {"shape_multiplier": "0.8"}}
    t.index = {"Municipal": {"2025": 140.3, "2026": 130.0},
               "TxDOT": {"2025": 159.8, "2026": 139.8}, "_default": {}}
    t.disc = {4: {"f": 0.872, "p25": 0.796, "p75": 0.926, "lettings": 488}}
    t.disc_muni = {4: {"f": 0.826, "p25": 0.773, "p75": 0.896, "lettings": 32}}
    t.borrow_sigma = {1: 0.2638}
    t.calib = {"municipal": {"market": "municipal", "n": "155", "p10": "0.85",
                             "p25": "0.928", "p75": "1.053", "p90": "1.15"}}
    t.ref_band = {}
    t.ref_tok = {}
    t.tok_inv = collections.defaultdict(
        lambda: collections.defaultdict(list))

    # 1 the municipal market must draw the municipal table
    chk("1 municipal uses municipal table",
        discount(t, 4, "municipal")["table"], "municipal")
    chk("1 txdot uses pooled table",
        discount(t, 4, "txdot")["table"], "pooled")

    # 2 a bidder count far from any bin is refused, not extrapolated
    with pricing_rule(clamp_high_bidders=False):
        d2 = discount(t, 12, "municipal")
    chk("2 refuses distant bidder count (clamp off)", d2, None)
    chk("2 allows 2 bins out", discount(t, 6, "municipal")["bin"], 4)

    # 3 escalation is market-specific, and says when it is borrowed
    e = escalation(t, "2025", "2026", "municipal")
    chk("3 municipal escalation", round(e["factor"], 4),
        round(130.0 / 140.3, 4))
    chk("3 not borrowed", e["borrowed"], False)
    e2 = escalation(t, "2025", "2026", "txdot")
    chk("3 txdot escalation differs", round(e2["factor"], 4),
        round(139.8 / 159.8, 4))
    # 3b if another script renames the market arm, the miss must be REPORTED,
    #    not absorbed by silently borrowing the statewide index
    t3 = Tables.__new__(Tables)
    for k, v in vars(t).items():
        setattr(t3, k, v)
    t3.index = {"Statewide": {"2025": 159.8, "2026": 139.8},
                "_default": {"2025": 159.8, "2026": 139.8}}
    chk("3b missing municipal arm detected",
        market_index_key(t3, "municipal"), None)
    e3 = escalation(t3, "2025", "2026", "municipal")
    chk("3b borrow is flagged", e3["borrowed"], True)
    chk("3b and says the arm is absent", e3["market_arm_found"], False)
    r3b = estimate(t3, [{"family": "gabion_wall", "unit": "CY",
                         "quantity": 245}], 4, "municipal", "2026")
    chk("3b the trace says BORROWED out loud",
        any("BORROWED" in w for w in r3b["trace"][0]["why"]), True)
    # a renamed arm must not change which DISCOUNT table is used
    chk("3b discount table unaffected by index naming",
        r3b["discount"]["table"], "municipal")

    # 3b0 the token tier runs BEFORE the band tier, matches on words, and
    #     refuses a dimension mismatch however many trade words are shared
    t0 = Tables.__new__(Tables)
    for k, v in vars(t).items():
        setattr(t0, k, v)
    tok18 = frozenset(item_tokens.tokens("18 in rcp storm sewer pipe").
                      __iter__())
    tok24 = frozenset(item_tokens.tokens("24 in rcp storm sewer pipe").
                      __iter__())
    t0.ref_tok = {
        (tok18, "LF", "200-1000"): {
            "price_median": "120", "n_projects": "6", "usable": "yes",
            "n_owners": "3", "vintage_year": "2025"}}
    t0.tok_inv = collections.defaultdict(lambda: collections.defaultdict(list))
    for w in tok18:
        t0.tok_inv["LF"][w].append((tok18, "LF", "200-1000"))
    # same words, same dimension -> priced off the token cell
    r_a = item_market_price(t0, "storm_pipe", "LF", 500, "", "2026",
                            "municipal", "storm sewer pipe rcp 18 inch")
    chk("3b0 token tier prices a reworded match",
        r_a["price_key"], "token_jaccard")
    chk("3b0 and records the similarity",
        r_a["token_match_jaccard"] is not None, True)
    # 24-inch must NOT borrow the 18-inch price
    r_b = item_market_price(t0, "storm_pipe", "LF", 500, "", "2026",
                            "municipal", "storm sewer pipe rcp 24 inch")
    chk("3b0 a dimension mismatch is refused, not priced",
        r_b["price_key"] != "token_jaccard", True)
    # and a cell with one letting behind it is not a reference
    t0.ref_tok[(tok18, "LF", "200-1000")]["n_projects"] = "1"
    r_c = item_market_price(t0, "storm_pipe", "LF", 500, "", "2026",
                            "municipal", "storm sewer pipe rcp 18 inch")
    chk("3b0 one letting is not a token reference",
        r_c["price_key"] != "token_jaccard", True)

    # 3c the band-keyed reference is tried FIRST, and when it answers, the
    #    band shape multiplier must NOT also be applied -- the band is already
    #    in the key, so scaling on top moves the price out of the band it was
    #    measured in.
    t4 = Tables.__new__(Tables)
    for k, v in vars(t).items():
        setattr(t4, k, v)
    t4.ref_band = {("gabion_wall", "CY", "", "200-1000"): {
        "price_median": "390", "qty_median": "245", "vintage_year": "2025",
        "usable": "yes", "n_projects": "6", "n_owners": "3"}}
    r3c = item_market_price(t4, "gabion_wall", "CY", 245, "", "2026",
                            "municipal")
    chk("3c band tier used when available", r3c["price_key"],
        "family+unit+size+band")
    chk("3c no shape multiplier on top", "qty_factor" in r3c, False)
    chk("3c band price, escalated once", round(r3c["price"], 4),
        round(390 * (130.0 / 140.3), 4))
    #    a band with too little behind it must fall back, not be used
    t4.ref_band = {("gabion_wall", "CY", "", "200-1000"): {
        "price_median": "390", "n_projects": "1", "usable": "no"}}
    r3d = item_market_price(t4, "gabion_wall", "CY", 245, "", "2026",
                            "municipal")
    chk("3d one letting is not a reference", r3d["price_key"],
        "family+unit+size")

    # 3e a lone bidder gets no discount, and is not extrapolated into the
    #    2-bidder bin
    d1 = discount(t, 1, "municipal")
    chk("3e single bid is not discounted", (d1["f"], d1["extrapolated"]),
        (1.0, False))

    # 3f fractional vintage_year must be honoured, not truncated.  2025.8
    #    against an index falling 140.3 -> 130.0 is only 0.2 of a year of
    #    decline away from 2026, not a whole one.
    e_frac = escalation(t, "2025.8", "2026", "municipal")
    e_floor = escalation(t, "2025", "2026", "municipal")
    chk("3f fraction gives less escalation than the floor",
        round(e_frac["factor"], 6) > round(e_floor["factor"], 6), True)
    chk("3f and it interpolates geometrically",
        round(e_frac["factor"], 6),
        round(130.0 / (140.3 * (130.0 / 140.3) ** 0.8), 6))

    # 3g an unusable reference row must raise a DOLLAR-WEIGHTED warning, not
    #    sit silently in the trace
    t5 = Tables.__new__(Tables)
    for k, v in vars(t).items():
        setattr(t5, k, v)
    t5.ref = {("gabion_wall", "CY", ""): {
        "price_median": "400", "qty_median": "245", "vintage_year": "2025",
        "usable": "thin", "n_projects": "3", "n_owners": "2"}}
    t5.ref_band = {}
    r5 = estimate(t5, [{"family": "gabion_wall", "unit": "CY",
                        "quantity": 245}], 4, "municipal", "2026")
    chk("3g unusable row warns, with the dollar share",
        any("not usable='yes'" in w for w in r5["warnings"]), True)
    chk("3g and the share is reported", r5["degraded_dollar_share"], 1.0)

    # 3h nothing priceable is a refusal, never a bid of 0.00
    r6 = estimate(t, [{"family": "unobtainium", "unit": "EA", "quantity": 1}],
                  4, "municipal", "2026")
    chk("3h nothing priced -> no estimate", r6["expected_low"], None)
    chk("3h and says so", any("NOT A SINGLE item" in w
                              for w in r6["warnings"]), True)

    # 3i the market argument: case and whitespace are normalised to the right
    #    table (helpful), while a value that is not a market RAISES rather than
    #    quietly falling through to the pooled discount (dangerous).
    r8 = estimate(t, [{"family": "gabion_wall", "unit": "CY",
                       "quantity": 245}], 4, "  Municipal ", "2026")
    chk("3i 'Municipal' normalises to the municipal table",
        r8["discount"]["table"], "municipal")
    try:
        estimate(t, [{"family": "gabion_wall", "unit": "CY",
                      "quantity": 245}], 4, "city", "2026")
        chk("3i an unknown market raises", "accepted", "raised")
    except ValueError:
        chk("3i an unknown market raises", "raised", "raised")

    # 3j a line item with no unit is a parse failure, not a coverage gap
    r7 = item_market_price(t, "gabion_wall", "", 245, "", "2026", "municipal")
    chk("3j blank unit gets its own reason",
        any("no unit on this line item" in w for w in r7["why"]), True)

    # 4 the discount lands on the TOTAL exactly once
    items = [{"family": "gabion_wall", "unit": "CY", "quantity": 245}]
    r = estimate(t, items, 4, "municipal", "2026")
    base = 400 * (130.0 / 140.3)
    chk("4 market total has no discount in it",
        round(r["market_total"], 4), round(base * 245, 4))
    chk("4 expected low = total x f once",
        round(r["expected_low"], 4), round(base * 245 * 0.826, 4))

    # 5 two items: one discount, not two
    items2 = items + [{"family": "gabion_wall", "unit": "CY", "quantity": 245}]
    r2 = estimate(t, items2, 4, "municipal", "2026")
    chk("5 discount applied once for two items",
        round(r2["expected_low"] / r["expected_low"], 6), 2.0)

    # 6 an unpriceable item must not be silently dropped from a total that is
    #   then presented as the project estimate
    r3 = estimate(t, items + [{"family": "unobtainium", "unit": "EA",
                               "quantity": 1}], 4, "municipal", "2026")
    chk("6 unpriced item counted", (r3["priced"], r3["unpriced"]), (1, 1))
    chk("6 and warned about",
        any("could not be priced" in w for w in r3["warnings"]), True)

    # 7 quantity band shifts the price, in the measured direction
    r4 = estimate(t, [{"family": "gabion_wall", "unit": "CY",
                       "quantity": 2000}], 4, "municipal", "2026")
    chk("7 bigger quantity prices lower per unit",
        round(r4["trace"][0]["qty_factor"], 4), 0.8)
    chk("7 and carries the borrow sigma",
        r4["trace"][0]["qty_sigma"], 0.2638)

    # 8 the interval inverts the calibration: actual = est / ratio
    chk("8 interval from calibration",
        tuple(round(x / r["expected_low"], 4) for x in r["p50_band"]),
        (round(1 / 1.053, 4), round(1 / 0.928, 4)))
    chk("8 band straddles the estimate",
        r["p50_band"][0] < r["expected_low"] < r["p50_band"][1], True)

    # 9 no discount table -> no estimate, and a warning, never a bare total
    t2 = Tables.__new__(Tables)
    for k, v in vars(t).items():
        setattr(t2, k, v)
    t2.disc, t2.disc_muni = {}, {}
    r5 = estimate(t2, items, 4, "municipal", "2026")
    chk("9 refuses without a discount", r5["expected_low"], None)
    chk("9 and says the total is undiscounted",
        any("NO discount" in w for w in r5["warnings"]), True)

    # 10 owner-set money: recognised narrowly, taken at face value, kept out
    #    of the discount, and never inferred from a quantity
    chk("10 contingency family is allowance-like",
        allowance_like("contingency", "LS", ""), True)
    chk("10 an ALLOW unit is allowance-like",
        allowance_like("other", "ALLOW", "repair/adjustment of sprinkler"), True)
    chk("10 'to allow' in a description is not an allowance",
        allowance_like("needs_review", "EA",
                       "inlet top adjustment including core to allow flex "
                       "base to drain"), False)
    chk("10 an amount is face value", owner_fixed_amount({"amount": "20000"}),
        20000.0)
    chk("10 unit price on an ALLOW line is face value",
        owner_fixed_amount({"family": "other", "unit": "ALLOW",
                            "quantity": 20000, "unit_price": 1}), 20000.0)
    chk("10 a unit price on an ordinary line is ignored",
        owner_fixed_amount({"family": "storm_pipe", "unit": "LF",
                            "quantity": 100, "unit_price": 50}), None)
    chk("10 an ALLOW line with no amount is not given one",
        owner_fixed_amount({"family": "other", "unit": "ALLOW",
                            "quantity": 20000}), None)
    r10 = estimate(t, items + [{"family": "other", "unit": "ALLOW",
                                "quantity": 20000, "unit_price": 1,
                                "description": "sprinkler repair allowance"}],
                   4, "municipal", "2026")
    chk("10 face value added once and undiscounted",
        round(r10["expected_low"] - r["expected_low"], 4), 20000.0)
    chk("10 and the market total does not contain it",
        round(r10["market_total"], 4), round(r["market_total"], 4))
    t6 = Tables.__new__(Tables)
    for k, v in vars(t).items():
        setattr(t6, k, v)
    t6.ref = dict(t.ref)
    t6.ref[("contingency", "LS", "")] = {
        "price_median": "50000", "qty_median": "1", "vintage_year": "2025",
        "usable": "yes", "n_projects": "9", "n_owners": "4"}
    r11 = estimate(t6, items + [{"family": "contingency", "unit": "LS",
                                 "quantity": 1,
                                 "description": "construction contingency"}],
                   4, "municipal", "2026")
    chk("10 an allowance without its amount is left to the user "
        "(LS_USER_PRICED: no lump sum is priced by the model)",
        (r11["trace"][-1].get("price"), r11["trace"][-1].get("lump_sum_user")),
        (None, True))
    g10 = globals()
    old10 = g10["LS_USER_PRICED"]
    g10["LS_USER_PRICED"] = False
    try:
        r11b = estimate(t6, items + [{"family": "contingency", "unit": "LS",
                                      "quantity": 1,
                                      "description": "construction contingency"}],
                        4, "municipal", "2026")
    finally:
        g10["LS_USER_PRICED"] = old10
    chk("10 with LS_USER_PRICED off, an allowance priced off other projects "
        "is flagged", any("owner-set allowances" in w for w in r11b["warnings"]),
        True)
    chk("10 bids prove owner-set money when identical",
        is_owner_fixed([50000, 50000, 50000], "contingency", "LS",
                       "construction contingency"), True)
    chk("10 not when the amounts differ (a percentage contingency)",
        is_owner_fixed([219097.5, 320000], "contingency", "LS",
                       "construction contingency"), False)
    chk("10 not on a single bid", is_owner_fixed([50000], "contingency", "LS",
                                                 ""), False)
    chk("10 not on an ordinary line that happens to tie",
        is_owner_fixed([100, 100], "storm_pipe", "LF", "18 in rcp"), False)

    # 11 the centring factor: 1/median without owner-set money, and with it the
    #    median of the centred ratio lands on 1 while the money stays put
    chk("11 centre is 1/median with no owner-set money",
        round(_centre([(0.9, 0.0, 1.0), (1.1, 0.0, 1.0), (1.2, 0.0, 1.0)]), 6),
        round(1 / 1.1, 6))
    trip = [(0.5, 0.4, 1.0), (0.7, 0.0, 1.0), (1.3, 0.1, 1.0)]
    lcx = _centre(trip)
    chk("11 with owner-set money the centred median is 1",
        round(statistics.median([(c * lcx + fx) / w for c, fx, w in trip]), 6),
        1.0)

    # 12 a centred calibration file is inverted directly, not de-centred twice
    t7 = Tables.__new__(Tables)
    for k, v in vars(t).items():
        setattr(t7, k, v)
    t7.calib = {"municipal": {"market": "municipal", "n": "132",
                              "p10": "0.8", "p25": "0.9", "p75": "1.1",
                              "p90": "1.25", "level_correction": "1.08",
                              "quantiles_basis": "centred"}}
    r12 = estimate(t7, items, 4, "municipal", "2026")
    chk("12 centred quantiles invert directly",
        tuple(round(x / r12["expected_low"], 4) for x in r12["p50_band"]),
        (round(1 / 1.1, 4), round(1 / 0.9, 4)))
    #    no p20 in the file -> no not-under figure is invented
    chk("12 no p20, no not-under estimate", "expected_low_p80" in r12, False)
    t7.calib["municipal"]["p20"] = "0.8"
    r13 = estimate(t7, items, 4, "municipal", "2026")
    chk("13 not-under estimate = estimate / p20",
        round(r13["expected_low_p80"] / r13["expected_low"], 6),
        round(1 / 0.8, 6))

    # P70 is independent of the guarded P80 baseline and absent without p30.
    chk("13 no p30, no invented P70", "expected_low_p70" in r13, False)
    t7.calib["municipal"]["p30"] = "0.9"
    r13p70 = estimate(t7, items, 4, "municipal", "2026")
    chk("13 P70 divides by the centred p30",
        round(r13p70["expected_low_p70"] / r13p70["expected_low"], 6),
        round(1 / 0.9, 6))
    chk("13 P70 leaves P50/P80 unchanged",
        (r13p70["expected_low"], r13p70["expected_low_p80"]),
        (r13["expected_low"], r13["expected_low_p80"]))
    # 13b P70_RULE (agent p70): P70's divisor from the recent lettings; twelve monthly lettings, actual = 1 / ratio
    pr13 = [("2024-%02d-01" % m_, 1.0, 0.0, x_) for m_, x_ in zip(
        range(1, 13), (1.25, 1.0, 0.8, 1.1, 0.9, 1.2, 1.05, 0.95, 1.15, 0.85, 1.3, 0.7))]
    w13 = {"markets": ("municipal",), "mode": "window", "days": 182, "min_n": 4, "alpha": 0.5}
    chk("13b P70 rule off: the pooled 30th percentile",
        tuple(round(v_, 6) for v_ in _p70_divisor(pr13, 1.0, "2025-01-01")), (round(1 / 1.15, 6), 12.0))
    chk("13b P70 window: the lettings of the last 182 days",
        tuple(round(v_, 6) for v_ in _p70_divisor(pr13, 1.0, "2025-01-01", w13)), (round(1 / 0.95, 6), 5.0))
    chk("13b P70 window: at least min_n, the latest ones",
        tuple(round(v_, 6) for v_ in _p70_divisor(pr13, 1.0, "2025-01-01", dict(w13, days=60, alpha=0.30))),
        (round(1 / 1.3, 6), 4.0))
    chk("13b P70 window: a new schedule's date is the day after the last",
        _p70_next(pr13), "2024-12-02")

    # 13c WIDTH_RULE (agent width): ordered, shrunk class offsets of a quantile; a schedule's pre-bid signals
    c13c = (lambda s_: s_["X"])
    r13c = [1.0, 1.1, 1.2, 1.3, 0.9, 1.0, 1.1, 1.2, 0.5, 0.7, 0.9, 1.1]
    s13c = [{"X": 0}] * 4 + [{"X": 1}] * 4 + [{"X": 2}] * 4
    chk("13c width offsets by class (median, no shrinkage)",
        tuple(round(v_, 6) for v_ in _width_offsets(c13c, 3, r13c, s13c, 0.5, 0.0, 1).values()),
        (round(math.log(1.1), 6), 0.0, round(math.log(0.7), 6)))
    chk("13c width offsets: a weaker class never narrower (merged)",
        tuple(round(v_, 6) for v_ in _width_offsets(c13c, 3, r13c[4:8] + r13c[:4] + r13c[8:], s13c, 0.5, 0.0,
                                                     1).values()),
        (round(math.log(1.1), 6), round(math.log(1.1), 6), round(math.log(0.7), 6)))
    chk("13c width offsets: shrunk n / (n + K)",
        round(_width_offsets(c13c, 3, r13c, s13c, 0.5, 4.0, 1)[0], 6), round(0.5 * math.log(1.1), 6))
    chk("13c width offsets: thin classes stay pooled",
        tuple(_width_offsets(c13c, 3, r13c, s13c, 0.5, 0.0, 5).values()), (0.0, 0.0, 0.0))
    l13c = [[None] * 6 + [a_, None, None, None, k_, u_, True] for a_, k_, u_ in (
        (600.0, "token_close", False), (300.0, "semantic_same", False), (100.0, "token_jaccard", False),
        (50.0, "token_close_other_band", True))]
    s13 = _width_signals(l13c, 121.0, 5, 110.0)
    chk("13c width signals: D, NE, WS, Z",
        (round(s13["D"], 6), round(s13["NE"], 6), round(s13["WS"], 6), round(s13["Z"], 6)),
        (round(2 * math.log(1.1), 6), round(1e6 / 460000.0, 6), 0.4, round(math.log(1000.0), 6)))
    chk("13c width signals: no comparables, no D", _width_signals(l13c, 121.0, 0, 110.0)["D"], None)
    chk("13c width classes: terciles, D without comparables the weakest",
        [_width_cls1("D", x_, [0.1, 0.2], 3) for x_ in (0.05, 0.1, 0.15, 0.3, None)], [0, 0, 1, 2, 2])
    m13c = _width_columns('{"p80": {"sig": "WS", "ncls": 3, "edges": {"WS": [0.0, 0.5]}, "delta": [0.1, 0.0, -0.2]}}')
    chk("13c width: the published constants as numeric columns",
        (m13c["width_p80_d0"], m13c["width_p80_d2"], m13c["width_p80_d3"], m13c["width_p80_e1"], m13c["width_p70_d0"],
         len(m13c), len(_width_columns(""))), (0.1, -0.2, "", 0.5, "", 18, 18))
    chk("13c width classes: few lines the weakest",
        [_width_cls1("NE", x_, [3.0, 6.0], 3) for x_ in (2.0, 3.0, 4.0, 9.0)], [2, 2, 1, 0])
    # 13d agent share2: WS reads a JOB_SHARE line as same-item; JobShare's class variance and class selection
    l13d = l13c + [[None] * 6 + [200.0, None, None, None, "job_share_blend", False, True]]
    chk("13d width signals: a JOB_SHARE line is same-item evidence",
        round(_width_signals(l13d, 121.0, 5, 110.0)["WS"], 6), round(400.0 / 1200.0, 6))
    js13 = JobShare.__new__(JobShare)
    js13.edges, js13.memo, js13.memo_s = (1e6,), {}, {}
    js13.sel = (lambda it_, D_=None: (0.5, 2.0))
    l13s = [math.log(0.02), math.log(0.08)] * 15 + [math.log(0.01)] * 5
    js13.items = {("x", "MO"): {"d": ["%04d-01-01" % (1990 + i_) for i_ in range(35)], "ls": l13s,
                                "cls": [0] * 30 + [1] * 5}}
    js13.cfg = {"classes": True, "class_min": 20}
    a13 = js13.share(("x", "MO"), None, 5e5)
    b13 = js13.share(("x", "MO"), None, 5e6)
    js13.cfg, js13.memo_s = {"classes": True, "class_min": 20, "wvar": "class"}, {}
    c13 = js13.share(("x", "MO"), None, 5e5)
    js13.cfg, js13.memo_s = {"classes": True, "class_min": 20, "wvar": "class", "csel": True}, {}
    d13 = (js13.share(("x", "MO"), None, 5e6), js13.share(("x", "MO"), None, 5e5)["scope"])
    js13.sel = (lambda it_, D_=None: (0.3, 0.4))
    chk("13d job share: class share, pooled weight (SHBL)",
        (round(a13["share"], 6), a13["scope"], round(a13["w"], 6), b13["scope"], round(b13["w"], 6)),
        (0.04, "class", 0.8, "all", 0.8))
    chk("13d job share: the class's own variance in the weight (wvar)",
        round(c13["w"], 6), round(2.0 / (2.0 + statistics.variance(l13s[:30])), 6))
    chk("13d job share: a share item in its size class only when deep and steady enough (csel)",
        d13 + (js13.share(("x", "MO"), None, 5e5),), (None, "class", None))
    # 13e agent sharebig: the weight read in the job's size class (wvar "err") and the nearest-in-size share (knn)
    js13e = JobShare.__new__(JobShare)
    js13e.edges, js13e.memo, js13e.memo_s, js13e.memo_e = (1e6,), {}, {}, {}
    js13e.sel = (lambda it_, D_=None: (0.5, 2.0))
    l13e = [math.log(0.02), math.log(0.08)] * 10 + [math.log(0.01), math.log(0.03)] * 10
    u13e = [math.log(10.0)] * 20 + [math.log(1000.0)] * 20
    c13e1, c13e2, a13e = [0.0], [0.0], 0.0
    for lu_ in u13e:
        c13e1.append(c13e1[-1] + (lu_ - u13e[0]))
        c13e2.append(c13e2[-1] + (lu_ - u13e[0]) ** 2)
    d13e = ["%04d-01-01" % (1980 + i_) for i_ in range(40)]
    js13e.items = {("x", "MO"): {"d": d13e, "ls": l13e, "cls": [0] * 20 + [1] * 20,
                                 "lx": [math.log(5e5)] * 20 + [math.log(5e6)] * 20, "u0": u13e[0],
                                 "ue": [[("b", lu_)] for lu_ in u13e], "ub": {"b": (d13e, c13e1, c13e2)}}}
    v13e = 0.5 * math.log(100.0)
    v13e = v13e * v13e
    js13e.cfg = {"classes": True, "class_min": 20, "wvar": "err"}
    e13 = js13e.share(("x", "MO"), None, 5e6)
    f13 = js13e.share(("x", "MO"), None, 5e5)
    js13e.cfg, js13e.memo_s = {"classes": True, "class_min": 20, "wvar": "err", "big_min": 1e6}, {}
    g13 = js13e.share(("x", "MO"), None, 5e5)
    js13e.cfg, js13e.memo_s, js13e.memo_e = {"classes": True, "class_min": 20, "knn": 20}, {}, {}
    k13 = js13e.share(("x", "MO"), None, 4e6)
    chk("13e job share: the unit price's spread around the all-size band centre (wvar err)",
        (round(js13e._vu_err(("x", "MO"), None, list(range(20, 40)))[0], 6), round(e13["w"], 6),
         round(f13["w"], 6)),
        (round(v13e, 6), round(v13e / (v13e + statistics.variance(l13e[20:])), 6),
         round(v13e / (v13e + statistics.variance(l13e[:20])), 6)))
    chk("13e job share: below big_min the weight stays pooled",
        (round(g13["w"], 6), round(g13["share"], 6)), (0.8, round(math.exp(statistics.median(l13e[:20])), 6)))
    chk("13e job share: the share and weight of the 20 nearest in size (knn)",
        (k13["scope"], k13["n_used"], round(k13["share"], 6), round(k13["w"], 6)),
        ("near", 20, round(math.exp(statistics.median(l13e[20:])), 6),
         round(v13e / (v13e + statistics.variance(l13e[20:])), 6)))

    # 13f agent megajob: P50_LEVEL's signals, class and level
    s13f = _lvl_signals([[None] * 6 + [a_, None, None, None, "k", False, True] for a_ in (100.0, 100.0, 200.0)]
                        + [[None] * 6 + [50.0, None, None, None, "k", True, True]])
    chk("13f p50 level: NE, NL, T of the priced covered lines",
        (round(s13f["NE"], 6), s13f["NL"], s13f["T"]), (round(400.0 ** 2 / 60000.0, 6), 3.0, 400.0))
    cf13f = {"sig": "NL", "edges": (2.0, 5.0)}
    chk("13f p50 level: the class (no signal: -1)", (_lvl_class(cf13f, s13f), _lvl_class(cf13f, {"NL": None})),
        (1, -1))
    chk("13f p50 level: g = exp(-n / (n + k) x median ln r); none: 1",
        (round(_lvl_factor([math.log(0.8), math.log(0.9), math.log(1.2)], 20.0), 9), _lvl_factor([], 20.0)),
        (round(math.exp(-math.log(0.9) * 3 / 23.0), 9), 1.0))

    # 14 a year past the index's last row is carried flat -- never priced
    #    at its vintage with the escalation silently dropped -- and said so
    e14 = escalation(t, "2025", "2027", "municipal")
    chk("14 a year past the index is carried flat",
        round(e14["factor"], 6), round(130.0 / 140.3, 6))
    chk("14 and the result says from which year", e14["carried_from"], 2026)
    chk("14 a year the index has carries nothing",
        escalation(t, "2025", "2026", "municipal")["carried_from"], None)
    chk("14 the market arm is kept, not borrowed", e14["borrowed"], False)
    r14 = estimate(t, items, 4, "municipal", "2027")
    chk("14 the trace says the level was carried",
        any(w.startswith("index carried flat")
            for w in r14["trace"][0]["why"]), True)
    chk("14 and the estimate warns in dollars",
        any("carried flat" in w for w in r14["warnings"]), True)
    chk("14 same money as the last year's level",
        round(r14["market_total"], 4),
        round(estimate(t, items, 4, "municipal", "2026")["market_total"], 4))

    # 15 the not-under guard: widens after a miss, recovers after a hit,
    #    never narrower than its target quantile, never below 0.02
    T15 = GUARD_TARGET
    a15 = round(T15 - 0.02 * (1 - T15), 6)
    chk("15 a miss lowers the level by gamma x (1 - target)",
        round(_guard_step(T15, [True], 0.02), 6), a15)
    chk("15 a hit raises it by gamma x target",
        round(_guard_step(a15, [False], 0.02), 6), round(a15 + 0.02 * T15, 6))
    chk("15 after hits it relaxes above the target",
        round(_guard_step(T15, [False, False], 0.02), 6),
        round(T15 + 2 * 0.02 * T15, 6))
    chk("15 but never above the plain 20th percentile",
        round(_guard_step(NOT_UNDER_FLOOR, [False, False], 0.02), 6),
        round(NOT_UNDER_FLOOR, 6))
    chk("15 the target sits below the user's 20% floor",
        GUARD_TARGET < NOT_UNDER_FLOOR, True)
    chk("15 never below 0.02", round(_guard_step(0.03, [True] * 5, 0.02), 6),
        0.02)
    #    end to end: 40 calibration lettings, then three misses and a hit
    trip15 = [("2020-%02d-%02d" % (1 + i // 28, 1 + i % 28),
               0.8 + 0.4 * i / 39, 0.0, 1.0) for i in range(40)]
    trip15 += [("2021-01-0%d" % (i + 1), c, 0.0, 1.0)
               for i, c in enumerate((0.5, 0.5, 0.5, 3.0))]
    g15 = _not_under_guard(trip15, 0.02)
    chk("15 three misses and a hit", round(g15["alpha"], 6),
        round(T15 - 3 * 0.02 * (1 - T15) + 0.02 * T15, 6))
    chk("15 scored only once 40 earlier lettings exist",
        (g15["n_scored"], round(g15["under_share"], 6)), (4, 0.75))
    chk("15 a hit after the 40th letting relaxes it by gamma x target",
        round(_not_under_guard(trip15[:40] + [("2021-01-01", 3.0, 0.0, 1.0)],
                               0.02)["alpha"], 6), round(T15 + 0.02 * T15, 6))

    # 16 a forward calibration file: estimate() divides by its p_not_under
    t7.calib["municipal"]["p_not_under"] = "0.7"
    t7.calib["municipal"]["not_under_level"] = "0.17"
    r16 = estimate(t7, items, 4, "municipal", "2026")
    chk("16 not-under estimate = estimate / p_not_under",
        round(r16["expected_low_p80"] / r16["expected_low"], 6),
        round(1 / 0.7, 6))
    chk("16 and the guard's level is reported", r16["not_under_level"], 0.17)

    # 17 forward tables hold only lettings dated strictly before D
    c17 = {"fam": {("gabion_wall", "CY", ""): {
        "A": [(100.0, 50.0, 2024.0, "o1")],
        "B": [(300.0, 50.0, 2025.0, "o2")]}}, "band": {}, "tok": {}}
    k17 = _forward_kinds(c17, {"A": "2024-03-01", "B": "2025-03-01"})
    key17 = ("gabion_wall", "CY", "")

    def at17(D):
        r_ = ForwardTables(t, k17, {}, D, t.index, t.disc,
                           t.disc_muni).ref.get(key17)
        return None if r_ is None else (r_["n_projects"], r_["price_median"])
    chk("17 before every letting: no reference", at17("2024-01-01"), None)
    chk("17 a later letting is not seen", at17("2025-01-01"), (1, 100.0))
    chk("17 nor one dated D itself", at17("2025-03-01"), (1, 100.0))
    chk("17 and once both are earlier, both count", at17("2025-06-01"),
        (2, 200.0))

    # 18 F1's size cells: size_ref and the slope k, forward, with the
    # registered defaults (k = 1 for pipes, 0 otherwise, until >= 5 sizes
    # and >= 20 lettings support a fit)
    rows18, sizes18, av18 = [], [], {}
    for i in range(20):
        pk = "L%02d" % i
        av18[pk] = "%d-%02d-01" % (2020 + i // 12, i % 12 + 1)
        s_ = (6.0, 8.0, 10.0, 12.0, 16.0)[i % 5]
        rows18.append(("municipal", pk, "water_pipe", "LF",
                       "4-12" if s_ <= 12 else "12-24", 100.0, 10.0 * s_, True,
                       "b", "%g in water line" % s_, "o", "2020"))
        sizes18.append(s_)
    si18 = SizeCells(rows18, sizes18, av18)
    chk("18 size_ref = median entry size of the cell", si18.size_ref(
        ("water_pipe", "LF", "4-12")), 9.0)
    chk("18 nothing before the first letting",
        si18.size_ref(("water_pipe", "LF", "4-12"), "2019-01-01"), None)
    chk("18 k before 20 lettings: the pipe default 1",
        si18.k_at("water_pipe", "LF", "2021-01-01")[0], 1.0)
    chk("18 k on 20 lettings, 5 sizes: fitted (price ~ size -> 1)",
        (round(si18.k_at("water_pipe", "LF")[0], 9),
         si18.k_at("water_pipe", "LF")[1]["src"]), (1.0, "fit"))
    chk("18 k default for a non-pipe family is 0",
        si18.k_at("gabion_wall", "CY")[0], 0.0)

    # 19 F1 in item_market_price: a sized line whose size has no band cell
    # no longer takes the UNSIZED cell
    t19 = Tables.__new__(Tables)
    t19.missing, t19.notes = [], []
    t19.ref = {("water_pipe", "LF", ""): {"price_median": "45", "qty_median":
                                          "100", "usable": "yes",
                                          "n_projects": "30"},
               ("water_pipe", "LF", "4-12"): {"price_median": "90", "qty_median":
                                              "100", "usable": "thin",
                                              "n_projects": "4"},
               ("water_pipe", "LF", "12-24"): {"price_median": "160",
                                               "qty_median": "100",
                                               "usable": "thin",
                                               "n_projects": "4"}}
    t19.ref_band, t19.ref_tok, t19.shape, t19.borrow_sigma = {}, {}, {}, {}
    t19.tok_inv = collections.defaultdict(
        lambda: collections.defaultdict(list))
    t19.index, t19.calib, t19.D = {}, {}, None
    t19.size_cells = si18
    p19 = item_market_price(t19, "water_pipe", "LF", 100.0, "36-48", None,
                            "municipal", "48 in water main")
    chk("19 without its size the line keeps the unsized fallback",
        (p19["price"], p19["price_key"]), (45.0, "family+unit+size"))
    p19 = item_market_price(t19, "water_pipe", "LF", 100.0, "36-48", None,
                            "municipal", "48 in water main", 48.0)
    k19 = si18.k_at("water_pipe", "LF")[0]
    chk("19 with it, F1: nearest sized cell x (48 / 16) ** k",
        (round(p19["price"], 6), p19["price_key"], p19["f1"]["ref_key"]),
        (round(160.0 * (48.0 / 16.0) ** k19, 6), "f1_nearest_size",
         ("water_pipe", "LF", "12-24")))
    with pricing_rule(size_fallback=False):
        p19o = item_market_price(t19, "water_pipe", "LF", 100.0, "36-48",
                                 None, "municipal", "48 in water main", 48.0)
    chk("19 switched off, the rule before F1", p19o["price"], 45.0)
    t19.size_cells = SizeCells([], [], {})
    p19n = item_market_price(t19, "water_pipe", "LF", 100.0, "36-48", None,
                             "municipal", "48 in water main", 48.0)
    chk("19 no sized cell at all: unpriced, never the unsized cell",
        (p19n["price"], p19n["f1"].get("no_sized_cell")), (None, True))

    # 20 F2: a removal-only line keys apart, and with no removal cell of its
    # own it gets the schedule's typical line amount
    chk("20 removal-only lines key apart", (
        family_key("water_pipe", "remove existing 8 in water line"),
        family_key("water_pipe", "remove and replace 8 in water line")),
        ("water_pipe#rm", "water_pipe"))
    t20 = Tables.__new__(Tables)
    t20.__dict__.update({k: v for k, v in t19.__dict__.items()})
    t20.size_cells = None
    t20.disc_muni = {4: {"f": 0.826, "p25": 0.8, "p75": 0.9, "lettings": 32}}
    t20.disc = dict(t20.disc_muni)
    items20 = [{"family": "water_pipe", "unit": "LF", "quantity": 100.0,
                "description": "8 in water line"},
               {"family": "water_pipe", "unit": "LF", "quantity": 300.0,
                "description": "12 in water line"},
               {"family": "water_pipe", "unit": "LF", "quantity": 50.0,
                "description": "remove existing water line"}]
    r20 = estimate(t20, items20, 4, "municipal")
    chk("20 TYPICAL_LINE_FILL off: the removal-only line with no cell of its "
        "own has no price (the user's)",
        (r20["trace"][2].get("price"), r20["trace"][2].get("removal_no_cell"),
         r20["trace"][2].get("typical_line_imputed")), (None, True, None))
    g20 = globals()
    g20["TYPICAL_LINE_FILL"] = True
    try:
        r20 = estimate(t20, items20, 4, "municipal")
    finally:
        g20["TYPICAL_LINE_FILL"] = False
    chk("20 typical line amount = median of the other lines' amounts",
        (r20["trace"][2]["price_key"], round(r20["trace"][2]["price"] * 50, 6)),
        ("removal_typical_line", round(statistics.median([4500.0, 13500.0]), 6)))

    # 21 V2: sqrt(CMP x line-priced bid part); no comparable -> the line bid
    P21 = {"market": "municipal", "L": [], "id_list": [], "inv": {},
           "postings": {}}
    pool21 = comparables.Pool.__new__(comparables.Pool)
    pool21.market, pool21.E = "municipal", sys.modules[__name__]
    pool21.ctx, pool21.bg = comparables.Ctx(P21), comparables.BetaGamma([])
    t20.comparables = {"municipal": pool21}
    it21 = [{"family": "water_pipe", "unit": "LF", "quantity": 100.0,
             "description": "8 in water line"}]
    r21 = estimate(t20, it21, 4, "municipal", "2026",
                   {"date": "2026-01-15"})
    chk("21 no comparable: the bid part is the line-priced one",
        (r21["comparables"]["n_comps"], round(r21["bid_part"], 9)),
        (0, round(r21["bid_part_lines"], 9)))
    tk = comparables.tokens("8 in water line")
    L21 = [{"pk": "C1", "date": "2025-01-01", "year": "2025", "n": 4,
            "low": 7000.0, "nonls": 6000.0, "owner": "x", "wtype": "",
            "lines": [{"iid": 0, "unit": "LF", "q": 100.0, "u": 60.0,
                       "rm": False, "ls": False}], "by_iid": {0: [0]}}]
    pool21.ctx = comparables.Ctx({"market": "municipal", "L": L21,
                                  "id_list": [(tk, "LF")],
                                  "inv": {"LF": {w: [0] for w in tk}},
                                  "postings": {0: comparables.np.array([0])}})
    r21 = estimate(t20, it21, 4, "municipal", "2026",
                   {"date": "2026-01-15"})
    chk("21 one earlier comparable: sqrt(CMP x line bid), CMP = its price",
        (r21["comparables"]["comps"], round(r21["comparables"]["cmp"], 9),
         round(r21["bid_part"], 9)),
        (["C1"], 6000.0, round(math.sqrt(6000.0 * r21["bid_part_lines"]), 9)))
    r21b = estimate(t20, it21, 4, "municipal", "2026",
                    {"date": "2024-06-01"})
    chk("21 a comparable dated after the schedule is never used",
        r21b["comparables"]["n_comps"], 0)
    with pricing_rule(comparables=False):
        r21o = estimate(t20, it21, 4, "municipal", "2026",
                        {"date": "2026-01-15"})
    chk("21 switched off: no blend", (r21o.get("comparables"),
                                      r21o["bid_part"] == r21o["bid_part_lines"]),
        (None, True))
    chk("21 the switches are restored", (SIZE_FALLBACK, COMPARABLES_BLEND,
                                         item_tokens.REMOVAL_IDENTITY),
        (True, True, True))

    # 22 T1 (TxDOT): D1 classes; the mobilization ratio, forward; D1 cells
    # with >= D1_MIN records before D; the C4 exact rule; estimate() with
    # T1 on a TxDOT schedule; municipal and the switch untouched
    chk("22 D1 bidder classes", [d1_n_class(n) for n in (2, 3, 4, 5, 6, 7)],
        [0, 1, 1, 2, 2, 3])
    chk("22 D1 size classes", [d1_s_class(x) for x in (
        249999.0, 250000.0, 999999.0, 1e6, 5e6)], [0, 1, 1, 2, 3])
    pool22 = []
    for pk, D_, mob_, base_ in (("T1", "2024-01-10", (5.0, 8.0), (100.0, 100.0)),
                                ("T2", "2024-05-10", (30.0, 30.0), (100.0, 300.0)),
                                ("M1", "2024-02-10", (50.0, 50.0), (100.0, 100.0))):
        mk22 = "municipal" if pk.startswith("M") else "txdot"
        for b, (m_, s_) in enumerate(zip(mob_, base_)):
            pool22.append((mk22, pk, "mobilization", "LS", "", 1.0, m_,
                           b == 0, "b%d" % b, "mobilization", "o", "2024"))
            pool22.append((mk22, pk, "excavation", "CY", "", 10.0, s_ / 10.0,
                           b == 0, "b%d" % b, "excavation", "o", "2024"))
    av22 = {"T1": "2024-01-10", "T2": "2024-05-10", "M1": "2024-02-10"}
    mr22 = MobRatio(pool22, av22, "txdot")
    chk("22 mobilization ratio before T2: T1's bids only, municipal out",
        mr22.at("2024-03-01"), (statistics.median([0.05, 0.08]), 1))
    chk("22 mobilization ratio: same-date letting blind, then both",
        (mr22.at("2024-05-10")[1], mr22.at(None)),
        (1, (statistics.median([0.05, 0.08, 0.3, 0.1]), 2)))
    st22 = T1State([], {})
    for i in range(D1_MIN):
        st22.note_scored("2024-01-%02d" % (i + 1), 4, 300000.0, 0.9 + i / 100,
                         1.0)
    chk("22 D1 cell: < D1_MIN records before D -> None",
        st22.d1(4, 300000.0, "2024-01-10"), None)
    chk("22 D1 cell: D1_MIN records -> their median",
        round(st22.d1(3, 900000.0, "2024-02-01"), 9),
        round(statistics.median([0.9 + i / 100 for i in range(D1_MIN)]), 9))
    chk("22 D1 cell: another class has none", st22.d1(7, 300000.0,
                                                      "2024-02-01"), None)
    q22 = "reflective pavement marker yellow"
    t22 = Tables.__new__(Tables)
    t22.__dict__.update({k: v for k, v in t19.__dict__.items()})
    t22.ref_tok = {}
    for dsc, pr, npj in ((q22, "10", 6), ("reflective pavement marker", "4", 9),
                         ("reflective pavement marker white", "5", 9)):
        t22.ref_tok[(item_tokens.tokens(dsc), "EA", "0-10")] = {
            "price_median": pr, "n_projects": npj, "vintage_year": None,
            "usable": "yes", "tok": dsc}
    t22.tok_inv = collections.defaultdict(lambda: collections.defaultdict(list))
    for k in t22.ref_tok:
        for w in k[0]:
            t22.tok_inv["EA"][w].append(k)
    p22t = item_market_price(t22, "other", "EA", 5.0, "", None, "txdot", q22)
    p22m = item_market_price(t22, "other", "EA", 5.0, "", None, "municipal",
                             q22)
    with pricing_rule(txdot_c4d1=False):
        p22o = item_market_price(t22, "other", "EA", 5.0, "", None, "txdot",
                                 q22)
    chk("22 C4: TxDOT takes the exact cell; municipal and off the median",
        (p22t["price"], p22t.get("token_exact_rule"), p22m["price"],
         p22o["price"]), (10.0, True, 5.0, 5.0))
    t22.disc = {4: {"f": 0.9, "p25": 0.8, "p75": 1.0, "lettings": 40}}
    t22.disc_muni = {4: {"f": 0.8, "p25": 0.7, "p75": 0.9, "lettings": 40}}
    t22.comparables, t22.size_cells, t22.D = None, None, "2024-06-01"
    t22.t1 = T1State(pool22, av22)
    for i in range(D1_MIN):
        t22.t1.note_scored("2024-01-%02d" % (i + 1), 4, 100.0, 0.7, 1.0)
    it22 = [{"family": "water_pipe", "unit": "LF", "quantity": 100.0,
             "description": "8 in water line"},
            {"family": "mobilization", "unit": "LS", "quantity": 1.0,
             "description": "mobilization"}]
    r22 = estimate(t22, it22, 4, "txdot")
    S22 = r22["trace"][0]["price"] * 100.0
    r_mob = t22.t1.mob.at("2024-06-01")
    chk("22 TxDOT: no T1 ratio with < MOB_MIN_LETTINGS lettings; D1 f",
        (r_mob[1] < MOB_MIN_LETTINGS, r22["trace"][1].get("price_key")
         == "mobilization_ratio", r22["discount"]["f"]), (True, False, 0.7))
    t22.t1.mob.lets = ["2024-01-01"] * MOB_MIN_LETTINGS
    r22 = estimate(t22, it22, 4, "txdot")
    chk("22 TxDOT, LS_USER_PRICED: mobilization is the user's price; the "
        "total is the rest of the schedule",
        (r22["trace"][1].get("price"), r22["trace"][1].get("lump_sum_user"),
         r22["trace"][1].get("price_key"), round(r22["market_total"], 9)),
        (None, True, None, round(S22, 9)))
    g22 = globals()
    old22 = g22["LS_USER_PRICED"]
    g22["LS_USER_PRICED"] = False
    try:
        r22 = estimate(t22, it22, 4, "txdot")
    finally:
        g22["LS_USER_PRICED"] = old22
    chk("22 TxDOT, LS_USER_PRICED off: mobilization = r x S, total and bid "
        "part follow",
        (r22["trace"][1]["price_key"], round(r22["trace"][1]["price"], 9),
         round(r22["market_total"], 9), round(r22["bid_part"], 9)),
        ("mobilization_ratio", round(r_mob[0] * S22, 9),
         round(S22 + r_mob[0] * S22, 9), round((S22 + r_mob[0] * S22) * 0.7, 9)))
    r22m = estimate(t22, it22, 4, "municipal")
    with pricing_rule(txdot_c4d1=False):
        r22o = estimate(t22, it22, 4, "txdot")
    chk("22 municipal and switched off: no ratio, production f(n)",
        (r22m["discount"]["f"], r22m["trace"][1].get("price_key"),
         r22o["discount"]["f"], r22o["trace"][1].get("price_key")),
        (0.8, None, 0.9, None))
    chk("22 the switch is restored", TXDOT_C4D1, True)

    # 23 coverage scope: an uncovered line is not priced, out of the total,
    # listed with its class; a quote is face value outside P50/P80 and gives
    # the complete total; an allowance with its amount stays owner-set;
    # not_covered by majority and by a whole-facility LS line; the switch
    # off prices every line; MobRatio and covered_actual
    t23 = Tables.__new__(Tables)
    t23.__dict__.update({k: v for k, v in t22.__dict__.items()})
    t23.t1, t23.comparables = None, None
    t23.calib = {"municipal": {"level_correction": "1", "quantiles_basis":
                               "centred", "p10": "0.8", "p90": "1.2",
                               "p25": "0.9", "p75": "1.1", "p20": "0.85"}}
    base23 = [{"family": "water_pipe", "unit": "LF", "quantity": 100.0,
               "description": "8 in water line", "item_no": "1"},
              {"family": "mobilization", "unit": "LS", "quantity": 1.0,
               "description": "mobilization", "item_no": "2"}]
    pump23 = {"family": "other", "unit": "EA", "quantity": 2.0, "item_no": "3",
              "description": "furnish and install 250 hp vertical turbine pumps"}
    r23 = estimate(t23, base23 + [pump23], 4, "municipal")
    with pricing_rule(coverage_scope=False):
        r23o = estimate(t23, base23 + [pump23], 4, "municipal")
    r23b = estimate(t23, base23, 4, "municipal")
    chk("23 the uncovered pump line: not priced, listed, outside the total",
        (r23["trace"][2]["price"], r23["trace"][2]["uncovered"],
         [(u["item"], u["class"], u["status"]) for u in r23["uncovered"]],
         round(r23["uncovered_share_lines"], 6), r23["market_total"]
         == r23b["market_total"], round(r23["expected_low"], 9)
         == round(r23b["expected_low"], 9),
         r23["unpriced"] == r23b["unpriced"],
         r23["warnings"][0].startswith(COVERAGE_STATUS), r23["not_covered"]),
        (None, "pump_equipment", [("3", "pump_equipment", COVERAGE_STATUS)],
         round(1 / 3, 6), True, True, True, True, False))
    chk("23 switched off: the pump line is priced (or counted unpriced) as "
        "before, nothing uncovered",
        (r23o["trace"][2].get("uncovered"), "uncovered" in r23o,
         r23o["trace"][2]["price_key"] != "uncovered"), (None, False, True))
    q23 = dict(pump23, quote=900000.0)
    r23q = estimate(t23, base23 + [q23], 4, "municipal")
    chk("23 a vendor quote: face value outside P50/P80, complete total",
        (round(r23q["expected_low"], 6) == round(r23["expected_low"], 6),
         round(r23q["complete_total"] - r23q["expected_low"], 6),
         round(r23q["complete_total_p80"] - r23q["expected_low_p80"], 6),
         r23q["uncovered"][0]["quote"]), (True, 900000.0, 900000.0, 900000.0))
    al23 = {"family": "contingency", "unit": "LS", "quantity": 1.0,
            "description": "lift station contingency", "amount": 50000.0}
    r23a = estimate(t23, base23 + [al23], 4, "municipal")
    chk("23 an allowance-like uncovered line with its amount stays owner-set",
        (r23a["trace"][2].get("fixed_amount"), r23a["uncovered"]),
        (50000.0, []))
    r23w = estimate(t23, base23 + [{"family": "other", "unit": "LS",
                                    "quantity": 1.0, "item_no": "9",
                                    "description": "Lift Station - Complete "
                                                   "in Place"}],
                    4, "municipal")
    r23m = estimate(t23, [base23[0], pump23, dict(pump23, item_no="4")], 4,
                    "municipal")
    if WHOLE_FACILITY_RULE:
        chk("23 not_covered: a whole-facility LS line; uncovered lines > half; "
            "no P50/P80, only the warning",
            (r23w["not_covered"], r23w["expected_low"], len(r23w["warnings"]),
             r23m["not_covered"], r23m["expected_low"], r23m.get("expected_low_p80"),
             r23["not_covered"]), (True, None, 1, True, None, None, False))
    else:
        chk("23 not_covered: uncovered lines > half (rule (a)); a whole-facility "
            "LS line alone is listed, flagged, and does not void the estimate",
            (r23w["not_covered"], r23w["expected_low"] is not None,
             [u["whole_facility"] for u in r23w["uncovered"]],
             r23m["not_covered"], r23m["expected_low"], r23m.get("expected_low_p80"),
             r23["not_covered"]), (False, True, [True], True, None, None, False))
    chk("23 the whole-facility rule (b) reads the description only",
        [is_whole_facility(d, u) for d, u in (
            ("lift station complete in place", "LS"),
            ("complete pump station", "LS"),
            ("lift station rehabilitation", "L.S."),
            ("ground storage tank 1 0 mg", "LS"),
            ("lift station complete in place", "EA"),
            ("lift station odor control", "LS"),
            ("lift station site work", "LS"),
            ("electrical building", "LS"),
            ("paint interior wet coating system for 1 500 000 gallon "
             "elevated storage tank", "LS"))],
        [True, True, True, True, False, False, False, False, False])
    pool23 = []
    for b, (mob_, pmp_) in enumerate(((10.0, 1000.0), (20.0, 3000.0))):
        for fam_, un_, q_, u_, dn_ in (
                ("mobilization", "LS", 1.0, mob_, "mobilization"),
                ("excavation", "CY", 10.0, 10.0, "excavation"),
                ("other", "EA", 1.0, pmp_, "furnish and install pumps")):
            pool23.append(("txdot", "TP", fam_, un_, "", q_, u_, b == 0,
                           "b%d" % b, dn_, "o", "2024"))
    av23 = {"TP": "2024-01-10"}
    with pricing_rule(coverage_scope=False):
        mr23o = MobRatio(pool23, av23, "txdot").at(None)
    mr23 = MobRatio(pool23, av23, "txdot").at(None)
    chk("23 MobRatio: uncovered lines out of the base under the coverage scope",
        (mr23, mr23o), ((statistics.median([0.1, 0.2]), 1),
                        (statistics.median([10.0 / 1100.0, 20.0 / 3100.0]),
                         1)))
    k23 = ("other", "EA", "", "0-10", "furnish and install pumps")
    d23 = {"wamt": {k23: 1000.0}, "bamt": {k23: {"b0": 1000.0, "b1": 3000.0,
                                                 "b2": 2000.0}}}
    cv23 = covered_actual(d23, {k23}, 5000.0)
    with pricing_rule(coverage_scope=False):
        cv23o = covered_actual(d23, {k23}, 5000.0)
    chk("23 covered actual: low minus the low bidder's own uncovered amount; "
        "the median bidder's for the sensitivity; the whole low bid when off",
        (cv23["actual_low"], cv23["actual_low_med"], cv23["actual_low_full"],
         cv23o), (4000.0, 3000.0, 5000.0, {"actual_low": 5000.0}))
    chk("23 the switch is restored", COVERAGE_SCOPE, True)

    # 24 MC: a municipal line reads the municipal-only cell of the same key
    # (token, band and family tiers) when it has >= MUNI_CELLS_NMIN lettings,
    # else the pooled cell; TxDOT lines and the switch off read the pooled
    # cell; forward, a letting dated D and later ones never count.  MC is OFF
    # by default (round 10 CORE), so these run under pricing_rule(muni_cells=
    # True)
    chk("24 MC is on in production (since round 23, 2026-11-22)", MUNI_CELLS,
        True)
    pool23, av23 = [], {}
    n_mu = MUNI_CELLS_NMIN
    for i in range(n_mu + 7):                      # TxDOT first, then municipal
        mk23 = "txdot" if i < 7 else "municipal"
        pk = "%s%d" % (mk23[0].upper(), i)
        av23[pk] = ("2023-%02d-01" % (i + 1)) if i < 7 else (
            "2024-%02d-01" % (i - 6))
        u23 = 6.0 if mk23 == "municipal" else 2.0
        for b in range(2):
            pool23.append((mk23, pk, "zz_test", "CY", "", 50.0, u23, b == 0,
                           "b%d" % b, "special widget fill", "o", "2024"))
            pool23.append((mk23, pk, "zz_band", "CY", "", 50.0, u23 * 10, b == 0,
                           "b%d" % b, "", "o", "2024"))
    cells23 = _reference_cells(pool23)
    t23 = Tables.__new__(Tables)
    t23.__dict__.update({k: v for k, v in t19.__dict__.items()})
    t23.ref_tok = _HeldOutMap(cells23["tok"], None, 2, "tok", {})
    t23.ref_band = _HeldOutMap(cells23["band"], None, 2, "band", {})
    t23.ref = _HeldOutMap(cells23["fam"], None, 1, "fam", {})
    t23.tok_inv = cells23["tok_inv"]
    t23.size_cells, t23.D, t23.comparables, t23.t1 = None, None, None, None
    t23.disc = {4: {"f": 0.9, "p25": 0.8, "p75": 1.0, "lettings": 40}}
    t23.disc_muni = dict(t23.disc)
    with pricing_rule(muni_cells=True):
        kinds23, cm23 = muni_forward_kinds(pool23, av23)
    with pricing_rule(muni_cells=False):
        mc_off23 = muni_forward_kinds(pool23, av23)
    chk("24 MC off: no municipal cells are built", mc_off23, (None, None))
    t23.ref_tok_m = _MuniMap(cm23["tok"], None, MUNI_CELLS_NMIN, "tok", {})
    t23.ref_band_m = _MuniMap(cm23["band"], None, MUNI_CELLS_NMIN, "band", {})
    t23.ref_m = _MuniMap(cm23["fam"], None, MUNI_CELLS_NMIN, "fam", {})
    it23 = [{"family": "zz_test", "unit": "CY", "quantity": 50.0,
             "description": "special widget fill"},              # token tier
            {"family": "zz_band", "unit": "CY", "quantity": 50.0,
             "description": ""},                                 # band tier
            {"family": "zz_band", "unit": "CY", "quantity": 5000.0,
             "description": ""}]                                 # family tier
    pr23 = lambda r: [(t["price"], t["price_key"], bool(t.get("muni_cell")))  # noqa: E731
                      for t in r["trace"]]
    with pricing_rule(muni_cells=True):
        r23m = estimate(t23, it23, 4, "municipal")
        r23t = estimate(t23, it23, 4, "txdot")
    with pricing_rule(muni_cells=False):
        r23o = estimate(t23, it23, 4, "municipal")
    pooled23 = statistics.median([6.0] * n_mu + [2.0] * 7)
    chk("24 MC: municipal line -> municipal cells (token, band, family)",
        pr23(r23m), [(6.0, "token_jaccard", True),
                     (60.0, "family+unit+size+band", True),
                     (60.0, "family+unit+size", True)])
    chk("24 MC: TxDOT and switched off -> the pooled cells",
        (pr23(r23t), pr23(r23o)),
        ([(pooled23, "token_jaccard", False),
          (pooled23 * 10, "family+unit+size+band", False),
          (pooled23 * 10, "family+unit+size", False)],) * 2)
    t23.ref_tok_m = _MuniMap(cm23["tok"], None, n_mu + 1, "tok", {})
    with pricing_rule(muni_cells=True):
        r23n = estimate(t23, it23[:1], 4, "municipal")
    chk("24 MC: a municipal cell under the minimum is not used",
        pr23(r23n), [(pooled23, "token_jaccard", False)])
    last_m = max(d for k, d in av23.items() if k.startswith("M"))
    ft23 = ForwardTables(t23, _forward_kinds(cells23, av23),
                         cells23["tok_inv"], last_m, {}, t23.disc,
                         t23.disc_muni, muni_kinds=kinds23)
    ft23b = ForwardTables(t23, _forward_kinds(cells23, av23),
                          cells23["tok_inv"], "2025-01-01", {}, t23.disc,
                          t23.disc_muni, muni_kinds=kinds23)
    with pricing_rule(muni_cells=True):
        f23 = (estimate(ft23, it23[:1], 4, "municipal")["trace"][0]["price"],
               estimate(ft23b, it23[:1], 4, "municipal")["trace"][0]["price"])
    chk("24 MC forward: on the last municipal letting's own date only the "
        "earlier ones count (pooled cell); after it, the municipal cell",
        f23, (statistics.median([2.0] * 7 + [6.0] * (n_mu - 1)), 6.0))
    chk("24 the switch is restored (on)", MUNI_CELLS, True)

    # 25 round 10 CORE = MC + E + F1P + T2 + D, every switch OFF by default:
    # the preset round10_core turns on exactly those five and is undone after
    # its block; F1P's pipe-like rule; T2 on a municipal family cell backed by
    # one letting; D's identical-bid rule and its back-test schedule hook;
    # E's municipal removal identity on the comparables side
    cmp25 = globals()["comparables"]
    sw25 = lambda: (MUNI_CELLS, cmp25.MUNI_REMOVAL_IDENTITY,  # noqa: E731
                    F1_PIPE_ONLY, FAMILY_CELL_T2, IDENTICAL_BID_OWNER_SET)
    off25 = sw25()
    with pricing_rule(round10_core=True):
        on25 = sw25()
    with pricing_rule(muni_cells=True):
        mc25 = sw25()
    chk("25 production: MC on (round 23), the other four off; round10_core "
        "turns on exactly the five; muni_cells alone only MC; restored after",
        (off25, on25, mc25, sw25(), len(ROUND10_CORE)),
        ((True, False, False, False, False), (True,) * 5,
         (True, False, False, False, False),
         (True, False, False, False, False), 5))
    chk("25 F1P: pipe-like families; pipe_fittings only when its size is a "
        "diameter (not the 4 of '2 1/4 in')",
        [_f1p_ok(f, d, z) for f, d, z in (
            ("storm_pipe", "24 in rcp", 24.0),
            ("curb_gutter", "6 in curb", 6.0),
            ("pipe_fittings", "12 in gate valve tee", 12.0),
            ("pipe_fittings", "anchor sleeve 2 1/4 in", 4.0),
            ("pipe_fittings", "ductile iron fittings", 8.0))],
        [True, False, True, False, False])
    pool25 = [("municipal", "M25", "zz_one", "CY", "", 50.0, 7.0, b == 0,
               "b%d" % b, "", "o", "2024") for b in range(2)]
    cells25 = _reference_cells(pool25)
    t25 = Tables.__new__(Tables)
    t25.__dict__.update({k: v for k, v in t23.__dict__.items()})
    t25.ref_tok = _HeldOutMap(cells25["tok"], None, 2, "tok", {})
    t25.ref_band = _HeldOutMap(cells25["band"], None, 2, "band", {})
    t25.ref = _HeldOutMap(cells25["fam"], None, 1, "fam", {})
    t25.tok_inv = cells25["tok_inv"]
    t25.ref_tok_m = t25.ref_band_m = t25.ref_m = None
    it25 = [{"family": "zz_one", "unit": "CY", "quantity": 50.0,
             "description": ""}]
    with pricing_rule(family_cell_t2=True):
        r25m = estimate(t25, it25, 4, "municipal")
        r25t = estimate(t25, it25, 4, "txdot")
    r25o = estimate(t25, it25, 4, "municipal")
    chk("25 T2: a municipal family cell backed by one letting is not used; "
        "TxDOT and the switch off use it",
        (r25m["trace"][0]["price"], bool(r25m["trace"][0].get("t2_skipped")),
         r25t["trace"][0]["price"] is not None,
         r25o["trace"][0]["price"] == r25t["trace"][0]["price"]),
        (None, True, True, True))
    chk("25 D: >= 3 distinct bidders, one identical price, LS or "
        "allowance-like (or exactly 1.00)",
        [identical_bid_owner_set(ps, n, f, u, d) for ps, n, f, u, d in (
            ([5000.0] * 3, 3, "traffic_control", "LS", "traffic control"),
            ([5000.0] * 2, 2, "traffic_control", "LS", "traffic control"),
            ([5000.0, 5000.0, 5100.0], 3, "traffic_control", "LS",
             "traffic control"),
            ([12.0] * 4, 4, "excavation", "CY", "excavation"),
            ([1.0] * 3, 3, "other", "EA", "testing"),
            ([250.0] * 3, 3, "other", "ALLOW", "material testing"))],
        [True, False, False, False, True, True])
    k25 = ("traffic_control", "LS", "", "0-10", "traffic control")
    d25 = {"mk": "municipal", "prices": {k25: [5000.0] * 3},
           "nb": {k25: {"a", "b", "c"}}}
    sos_off = schedule_owner_set(d25, k25)
    with pricing_rule(identical_bid_owner_set=True):
        sos_on = schedule_owner_set(d25, k25)
        sos_tx = schedule_owner_set(dict(d25, mk="txdot"), k25)
    chk("25 D in the back-test schedule: municipal lettings, switch on only",
        (sos_off, sos_on, sos_tx), ((False, False), (True, True),
                                    (False, False)))
    rm25 = "remove existing sanitary sewer pipe"
    rr25 = "remove and replace 6 in concrete pavement"
    e_off = item_tokens.RM_FLAG in cmp25.tokens(rm25, "municipal")
    with pricing_rule(cmp_removal_identity=True):
        e_on = (item_tokens.RM_FLAG in cmp25.tokens(rm25, "municipal"),
                item_tokens.RM_FLAG in cmp25.tokens(rm25, "txdot"),
                item_tokens.RM_FLAG in cmp25.tokens(rr25, "municipal"))
    chk("25 E: the municipal comparables identity carries the removal flag "
        "(not TxDOT, not remove-and-replace, not with the switch off)",
        (e_off,) + e_on, (False, True, False, False))
    chk("25 the switches are restored (MC on, four off)", sw25(),
        (True, False, False, False, False))

    # 26 round 11's selected arm: the preset round11_core_not2 turns on
    # exactly MC, E, F1P and D (not T2), and is undone after its block
    with pricing_rule(round11_core_not2=True):
        on26 = sw25()
    chk("26 round11_core_not2 = round10_core without T2; restored after",
        (on26, sw25(), ROUND11_CORE_NOT2,
         tuple(s for s in ROUND10_CORE if s != "family_cell_t2")),
        ((True, True, True, False, True), (True, False, False, False, False),
         ROUND11_CORE_NOT2, ROUND11_CORE_NOT2))

    # 27 low confidence (LOWCONF): classes, the forward history, and the block is
    # presentation only -- the same schedule gives the same P50/P80 with it
    # on and off
    chk("27 low-confidence classes",
        [lowconf_class(f, u, dsc) for f, u, dsc in (
            ("mobilization", "LS", "mobilization"),
            ("mobilization", "EA", "mobilization bonds"),
            ("other", "LS", "mobilizaton and demobilization"),
            ("other", "LS", "Mobilization (5% max)"),
            ("bonds_insurance", "LS", "bonds and insurance"),
            ("traffic_control", "LS", "traffic control"),
            ("traffic_control", "MO", "traffic control"),
            ("erosion_control", "LS", "swppp"),
            ("erosion_control", "LF", "silt fence"),
            ("site_prep_clearing", "LS", "general site preparation"),
            ("other", "LS", "right of way/easement preparation"),
            ("other", "LS", "general site preperation"),
            ("other", "LS", "storm water pollution prevention plan"),
            ("other", "LS", "scada"),
            ("needs_review", "LS", "mobilization max 5 of total bid"),
            ("storm_pipe", "LF", "24 in rcp"))],
        ["mobilization", "mobilization", "mobilization", "mobilization",
         "bonds_insurance", "traffic_control", None, "swppp_erosion", None,
         "site_prep", "site_prep", "site_prep", "swppp_erosion", None,
         "mobilization", None])
    # a pool of 20 + 20 small lettings (rest $100k, mobilization 5% / 3%
    # of the low bid) dated 2024, and 20 large ones (rest $5M, 4%)
    pool27, avail27 = [], {}
    for i in range(60):
        pk = "lc27_%02d" % i
        big = i >= 40
        rest = 5e6 if big else 1e5
        sh = 0.04 if big else (0.05 if i < 20 else 0.03)
        mob = rest * sh / (1 - sh)
        avail27[pk] = "2024-%02d-%02d" % (1 + i // 28, 1 + i % 28)
        for b, mult, w in (("A", 1.0, True), ("B", 1.2, False)):
            for fam, un, q, u, dn in (
                    ("mobilization", "LS", 1.0, mob * mult, "mobilization"),
                    ("storm_pipe", "LF", 100.0, rest / 300 * mult, "24 rcp"),
                    ("excavation", "CY", 100.0, rest / 300 * mult, "exc"),
                    ("sidewalk", "SY", 100.0, rest / 300 * mult, "walk")):
                pool27.append(("municipal", pk, fam, un, "", q, u, w, b, dn,
                               "own", "2024"))
    lch27 = LowConfShare(pool27, avail27)
    h_small = lch27.at("municipal", "mobilization", 1e5, "2025-01-01")
    h_early = lch27.at("municipal", "mobilization", 1e5, "2024-01-10")
    h_big = lch27.at("municipal", "mobilization", 4e6, "2025-01-01")
    h_mid = lch27.at("municipal", "mobilization", 1e6, "2025-01-01")
    chk("27 history: same size class, forward in time, all sizes when thin",
        (h_small["n"], h_small["scope"], round(h_small["p25"], 4),
         round(h_small["p75"], 4), h_early, h_big["n"],
         round(h_big["median"], 4), h_mid["scope"], h_mid["n"],
         lch27.at("municipal", "traffic_control", 1e5, "2025-01-01"),
         lch27.at("txdot", "mobilization", 1e5, "2025-01-01")),
        (40, "size", 0.03, 0.05, None, 20, 0.04, "all_sizes", 60, None,
         None))
    # presentation only: estimate() with the block on vs off
    t27 = Tables.__new__(Tables)
    t27.__dict__.update(t.__dict__)
    t27.ref = dict(t.ref)
    t27.ref[("mobilization", "LS", "")] = {
        "price_median": "80000", "qty_median": "1", "vintage_year": "2025",
        "usable": "yes", "n_projects": "30", "n_owners": "9"}
    t27.calib = {"municipal": {"market": "municipal", "n": "155",
                               "p10": "0.85", "p25": "0.928", "p75": "1.053",
                               "p90": "1.15", "quantiles_basis": "centred",
                               "level_correction": "1.02",
                               "p_not_under": "0.80"}}
    t27.lowconf = lch27
    s27 = [{"item_no": "1", "family": "mobilization", "unit": "LS",
            "quantity": 1, "description": "Mobilization (5% max)"},
           {"item_no": "2", "family": "gabion_wall", "unit": "CY",
            "quantity": 300, "description": "gabion"},
           {"item_no": "3", "family": "contingency", "unit": "LS",
            "quantity": 1, "amount": 10000.0,
            "description": "construction contingency"}]
    with pricing_rule(comparables=False):
        u27 = estimate(t27, s27, 4, "municipal", "2025",
                       target={"date": "2025-06-01"})
    uu27 = ((u27.get("low_confidence") or {}).get("lines") or [{}])[0]
    chk("27 LS_USER_PRICED: the mobilization is the user's price -- ours "
        "blank, no position, the history range kept for the user",
        (u27["trace"][0].get("price"), uu27.get("user_priced"),
         uu27.get("ours_p50"), uu27.get("position"),
         bool(uu27.get("implied_p50_range")),
         round(uu27.get("rest_p50") or 0, 2)),
        (None, True, None, None, True,
         round(u27["expected_low"] - 10000.0, 2)))
    g = globals()
    g["LS_USER_PRICED"] = False      # the block's arithmetic on a model price
    try:
        with pricing_rule(comparables=False):
            on27 = estimate(t27, s27, 4, "municipal", "2025",
                            target={"date": "2025-06-01"})
            g["LOWCONF"] = False
            try:
                off27 = estimate(t27, s27, 4, "municipal", "2025",
                                 target={"date": "2025-06-01"})
            finally:
                g["LOWCONF"] = True
    finally:
        g["LS_USER_PRICED"] = True
    lc27 = (on27.get("low_confidence") or {}).get("lines") or [{}]
    m27 = lc27[0]
    pm27 = sum(tt["price"] * tt["quantity"] for tt in on27["trace"]
               if tt.get("price"))
    chk("27 P50/P80 identical with the block on and off; no block when off",
        (on27["expected_low"] == off27["expected_low"],
         on27["expected_low_p80"] == off27["expected_low_p80"],
         on27["market_total"] == off27["market_total"],
         "low_confidence" in off27, len(lc27)),
        (True, True, True, False, 1))
    rest27 = on27["expected_low"] - 10000.0 - m27.get("ours_p50", 0)
    chk("27 the block: ours at the P50 level, the size class of the rest, "
        "the implied range and where ours sits",
        (m27.get("class"), m27.get("status"), m27.get("items"),
         round(m27.get("ours_p50", 0), 2),
         round(m27.get("ours_p80", 0), 2),
         (m27.get("history") or {}).get("scope"),
         (m27.get("history") or {}).get("size_class"),
         tuple(round(x, 2) for x in m27.get("implied_p50_range", ())),
         m27.get("position")),
        ("mobilization", LOWCONF_LABEL, ["1"],
         round(80000.0 * (on27["expected_low"] - 10000.0) / pm27, 2),
         round(80000.0 * (on27["expected_low"] - 10000.0) / pm27
               / 0.80, 2),
         "size" if rest27 < 5e5 else "all_sizes",
         lowconf_size_class(rest27),
         tuple(round(rest27 * x / (1 - x), 2) for x in (
             lch27.at("municipal", "mobilization", rest27,
                      "2025-06-01")["p25"],
             lch27.at("municipal", "mobilization", rest27,
                      "2025-06-01")["p75"])),
         "above"))
    t27b = Tables.__new__(Tables)
    t27b.__dict__.update(t27.__dict__)
    del t27b.__dict__["lowconf"]
    g["LS_USER_PRICED"] = False
    try:
        with pricing_rule(comparables=False):
            nb27 = estimate(t27b, s27, 4, "municipal", "2025",
                            target={"date": "2025-06-01"})
    finally:
        g["LS_USER_PRICED"] = True
    nl27 = nb27["low_confidence"]["lines"][0]
    chk("27 bare tables (no history): ours shown, no range, same P50",
        (nl27.get("history"), "implied_p50_range" in nl27,
         nb27["expected_low"] == on27["expected_low"]),
        (None, False, True))

    # 29. round 13 P_L (synthetic): the market level, the share, the hook,
    # the preset.
    av29 = {"m1": "2023-01-01", "m2": "2023-06-01", "t1": "2023-02-01",
            "t2": "2023-03-01", "t3": "2023-04-01", "m3": "2024-01-01",
            "m4": "2023-07-01", "t4": "2023-08-01"}
    mk29 = {k: ("municipal" if k.startswith("m") else "txdot") for k in av29}
    fam29 = {("pipe", "LF", "12"): {"m1": [(100.0, 50.0, 2023.0, "a")],
                                    "t1": [(80.0, 500.0, 2023.0, "b")]},
             ("pipe", "LF", "24"): {"m2": [(220.0, 40.0, 2023.0, "c")],
                                    "t2": [(180.0, 400.0, 2023.0, "d")],
                                    "m3": [(999.0, 10.0, 2024.0, "e")]},
             ("pipe", "LF", ""): {"t3": [(30.0, 100.0, 2023.0, "f")]}}
    band29 = {}
    for i in range(3):
        band29[("conc", "SY", "", "b%d" % i)] = {
            "m1": [(120.0, 1.0, 2023.0, "a")], "m2": [(120.0, 1.0, 2023.0, "a")],
            "m4": [(120.0, 1.0, 2023.0, "a")],
            "t1": [(100.0, 1.0, 2023.0, "b")], "t2": [(100.0, 1.0, 2023.0, "b")],
            "t3": [(100.0, 1.0, 2023.0, "b")]}
    band29[("conc#rm", "SY", "", "b9")] = {"m1": [(10.0, 1.0, 2023.0, "a")]}
    ml29 = MarketLevel({"band": band29, "fam": fam29, "tok": {}}, mk29, av29)
    r29 = ml29.ratio("conc", "2023-12-31")
    chk("29 market level: family scope, 3 both-market cells",
        (round(r29[0], 6), r29[1], r29[2]), (1.2, "family", 3))
    chk("29 market level: too few lettings before D -> none (all < 10)",
        ml29.ratio("conc", "2023-06-15")[1:], ("none", 0))
    chk("29 market level: other family falls back to all (< 10 -> none)",
        ml29.ratio("pipe", "2023-12-31")[1:], ("none", 3))
    chk("29 share: TxDOT share of the cell's lettings before D",
        (ml29.share("fam", ("pipe", "LF", "24"), "2023-12-31"),
         ml29.share("fam", ("pipe", "LF", "24"), "2025-01-01"),
         ml29.share("fam", ("nope", "LF", ""), "2025-01-01")),
        (0.5, 1.0 / 3.0, None))

    class _T29:
        pass
    t29 = _T29()
    t29.D, t29.shape = "2023-12-31", {}
    t29.market_level = ml29
    old29 = MUNI_TXDOT_LEVEL
    g29 = globals()
    g29["MUNI_TXDOT_LEVEL"] = True
    o29e = {"price": 100.0, "n_projects": 3, "why": []}
    _r13_level(t29, o29e, "band", ("conc", "SY", "", "b0"), "conc",
               "municipal")
    chk("29 P_L: x R ** s (s 3/6 = 0.5 at D)",
        round(o29e["price"], 6), round(100.0 * 1.2 ** 0.5, 6))
    o29f = {"price": 100.0, "n_projects": 3, "why": [], "muni_cell": True}
    _r13_level(t29, o29f, "band", ("conc", "SY", "", "b0"), "conc",
               "municipal")
    chk("29 P_L: a municipal-only (MC) cell -> s 0, unchanged",
        o29f["price"], 100.0)
    o29d = {"price": 100.0, "n_projects": 3, "why": []}
    _r13_level(t29, o29d, "band", ("conc", "SY", "", "b0"), "conc", "txdot")
    chk("29 P_L: a TxDOT line is left alone", o29d["price"], 100.0)
    g29["MUNI_TXDOT_LEVEL"] = old29
    with pricing_rule(round13_l=True):
        on29 = MUNI_TXDOT_LEVEL
    chk("29 preset round13_l sets / restores", (on29, MUNI_TXDOT_LEVEL),
        (True, False))

    # 34 round 17: the abandonment identity (AB token flag; AB2 "#ab" key).
    # The token cells of the brief's case: the abandon line's own words and
    # two NEW 8 in sanitary pipe cells (the production pick was a new pipe)
    def t34_tab():
        t = Tables.__new__(Tables)
        t.missing, t.notes = [], []
        t.ref, t.ref_band, t.shape, t.borrow_sigma = {}, {}, {}, {}
        t.index, t.calib, t.D, t.size_cells = {}, {}, None, None
        t.ref_tok = {}
        t.tok_inv = collections.defaultdict(
            lambda: collections.defaultdict(list))
        for d, p in (("abandon existing sanitary sewer line", "22.5"),
                     ("8 in sanitary sewer pvc pipe sdr 26 by open cut",
                      "132.35"),
                     ("8 in pvc sdr 26 astm 3034 sanitary sewer pipe", "142.5")):
            k = (item_tokens.tokens(d), "LF", "200-1000")
            t.ref_tok[k] = {"price_median": p, "n_projects": "2",
                            "usable": "no", "vintage_year": "2024",
                            "tok": " ".join(sorted(k[0]))}
            for w in k[0]:
                t.tok_inv["LF"][w].append(k)
        return t
    ab34 = "Abandon existing 8 inch sanitary sewer pipe in place"
    nw34 = "8 in pvc sdr 26 sanitary sewer pipe by open cut"
    with pricing_rule(abandon_identity=False):
        p34 = item_market_price(t34_tab(), "demo_utility", "LF", 500.0,
                                "6-9 in", None, "municipal", ab34, 8.0)
    chk("34 off: the abandon line takes a new-pipe cell",
        (p34["price"], p34["price_key"]), (132.35, "token_jaccard"))
    with pricing_rule(round17_ab=True):
        p34a = item_market_price(t34_tab(), "demo_utility", "LF", 500.0,
                                 "6-9 in", None, "municipal", ab34, 8.0)
        p34n = item_market_price(t34_tab(), "sanitary_pipe", "LF", 500.0,
                                 "6-9 in", None, "municipal", nw34, 8.0)
        on34 = (item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY,
                family_key("water_pipe", "abandon existing 8 in water line"))
    chk("34 AB: only the abandon cell (22.5); new pipe never the abandon cell",
        (p34a["price"], p34a["token_candidates"], p34n["price"] > 100),
        (22.5, 1, True))
    chk("34 preset round17_ab: the flag only, no family key; restored",
        (on34, item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY),
        ((True, False, "water_pipe"), True, False))
    with pricing_rule(round17_ab2=True):
        on34b = (item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY,
                 family_key("water_pipe", "abandon existing 8 in water line"),
                 family_key("water_pipe", "remove existing 8 in water line"),
                 family_key("water_pipe", "8 in water line"))
        t34b = Tables.__new__(Tables)
        t34b.__dict__.update({k: v for k, v in t20.__dict__.items()})
        items34 = [dict(x) for x in items20[:2]] + [
            {"family": "water_pipe", "unit": "LF", "quantity": 50.0,
             "description": "abandon existing water line"}]
        g34 = globals()
        g34["TYPICAL_LINE_FILL"] = True
        try:
            r34b = estimate(t34b, items34, 4, "municipal")
        finally:
            g34["TYPICAL_LINE_FILL"] = False
    chk("34 preset round17_ab2: flag + #ab key (#rm first); restored",
        (on34b, item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY),
        ((True, True, "water_pipe#ab", "water_pipe#rm", "water_pipe"),
         True, False))
    chk("34 AB2: an abandon line with no #ab cell gets the typical line",
        (r34b["trace"][2]["price_key"],
         round(r34b["trace"][2]["price"] * 50, 6),
         r34b["trace"][2]["why"][-1].startswith("abandon-only line")),
        ("removal_typical_line", round(statistics.median([4500.0, 13500.0]), 6),
         True))
    with pricing_rule(abandon_identity=False):
        r34o = estimate(t34b, items34, 4, "municipal")
    chk("34 off: the same line priced from the family's new-work cell",
        (r34o["trace"][2]["price_key"], r34o["trace"][2]["price"]),
        ("family+unit+size", 45.0))

    # 35. round 17 B80 (synthetic; round 16's group 33 without the clamp):
    # forward_scores(b_records) takes the divisor and the guard's level from
    # B's records at each date and the P50 (and its centring) from its own;
    # production_b() and the presets.
    import random as _rnd35
    r35 = _rnd35.Random(33)
    pl35 = []
    for k in range(70):
        pl35.append({"project_key": "m%03d" % k, "market": "municipal",
                     "date": "%04d-%02d-%02d" % (2021 + k // 24,
                                                 1 + (k % 24) // 2,
                                                 1 + (k % 2) * 14),
                     "bid_part": r35.uniform(0.6, 1.6) * 1e6,
                     "owner_fixed": (r35.uniform(0, 5e4) if k % 5 == 0
                                     else 0.0),
                     "actual_low": 1e6})
    b35 = [dict(r) for r in pl35]
    forward_scores(b35)
    v35 = [dict(r, bid_part=r["bid_part"] * (1.1 if k % 3 == 0 else 1.0))
           for k, r in enumerate(pl35)]
    own35 = [dict(r) for r in v35]
    forward_scores(own35)
    x35 = [dict(r) for r in v35]
    forward_scores(x35, b_records=b35)
    sc35 = [(a, b, c) for a, b, c in zip(b35, own35, x35) if "p50" in a]
    # round 30 (FACE_VALUE_FIXED): the divisor applies to the modelled part,
    # owner-set money goes on at face value
    chk("35 B80: P50 and centring its own, divisor and alpha B's, P80 = own "
        "modelled part / B's divisor + owner-set money, flagged",
        (len(sc35) > 0, all(c["p50"] == b["p50"] and
                            c["centring"] == b["centring"] and
                            c["divisor"] == a["divisor"] and
                            c["alpha"] == a["alpha"] and
                            abs(c["p80"] - (c["bid_part"] * c["centring"]
                                            / a["divisor"] + c["owner_fixed"])
                                / c["actual_low"]) < 1e-12 and
                            c.get("p80_from_b") for a, b, c in sc35),
         any(b["divisor"] != a["divisor"] for a, b, _ in sc35)),
        (True, True, True))
    with pricing_rule(round17_ab_b80=True):
        on35 = (item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY,
                P80_FROM_B)
        with production_b():
            pb35 = (item_tokens.ABANDON_IDENTITY,
                    item_tokens.ABANDON_FAMILY_KEY, P80_FROM_B,
                    MUNI_TXDOT_LEVEL)
        back35 = (item_tokens.ABANDON_IDENTITY, P80_FROM_B)
    with pricing_rule(round17_ab2_b80=True):
        on35b = (item_tokens.ABANDON_IDENTITY, item_tokens.ABANDON_FAMILY_KEY,
                 P80_FROM_B)
    chk("35 presets round17_ab_b80 / _ab2_b80; production_b clears them; "
        "restored",
        (on35, pb35, back35, on35b, (item_tokens.ABANDON_IDENTITY,
                                     item_tokens.ABANDON_FAMILY_KEY,
                                     P80_FROM_B)),
        ((True, False, True), (False, False, False, False), (True, True),
         (True, True, True), (True, False, True)))

    # 32. round 16 C (synthetic): a bidder count above the table's top bin
    # is priced off that bin, marked extrapolated; every other refusal and
    # the n <= 1 rule are production's; the switch and its preset.
    t32 = Tables.__new__(Tables)
    t32.disc = {2: {"f": 0.93, "p25": 0.84, "p75": 0.97, "lettings": 50},
                3: {"f": 0.90, "p25": 0.82, "p75": 0.96, "lettings": 40},
                10: {"f": 0.83, "p25": 0.78, "p75": 0.87, "lettings": 12}}
    t32.disc_muni = {}
    t32b = Tables.__new__(Tables)
    t32b.disc = {6: {"f": 0.84, "p25": 0.78, "p75": 0.90, "lettings": 30},
                 7: {"f": 0.83, "p25": 0.76, "p75": 0.89, "lettings": 20}}
    t32b.disc_muni = {6: {"f": 0.80, "p25": 0.75, "p75": 0.86, "lettings": 30},
                      7: {"f": 0.81, "p25": 0.74, "p75": 0.87, "lettings": 20}}
    with pricing_rule(clamp_high_bidders=False):
        off32 = (discount(t32, 17, "txdot"), discount(t32b, 12, "municipal"))
    with pricing_rule(clamp_high_bidders=True):
        hi32 = discount(t32, 17, "txdot")
        in32 = discount(t32, 12, "txdot")
        gap32 = discount(t32, 6, "txdot")
        low32 = discount(t32b, 2, "municipal")
        one32 = discount(t32b, 1, "municipal")
        mu32 = discount(t32b, 12, "municipal")
    chk("32 C: above the top bin -> the top bin, marked extrapolated",
        (hi32["bin"], hi32["f"], hi32["p25"], hi32["extrapolated"],
         hi32["table"], hi32["lettings"]),
        (10, 0.83, 0.78, True, "pooled", 12))
    chk("32 C: the municipal table's own top bin",
        (mu32["bin"], mu32["f"], mu32["table"], mu32["extrapolated"]),
        (7, 0.81, "municipal", True))
    chk("32 C: within 2 bins as production; a gap > 2 inside the table and "
        "below the lowest bin still refused; n <= 1 not discounted",
        (in32["bin"], in32["extrapolated"], gap32, low32, one32["f"],
         one32["extrapolated"]),
        (10, True, None, None, 1.0, False))
    chk("32 C off: above the top bin is refused", off32,
        (None, None))
    it32 = [{"family": "gabion_wall", "unit": "CY", "quantity": 245}]
    with pricing_rule(clamp_high_bidders=False):
        r32o = estimate(t, it32, 12, "municipal", "2026")
    with pricing_rule(clamp_high_bidders=True):
        r32 = estimate(t, it32, 12, "municipal", "2026")
        r32n = estimate(t, it32, 4, "municipal", "2026")
    chk("32 C: estimate() prices 12 bidders off the 4-bidder bin (= the "
        "4-bidder estimate), says so, no refusal; off refuses",
        (r32.get("expected_low") == r32n.get("expected_low") is not None,
         r32["discount"]["bin"], r32["discount"]["extrapolated"],
         any("priced off the 4-bidder bin" in w for w in r32["warnings"]),
         any("refusing" in w for w in r32["warnings"]),
         r32o.get("expected_low"),
         any("refusing" in w for w in r32o["warnings"])),
        (True, 4, True, True, False, None, True))
    with pricing_rule(round16_c=True):
        on32 = CLAMP_ABOVE_TOP_BIN
    chk("32 preset round16_c sets / restores", (on32, CLAMP_ABOVE_TOP_BIN),
        (True, True))
    with pricing_rule(round16_c_b80=True):
        on32b = (CLAMP_ABOVE_TOP_BIN, P80_FROM_B)
        with production_b():
            pb32 = (CLAMP_ABOVE_TOP_BIN, P80_FROM_B)
    chk("32 preset round16_c_b80 sets both; production_b clears them; "
        "restored", (on32b, pb32, (CLAMP_ABOVE_TOP_BIN, P80_FROM_B)),
        ((True, True), (False, False), (True, True)))

    # 36. round 18: the X1 presets set exactly their switches;
    # production_b() clears every non-production switch; all restored.
    def sw36():
        return (CLAMP_ABOVE_TOP_BIN, item_tokens.ABANDON_IDENTITY,
                item_tokens.ABANDON_FAMILY_KEY, P80_FROM_B)
    got36, pb36 = {}, {}
    for nm in ("round18_x1", "round18_x1_b80"):
        with pricing_rule(**{nm: True}):
            got36[nm] = sw36()
            with production_b():
                pb36[nm] = sw36() + (MUNI_TXDOT_LEVEL, MUNI_CELLS,
                                     comparables.MUNI_REMOVAL_IDENTITY)
    chk("36 round 18 presets set exactly their switches",
        got36, {"round18_x1": (True, True, False, True),
                "round18_x1_b80": (True, True, False, True)})
    chk("36 production_b clears every one of them",
        set(pb36.values()), {(False,) * 7})
    chk("36 restored (production: ON)", sw36(), (True, True, False, True))
    with pricing_rule(clamp_high_bidders=False, abandon_identity=False,
                      p80_from_b=False):
        off36 = sw36()
    chk("36 the three named False = production before round 18", off36,
        (False,) * 4)

    # 38. rounds 22-24: production values; production_b and pricing_rule
    chk("38 production: CLOSE_FIRST, FALLBACK_CLOSE, MUNI_CELLS, BLEND_THIN on",
        (CLOSE_FIRST, FALLBACK_CLOSE, MUNI_CELLS, BLEND_THIN),
        (CLOSE_FIRST_SETTINGS, FALLBACK_CLOSE_SETTINGS, True,
         BLEND_THIN_SETTINGS))
    with production_b():
        pb38 = (CLOSE_FIRST, FALLBACK_CLOSE, MUNI_CELLS, BLEND_THIN)
    chk("38 production_b clears all four", pb38, (None, None, False, None))
    with pricing_rule(close_first=False, fallback_close=False,
                      muni_cells=False):
        off38 = (CLOSE_FIRST, FALLBACK_CLOSE, MUNI_CELLS)
    chk("38 pricing_rule turns them off and back on",
        (off38, CLOSE_FIRST is not None, MUNI_CELLS),
        ((None, None, False), True, True))

    # 37. round 21: the unit-line scope (SCOPE_UNIT_LINES, default OFF)
    chk("37 scope_lump_sum: LS, LOT, mobilization in any unit; not a unit line",
        [scope_lump_sum("other", "LS", "x"), scope_lump_sum("other", "lot", "x"),
         scope_lump_sum("mobilization", "EA", "mobilization"),
         scope_lump_sum("storm_pipe", "LF", "18 in rcp storm sewer")],
        [True, True, True, False])
    d37 = {"wamt": {"a": 100.0, "b": 50.0, "c": 30.0, "u": 20.0}}
    ok37 = collections.defaultdict(lambda: True)
    ok37["c"] = False
    cv37 = scope_actual(d37, ["a", "b", "c"], ok37, {"u"}, 250.0)
    chk("37 scope_actual: priced scope lines only; the rest accounted",
        (cv37["actual_low"], cv37["scope_unpriced_low"],
         cv37["uncovered_low"], cv37["scope_out_low"],
         cv37["n_scope_lines"]), (150.0, 30.0, 20.0, 50.0, 2))
    chk("37 nothing priced in the scope -> None",
        scope_actual(d37, ["c"], ok37, set(), 250.0), None)
    chk("37 production calibrates on the eligible-line scope (round 30)",
        (SCOPE_UNIT_LINES, RECORD_LINES), (True, False))

    # 39. round 30: ELIGIBLE_FITS -- eligibility of a line, the eligible
    #     subtotals (owner-set keys out, the awarded bidder's low), and the
    #     face-value rule for P80
    chk("39 eligible_line: unit lines in, LS / mobilization / not covered out",
        (eligible_line("excavation", "CY", "unclassified channel excavation"),
         eligible_line("misc", "LS", "temporary erosion control"),
         eligible_line("mobilization", "EA", "mobilization"),
         eligible_line("other", "EA", "submersible pump 15 hp")),
        (True, False, False, False))
    d39 = {"win": {"A"}, "prices": {("c", "CY", "", "b", "x"): [10.0, 12.0],
                                    ("contingency", "LS", "", "b", "owner allowance"): [5e4, 5e4]},
           "eu": {("c", "CY", "", "b", "x"): {"A": 100.0, "B": 120.0, "C": 90.0},
                  ("contingency", "LS", "", "b", "owner allowance"): {"A": 5e4, "B": 5e4}}}
    chk("39 eligible_subtotals: owner-set out; awarded low; median of bidders",
        eligible_subtotals(d39), (100.0, 100.0, 1))
    chk("39 production reads eligible lines only",
        (ELIGIBLE_FITS == frozenset(ELIGIBLE_PARTS), FACE_VALUE_FIXED),
        (True, True))

    # 40. round 31: TierFactors -- strictly earlier dates only, shrink toward
    #     the all-tier mean, relative factors; the letting-level scale
    tf40 = TierFactors()
    tf40.note("2024-01-01", "municipal", [("fam", 0.5, -1.0), ("close", 0.5, 0.0)])
    tf40.note("2024-02-01", "municipal", [("fam", 1.0, -2.0)])
    g40a = tf40.at("2024-01-01", "municipal", 0.0)
    g40b = tf40.at("2024-02-01", "municipal", 0.0)
    chk("40 tier factors: nothing before the first date; relative to the "
        "all-tier mean", (g40a, round(g40b["fam"], 6), round(g40b["close"], 6)),
        ({}, -0.5, 0.5))
    chk("40 tier factors: on in production (letting level, municipal)",
        (TIER_FACTORS["level"], tuple(TIER_FACTORS["markets"])),
        ("letting", ("municipal",)))
    # 40b. agents tier2 / tier2b: the age keys of the word tiers and of the semantic tier, each nested under
    #      its tier (a sub-key shrunk toward its tier's shrunk mean; an unseen sub-key takes its tier's factor);
    #      the year a NEW schedule counts the age to; the as-of notes carry the sub-keys
    a40b = [3, 2021.0, 0.6, None, None, None, ""]
    chk("40b tier factors: the age keys (old >= 2 years, else new)",
        (tf2_key("token_close", 1.0, a40b, ("age", "semage"), "2024"),
         tf2_key("semantic_same", 1.0, [3, 2023.5, None, None, None, None, ""],
                 ("age", "semage"), "2024"),
         tf2_key("token_match", 1.0, a40b, ("age",), "2024"),
         tf2_key("family", 1.0, a40b, ("age", "semage"), "2024"),
         tf2_key("token_near", 1.0, [3, None, None, None, None, None, ""], ("age",), "2024")),
        ("close|old", "sem|new", "tok|old", "fam", "near|na"))
    chk("40b tier factors: the age is counted to the bid year, else to the pricing date's year (today)",
        (_tf2_year("2024", "2026-11-30"), _tf2_year(None, "2026-11-30"), _tf2_year("", NEVER)),
        ("2024", "2026", None))
    tf40b = TierFactors()
    tf40b.note("2024-01-01", "municipal", [("sem|old", 1.0, -1.0), ("sem|new", 1.0, 1.0)])
    tf40b.note("2024-01-01", "municipal", [("close|new", 2.0, 0.5)])
    _tf40m = globals()["TIER_FACTORS"]            # agent robust: the nesting itself, without a minimum
    globals()["TIER_FACTORS"] = dict(_tf40m or {}, min_w_sub=None)
    try:
        g40b = tf40b.at("2024-02-01", "municipal", 0.0, True, 0.0)
        g40c = TierFactors.at_notes(tf40b.log).at("2024-02-01", "municipal", 0.0, True, 0.0)
    finally:
        globals()["TIER_FACTORS"] = _tf40m
    chk("40b tier factors: nested sub-keys and their tier's entry",
        (round(g40b["sem|old"], 6), round(g40b["sem|new"], 6), round(g40b["sem"], 6),
         round(g40b["close"], 6)), (-1.25, 0.75, -0.25, 0.25))
    _tf40 = globals()["TIER_FACTORS"]
    globals()["TIER_FACTORS"] = dict(_tf40 or {}, split=None)
    try:
        g40d = TierFactors.at_notes(tf40b.log).at("2024-02-01", "municipal", 0.0)
    finally:
        globals()["TIER_FACTORS"] = _tf40
    chk("40b tier factors: the as-of notes carry the sub-keys; read without a split, their tiers",
        (g40c == g40b, sorted(g40d), round(g40d["sem"], 6), round(g40d["close"], 6)),
        (True, ["close", "sem"], -0.25, 0.25))
    chk("40b tier factors: the age split on in production (S_AGEK2)",
        (tuple(TIER_FACTORS.get("split") or ()), TIER_FACTORS.get("nest"),
         TIER_FACTORS.get("k")), (("age", "semage"), True, 2.0))

    # 41. SEMANTIC_SAME: its own tier; the identity guards; on in production
    chk("41 semantic tier: its own tier for TIER_FACTORS",
        (tier_of("semantic_same"), tier_of("token_close")), ("sem", "close"))

    def g41(d):
        return (item_tokens.removal_only(d), item_tokens.abandon_only(d),
                item_tokens.sizes(d, "in_ft"), item_tokens.method(d),
                item_tokens.numbers(item_tokens.tokens(d)))
    chk("41 semantic guards: sizes and methods agree; removal and "
        "abandonment stay themselves",
        (_sem_ok(g41("8 in water line"), g41("8 in water main")),
         _sem_ok(g41("8 in water line"), g41("24 in water line")),
         _sem_ok(g41("8 in water line by bore"), g41("8 in water line open cut")),
         _sem_ok(g41("remove 8 in water line"), g41("8 in water line")),
         _sem_ok(g41("abandon 8 in water line"), g41("remove 8 in water line"))),
        (True, False, False, False, False))
    chk("41 semantic tier: on in production, city lines only",
        (bool(SEMANTIC_SAME), tuple(SEMANTIC_SAME["markets"]),
         SEMANTIC_SAME["thr"]), (True, ("municipal",), 0.75))

    class _K41:                       # two description cells, three lettings
        c = {("a", "EA"): {"m1": [], "t1": []}, ("b", "EA"): {"m2": []}}
        av = {"m1": "2020-01-01", "t1": "2020-02-01", "m2": "2021-01-01"}
        muni = {"m1", "m2"}
    chk("41 semantic tier: municipal history counted before D (H100 rule)",
        (_sem_history(_K41, "2020-06-01", True), _sem_history(_K41, "2021-06-01", True),
         _sem_history(_K41, "2021-06-01"), SEMANTIC_SAME.get("min_muni_lettings")),
        (1, 2, 3, 100))

    # 41b. SEM_ORDER (agent semorder): city lines only; the tiers of its price keys
    chk("41b semantic order: city only; its keys' tiers",
        (tuple((SEM_ORDER or {}).get("markets", ("municipal",))), (SEM_ORDER or {}).get("close_thr"),
         tier_of("semantic_same"), tier_of("token_jaccard")),
        (("municipal",), 0.8, "sem", "tok"))

    # 41c. agent robust: a nested sub-key below TIER_FACTORS["min_w_sub"] takes its tier's factor;
    #      SEM_ORDER["min_n"] as installed
    tf41c = TierFactors()
    tf41c.note("2024-01-01", "municipal", [("sem|old", 1.0, -1.0), ("sem|new", 3.0, 1.0)])
    _tf41 = globals()["TIER_FACTORS"]
    globals()["TIER_FACTORS"] = dict(_tf41 or {}, min_w_sub=2.0)
    try:
        g41c = tf41c.at("2024-02-01", "municipal", 0.0, True, 0.0)
        g41d = TierFactors.at_notes(tf41c.log).at("2024-02-01", "municipal", 0.0, True, 0.0)
    finally:
        globals()["TIER_FACTORS"] = _tf41
    chk("41c robust: a thin sub-key takes its tier's factor (pass and as-of notes)",
        (sorted(g41c), round(g41c["sem|new"], 6), round(g41c["sem"], 6), g41d == g41c),
        (["sem", "sem|new"], 0.5, 0.0, True))
    chk("41c robust: the installed minimums",
        ((TIER_FACTORS or {}).get("min_w_sub"), (SEM_ORDER or {}).get("min_n")), (10.0, None))

    # 42. CLOSE_RECENT (agent txdot's RB1): the months-back date; TxDOT only;
    #     the open top band and other markets keep all history
    chk("42 recent window: months back, day clipped to the month",
        (_rc_months_back("2026-03-31", 1), _rc_months_back("2024-02-29", 12),
         _rc_months_back("2026-01-15", 36)),
        ("2026-02-28", "2023-02-28", "2023-01-15"))
    sel42 = [(1.0, "c", [("2025-06-01", "L1", 10.0, 1.0, "2025"),
                         ("2022-01-01", "L0", 8.0, 1.0, "2022")])]
    chk("42 recent window: the first window with a letting; open band and "
        "the city keep all history",
        (_close_recent(sel42, "2026-01-01", "txdot", "10-50")[1:],
         _close_recent(sel42, "2026-01-01", "txdot", "25000+"),
         _close_recent(sel42, "2026-01-01", "municipal", "10-50")),
        ((12, 1), None, None))
    chk("42 recent window: on in production, TxDOT only, half and half",
        (tuple(CLOSE_RECENT["markets"]), CLOSE_RECENT["w"]), (("txdot",), 0.5))

    # 43. the owner's rule (2026-11-29): a line the model cannot price is out
    #     of the comparables half too, and no letting is dropped for it
    chk("43 no-price lines out of the model; no letting dropped for them",
        (NO_PRICE_OUT, MIN_PRICED_SHARE), (True, 0.0))

    # 44. a lump sum is the user's price (LS_USER_PRICED): a removal line in LS
    #     gets no typical-line price (and with TYPICAL_LINE_FILL off, no line
    #     does)
    chk("44 lump sums are never priced by the model", LS_USER_PRICED, True)

    # 45. no typical-line fill (the owner, 2026-11-29): a line with no price
    #     of its own stays blank for the user, like any other no-price line
    chk("45 no-price lines are never filled with the typical line",
        TYPICAL_LINE_FILL, False)

    # 46. SEMANTIC_TXDOT (agent semtx's TX75W): the semantic tier for TxDOT
    #     lines too, with TxDOT's own start rule; city lines keep SEMANTIC_SAME
    chk("46 semantic tier for TxDOT: on, TxDOT only, its settings",
        (bool(SEMANTIC_TXDOT), _sem_tx("municipal"), _sem_tx("txdot")["thr"],
         _sem_tx("txdot")["K"], _sem_tx("txdot").get("start"),
         tuple(SEMANTIC_SAME["markets"])),
        (True, None, 0.75, 3, ('txdot', 100), ("municipal",)))

    class _K46:                       # two description cells, three lettings
        c = {("a", "EA"): {"m1": [], "t1": []}, ("b", "EA"): {"t2": []}}
        av = {"m1": "2020-01-01", "t1": "2020-02-01", "t2": "2021-01-01"}
        mkt = {"m1": "municipal", "t1": "txdot", "t2": "txdot"}
    chk("46 semantic tier for TxDOT: the start rule counts the market's "
        "lettings before D",
        (_sem_history_mk(_K46, "2020-06-01", "txdot"),
         _sem_history_mk(_K46, "2021-06-01", "txdot"),
         _sem_history_mk(_K46, "2021-06-01", "municipal")), (1, 2, 1))
    chk("46 semantic tier for TxDOT: a neighbour must share a content word",
        (sorted(_sem_words("16 in double shoulder plate")),
         sorted(_sem_words("cut in 16 in x 16 in tee")), _sem_words("16")),
        (["double", "plate", "shoulder"], ["cut", "tee"], frozenset()))

    # 46. CITY_RECENT (agent cityrb): RB1's recent-price blend on city lines.  The window [D - m, D): the
    #     first with a (municipal) letting; the open band keeps all history; the window's end is the
    #     tables' date, else the bid date (published tables), else none; TxDOT's rule is unchanged
    tk46 = frozenset(item_tokens.tokens("storm drain pipe rcp"))
    qb46 = qty_shape.band_of(20.0)
    k46 = (tk46, "LF", qb46)
    obs46 = [("2021-05-01", "L2", 9.0, 20.0, ""), ("2022-01-01", "L0", 8.0, 20.0, ""),
             ("2025-06-01", "L1", 16.0, 20.0, ""), ("2025-09-01", "T1", 40.0, 20.0, "")]

    class _K46:
        def obs(self, k, D):
            return [o for o in obs46 if o[0] < D] if k == k46 else []

    class _T46:
        pass
    t46 = _T46()
    t46.tok_kind, t46.D, t46.close_D = _K46(), None, "9999-12-31"
    t46.tok_inv_all = {"LF": {w: [k46] for w in tk46}}
    t46.muni_lets = frozenset(("L0", "L1", "L2"))

    def p46(tab, bd, mk="municipal"):
        r_ = _close_first(tab, tk46, "LF", qb46, 20.0, "2026", mk, bid_date=bd)
        return (round(r_["out"]["price"], 6), r_["out"]["n_projects"],
                (r_["out"].get("close_recent") or {}).get("months"))
    g46 = globals()
    old46 = g46["CITY_RECENT"]
    try:
        g46["CITY_RECENT"] = dict(CITY_RECENT_SETTINGS, scope="muni", min_n=1, w=0.5, n="all")
        pub46 = (p46(t46, "2026-01-01"), p46(t46, None), p46(t46, "2026-01-01", "txdot"))
        t46.D = "2026-01-01"
        fwd46 = p46(t46, None)
        t46.D = None
        win46 = (_city_recent(t46, [(1.0, k46, obs46)], "2025-03-01", qb46),
                 _city_recent(t46, [(1.0, k46, obs46)], "2026-01-01", "25000+"))
        g46["CITY_RECENT"] = dict(CITY_RECENT_SETTINGS, scope=None, min_n=1, w=0.5, n="all")
        any46 = p46(t46, "2026-01-01")
    finally:
        g46["CITY_RECENT"] = old46
    chk("46 city recent window on the published tables: the bid date ends the window (municipal "
        "lettings: sqrt(16 x 12.5)); no date keeps all history; TxDOT: the RB1 fix ends its window at the "
        "bid date too (all lettings: sqrt(28 x 12.5), 2 in the window)",
        pub46, ((round((16.0 * 12.5) ** 0.5, 6), 4, 12), (12.5, 4, None),
                (round((28.0 * 12.5) ** 0.5, 6), 2, 12)))
    chk("46 city recent window on forward / as-of tables: the tables' date ends it", fwd46,
        (round((16.0 * 12.5) ** 0.5, 6), 4, 12))
    chk("46 city recent window: nothing on or after D; the open band keeps all history; any scope "
        "takes the TxDOT letting", (win46, any46), ((None, None), (round((28.0 * 12.5) ** 0.5, 6), 4, 12)))
    with production_b():
        b46 = CITY_RECENT
    with pricing_rule(city_recent=False):
        o46 = CITY_RECENT
    chk("46 city recent window: on in production (city), off in production B and when switched off; "
        "TxDOT's rule unchanged",
        (CITY_RECENT == CITY_RECENT_SETTINGS, b46, o46, tuple(CLOSE_RECENT["markets"]), CLOSE_RECENT["w"]),
        (True, None, None, ("txdot",), 0.5))

    # 46c. the RB1 fix (batch 4, agent integrator; agent cityrb's REPORT 7a): TxDOT's recent window ends at the
    #      tables' date (forward / as-of tables, before any bid date), else at the schedule's bid date (the
    #      published tables), else at close_D (all history); a letting on or after the end never enters it
    t46.D = "2025-09-01"
    fwd46c = p46(t46, "2026-01-01", "txdot")
    t46.D = None
    chk("46c RB1 window (TxDOT): the tables' date ends it (forward / as-of); no tables' date and no bid "
        "date: all history; nothing on or after the window's end",
        (fwd46c, p46(t46, None, "txdot"),
         _close_recent([(1.0, "c", [("2025-06-01", "L1", 10.0, 1.0, "2025"),
                                    ("2026-02-01", "L9", 99.0, 1.0, "2026")])],
                       "2026-01-01", "txdot", "10-50")[1:]),
        ((12.0, 1, 12), (12.5, 4, None), (12, 1)))

    # 47. BAND_WINDOW (agent band): the same-item references centred on the line's quantity.  Off: the band
    #     rule; union: the own band + the other bands' lettings within x F (quantity-adjusted); window: every
    #     band's lettings within x F; weight: the weighted median; nothing in reach: the band rule
    tk47 = frozenset(item_tokens.tokens("concrete pavement 8 inch"))
    c47 = {(tk47, "SY", "1000-5000"): [("2024-01-01", "L1", 60.0, 1100.0, ""), ("2024-02-01", "L2", 50.0, 4500.0, ""),
                                       ("2024-03-01", "L3", 52.0, 3000.0, "")],
           (tk47, "SY", "200-1000"): [("2024-04-01", "L4", 70.0, 900.0, ""), ("2024-05-01", "L5", 80.0, 250.0, "")]}

    class _K47:
        def obs(self, k, D):
            return [o for o in c47.get(k, []) if o[0] < D]

    class _T47:
        pass
    t47 = _T47()
    t47.tok_kind, t47.D, t47.close_D, t47.comparables = _K47(), "2025-01-01", None, None   # beta -0.18
    t47.tok_inv_all = {"SY": {w: list(c47) for w in tk47}}

    def p47(q, cfg):
        g_ = globals()
        old_ = g_["BAND_WINDOW"]
        g_["BAND_WINDOW"] = cfg
        try:
            r_ = _close_first(t47, tk47, "SY", qty_shape.band_of(q), q, "2025", "municipal")
        finally:
            g_["BAND_WINDOW"] = old_
        return (round(r_["out"]["price"], 6), r_["out"]["n_projects"], r_["out"]["price_key"])
    a47 = lambda q, qr: min(2.0, max(0.5, (q / qr) ** -0.18))   # noqa: E731
    u47, w47 = (dict(BAND_WINDOW_SETTINGS, mode="union", F=5 ** 0.5, markets=("municipal", "txdot")),
                dict(BAND_WINDOW_SETTINGS, mode="window", F=5 ** 0.5, markets=("municipal", "txdot")))
    # integrator5: these checks are written for F = sqrt 5 on a city line (the installed WTD_TX is TxDOT only)
    h47 = dict(BAND_WINDOW_SETTINGS, mode="weight", F=5.0, markets=("municipal", "txdot"))
    chk("47 band window off: the band rule (median of the own band)", (p47(1050.0, None), p47(950.0, None)),
        ((52.0, 3, "token_close"), (75.0, 2, "token_close")))
    chk("47 band window union: + the next band's lettings within x sqrt(5), quantity-adjusted; none in reach: "
        "the band rule", (p47(1050.0, u47), p47(950.0, u47), p47(2200.0, u47)),
        ((round(statistics.median([50.0, 52.0, 60.0, 70.0 * a47(1050.0, 900.0)]), 6), 4, "token_close"),
         (round(statistics.median([70.0, 80.0, 60.0 * a47(950.0, 1100.0)]), 6), 3, "token_close"),
         (52.0, 3, "token_close")))
    chk("47 band window window: every band's lettings within x sqrt(5) (own band unadjusted)",
        (p47(1050.0, w47), p47(300.0, w47)),
        ((round(statistics.median([60.0, 70.0 * a47(1050.0, 900.0)]), 6), 2, "token_close"),
         (80.0, 1, "token_close")))
    chk("47 band window weight: the weighted median (weights 1 - |ln(q/q_ref)| / ln 5)", p47(1050.0, h47),
        (60.0, 5, "token_close"))
    chk("47 band window: equal weights give the plain median",
        (_bw_median([3.0, 1.0, 2.0, 4.0], [(1, "c", [("d", "a", 3.0, 1.0, "", 1.0, 1.0), ("d", "b", 1.0, 1.0, "", 1.0, 1.0),
                                                    ("d", "c", 2.0, 1.0, "", 1.0, 1.0), ("d", "e", 4.0, 1.0, "", 1.0, 1.0)])],
                    {"mode": "weight"}),),
        (2.5,))

    # 48. CITY_LEVEL (agent citylevel, batch 7): the municipal / TxDOT level of a city line's TxDOT references.
    #     The pairs (token cell, year) need both markets before the cut (the first day of the bid month); a
    #     family's ratio is shrunk to the market's; s = the TxDOT share of the lettings behind the price (CITY_RECENT's
    #     all-history half and a thin blend's classic price by their weights); x R ** s at the outermost call on a
    #     municipal line of a listed tier; TxDOT lines, the switch off and production B are untouched
    av48 = {"M1": "2023-03-01", "M2": "2023-06-01", "T1": "2023-02-01", "M3": "2024-05-01", "T2": "2024-04-01",
            "M4": "2025-02-01", "T3": "2025-03-15"}
    r48 = [("municipal", "M1", "pavement_marking", "LF", "", 500.0, 1.10, False, "b", "pavement marking 4 in", "", "2023"),
           ("municipal", "M1", "pavement_marking", "LF", "", 500.0, 1.30, False, "c", "pavement marking 4 in", "", "2023"),
           ("municipal", "M2", "pavement_marking", "LF", "", 600.0, 1.40, False, "b", "pavement marking 4 in", "", "2023"),
           ("txdot", "T1", "pavement_marking", "LF", "", 700.0, 1.00, False, "d", "pavement marking 4 in", "", "2023"),
           ("municipal", "M3", "storm_pipe", "LF", "", 300.0, 90.0, False, "b", "rcp 24 in", "", "2024"),
           ("txdot", "T2", "storm_pipe", "LF", "", 300.0, 100.0, False, "d", "rcp 24 in", "", "2024"),
           ("municipal", "M4", "storm_pipe", "LF", "", 300.0, 150.0, False, "b", "rcp 24 in", "", "2025"),
           ("txdot", "T3", "storm_pipe", "LF", "", 300.0, 100.0, False, "d", "rcp 24 in", "", "2025")]
    cl48 = CityLevelRatio(r48, av48)
    x1, x2, x3 = math.log(1.3 / 1.0), math.log(0.9), math.log(1.5)
    chk("48 city level: the pairs (cell, year) with both markets", len(cl48.pairs), 3)
    chk("48 city level: a cut before the pair's lettings sees nothing; the cut is the bid month's first day",
        (cl48.ratio("pavement_marking", "2023-03-01", 0.0, 1)[0], CityLevelRatio.cut_of("2024-05-17"),
         CityLevelRatio.cut_of(None)), (None, "2024-05-01", NEVER))
    chk("48 city level: the municipal lettings available then (M1 only on 2023-04-xx)",
        round(cl48.ratio("pavement_marking", "2023-04-20", 0.0, 1)[0], 9), round(1.2, 9))
    chk("48 city level: the family's median shrunk to every pair's (k = 2)",
        round(math.log(cl48.ratio("storm_pipe", NEVER, 2.0, 1)[0]), 9),
        round((2 * statistics.median([x2, x3]) + 2 * statistics.median([x1, x2, x3])) / 4.0, 9))
    chk("48 city level: a family without pairs takes the market's; too few pairs: no ratio; k None: the market's",
        (round(math.log(cl48.ratio("water_pipe", NEVER, 2.0, 1)[0]), 9), cl48.ratio("water_pipe", NEVER, 2.0, 4)[0],
         round(math.log(cl48.ratio("storm_pipe", NEVER, None, 1)[0]), 9)),
        (round(statistics.median([x1, x2, x3]), 9), None, round(statistics.median([x1, x2, x3]), 9)))

    class _T48:
        pass
    t48 = _T48()
    t48.muni_lets, t48.D, t48.city_level = frozenset(("M1", "M2", "M3", "M4")), "2026-01-15", cl48
    chk("48 city level: the share of the close tier, CITY_RECENT's all-history half and a thin blend",
        tuple(round(_cl_line_share(t48, o_)["s"], 9) for o_ in (
            {"price": 1.0, "price_key": "token_close", "close_lets": ["M1", "T1", "T2", "T3"]},
            {"price": 1.0, "price_key": "token_close", "close_lets": ["M1"],
             "close_recent": {"w": 0.5, "all_lets": ["M1", "T1"]}},
            {"price": 1.0, "price_key": "token_close", "close_lets": ["T1"],
             "blend": {"w_close": 0.5, "classic_cl": {"s": 0.0}}},
            {"price": 1.0, "price_key": "semantic_same", "semantic_lets": ["T1", "T2"]},
            {"price": 1.0, "price_key": "family+unit+size+band", "muni_cell": True, "n_projects": 4})),
        (0.75, 0.25, 0.5, 1.0, 0.0))
    o48 = {"price": 10.0, "price_key": "token_close", "close_lets": ["M1", "T1"], "why": []}
    g48 = globals()
    old48 = (g48["CITY_LEVEL"], g48["CITY_LEVEL_RECORD"], g48["_item_market_price0"])
    try:
        g48["_item_market_price0"] = lambda *a_, **k_: dict(o48, why=[])
        g48["CITY_LEVEL"], g48["CITY_LEVEL_RECORD"] = None, False
        off48 = item_market_price(t48, "storm_pipe", "LF", 300.0, "", "2026", "municipal", "rcp 24 in")
        g48["CITY_LEVEL"] = {"tiers": "all", "k": 2.0, "min_all": 1}
        on48 = item_market_price(t48, "storm_pipe", "LF", 300.0, "", "2026", "municipal", "rcp 24 in")
        tx48 = item_market_price(t48, "storm_pipe", "LF", 300.0, "", "2026", "txdot", "rcp 24 in")
        g48["CITY_LEVEL"] = {"tiers": ["semantic_same"], "k": 2.0, "min_all": 1}
        nt48 = item_market_price(t48, "storm_pipe", "LF", 300.0, "", "2026", "municipal", "rcp 24 in")
        g48["CITY_LEVEL"] = {"tiers": "all", "k": 2.0, "min_all": 1}
        with production_b():
            pb48 = (CITY_LEVEL, CITY_LEVEL_RECORD)
        R48 = cl48.ratio("storm_pipe", "2026-01-15", 2.0, 1)[0]
        chk("48 city level: x R ** s at the outermost municipal call; off, TxDOT and an unlisted tier untouched; "
            "production B clears it",
            (off48["price"], "city_level" in off48, round(on48["price"], 9), round(on48["city_level"]["s"], 9),
             tx48["price"], "city_level" in tx48, nt48["price"], pb48, _CL_DEPTH[0]),
            (10.0, False, round(10.0 * R48 ** 0.5, 9), 0.5, 10.0, False, 10.0, (None, False), 0))
    finally:
        g48["CITY_LEVEL"], g48["CITY_LEVEL_RECORD"], g48["_item_market_price0"] = old48

    # 49. CMP_BETA_ALL (agent cityql, batch 8): the comparables transfer's slope for a listed market is the pool's
    #     within-item slope on every candidate dated before the bid date (QSLOPE's "cut" "all"), not before
    #     min(date, 2023-01-01); gamma keeps its cut; off () = production; production B (B80) clears it
    L49 = [{"pk": "A", "date": "2021-06-01", "nonls": 1000.0, "lines": [{"iid": 0, "ls": False, "q": 10.0, "u": 100.0}]},
           {"pk": "B", "date": "2022-06-01", "nonls": 6000.0, "lines": [{"iid": 0, "ls": False, "q": 100.0, "u": 60.0}]},
           {"pk": "C", "date": "2024-06-01", "nonls": 8000.0, "lines": [{"iid": 0, "ls": False, "q": 100.0, "u": 80.0}]}]
    pl49 = comparables.Pool.__new__(comparables.Pool)
    pl49.bg, pl49.market = comparables.BetaGamma(L49), "municipal"
    old49 = comparables.CMP_BETA_ALL
    try:
        comparables.CMP_BETA_ALL = ()
        off49 = pl49.beta_gamma("2025-03-01")
        comparables.CMP_BETA_ALL = ("municipal",)
        on49 = pl49.beta_gamma("2025-03-01")
        early49 = pl49.beta_gamma("2022-09-01")
        pl49.market = "txdot"
        tx49 = pl49.beta_gamma("2025-03-01")
        pl49.market = "municipal"
        with production_b():
            pb49 = comparables.CMP_BETA_ALL
        chk("49 CMP_BETA_ALL: off = the 2023 cut; on = every candidate before the date; before 2023 the same; "
            "gamma kept; an unlisted market untouched; production B clears it",
            (round(off49[0], 6), round(on49[0], 6), round(early49[0], 6), on49[1] == off49[1],
             round(tx49[0], 6), pb49, comparables.CMP_BETA_ALL),
            (round(math.log(0.6) / math.log(10.0), 6),
             round(max(-0.5, min(0.0, comparables.BetaGamma(L49).at("2025-03-01")[2])), 6),
             round(math.log(0.6) / math.log(10.0), 6), True,
             round(math.log(0.6) / math.log(10.0), 6), (), ("municipal",)))
    finally:
        comparables.CMP_BETA_ALL = old49


    # 50. PIPE_CURVE (agent pipecurve, batch 9): the forward pipe price curve recovers a noise-free curve (diameter
    #     slope, quantity slope, municipal level) from lettings before the tables' date only; tier / blend / bound on
    #     the outermost price; out of scope: removal, no size, another family, TxDOT; production B clears it
    rows50, sz50, av50 = [], [], {}
    for i50 in range(120):
        for fam50, k50 in (("water_pipe", 1.0), ("storm_pipe", 0.9)):
            s50_ = (8.0, 12.0, 24.0)[i50 % 3]
            q50 = (50.0, 400.0, 2000.0)[(i50 // 3) % 3]
            mk50 = "municipal" if i50 % 2 else "txdot"
            pk50 = "P%s%d" % (fam50[0], i50)
            av50[pk50] = "2024-%02d-01" % (1 + i50 % 12)
            u50 = 10.0 * s50_ ** k50 * q50 ** -0.1 * (1.2 if mk50 == "municipal" else 1.0)
            for b50 in ("A", "B"):
                rows50.append((mk50, pk50, fam50, "LF", "", q50, u50, b50 == "A", b50,
                               "%g in %s pvc" % (s50_, fam50.replace("_", " ")), "", "2024"))
                sz50.append(s50_)
    av50["LATE"] = "2026-06-01"
    rows50.append(("municipal", "LATE", "water_pipe", "LF", "", 100.0, 9999.0, True, "A", "16 in water pipe pvc", "", "2026"))
    sz50.append(16.0)
    old50 = globals()["PIPE_CURVE"]
    try:
        globals()["PIPE_CURVE"] = dict(PIPE_CURVE_SETTINGS)
        pc50 = PipeCurve(rows50, sz50, av50)
        t50 = Tables.__new__(Tables)
        t50.index = {"Municipal": {str(y): 100.0 for y in range(2020, 2027)},
                     "TxDOT": {str(y): 100.0 for y in range(2020, 2027)},
                     "_default": {str(y): 100.0 for y in range(2020, 2027)}}
        t50.D, t50.pipe_curve = "2026-01-01", pc50
        r50 = pc50.price(t50, "water_pipe", "LF", 100.0, 16.0, "16 in water pipe pvc", "2026", "municipal")
        want50 = 10.0 * 16.0 * 100.0 ** -0.1 * 1.2
        early50 = PipeCurve(rows50, sz50, av50).fit(t50, "2024-03-15", "2026", "municipal")
        oos50 = [pc50.in_scope(*a_) for a_ in (("water_pipe", "LF", 100.0, 16.0, "remove 16 in water pipe"),
                                               ("water_pipe", "LF", 100.0, None, "16 in water pipe"),
                                               ("seeding_sod", "LF", 100.0, 16.0, "16 in sod"),
                                               ("water_pipe", "SY", 100.0, 16.0, "16 in water pipe"))]
        cv50 = r50[0]
        res50 = []
        for mode50, pk50, p50_, n50 in (("tier", "semantic_same", 50.0, 2), ("tier", "token_close", 50.0, 2),
                                        ("tier", None, None, 0), ("blend", "semantic_same", 50.0, 2),
                                        ("blend", "token_close", 50.0, 9), ("bound", "semantic_same", cv50 * 3.0, 2),
                                        ("bound", "semantic_same", cv50 * 1.5, 2)):
            globals()["PIPE_CURVE"] = dict(PIPE_CURVE_SETTINGS, mode=mode50)
            o50 = {"price": p50_, "price_key": pk50, "n_projects": n50, "why": []}
            _pc_apply(t50, o50, "water_pipe", "LF", 100.0, 16.0, "16 in water pipe pvc", "2026", "municipal")
            res50.append((o50["price_key"], round(o50["price"], 6) if o50["price"] else None))
        o50 = {"price": 50.0, "price_key": "semantic_same", "n_projects": 2, "why": []}
        globals()["PIPE_CURVE"] = dict(PIPE_CURVE_SETTINGS)
        _pc_apply(t50, o50, "water_pipe", "LF", 100.0, 16.0, "16 in water pipe pvc", "2026", "txdot")
        with production_b():
            pb50 = globals()["PIPE_CURVE"]
        chk("50 pipe curve: the noise-free curve (16 in, 100 LF, a city line); slopes and level; a fit before the "
            "data has none; out of scope; tier / blend / bound; TxDOT untouched; production B clears it",
            (round(cv50, 6), round(r50[1]["b_diam"], 6), round(r50[1]["c_qty"], 6), round(r50[1]["muni"], 6),
             r50[1]["n_obs"], early50 is None, oos50, res50, (o50["price_key"], o50["price"]), pb50),
            (round(want50, 6), 1.0, -0.1, round(math.log(1.2), 6), 240, True,
             [False, False, False, False],
             [("pipe_curve", round(want50, 6)), ("token_close", 50.0), ("pipe_curve", round(want50, 6)),
              ("semantic_same", round(math.sqrt(50.0 * want50), 6)), ("token_close", 50.0),
              ("pipe_curve_bound", round(want50, 6)), ("semantic_same", round(want50 * 1.5, 6))],
             ("semantic_same", 50.0), None))
    finally:
        globals()["PIPE_CURVE"] = old50


    # 51. PIPE_CURVE addendum 1 (agent pipecurve): "install_only" leaves out encasement / bursting and descriptions of
    #     inspection or other work on an existing pipe or a casing; "nominal" leaves out a size the description does
    #     not state as a diameter (a fraction, a thickness) and storm / RCP below 12 in; both act on the fit and the
    #     scope, and with neither set nothing changes
    g51 = [(_pc_install(f_, d_), _pc_nominal(f_, d_, s_, 12.0)) for f_, d_, s_ in (
        ("sanitary_pipe", "tv 15 in sanitary sewer", 15.0),
        ("encasement", "1/2 in thick 30 in steel encasement for carrier pipe", 2.0),
        ("storm_pipe", "8 in drainage pipe rcp class iii", 8.0),
        ("encasement", "60 inchx3/8 in steel casing by bore", 8.0),
        ("water_pipe", "8 in pvc water line c900", 8.0),
        ("storm_pipe", "36 in rcp class iii", 36.0),
        ("water_pipe", "12 in water line in casing pipe", 12.0))]
    n51 = [len(PipeCurve(rows50, sz50, av50, cfg=dict(PIPE_CURVE_SETTINGS, **o_)).obs)
           for o_ in ({}, {"install_only": True}, {"install_only": True, "nominal": True, "rcp_min": 12.0})]
    pc51 = PipeCurve(rows50, sz50, av50, cfg=dict(PIPE_CURVE_SETTINGS, install_only=True, nominal=True))
    sc51 = (pc51.in_scope("water_pipe", "LF", 100.0, 16.0, "tv 16 in water pipe"),
            pc51.in_scope("water_pipe", "LF", 100.0, 16.0, "16 in water pipe pvc"),
            pc51.in_scope("storm_pipe", "LF", 100.0, 8.0, "8 in storm pipe pvc"),
            pc50.in_scope("storm_pipe", "LF", 100.0, 8.0, "8 in storm pipe pvc"))
    chk("51 pipe curve guards: installation only, nominal diameter; the fit (observations: off, install only, both) "
        "and the scope; off changes nothing",
        (g51, n51, sc51),
        ([(False, True), (False, False), (True, False), (False, False), (True, True), (True, True), (False, True)],
         [241, 241, 201], (False, True, False, True)))


    # 52. SIZE_CURVE (agent sizecurve, batch 10): the size readers (a manhole's diameter in feet, a box culvert's span
    #     + rise, a layer's thickness; ambiguous, depth and multi-barrel readings refused); the per-family forward
    #     curve recovers a noise-free curve (size slope, quantity slope, municipal level) from lettings before the
    #     tables' date only; no extrapolation; the bound on the outermost price (thin / semantic replaced beyond the
    #     factor, a deep close match kept, close "none" keeps a thin one); out of scope: removal, work words, no size,
    #     another family or unit; TxDOT untouched; its own tier; production B clears it
    rd52 = [_sc_size(f_, d_) for f_, d_ in (
        ("manhole", "install standard 5 ft manhole"), ("manhole", "4' Dia. Sanitary Sewer Manhole"),
        ("manhole", "sanitary sewer manhole 60 in diameter complete"), ("manhole", "manhole 6 ft deep"),
        ("manhole", "4 dia ssmh furnish install 5 dia ssmh"), ("box_culvert", "10 x 5 rcb"),
        ("box_culvert", "3 10 x 5 cbc"), ("flex_base", "8 in flexible base"),
        ("subgrade_stab", "8 in concrete pavement on 6 in lime subgrade"))]
    wk52 = [_sc_install(f_, d_) for f_, d_ in (
        ("manhole", "48 in butterfly valve and 4 foot manhole"), ("manhole", "adjust 4 ft manhole to grade"),
        ("box_culvert", "headwall for 10 x 5 rcb"), ("asphalt_pavement", "mill 2 in hmac"),
        ("manhole", "5 ft diameter storm manhole"))]
    rows52, av52 = [], {}
    for i52 in range(90):
        s52_ = (4.0, 5.0, 6.0)[i52 % 3]
        q52 = (1.0, 4.0, 10.0)[(i52 // 3) % 3]
        mk52 = "municipal" if i52 % 2 else "txdot"
        pk52 = "M%d" % i52
        av52[pk52] = "2024-%02d-01" % (1 + i52 % 12)
        u52 = 1000.0 * s52_ ** 2.0 * q52 ** -0.05 * (1.1 if mk52 == "municipal" else 1.0)
        for b52 in ("A", "B"):
            rows52.append((mk52, pk52, "manhole", "EA", "", q52, u52, b52 == "A", b52,
                           "%g ft diameter sanitary sewer manhole" % s52_, "", "2024"))
    av52["LATE"] = "2026-06-01"
    rows52.append(("municipal", "LATE", "manhole", "EA", "", 2.0, 99999.0, True, "A",
                   "5 ft diameter sanitary sewer manhole", "", "2026"))
    old52 = globals()["SIZE_CURVE"]
    try:
        globals()["SIZE_CURVE"] = dict(SIZE_CURVE_SETTINGS)
        sc52 = SizeCurve(rows52, av52)
        t52 = Tables.__new__(Tables)
        t52.index = {"Municipal": {str(y): 100.0 for y in range(2020, 2027)},
                     "TxDOT": {str(y): 100.0 for y in range(2020, 2027)},
                     "_default": {str(y): 100.0 for y in range(2020, 2027)}}
        t52.D, t52.size_curve = "2026-01-01", sc52
        d52 = "5 ft diameter sanitary sewer manhole"
        r52 = sc52.price(t52, "manhole", "EA", 2.0, d52, "2026", "municipal")
        want52 = 1000.0 * 25.0 * 2.0 ** -0.05 * 1.1
        early52 = SizeCurve(rows52, av52).fit(t52, "2024-03-15", "2026", "municipal")
        oos52 = [sc52.price(t52, *a_) for a_ in (
            ("manhole", "EA", 2.0, "remove 5 ft diameter manhole", "2026", "municipal"),
            ("manhole", "EA", 2.0, "sanitary sewer manhole", "2026", "municipal"),
            ("manhole", "EA", 2.0, "9 ft diameter sanitary sewer manhole", "2026", "municipal"),
            ("manhole", "VF", 2.0, d52, "2026", "municipal"),
            ("inlet_structure", "EA", 2.0, "5 ft inlet", "2026", "municipal"))]
        cv52 = r52[0]
        res52 = []
        for cl52, pk52, p52_, n52 in (("thin", "semantic_same", cv52 * 3.0, 2), ("thin", "semantic_same", cv52 * 1.5, 2),
                                      ("thin", "token_close", cv52 * 3.0, 9), ("thin", "token_close", cv52 * 3.0, 2),
                                      ("none", "token_close", cv52 * 3.0, 2), ("thin", None, None, 0)):
            globals()["SIZE_CURVE"] = dict(SIZE_CURVE_SETTINGS, close=cl52)
            o52 = {"price": p52_, "price_key": pk52, "n_projects": n52, "why": []}
            _sc_apply(t52, o52, "manhole", "EA", 2.0, d52, "2026", "municipal")
            res52.append((o52["price_key"], round(o52["price"], 6) if o52["price"] else None))
        globals()["SIZE_CURVE"] = dict(SIZE_CURVE_SETTINGS)
        o52 = {"price": cv52 * 3.0, "price_key": "semantic_same", "n_projects": 2, "why": []}
        _sc_apply(t52, o52, "manhole", "EA", 2.0, d52, "2026", "txdot")
        with production_b():
            pb52 = globals()["SIZE_CURVE"]
        chk("52 size curve: readers; installation words; the noise-free manhole curve (5 ft, 2 EA, a city line); "
            "slopes and level; a fit before the data has none; out of scope (removal, no size, beyond the history's "
            "sizes, another unit or family); the bound (thin / semantic, within the factor, deep close, thin close, "
            "close none, no price); TxDOT untouched; tier sizec; production B clears it",
            (rd52, wk52, round(cv52, 4), round(r52[1]["b_size"], 6), round(r52[1]["c_qty"], 6),
             round(r52[1]["muni"], 6), r52[1]["n_family"], early52 is None, oos52, res52,
             (o52["price_key"], round(o52["price"], 4)), tier_of("size_curve_bound"), pb52),
            ([5.0, 4.0, 5.0, None, None, 15.0, None, 8.0, None], [False, False, False, False, True],
             round(want52, 4), 2.0, -0.05, round(math.log(1.1), 6), 90, True, [None] * 5,
             [("size_curve_bound", round(want52, 6)), ("semantic_same", round(cv52 * 1.5, 6)),
              ("token_close", round(cv52 * 3.0, 6)), ("size_curve_bound", round(want52, 6)),
              ("token_close", round(cv52 * 3.0, 6)), (None, None)],
             ("semantic_same", round(cv52 * 3.0, 4)), "sizec", None))
    finally:
        globals()["SIZE_CURVE"] = old52

    print("\n" + ("ALL PASS" if ok else "FAILURES ABOVE"))
    return ok


def main():
    tab = Tables()
    if tab.missing:
        print("MISSING INPUTS:", tab.missing)
    seen = tab.assert_all_bids_basis()
    if seen:
        print("price pool basis:", dict(seen))
    for n in tab.notes:
        print("NOTE:", n)
    def show(title, rows):
        print("=== %s ===" % title)
        print("%-12s %6s %12s %14s %8s %8s %8s %8s  %s"
              % ("market", "n", "median", "median|err|", "p10", "p25", "p75",
                 "p90", "discount"))
        for r in rows:
            print("%-12s %6d %12.4f %13.1f%% %8.3f %8.3f %8.3f %8.3f  %s"
                  % (r["market"], r["n"], r["median_ratio"],
                     100 * r["median_abs_error"], r["p10"], r["p25"],
                     r["p75"], r["p90"], r["discount_table"]))
        print()

    print()
    # The discount's own spread, with the price level handed to it exact.  Not
    # the estimator's error -- kept because the GAP between the two is the
    # price-level substitution error, and that gap is the thing worth working
    # on next.
    d_only = calibrate(write=False)
    show("discount only, price level held exact (NOT the estimator's error)",
         d_only)

    # these two score against the WHOLE low bid, so they run in the
    # full-total scope (pricing_rule(coverage_scope=False)); the forward
    # calibration below is the coverage scope's
    with pricing_rule(coverage_scope=False):
        fp, cov = calibrate_full_path(write=False)
    show("FULL PATH, in-sample (reads the reference it helped build; "
         "full-total scope)", fp)
    print("scoring coverage:", dict(cov))
    print()
    with pricing_rule(coverage_scope=False):
        rows, cov2 = calibrate_out_of_fold(write=False)
    show("OUT OF FOLD (leave-one-out; NOT written -- later lettings inform "
         "each price; full-total scope)", rows)
    print("scoring coverage:", dict(cov2))
    print()
    rows_f, cov3 = calibrate_forward()
    show("FORWARD (written): every letting priced only from lettings dated "
         "before it%s" % ("; COVERED lines vs the covered low bid"
                          if COVERAGE_SCOPE else ""), rows_f)
    print("scoring coverage:", dict(cov3))
    for r in rows_f:
        if r.get("not_under_rule") == "guard":
            print("  %s not-under guard: level %.3f, divide by %.4f (the "
                  "plain 20th percentile is %.4f); %d forward lettings "
                  "scored, %.1f%% came in under their P80"
                  % (r["market"], r["not_under_level"], r["p_not_under"],
                     r["p20"], r["guard_scored"],
                     100 * r["guard_under_share"]))
    a = next((r for r in fp if r["market"] == "all"), None)
    b = next((r for r in rows if r["market"] == "all"), None)
    if a and b:
        print()
        print("in-sample optimism: %.1f%% -> %.1f%% median error once a "
              "letting cannot see itself. The interval below is written from "
              "the OUT-OF-FOLD quantiles."
              % (100 * a["median_abs_error"], 100 * b["median_abs_error"]))
    if d_only and rows:
        a = next((r for r in d_only if r["market"] == "all"), None)
        b = next((r for r in rows if r["market"] == "all"), None)
        if a and b:
            print()
            print("the price level, not the discount, is where the accuracy "
                  "goes: %.1f%% -> %.1f%% median error once family medians "
                  "replace the letting's own totals."
                  % (100 * a["median_abs_error"],
                     100 * b["median_abs_error"]))
    print()
    print("-> data/clean/estimator_calibration.csv  (FORWARD quantiles and "
          "the not-under guard; the interval estimate() prints comes from "
          "these)")
    return rows_f


def run_schedule(path, n_bidders, market="municipal", to_year=None,
                 bid_date=None, owner=None, work_type=None):
    """Price a real bid schedule from a CSV and print the estimate with its
    whole derivation, item by item.

    Columns read: item_family, unit, quantity, and optionally item_no,
    description, size_bucket, size_in (the line's parsed size in inches,
    which F1 needs for a sized line) -- plus `amount` (or `unit_price`, or
    owner_fixed=yes) for owner-set money: an allowance, contingency or force
    account is taken at that face value and kept out of the discount.  A
    unit_price on an ordinary line is ignored; prices are estimated, not read.
    An estimate nobody can take apart is an estimate nobody can defend in a bid
    review, so every item prints what happened to it, including the items that
    could not be priced and why.

    Coverage scope: lines src/coverage.py calls not covered (pumps, generators,
    prefab bridges, ...) are listed FIRST, are not priced and are not in
    P50/P80; a `quote` column (or `amount`) gives a line's vendor quote, and
    once every such line has one a complete total is printed too.  The
    description is folded as the parser's desc_norm (or give `desc_norm`).
    """
    try:
        from parse_bidtabs import norm_desc as _norm_desc
    except Exception:                                     # noqa: BLE001
        _norm_desc = _fold_desc
    with open(path, encoding="utf-8-sig", newline="") as f:
        items = []
        for r in csv.DictReader(f):
            desc = (r.get("description") or "").strip()
            items.append({
                "item_no": (r.get("item_no") or "").strip(),
                "description": desc,
                "desc_norm": ((r.get("desc_norm") or "").strip()
                              or _norm_desc(desc)),
                "family": (r.get("item_family") or "").strip(),
                "unit": (r.get("unit") or "").strip(),
                "quantity": _f(r.get("quantity"), 0.0),
                "size_bucket": (r.get("size_bucket") or "").strip(),
                "size_in": _f(r.get("size_in")),
                "amount": _f(r.get("amount")),
                "quote": _f(r.get("quote") or r.get("vendor_quote")),
                "unit_price": _f(r.get("unit_price")),
                "owner_fixed": (r.get("owner_fixed") or "").strip().lower()
                in ("1", "true", "yes", "y")})
    tab = Tables()
    if tab.missing:
        print("MISSING INPUTS:", tab.missing)
    tab.attach_v2f1f2()
    tab = tables_for(tab, bid_date)      # a past bid date: as of that day
    target = {"date": bid_date, "owner": owner, "work_type": work_type or ""}
    r = estimate(tab, items, n_bidders, market, to_year, target)
    print_uncovered(r)

    print("%-5s %-26s %-8s %12s %12s %14s  %s"
          % ("item", "family", "unit", "quantity", "unit price", "extended",
             "notes"))
    for t in r["trace"]:
        if t.get("fixed_amount"):
            ext, ps = t["fixed_amount"], "OWNER-SET"
        elif t.get("uncovered") or t.get("price_key") == "not_covered":
            ext = t.get("quote")
            ps = "NOT COVERED" if t.get("uncovered") else "NOT PRICED"
        else:
            ext = ((t["price"] * t["quantity"])
                   if t["price"] and t["quantity"] else None)
            ps = ("%.2f" % t["price"]) if t["price"] else "NOT PRICED"
        print("%-5s %-26s %-8s %12s %12s %14s  %s"
              % (str(t.get("item") or "")[:5], t["family"][:26], t["unit"][:8],
                 ("%.2f" % t["quantity"]) if t["quantity"] else "-",
                 ps, ("%.2f" % ext) if ext else "-",
                 "; ".join(t["why"])[:72]))
    print()
    print("items priced %d of %d" % (r["priced"], r["n_items"]))
    if not r.get("not_covered"):
        print("market total (all-bids level, NO discount)   %18.2f"
              % r["market_total"])
    if r.get("fixed_total"):
        print("owner-set amounts (face value, no discount)  %18.2f   [%d items]"
              % (r["fixed_total"], r.get("n_fixed", 0)))
    d = r.get("discount")
    if d:
        print("competition discount  f(%s) = %.4f   [%s table, %d-bidder bin, "
              "%d lettings]"
              % (n_bidders, d["f"], d["table"], d["bin"], d["lettings"]))
    cov_note = ("   [COVERED LINES ONLY -- %d uncovered line(s) not in it]"
                % len(r["uncovered"]) if r.get("uncovered") else "")
    if r["expected_low"] is not None:
        print("EXPECTED LOW BID                             %18.2f%s"
              % (r["expected_low"], cov_note))
        if r.get("expected_low_p70"):
            print("P70 TRIAL OPCC (nominal 70%% target)          %18.2f   [x%.3f]%s"
                  % (r["expected_low_p70"], r["p70_multiplier"], cov_note))
        if r.get("expected_low_p80"):
            print("NOT-UNDER ESTIMATE (low bid at or below it in 80%% of "
                  "lettings)  %12.2f   [x%.3f]%s"
                  % (r["expected_low_p80"], r["p80_multiplier"], cov_note))
        for k, lab in (("p50_band", "50% of lettings land in"),
                       ("p80_band", "80% of lettings land in")):
            if r.get(k):
                print("  %-28s %16.2f  ~ %.2f" % (lab, r[k][0], r[k][1]))
        if r.get("calibration_n"):
            print("  interval calibrated on %d real lettings (%s market)"
                  % (r["calibration_n"], r.get("calibration_market")))
        if r.get("complete_total") is not None:
            print("COMPLETE TOTAL = covered P50 + quotes %.2f      %18.2f"
                  % (r["uncovered_quoted_total"], r["complete_total"]))
            if r.get("complete_total_p80") is not None:
                print("COMPLETE TOTAL = covered P80 + quotes          %18.2f"
                      % r["complete_total_p80"])
    elif r.get("not_covered"):
        print("NO ESTIMATE: NOT COVERED AS A WHOLE -- %s"
              % "; ".join(r.get("not_covered_why") or ()))
    print_low_confidence(r)
    for w in r["warnings"]:
        print("WARNING: %s" % w)
    return r


def print_uncovered(r):
    """The "not covered" block a quote printout opens with (coverage scope)."""
    unc = r.get("uncovered") or []
    if not unc:
        return
    bar = "=" * 78
    print(bar)
    if r.get("not_covered"):
        print("NOT COVERED AS A WHOLE -- NO P50/P80 IS GIVEN")
        for w in r.get("not_covered_why") or ():
            print("  because %s" % w)
    print("NOT COVERED: %d of %d lines (%.0f%% of the lines) -- "
          "price separately (get a vendor quote)"
          % (len(unc), r["n_items"], 100 * r.get("uncovered_share_lines", 0)))
    print("These are specialty items with almost no comparable bid history. "
          "They are NOT priced\nand NOT in P50/P80%s."
          % ("" if r.get("not_covered") else
             ", which cover the other lines only"))
    print("  %-6s %-46s %-26s %10s %-5s %14s"
          % ("item", "description", "class", "quantity", "unit", "quote"))
    for u in unc:
        print("  %-6s %-46s %-26s %10s %-5s %14s"
              % (str(u["item"] or "-")[:6], (u["description"] or "")[:46],
                 u["class"][:26],
                 ("%.2f" % u["quantity"]) if u["quantity"] else "-",
                 (u["unit"] or "")[:5],
                 ("%.2f" % u["quote"]) if u["quote"] else "get a quote"))
    print(bar)
    print()


def print_low_confidence(r):
    """The low-confidence block of a quote printout (LOWCONF): mobilization and the
    general-condition LS lines, each with our amount, its share of the P50,
    the earlier low bidders' share range and the dollar range it implies.
    The P50/P80 above are not changed by it."""
    lc = r.get("low_confidence") or {}
    lines = lc.get("lines") or []
    if not lines:
        return
    bar = "-" * 78
    print(bar)
    print("%s -- mobilization / general-condition LS lines, shown on their own; the P50/P80 above do not change because of them"
          % LOWCONF_LABEL)
    print("Bidders' prices for these lines differ widely and our unit prices do not scale with the job, so the amounts are for reference only; "
          "below is the share the low bidders of earlier lettings\ngave this class (p25-p75, same size class) "
          "and the dollar range it implies for this schedule.\nThe range is a guide, not a guarantee: in back-tests the actual amount "
          "fell inside it about a third of the time.")
    for g in lines:
        print("  [%s] %s  -- items %s"
              % (g["status"], g["label"],
                 ", ".join(str(x) for x in g["items"][:6] if x) or "-"))
        if g.get("user_priced"):
            print("      ours         none: your price (the model prices no "
                  "lump sum)")
        elif g.get("ours_p50") is None:
            print("      ours: market level %.2f (no P50 to place it in)"
                  % g["ours_market"])
            continue
        else:
            print("      ours in P50  %14.2f   (%.1f%% of P50; P80 level %s; "
                  "market level %.2f%s)"
                  % (g["ours_p50"], 100 * (g.get("share_of_p50") or 0),
                     ("%.2f" % g["ours_p80"]) if g.get("ours_p80") else "-",
                     g["ours_market"],
                     "; %d line(s) NOT PRICED" % g["unpriced"]
                     if g["unpriced"] else ""))
        h = g.get("history")
        if not h:
            print("      history: fewer than %d earlier lettings with this "
                  "class -- no range" % LOWCONF_MIN_LETTINGS)
            continue
        lo, hi = g["implied_p50_range"]
        print("      history      share of contract p25-p75 %.1f%%-%.1f%% "
              "(median %.1f%%), %d earlier lettings, %s"
              % (100 * h["p25"], 100 * h["p75"], 100 * h["median"], h["n"],
                 ("rest of job %s" % LOWCONF_SIZE_LABELS[h["size_class"]])
                 if h["scope"] == "size" else "all job sizes"))
        print("      implied      %14.2f  ~ %.2f   (median %.2f)"
              % (lo, hi, g["implied_p50_median"]))
        if not g.get("position"):
            continue
        print("      -> %s"
              % {"above": "ours is ABOVE the historical range (%.1fx its "
                          "median): the P50 is likely on the high side"
                          % (g["ours_p50"] / g["implied_p50_median"]),
                 "below": "ours is BELOW the historical range (%.1fx its "
                          "median): the P50 is likely on the low side"
                          % (g["ours_p50"] / g["implied_p50_median"]),
                 "within": "ours is within the historical range"}[
                     g["position"]])
    print(bar)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(0 if _selftest() else 1)
    if "--schedule" in sys.argv:
        a = sys.argv
        sched = a[a.index("--schedule") + 1]
        nb = int(a[a.index("--bidders") + 1]) if "--bidders" in a else 4
        mk = a[a.index("--market") + 1] if "--market" in a else "municipal"
        yr = a[a.index("--year") + 1] if "--year" in a else None
        bd = a[a.index("--bid-date") + 1] if "--bid-date" in a else None
        if "--full-scope" in a:
            with pricing_rule(coverage_scope=False):
                run_schedule(sched, nb, mk, yr, bd)
        else:
            run_schedule(sched, nb, mk, yr, bd)
        sys.exit(0)
    if not _selftest():
        print("\nself-tests failed -- not calibrating")
        sys.exit(1)
    print()
    main()
