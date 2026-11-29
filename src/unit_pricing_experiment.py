"""Compare bid statistics within a physical pay position and equivalent descriptions.

python -m src.unit_pricing_experiment DATA_DIR REQUEST.json --price-basis q25 \
    --matching strict --output RECEIPT.json

Each source statistic summarizes contractor quotes for one physical pay item.
Each instance has its own rates, annual price index, chronological residuals
and percentile multipliers.
"""
import argparse
import csv
from collections import defaultdict
from dataclasses import replace
from datetime import date
from functools import lru_cache
import json
import math
from pathlib import Path
import re

if __package__:
    from . import unit_only_estimator as U
    from .unit_wording_fallback import physical_key
else:
    import unit_only_estimator as U
    from unit_wording_fallback import physical_key

BASES = ("median", "q25", "geometric")
MATCHES = ("strict", "equivalent", "safe_alias")

# Equivalences of the item itself. Keep all remaining scope words, dimensions
# and numbers; a reference is never accepted just because its family matches.
PHRASES = (
    (r"\bpolyvinyl[ -]+chloride\b", "pvc"),
    (r"\bhigh[ -]+density[ -]+polyethylene\b", "hdpe"),
    (r"\bductile[ -]+iron(?:[ -]+pipe)?\b", "dip"),
    (r"\breinforced[ -]+concrete[ -]+pipe\b", "rcp"),
    (r"\bcorrugated[ -]+metal[ -]+pipe\b", "cmp"),
    (r"\bstandard[ -]+dimension[ -]+ratio\b", "sdr"),
    (r"\bopen[ -]+trench\b", "open cut"),
    (r"\bhdd\b", "directional drilling"),
    (r"\b(?:stone|rock)[ -]+rip[ -]*rap\b", "rock riprap"),
    (r"\brip[ -]+rap\b", "riprap"),
    (r"\bfire[ -]+hyd(?:\.(?=\s|$)|\b)", "fire hydrant"),
    (r"\bfurnish(?:ing)?[ ,]+(?:and[ ,]+)?install(?:ing)?\b", "install"),
    (r"\b(?:complete[ -]+in[ -]+place|as[ -]+(?:shown|indicated)[ -]+on[ -]+(?:the[ -]+)?plans|"
     r"per[ -]+(?:the[ -]+)?plans|including[ -]+(?:all[ -]+)?incidentals)\b", " "),
)
SUBSTITUTIONS = tuple((re.compile(pattern, re.I), replacement) for pattern, replacement in PHRASES)


@lru_cache(maxsize=16384)
def equivalent_spec(description, initial):
    words = U.text_key(description)
    for pattern, replacement in SUBSTITUTIONS:
        words = pattern.sub(replacement, words)
    result = U.spec_for(words, initial.size, initial.size_bucket, " ".join(sorted(initial.material)))
    # The original token rule distinguishes pure removals and abandonment.
    # Also distinguish replacement and named trenchless installation methods.
    grades = set(result.grades)
    for term, lettered in re.findall(
            r"\b(class|grade|type|sdr|dr|schedule)\s*[-:]?\s*(\d+(?:\.\d+)?[a-z])\b", words):
        grades.add((term, lettered))
    actions = (("replacement", r"\breplac(?:e|es|ing|ement)\b"),
               ("repair", r"\brepairs?|\brepairing\b"),
               ("rehabilitation", r"\brehab(?:ilitat(?:e|ion|ing))?\b"),
               ("relocation", r"\brelocat(?:e|ion|ing)\b"),
               ("reset", r"\breset(?:ting)?\b"))
    for label, pattern in actions:
        if re.search(pattern, words):
            grades.add(("action", label))
    for label, pattern in (("bursting", r"\b(?:pipe[ -]+)?burst(?:ing)?\b"),
                           ("directional_drill", r"\b(?:hdd|directional(?:ly)?[ -]+drill\w*)\b"),
                           ("jack_bore", r"\bjack(?:ing)?[ /&-]*(?:and[ -]*)?bor(?:e|ing)\b"),
                           ("microtunnel", r"\bmicro[ -]*tunnel\w*\b")):
        if re.search(pattern, words):
            grades.add(("method", label))
    for coating in ("stainless", "galvanized", "uncoated", "unlined"):
        if re.search(r"\b" + coating + r"\b", words):
            grades.add(("finish", coating))
    return replace(result, grades=frozenset(grades))


def rate_for(basis, median, lower):
    if basis == "median":
        return median
    if basis == "q25":
        return lower
    return math.sqrt(median) * math.sqrt(lower)


