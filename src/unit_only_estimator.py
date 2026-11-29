"""Forecast pay-item unit prices from independent public pay positions.

python -m src.unit_only_estimator DATA_DIR REQUEST.json [--output RECEIPT.json]
The estimator opens only unit_observations.csv. Each row already contains the
median unit quote for a physical payment position, with one vote per bidder.
"""
import argparse
import bisect
import csv
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys

if __package__:
    from . import eligible_corpus as scope, item_tokens
    from .unit_source_identity import ambiguous_source, source_date_hold, source_identity
else:
    import eligible_corpus as scope
    import item_tokens
    from unit_source_identity import ambiguous_source, source_date_hold, source_identity

LEVELS = ("p50", "p70", "p80")
HOLDS = scope.UNRESOLVED_SCOPE
PRECISE = {"precise", "day", "exact"}
MIN_PROJECTS = 10
MAX_QTY_RATIO = 4
MATERIAL = re.compile(r"\b(pvc|hdpe|rcp|dip|ductile iron|reinforced concrete pipe|"
                      r"polyvinyl chloride|high density polyethylene|corrugated metal pipe|cmp|"
                      r"cast iron|steel|copper|vitrified clay)\b", re.I)
MATERIAL_NAMES = {"ductile iron": "dip", "reinforced concrete pipe": "rcp",
                  "polyvinyl chloride": "pvc", "high density polyethylene": "hdpe",
                  "corrugated metal pipe": "cmp"}


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def text_key(value):
    return " ".join(str(value or "").lower().split())


@lru_cache(maxsize=2048)
def lookback(day):
    try:
        return day.replace(year=day.year - 2)
    except ValueError:  # A leap day two years after a non-leap year.
        return day.replace(year=day.year - 2, day=28)


@dataclass(frozen=True, slots=True)
class Spec:
    grades: frozenset
    words: frozenset
    numbers: frozenset
    size: float | None
    size_bucket: str
    material: frozenset


@lru_cache(maxsize=40000)
def spec_for(desc, size, size_bucket, material):
    words = item_tokens.tokens(desc, removal=True)
    labels = {MATERIAL_NAMES.get(t, t) for t in MATERIAL.findall(text_key(material) + " " + desc)}
    if not labels and material and material not in {"unknown", "other", "n/a"}:
        labels.add(material)
    grades = frozenset(re.findall(r"\b(class|grade|type|sdr|dr|schedule)\s*[-:]?\s*([a-z]|[ivx]+|\d+(?:\.\d+)?)\b", desc))
    installation = set()
    for key, pattern in (("open_cut", r"\bopen[ -]cut\b"),
                         ("trenchless", r"\b(trenchless|boring|bore|tunneling|tunnelling|directional drill\w*|bursting)\b")):
        if re.search(pattern, desc):
            installation.add(("installation", key))
    return Spec(grades.union(installation), words, item_tokens.numbers(words), size, size_bucket, frozenset(labels))


@dataclass(slots=True)
class Position:
    project: str
    source_id: str
    row_id: str
    number: str
    description: str
    normalized_description: str
    day: date
    market: str
    family: str
    unit: str
    quantity: float
    spec: Spec
    owner: str
    rate: float | None
    unit_evidence: str


def position(row, market, day, project, owner, rate=None):
    desc = str(row.get("description") or row.get("desc_norm") or "")
    normalized = text_key(row.get("desc_norm") or desc)
    fam = text_key(row.get("family") or row.get("item_family") or "other")
    unit = scope._canonical_unit(row.get("unit"))
    spec = spec_for(normalized, numeric(row.get("size_in")), text_key(row.get("size_bucket")),
                    text_key(row.get("material")))
    return Position(project, source_identity(market, project), str(row.get("row_id", "")),
                    str(row.get("item_no") or ""), desc, normalized, day,
                    market, sys.intern(fam), sys.intern(unit), numeric(row.get("quantity")),
                    spec, text_key(owner), rate, str(row.get("unit_evidence") or ""))


