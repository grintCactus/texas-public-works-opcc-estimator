"""Strict-first unit pricing with separately documented opening and public-by dates."""
import bisect
from collections import defaultdict
from contextvars import ContextVar
from datetime import date
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from . import unit_only_estimator as U
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_wording_fallback import physical_key


REGISTERED_LOOKUP = "619db966e4ef1b6ed76678e969f5fa60e919254b121b74aae3a68944f0f39eeb"
SOURCE_FIELDS = ("available_by", "availability_provenance", "verified_opening_provenance")
ORIGINAL_FIELDS = ("original_bid_date", "original_date_precision")
VERIFIED_POSITIONS = {"verified_addition", "verified_new_position"}


class AvailabilityExperiment(UnitPricingExperiment):
    registered_lookup_sha256 = REGISTERED_LOOKUP

    def __init__(self, data_dir, price_basis="median", matching="safe_alias"):
        if (price_basis, matching) != ("median", "safe_alias"):
            raise ValueError("The registered availability comparison requires median and safe_alias")
        self.additions = {}
        self._added_contracts = {}
        self._issue = ContextVar("unit_information_issue_date", default=None)
        self._pools_with_additions = {}
        self._ledger = self._read_ledger(Path(data_dir))
        super().__init__(data_dir, price_basis, matching)
        # Release, not opening, determines when an observed forward ratio first becomes usable.
        self._release_order = {
            group: sorted(records, key=lambda p: (self._release(p), p.day, p.project, p.row_id))
            for group, records in self.by_unit.items()
            if group[0] == "municipal" and any(self._addition(p) for p in records)
        }
        # The inherited cache key would omit the optional information cutoff. The cached
        # baseline implementation below receives the effective cutoff in its 'before' argument.
        self._as_of_factors = lru_cache(maxsize=2048)(super()._factors)
        self._factors = self._target_factors

    @classmethod
    def _read_ledger(cls, data_dir):
        path = data_dir / "source-ledger.json"
        if not path.exists():
            return {}
        ledger = json.loads(path.read_text(encoding="utf-8"))
        if ledger.get("preregistered_lookup_sha256") != cls.registered_lookup_sha256:
            raise ValueError("Source ledger does not identify the registered opening-date lookup")
        sources = ledger["admitted_sources"]
        openings = {}
        for project, entry in sources.items():
            identity = U.source_identity("municipal", project)
            if entry.get("project_key") != project or entry.get("source_identity") != identity:
                raise ValueError("Project evidence does not identify the same municipal contract")
            opening = entry.get("bid_date")
            if openings.setdefault(identity, opening) != opening:
                raise ValueError("One witnessed contract cannot have conflicting bid openings")
            ids = entry.get("admitted_row_ids")
            if (not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or
                    entry.get("positions") != len(ids)):
                raise ValueError("Verified source requires its original admitted physical row IDs")
            entry["admitted_row_ids"] = frozenset(ids)
            for evidence, provenance in (("opening_evidence", "verified_opening_provenance"),
                                         ("availability_evidence", "availability_provenance")):
                records = entry.get(evidence)
                if not isinstance(records, list) or not records:
                    raise ValueError("Detailed municipal source evidence is missing: " + evidence)
                text = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                if hashlib.sha256(text.encode()).hexdigest() != entry.get(provenance):
                    raise ValueError("Detailed municipal evidence digest disagrees with " + provenance)
        return sources

    def _add_position(self, row):
        kind = row.get("availability_class") or "baseline_proxy"
        if kind == "baseline_proxy":
            if any(row.get(k) for k in SOURCE_FIELDS) or any(
                    k in row and (row[k] or "") != (row.get(old) or "")
                    for k, old in zip(ORIGINAL_FIELDS, ("bid_date", "date_precision"))):
                raise ValueError("A baseline proxy has altered dates or unregistered evidence")
            return super()._add_position(row)
        if kind not in VERIFIED_POSITIONS:
            raise ValueError("Unknown historical availability class")
        key = (row["project_key"], row["row_id"])
        record = self._ledger.get(key[0])
        if not record or row.get("market") != "municipal":
            raise ValueError("New reference is outside the independently witnessed municipal source set")
        if key[1] not in record["admitted_row_ids"]:
            raise ValueError("Pay position is outside its witnessed base schedule")
        if row.get("date_precision") not in U.PRECISE:
            raise ValueError("New reference needs a verified opening")
        if kind == "verified_addition":
            if row.get("original_date_precision") != "approx" or record.get("new_original_positions"):
                raise ValueError("A date repair needs its originally imprecise position")
        elif record.get("new_original_positions") is not True or any(row.get(f) for f in ORIGINAL_FIELDS):
            raise ValueError("A newly recovered position cannot replace an observation")
        for field in ("bid_date", *SOURCE_FIELDS):
            if not row.get(field) or row[field] != record.get(field):
                raise ValueError("New reference disagrees with its project evidence: " + field)
        opening = date.fromisoformat(row["bid_date"])
        release = date.fromisoformat(row["available_by"])
        if release < opening:
            raise ValueError("Detailed price grid cannot have been public before opening")
        super()._add_position(row)
        if key in self.quote_stats:
            self.additions[key] = (release, {f: row.get(f, "") for f in
                                   ("availability_class", *SOURCE_FIELDS, *ORIGINAL_FIELDS)})
            self._added_contracts[U.source_identity("municipal", key[0])] = release.isoformat()

    def _addition(self, p):
        return self.additions.get((p.project, p.row_id))

    def _release(self, p):
        added = self._addition(p)
        return added[0] if added else p.day

    def _information_date(self, opening):
        issued = self._issue.get()
        return min(opening, issued) if issued else opening

    def _visible(self, pool, first, opening, cutoff):
        # The backing pools are kept alive by the engine and already ordered by real opening.
        ident = id(pool)
        if ident not in self._pools_with_additions:
            self._pools_with_additions[ident] = any(self._addition(p) for p in pool)
        if not self._pools_with_additions[ident] and cutoff == opening:
            return pool
        left = bisect.bisect_left(pool, first, key=lambda p: p.day)
        right = bisect.bisect_left(pool, cutoff, key=lambda p: p.day)
        return [p for p in pool[left:right] if self._release(p) < cutoff]

    def _reference(self, target, details):
        # For a historical denominator the relevant issue is its own opening, even
        # when computed later while preparing a forecast for an entirely different day.
        cutoff = target.day if target.rate is not None else self._information_date(target.day)
        first = U.lookback(target.day)
        group = target.market, target.unit, target.family
        strict = ((self._visible(self.by_spec[(*group, spec)], first, target.day, cutoff), score)
                  for spec, score in self._neighbors(*group, target.spec))
        method = "strict"
        rate, refs, count = U.UnitOnlyEstimator._reference(self, target, details, pools=strict)
        if rate is None:
            method = "exact_alias_fallback"
            candidates = self.alias_positions.get(physical_key(target), ())
            pool = self._visible(candidates, first, target.day, cutoff)
            rate, refs, count = U.UnitOnlyEstimator._reference(self, target, details, pools=[(pool, 1.0)])
        for ref in refs:
            key = ref["project_key"], ref["row_id"]
            median_rate, lower = self.quote_stats[key]
            ref.update(historical_basis_unit_price=ref["historical_median_unit_price"],
                       historical_median_unit_price=median_rate, historical_q25_unit_price=lower,
                       historical_price_basis=self.basis, matching=method)
            if key in self.additions:
                ref.update(self.additions[key][1])
        return rate, refs, count

    def _annual_median(self, key, first, before, exclude):
        # 'before' is the actual information cutoff. 'first' is based on the opening
        # that the forecast targets, not on any earlier date when the estimate was issued.
        pool = self.annual.get(key, ())
        left = bisect.bisect_left(pool, first, key=lambda p: p.day)
        right = bisect.bisect_left(pool, before, key=lambda p: p.day)
        by_source = defaultdict(list)
        for p in pool[left:right]:
            if p.source_id != exclude and self._release(p) < before:
                by_source[p.source_id].append(p.rate)
        return median(median(rows) for rows in by_source.values()) if len(by_source) >= 2 else None

    def _inflation(self, ref, target, first):
        if ref.day.year == target.day.year:
            return 1.0, "same_year"
        key = ref.market, ref.unit, ref.family, ref.spec, math.floor(math.log2(ref.quantity))
        cutoff = target.day if target.rate is not None else self._information_date(target.day)
        factor = 1.0
        for year in range(ref.day.year, target.day.year):
            old = self._annual_median((*key, year), first, cutoff, target.source_id)
            new = self._annual_median((*key, year + 1), first, cutoff, target.source_id)
            if old is None or new is None:
                return 1.0, "insufficient_matched_annual_rates"
            factor *= new / old
        return factor, "matched_unit_rates"

    def _advance(self, market, unit, before):
        group = market, unit
        if group not in self._release_order:
            return super()._advance(market, unit, before)
        records = self._release_order[group]
        i = self.processed[group]
        while i < len(records) and self._release(records[i]) < before:
            p = records[i]
            base = self._reference(p, False)[0]
            if base is not None and base > 0:
                residual = (self._release(p), p.source_id, p.rate / base)
                self.residuals[market, unit, p.family].append(residual)
                self.residuals[market, unit, None].append(residual)
            i += 1
        self.processed[group] = i

    def _target_factors(self, market, unit, family, before, exclude):
        return self._as_of_factors(market, unit, family, self._information_date(before), exclude)

    def estimate(self, items, bid_date, *args, issue_date=None, **kwargs):
        issued = date.fromisoformat(issue_date) if issue_date is not None else None
        token = self._issue.set(issued)
        try:
            result = super().estimate(items, bid_date, *args, **kwargs)
            result["information_cutoff"] = self._information_date(date.fromisoformat(bid_date)).isoformat()
            if issued is not None:
                result["issue_date"] = issued.isoformat()
            return result
        finally:
            self._issue.reset(token)

    def provenance(self):
        result = super().provenance()
        result.update(registered_lookup_sha256=self.registered_lookup_sha256, verified_added_rows=len(self.additions),
                      verified_added_contracts=len(self._added_contracts),
                      availability="Opening controls recency, ranking and year. Known public grid dates "
                          "and openings must precede the estimate's issue or opening, whichever is earlier. "
                          "Established sources retain their archive opening proxy. A forward residual uses "
                          "its opening-day forecast and becomes usable after the numerator is public.")
        return result