class UnitPricingExperiment(U.UnitOnlyEstimator):
    def __init__(self, data_dir, price_basis="median", matching="strict"):
        if price_basis not in BASES or matching not in MATCHES:
            raise ValueError("Unsupported price basis or matching rule")
        self.basis, self.matching = price_basis, matching
        self.path = Path(data_dir) / "unit_quote_observations.csv"
        self.by_spec = defaultdict(list)
        self.by_unit = defaultdict(list)
        self.words = defaultdict(set)
        self.annual = defaultdict(list)
        self.earliest = {}
        self.quote_stats = {}
        self.original_specs = {}
        self.alias_positions = defaultdict(list)
        self.skip = defaultdict(int)
        self.residuals = defaultdict(list)
        self.processed = defaultdict(int)
        self._neighbors = lru_cache(maxsize=8192)(self._neighbors)
        self._factors = lru_cache(maxsize=2048)(self._factors)
        self._annual_median = lru_cache(maxsize=32768)(self._annual_median)
        with self.path.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source):
                self._add_position(row)
        for groups in (self.by_spec, self.by_unit, self.annual):
            for records in groups.values():
                records.sort(key=lambda p: (p.day, p.project, p.row_id))
        if self.matching == "safe_alias":
            for records in self.by_unit.values():
                for p in records:  # Each market/unit list is already date ordered.
                    key = physical_key(p)
                    if key[-1]:
                        self.alias_positions[key].append(p)

    def _add_position(self, row):
        if "unit_raw" in row and not row["unit_raw"]:
            del row["unit_raw"]
        reason = U.scope.exclusion_reason(row)
        if reason or row.get("date_precision") not in U.PRECISE:
            self.skip[reason or "imprecise_opening"] += 1
            return
        day = date.fromisoformat(row["bid_date"])
        if U.ambiguous_source(row["market"], row["project_key"]) or U.source_date_hold(
                row["market"], row["project_key"], day):
            self.skip["unverified_contract_or_opening"] += 1
            return
        # Both statistics are from this physical pay position only.
        median = U.numeric(row["median_unit_price"])
        lower = U.numeric(row["q25_unit_price"])
        if lower is None or median is None or lower < 0 or lower > median:
            raise ValueError("Invalid within-item bid statistics")
        p = U.position(row, row["market"], day, row["project_key"],
                       row.get("owner"), rate_for(self.basis, median, lower))
        if p.quantity is None or p.quantity <= 0:
            raise ValueError("Invalid reference quantity")
        if not p.project or not p.row_id or not p.spec.words:
            self.skip["missing_observation_identity"] += 1
            return
        key = (p.project, p.row_id)
        if self.matching == "equivalent":
            self.original_specs[key] = p.spec
            p.spec = equivalent_spec(p.description, p.spec)
        if key in self.quote_stats:
            raise ValueError("Duplicate project and pay position in quote distribution")
        self.quote_stats[key] = (median, lower)
        group = p.market, p.unit, p.family
        cell = (*group, p.spec)
        if cell not in self.by_spec:
            for token in p.spec.words:
                self.words[(*group, token)].add(p.spec)
        self.by_spec[cell].append(p)
        self.by_unit[p.market, p.unit].append(p)
        self.earliest[p.source_id] = min(self.earliest.get(p.source_id, p.day), p.day)
        if p.rate > 0:
            self.annual[(*cell, math.floor(math.log2(p.quantity)), p.day.year)].append(p)

    def _reference(self, target, details):
        original = target.spec
        if self.matching == "equivalent" and target.rate is None:
            # Historical calibration positions already have canonical descriptions.
            target = replace(target, spec=equivalent_spec(target.description, target.spec))
        rate, refs, available = super()._reference(target, details)
        mode = self.matching
        if mode == "safe_alias":
            mode = "strict"
            if rate is None:
                mode = "exact_alias_fallback"
                pool = self.alias_positions.get(physical_key(target), ())
                rate, refs, available = super()._reference(target, details, pools=[(pool, 1.0)])
        for ref in refs:
            key = (ref["project_key"], ref["row_id"])
            median, lower = self.quote_stats[key]
            if self.matching == "equivalent":
                score = U.compatible(original, self.original_specs[key])
                ref["original_wording_similarity"] = score
                ref["eligible_under_original_wording"] = score > 0
            ref["historical_basis_unit_price"] = ref["historical_median_unit_price"]
            ref.update(historical_median_unit_price=median, historical_q25_unit_price=lower,
                       historical_price_basis=self.basis, matching=mode)
        return rate, refs, available

    def estimate(self, *args, **kwargs):
        result = super().estimate(*args, **kwargs)
        result.update(unit_observation_basis=self.basis, matching=self.matching)
        for line in result["lines"]:
            if line.get("price_basis") is not None:
                line["price_basis"] = "recent_comparable_unit_" + self.basis
        return result

    def provenance(self):
        result = super().provenance()
        if self.matching == "safe_alias":
            result["fallback"] = ("Try equivalent construction abbreviations only if the strict "
                                  "search finds no unit rate. Preserve scope, quantities, dimensions, "
                                  "payment scale and market; compare the entire ordered description.")
        result.update(unit_observation_basis=self.basis, matching=self.matching,
                      quote_population="One quote per contractor per project pay position. "
                        "Q25 uses linear interpolation on sorted contractor unit bids; geometric "
                        "uses the square root of Q25 times the median.",
                      time_adjustment="Same adjacent-year, project-balanced index as the baseline, "
                        "refit from positive unit observations of this arm's price basis.",
                      calibration_target="The selected historical unit statistic divided by the "
                        "same arm's earlier P50, including its matching and inflation rules.")
        return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("data_dir", type=Path)
    cli.add_argument("request", type=Path)
    cli.add_argument("--price-basis", choices=BASES, default="median")
    cli.add_argument("--matching", choices=MATCHES, default="strict")
    cli.add_argument("--quantity-adjustment", action="store_true",
                     help="Apply the registered quantity adjustment to each matched unit rate.")
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    engine_class = UnitPricingExperiment
    if args.quantity_adjustment:
        if not __package__:
            cli.error("Run this option with python -m src.unit_pricing_experiment")
        from .unit_quantity_experiment import UnitQuantityExperiment
        engine_class = UnitQuantityExperiment
    engine = engine_class(args.data_dir, args.price_basis, args.matching)
    result = engine.estimate(**json.loads(args.request.read_text()))
    text = json.dumps(result, indent=2, allow_nan=False) + "\n"
    if args.output:
        with args.output.open("x") as output:
            output.write(text)
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