def compatible(a, b):
    if not a.words or not b.words or a.material != b.material:
        return 0.0
    if a.size is not None and b.size is not None and not math.isclose(a.size, b.size, abs_tol=.01):
        return 0.0
    if a.size_bucket and b.size_bucket and a.size_bucket != b.size_bucket:
        return 0.0
    if a.numbers and b.numbers and a.numbers != b.numbers:
        return 0.0
    # A specified diameter must have corresponding reference specifications.
    if (a.size is None) != (b.size is None) and not (a.numbers and a.numbers == b.numbers):
        return 0.0
    if a.grades != b.grades:
        return 0.0
    for flag in (item_tokens.RM_FLAG, item_tokens.AB_FLAG):
        if (flag in a.words) != (flag in b.words):
            return 0.0
    # The published fuzzy threshold was chosen on whole-project errors.
    # This rule uses a fixed majority of shared specification words.
    common = len(a.words & b.words)
    distinct = len(a.words) + len(b.words) - common
    return common / distinct if 2 * common >= distinct else 0.0


class UnitOnlyEstimator:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "unit_observations.csv"
        self.by_spec = defaultdict(list)
        self.by_unit = defaultdict(list)
        self.words = defaultdict(set)
        self.annual = defaultdict(list)
        self.earliest = {}
        self.skip = defaultdict(int)
        self.residuals = defaultdict(list)
        self.processed = defaultdict(int)
        self._neighbors = lru_cache(maxsize=8192)(self._neighbors)
        self._factors = lru_cache(maxsize=2048)(self._factors)
        self._annual_median = lru_cache(maxsize=32768)(self._annual_median)
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                # A blank provenance column in this specific compiled file means
                # archive-only. Preserve stricter semantics on user request rows.
                if "unit_raw" in row and not row["unit_raw"]:
                    del row["unit_raw"]
                reason = scope.exclusion_reason(row)
                precision = row.get("date_precision")
                if reason or precision not in PRECISE:
                    self.skip[reason or "imprecise_opening"] += 1
                    continue
                day = date.fromisoformat(row["bid_date"])
                if ambiguous_source(row["market"], row["project_key"]) or source_date_hold(
                        row["market"], row["project_key"], day):
                    self.skip["unverified_contract_or_opening"] += 1
                    continue
                p = position(row, row["market"], day, row["project_key"], row.get("owner"),
                             numeric(row["median_unit_price"]))
                if p.quantity is None or p.quantity <= 0 or p.rate is None or p.rate < 0:
                    raise ValueError("Invalid historical unit observation")
                if not p.project or not p.row_id or not p.spec.words:
                    self.skip["missing_observation_identity"] += 1
                    continue
                g = (p.market, p.unit, p.family)
                key = (*g, p.spec)
                if key not in self.by_spec:
                    for token in p.spec.words:
                        self.words[(*g, token)].add(p.spec)
                self.by_spec[key].append(p)
                self.by_unit[p.market, p.unit].append(p)
                self.earliest[p.source_id] = min(self.earliest.get(p.source_id, day), day)
                if p.rate > 0:
                    self.annual[(*key, math.floor(math.log2(p.quantity)), day.year)].append(p)
        for records in list(self.by_spec.values()) + list(self.by_unit.values()) + list(self.annual.values()):
            records.sort(key=lambda r: (r.day, r.project, r.row_id))

    def provenance(self):
        with self.path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        return dict(inputs_sha256={self.path.name: digest}, skipped=dict(self.skip),
                    independent_sources="Count confirmed contracts once across municipal document "
                                        "aliases and repeated pages. Unresolved sections in one PDF "
                                        "count as a single source. Retain original page keys for review.",
                    match="Same market, family, payment unit and compatible specifications. Quantity "
                          "within a factor of four and at least half the distinct specification words shared; "
                          "rank by wording similarity, newest opening, "
                          "closest quantity, same owner, project and original row. Two calendar years.",
                    time_adjustment="Positive median unit rates for the same specification and "
                        "base-two quantity band in adjacent years, with two projects in each year. "
                        "Each project votes once. Missing links use 1.0 and are reported.",
                    calibration="At least ten strictly prior projects: median forward actual/unit-P50 "
                        "within each project and group, followed by nearest-rank 70th/80th percentiles. "
                        "Prefer family and unit, then unit in the same market. Rates are never allocated "
                        "from project money. Only exact archive bid dates are used; publication timing "
                        "and printed payment units have not been independently verified on every row.")

    def _neighbors(self, market, unit, family, spec):
        possible = set()
        for token in spec.words:
            possible.update(self.words.get((market, unit, family, token), ()))
        return [(cand, score) for cand in possible if (score := compatible(spec, cand)) > 0]

    def _annual_median(self, key, first, before, exclude):
        records = self.annual.get(key, ())
        start = bisect.bisect_left(records, first, key=lambda p: p.day)
        stop = bisect.bisect_left(records, before, key=lambda p: p.day)
        projects = defaultdict(list)
        for p in records[start:stop]:
            if p.source_id != exclude:
                projects[p.source_id].append(p.rate)
        if len(projects) < 2:
            return None
        return statistics.median(statistics.median(a) for a in projects.values())

    def _inflation(self, ref, target, first):
        if ref.day.year == target.day.year:
            return 1.0, "same_year"
        key = (ref.market, ref.unit, ref.family, ref.spec, math.floor(math.log2(ref.quantity)))
        factor = 1.0
        for year in range(ref.day.year, target.day.year):
            a = self._annual_median((*key, year), first, target.day, target.source_id)
            b = self._annual_median((*key, year+1), first, target.day, target.source_id)
            if a is None or b is None:
                return 1.0, "insufficient_matched_annual_rates"
            factor *= b / a
        return factor, "matched_unit_rates"

    def _reference(self, target, details, *, pools=None):
        first = lookback(target.day)
        per_project = {}
        if pools is None:
            group = target.market, target.unit, target.family
            pools = ((self.by_spec[(*group, spec)], score)
                     for spec, score in self._neighbors(*group, target.spec))
        for pool, score in pools:
            start = bisect.bisect_left(pool, first, key=lambda p: p.day)
            stop = bisect.bisect_left(pool, target.day, key=lambda p: p.day)
            for ref in pool[start:stop]:
                if ref.source_id == target.source_id:
                    continue
                ratio = max(target.quantity, ref.quantity) / min(target.quantity, ref.quantity)
                if ratio > MAX_QTY_RATIO:
                    continue
                rank = (-score, -ref.day.toordinal(), ratio, not (target.owner and target.owner == ref.owner),
                        ref.project, ref.row_id)
                prev = per_project.get(ref.source_id)
                if prev is None or rank < prev[0]:
                    per_project[ref.source_id] = (rank, ref)
        selected = sorted(per_project.values(), key=lambda r: r[0])[:3]
        adjusted, refs = [], []
        for rank, ref in selected:
            factor, basis = self._inflation(ref, target, first)
            value = ref.rate * factor
            adjusted.append(value)
            if details:
                refs.append(dict(project_key=ref.project, row_id=ref.row_id, item_no=ref.number,
                    bid_date=ref.day.isoformat(), description=ref.description, quantity=ref.quantity,
                    unit=ref.unit, wording_similarity=-rank[0], unit_evidence=ref.unit_evidence,
                    historical_median_unit_price=ref.rate, inflation_factor=factor,
                    inflation_basis=basis, adjusted_unit_price=value))
        return (statistics.median(adjusted) if adjusted else None), refs, len(per_project)

    def _advance(self, market, unit, before):
        key = market, unit
        records = self.by_unit.get(key, ())
        i = self.processed[key]
        while i < len(records) and records[i].day < before:
            p = records[i]
            base = self._reference(p, False)[0]
            if base is not None and base > 0:
                residual = (p.day, p.source_id, p.rate / base)
                self.residuals[market, unit, p.family].append(residual)
                self.residuals[market, unit, None].append(residual)
            i += 1
        self.processed[key] = i

    def _factors(self, market, unit, family, before, exclude):
        self._advance(market, unit, before)
        for group in (family, None):
            records = self.residuals.get((market, unit, group), ())
            stop = bisect.bisect_left(records, before, key=lambda r: r[0])
            by_project = defaultdict(list)
            for _, project, ratio in records[:stop]:
                if project != exclude:
                    by_project[project].append(ratio)
            n = len(by_project)
            if n >= MIN_PROJECTS:
                values = sorted(statistics.median(v) for v in by_project.values())
                p70 = max(1.0, values[math.ceil(n * .7) - 1])
                p80 = max(p70, values[math.ceil(n * .8) - 1])
                return p70, p80, n, "market_family_unit" if group else "market_unit"
        return None, None, n, "insufficient_market_unit_history"

    def _check_target_opening(self, market, project, day):
        source = source_identity(market, project)
        if source_date_hold(market, project, day):
            raise ValueError("Historical contract opening is unresolved or conflicts with the recorded date")
        if ambiguous_source(market, project):
            # A packet without a contract/page identifier could contain any of its dated lettings.
            if any(k.startswith(source + "::") and earlier < day for k, earlier in self.earliest.items()):
                raise ValueError("Identify the historical contract within the multi-contract packet")
        if source in self.earliest and self.earliest[source] < day:
            raise ValueError("Historical project's forecast must precede its observations")

    def estimate(self, items, bid_date, n_bidders=None, market="municipal",
                 project_key=None, owner=None, work_type=None):
        if market not in {"municipal", "txdot"}:
            raise ValueError("market must be municipal or txdot")
        day = date.fromisoformat(bid_date)
        self._check_target_opening(market, project_key, day)
        lines = []
        eligible = []
        reasons = []
        zeros = 0
        for i, item in enumerate(items):
            row = dict(item)
            if not row.get("project_key"):
                row["project_key"] = project_key
            if row.get("source_scope_witness"):
                row.update(market=market, owner=owner if owner is not None else row.get("owner"))
            reason = scope.exclusion_reason(row)
            q = numeric(row.get("quantity"))
            line = dict(row_id=row.get("row_id", i), item_no=row.get("item_no", ""),
                        quantity=q, unit=str(row.get("unit") or "").strip().upper(), scope_reason=reason or None,
                        status="unpriced", market_unit=None, market_amount=None, references=[],
                        reference_projects=0, available_projects=0, thin_evidence=None,
                        calibration_scope=None, calibration_n=0, p70_factor=None, p80_factor=None,
                        unit_price_p50=None, unit_price_p70=None, unit_price_p80=None,
                        amount_p50=None, amount_p70=None, amount_p80=None)
            lines.append(line)
            if reason in HOLDS:
                line["hold_reason"] = reason
                reasons.append(reason)
                eligible.append(line)
            elif reason:
                line["status"] = "excluded_ls" if reason == "lump_sum" else "not_covered"
            elif q is None or q < 0:
                line["hold_reason"] = "missing_or_invalid_quantity"
                reasons.append("missing_or_invalid_quantity")
                eligible.append(line)
            elif q == 0:
                line.update(status="zero_quantity", market_amount=0.0, amount_p50=0.0,
                            amount_p70=0.0, amount_p80=0.0)
                zeros += 1
                eligible.append(line)
            else:
                identity = row.get("project_key") or ""
                target = position(row, market, day, identity, owner or row.get("owner"))
                if identity != project_key and identity:
                    self._check_target_opening(market, identity, day)
                base, refs, available = self._reference(target, True)
                eligible.append(line)
                line.update(references=refs, reference_projects=len(refs), available_projects=available,
                            thin_evidence=len(refs)<3, price_basis="recent_comparable_unit_medians")
                if base is None:
                    line["hold_reason"] = "missing_comparable_unit_price"
                    reasons.append("missing_comparable_unit_price")
                    continue
                line.update(status="priced", market_unit=base, market_amount=base*q,
                            unit_price_p50=base, amount_p50=base*q)
                if base == 0:
                    line["hold_reason"] = "zero_unit_basis_for_percentiles"
                    reasons.append("zero_unit_basis_for_percentiles")
                    continue
                f70, f80, n, group = self._factors(market, target.unit, target.family, day, target.source_id)
                line.update(calibration_n=n, calibration_scope=group, p70_factor=f70, p80_factor=f80)
                if f70 is None:
                    line["hold_reason"] = "insufficient_prior_unit_residuals"
                    reasons.append("insufficient_prior_unit_residuals")
                    continue
                for label, factor in (("p70", f70), ("p80", f80)):
                    line["unit_price_" + label] = base * factor
                    line["amount_" + label] = base * factor * q
        headline = {}
        for label in LEVELS:
            amounts = [r["amount_" + label] for r in eligible]
            headline[label] = (math.fsum(amounts) if amounts and all(a is not None for a in amounts) else None)
        if not eligible:
            reasons.append("no_eligible_lines")
        elif zeros == len(eligible):
            reasons.append("only_zero_quantity_lines")
        return dict(headline=headline, lines=lines, market=market, bid_date=bid_date,
                    hold_reason=reasons[0] if reasons else None, hold_reasons=sorted(set(reasons)),
                    calibration=None)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("data_dir", type=Path)
    cli.add_argument("request", type=Path)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    engine = UnitOnlyEstimator(args.data_dir)
    results = engine.estimate(**json.loads(args.request.read_text()))
    data = json.dumps(results, indent=2, allow_nan=False) + "\n"
    if args.output:
        with args.output.open("x") as f:
            f.write(data)
    else:
        print(data, end="")


if __name__ == "__main__":
    main()
