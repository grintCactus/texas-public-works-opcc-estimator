"""Filter the registered contractual work conflicts in municipal median unit pricing."""
import bisect
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
import math
import re
from statistics import median

from . import unit_only_estimator as U
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_wording_fallback import physical_key


_SUPPLY = re.compile(
    r"\b(?:supply|furnish|deliver(?:y)?|materials?(?:\s+(?:and|&)\s+delivery)?)"
    r"[\s-]+only\b(?!\s+(?:if|when|where|as|during)\b)|"
    r"\b(?:no\s+installation|installation\s+(?:not\s+included|by\s+others))\b")
_INSTALL = re.compile(r"\b(?:furnish(?:ing)?|supply(?:ing)?|provid(?:e|ing))\s*[-,&/ ]*\b(?:and\b[ -]*)?install(?:ation|ing)?\b")
_NEW = re.compile(r"\b(?:furnish|supply|provide|install)\s+(?:(?:a|the)\s+)?new\b")
_REINSTALL = re.compile(r"\bre[ -]?install(?:ation|ing|ed)?\b|\bre[ -]?us(?:e|ing)\s+(?:the\s+)?existing\b")
_SALVAGE = re.compile(r"\bsalvag(?:e|ing)\b(?![ -]+(?:yard|value|credit)\b)|\binstall(?:ing)?\s+(?:the\s+)?salvaged\b")
_VULGAR = str.maketrans({"¼":" 1/4", "½":" 1/2", "¾":" 3/4", "⅛":" 1/8", "⅜":" 3/8",
                         "⅝":" 5/8", "⅞":" 7/8", "⅓":" 1/3", "⅔":" 2/3", "⁄":"/",
                         "–":"-", "—":"-", "‑":"-", "−":"-", "‐":"-"})
# Consume the entire mixed number first: 2-1/2 is an inch fraction, not a range 2 to 1.
_NUMERIC = re.compile(
    r"(?<![\w.])(?:(?P<mixed>\d+[ -]+\d+\s*/\s*\d+)|"
    r"(?P<a>\d+(?:\.\d+)?)(?:\s*(?P<slash>/)\s*|\s*[\"″]?\s*(?:-|\bto\b)\s*)"
    r"(?P<b>\d+(?:\.\d+)?))(?![\d./])")
_CODE = re.compile(r"\b(?:item|sheet|section|spec(?:ification)?|detail|plan|drawing|pay code|station)"
                   r"\s*(?:no\.?|number|#)?\s*$")
_ELECTRIC = re.compile(r"^\s*(?:[- ]?volt(?:s|age)?\b|v(?:ac|dc)?\b|kv\b|[- ]?phase\b|/\s*\d)")
_DATE = re.compile(r"^\s*[-/]\s*\d{2,4}\b")


@dataclass(frozen=True, slots=True)
class PaidWork:
    supply_only: bool
    includes_install: bool
    reuse: str
    fractions: frozenset
    ranges: frozenset
    conflict: bool


@lru_cache(maxsize=32768)
def signature(original, normalized):
    supply = install = False
    actions, fractions, ranges = set(), set(), set()
    fraction_only, range_only = set(), set()
    explicit_new = False
    for text in {original, normalized}:
        text = text.casefold().translate(_VULGAR)
        supply |= bool(_SUPPLY.search(text))
        install |= bool(_INSTALL.search(text))
        if _REINSTALL.search(text):
            actions.add("reinstall")
        elif _SALVAGE.search(text):
            actions.add("salvage")
        elif _NEW.search(text):
            explicit_new = True
        local_fractions, local_ranges = set(), set()
        for m in _NUMERIC.finditer(text):
            if m["mixed"]:
                continue
            after = text[m.end():]
            if _CODE.search(text[:m.start()]) or _ELECTRIC.search(after) or _DATE.search(after):
                continue
            pair = (m["a"], m["b"])
            if m["slash"]:
                # Engineering fractions are distinct from common slash-separated circuit ratings.
                if pair not in {("120","208"), ("120","240"), ("208","240"), ("240","480"), ("277","480")}:
                    local_fractions.add(pair)
            else:
                local_ranges.add(pair)
        # One schedule may legitimately state both "1/2 bedding" and "1-2 rock".
        # Flag a source contradiction only when its two representations disagree.
        fractions.update(local_fractions)
        ranges.update(local_ranges)
        fraction_only.update(local_fractions - local_ranges)
        range_only.update(local_ranges - local_fractions)
    return PaidWork(supply, install, max(actions, default=""), frozenset(fractions), frozenset(ranges),
                    bool(fraction_only & range_only) or supply and install or len(actions) > 1 or bool(actions and explicit_new))


@lru_cache(maxsize=8192)
def refusal(a, b):
    if a.conflict or b.conflict:
        return "conflicting_source_wording"
    if a.supply_only != b.supply_only:
        return "supply_only_scope"
    if a.reuse != b.reuse:
        return "salvage_or_reinstallation_scope"
    if (a.fractions & b.ranges) ^ (a.ranges & b.fractions):
        return "fraction_range_conflict"
    return None


def work(position):
    return signature(position.description, position.normalized_description)


def dates(pool, start, stop):
    return pool[bisect.bisect_left(pool, start, key=lambda p: p.day):
                bisect.bisect_left(pool, stop, key=lambda p: p.day)]


def refused_row(ref, reason, matching):
    return dict(project_key=ref.project, row_id=ref.row_id, item_no=ref.number,
                description=ref.description, normalized_description=ref.normalized_description,
                reason=reason, matching=matching)


class WorkScopeExperiment(UnitPricingExperiment):
    def __init__(self, data_dir, price_basis="median", matching="safe_alias"):
        if (price_basis, matching) != ("median", "safe_alias"):
            raise ValueError("The registered work-scope experiment requires median pricing and safe_alias")
        super().__init__(data_dir, price_basis, matching)
        self._groups = {}
        self._year = lru_cache(maxsize=8192)(self._year)
        self._positions = {(p.project, p.row_id): p for (market, _), records in self.by_unit.items()
                           if market == "municipal" for p in records}
        # The inherited cache key contains no work scope. Use separate, correctly keyed
        # caches for municipal work and the unmodified highway comparison.
        self._factors = self._work_factors
        self._municipal_factors = lru_cache(maxsize=2048)(self._municipal_factors)
        self._highway_factors = lru_cache(maxsize=2048)(super()._factors)
        self._municipal_residuals = defaultdict(list)
        self._audit = ContextVar("municipal_unit_work_scope", default=None)

    def _partition(self, pool):
        # All record lists are held for the lifetime of the engine. Keep date order in each subgroup.
        key = id(pool)
        if key not in self._groups:
            groups = defaultdict(list)
            for ref in pool:
                groups[work(ref)].append(ref)
            self._groups[key] = tuple(groups.items())
        return self._groups[key]

    def _year(self, key, first, before, exclude, target_work, ref_work):
        by_source = defaultdict(list)
        active = []
        for signature_key, pool in self._partition(self.annual.get(key, ())):
            if refusal(target_work, signature_key) or refusal(ref_work, signature_key):
                continue
            supported = False
            for ref in dates(pool, first, before):
                if ref.source_id != exclude:
                    by_source[ref.source_id].append(ref.rate)
                    supported = True
            if supported:
                active.append(signature_key)
        value = median(median(v) for v in by_source.values()) if len(by_source) >= 2 else None
        return value, tuple(active)

    def _inflation(self, ref, target, first):
        if target.market != "municipal" or ref.day.year == target.day.year:
            return super()._inflation(ref, target, first)
        key = ref.market, ref.unit, ref.family, ref.spec, math.floor(math.log2(ref.quantity))
        context = first, target.day, target.source_id, work(target), work(ref)
        factor = 1.0
        for year in range(ref.day.year, target.day.year):
            old, old_work = self._year((*key, year), *context)
            new, new_work = self._year((*key, year + 1), *context)
            if old is None or new is None:
                return 1.0, "insufficient_matched_annual_rates"
            payment_scopes = set(old_work + new_work)
            if len(payment_scopes) > 1 and any(refusal(a, b) for a in payment_scopes for b in payment_scopes):
                return 1.0, "incompatible_annual_work_scopes"
            factor *= new / old
        return factor, "matched_unit_rates"

    def _annual_refusals(self, reference, target, first):
        if target.day.year == reference.day.year:
            return []
        key = (reference.market, reference.unit, reference.family, reference.spec,
               math.floor(math.log2(reference.quantity)))
        denied = []
        for year in range(reference.day.year, target.day.year + 1):
            for group, pool in self._partition(self.annual.get((*key, year), ())):
                why = refusal(work(target), group) or refusal(work(reference), group)
                if why:
                    denied.extend(refused_row(p, why, "annual_adjustment")
                                  for p in dates(pool, first, target.day) if p.source_id != target.source_id)
        return sorted(denied, key=lambda item: (item["project_key"], item["row_id"]))

    def _advance(self, market, unit, before):
        if market != "municipal":
            return super()._advance(market, unit, before)
        key = market, unit
        records = self.by_unit.get(key, ())
        i = self.processed[key]
        while i < len(records) and records[i].day < before:
            p = records[i]
            base = self._reference(p, False)[0]
            if base is not None and base > 0:
                row = (p.day, p.source_id, p.rate / base, work(p))
                self._municipal_residuals[unit, p.family].append(row)
                self._municipal_residuals[unit, None].append(row)
            i += 1
        self.processed[key] = i

    def _municipal_factors(self, unit, family, before, exclude, target_work):
        self._advance("municipal", unit, before)
        rejected = {}
        for group in (family, None):
            records = self._municipal_residuals.get((unit, group), ())
            stop = bisect.bisect_left(records, before, key=lambda r: r[0])
            by_project = defaultdict(list)
            refused = defaultdict(set)
            for _, source, ratio, paid_work in records[:stop]:
                if source == exclude:
                    continue
                reason = refusal(target_work, paid_work)
                if reason:
                    refused[reason].add(source)
                else:
                    by_project[source].append(ratio)
            scope = "market_family_unit" if group else "market_unit"
            if refused:
                rejected[scope] = {reason: len(ids) for reason, ids in sorted(refused.items())}
            n = len(by_project)
            if n >= U.MIN_PROJECTS:
                ordered = sorted(median(rows) for rows in by_project.values())
                p70 = max(1.0, ordered[math.ceil(n * .7) - 1])
                p80 = max(p70, ordered[math.ceil(n * .8) - 1])
                return (p70, p80, n, scope), rejected
        return (None, None, n, "insufficient_market_unit_history"), rejected

    def _work_factors(self, market, unit, family, before, exclude):
        if market != "municipal":
            return self._highway_factors(market, unit, family, before, exclude)
        # The parent requests factors immediately after this target's reference price.
        decision = self._audit.get()[-1]
        result, rejected = self._municipal_factors(unit, family, before, exclude, decision["work"])
        decision["calibration"] = rejected
        return result

    def _reference(self, target, details):
        audit = self._audit.get()
        denied = {}
        if details and audit is not None:
            audit.append({"direct": denied, "work": work(target)})
        if target.market != "municipal":
            return super()._reference(target, details)

        target_work, first = work(target), U.lookback(target.day)
        group = target.market, target.unit, target.family

        def allowed(pools, method):
            for pool, score in pools:
                for ref_work, partition in self._partition(pool):
                    why = refusal(target_work, ref_work)
                    if not why:
                        yield partition, score
                    elif details:
                        for p in dates(partition, first, target.day):
                            if p.source_id != target.source_id and (
                                    1 / U.MAX_QTY_RATIO <= p.quantity / target.quantity <= U.MAX_QTY_RATIO):
                                denied.setdefault((p.project, p.row_id), refused_row(p, why, method))

        strict = ((self.by_spec[(*group, spec)], score) for spec, score in self._neighbors(*group, target.spec))
        method = "strict"
        rate, refs, count = U.UnitOnlyEstimator._reference(self, target, details, pools=allowed(strict, method))
        if rate is None:
            method = "exact_alias_fallback"
            pool = self.alias_positions.get(physical_key(target), ())
            rate, refs, count = U.UnitOnlyEstimator._reference(
                self, target, details, pools=allowed(((pool, 1.0),), method))
        for ref in refs:
            median_rate, lower = self.quote_stats[ref["project_key"], ref["row_id"]]
            annual = self._annual_refusals(self._positions[ref["project_key"], ref["row_id"]], target, first)
            if annual:
                ref["annual_work_scope_refusals"] = annual
            ref.update(historical_basis_unit_price=ref["historical_median_unit_price"],
                       historical_median_unit_price=median_rate, historical_q25_unit_price=lower,
                       historical_price_basis=self.basis, matching=method)
        return rate, refs, count

    def estimate(self, *args, **kwargs):
        decisions = []
        token = self._audit.set(decisions)
        try:
            result = super().estimate(*args, **kwargs)
        finally:
            self._audit.reset(token)
        checked = (line for line in result["lines"] if "price_basis" in line)
        for line, decision in zip(checked, decisions, strict=True):
            if decision.get("calibration"):
                line["calibration_work_scope_refusals"] = decision["calibration"]
            records = decision["direct"]
            if records:
                line["work_scope_refusals"] = [records[key] for key in sorted(records)]
        return result

    def provenance(self):
        result = super().provenance()
        result["work_scope"] = ("Original and normalized wording must have compatible supply-only and "
            "salvage/reinstall obligations. Identical component digits used as a fraction versus a range "
            "conflict. Donors, annual indices and historical P50 denominators use these checks. "
            "Upper factors include only work-compatible historical residuals in the original two pools.")
        return result
