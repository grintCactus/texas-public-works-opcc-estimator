"""Experiment with a mild P50 correction from earlier errors in the same municipal pay family and unit."""
import bisect
from collections import defaultdict
from contextvars import ContextVar
from datetime import date
from functools import lru_cache
import math
from statistics import median

from . import unit_only_estimator as U
from .unit_availability_experiment import AvailabilityExperiment


# These values do not identify an item family. A named family such as
# unclassified excavation is still an identifiable work type.
UNKNOWN_FAMILIES = {"", "other", "unknown", "unclassified", "n/a", "none"}


class FamilyCenterExperiment(AvailabilityExperiment):
    def __init__(self, data_dir, price_basis="median", matching="safe_alias"):
        super().__init__(data_dir, price_basis, matching)
        self._raw_ratios = defaultdict(list)
        self._summary = lru_cache(maxsize=4096)(self._summary)
        self._center_receipts = ContextVar("family_unit_p50_receipts", default=None)

    def _add_position(self, row):
        # The registered source tables already exclude engineer inputs at extraction.
        # A flagged extra row cannot manufacture a peer or a calibration observation.
        if ("is_engineer_estimate" in row and
                U.scope._normalized_text(row["is_engineer_estimate"]) not in U.scope.FALSE):
            self.skip["noncontractor_observation"] += 1
            return
        super()._add_position(row)

    def _votes(self, unit, family, cutoff, exclude):
        rows = self._raw_ratios.get((unit, family), ())
        stop = bisect.bisect_left(rows, cutoff, key=lambda r: r[0])
        grouped = defaultdict(list)
        for _, source_id, ratio in rows[:stop]:
            if source_id != exclude:
                grouped[source_id].append(ratio)
        return {source: median(values) for source, values in grouped.items()}

    def _summary(self, unit, family, cutoff, exclude):
        if family in UNKNOWN_FAMILIES:
            return 1.0, 0, None, "unknown_family"
        votes = self._votes(unit, family, cutoff, exclude)
        n = len(votes)
        ratio = median(votes.values()) if n else None
        if n < U.MIN_PROJECTS:
            return 1.0, n, ratio, "insufficient_same_family_unit_projects"
        if not math.isfinite(ratio) or ratio <= 0:
            return 1.0, n, ratio, "nonpositive_or_invalid_median_ratio"
        return math.sqrt(ratio), n, ratio, "same_family_unit_history"

    def _correct(self, raw, target, cutoff):
        if raw is None:
            return raw, (1.0, 0, None, "no_reference_price")
        if raw == 0:
            return raw, (1.0, 0, None, "zero_reference_price")
        if not math.isfinite(raw) or raw < 0:
            return raw, (1.0, 0, None, "invalid_reference_price")
        stats = self._summary(target.unit, target.family, cutoff, target.source_id)
        factor, n, ratio, _ = stats
        adjusted = raw * factor
        if not math.isfinite(adjusted) or adjusted <= 0:
            return raw, (1.0, n, ratio, "invalid_adjusted_price")
        return adjusted, stats

    def _advance(self, market, unit, before):
        if market != "municipal":
            return super()._advance(market, unit, before)
        group = market, unit
        # The verified-table arm can release an early opening AFTER a later opening.
        # Order by release, then evaluate each historical denominator as of its own
        # opening, even when later outcomes have already been processed in this engine.
        records = self._release_order.get(group, self.by_unit.get(group, ()))
        i = self.processed[group]
        while i < len(records) and self._release(records[i]) < before:
            p = records[i]
            release = self._release(p)
            raw = super()._reference(p, False)[0]
            if raw is not None and math.isfinite(raw) and raw > 0:
                corrected, _ = self._correct(raw, p, p.day)
                raw_ratio = p.rate / raw
                if math.isfinite(raw_ratio):
                    self._raw_ratios[unit, p.family].append((release, p.source_id, raw_ratio))
                corrected_ratio = p.rate / corrected
                if math.isfinite(corrected_ratio):
                    observation = (release, p.source_id, corrected_ratio)
                    self.residuals[market, unit, p.family].append(observation)
                    self.residuals[market, unit, None].append(observation)
            i += 1
        self.processed[group] = i

    def _reference(self, target, details):
        raw, refs, count = super()._reference(target, details)
        if target.market != "municipal":
            return raw, refs, count
        cutoff = target.day if target.rate is not None else self._information_date(target.day)
        if raw is not None and math.isfinite(raw) and raw > 0:
            self._advance(target.market, target.unit, cutoff)
        result, stats = self._correct(raw, target, cutoff)
        receipts = self._center_receipts.get()
        if details and receipts is not None:
            factor, n, ratio, reason = stats
            receipts.append(dict(p50_uncorrected=raw, p50_center_factor=factor, p50_center_projects=n,
                                 p50_center_median_ratio=ratio, p50_center_reason=reason))
        return result, refs, count

    def center_sample(self, family, unit, before, project_key=None):
        """Reproduce one P50 receipt's independent project votes at its information cutoff."""
        cutoff = date.fromisoformat(before)
        family = U.text_key(family)
        if family in UNKNOWN_FAMILIES:
            return {}
        unit = U.scope._canonical_unit(unit)
        self._advance("municipal", unit, cutoff)
        return self._votes(unit, family, cutoff, U.source_identity("municipal", project_key))

    def estimate(self, items, bid_date, *args, issue_date=None, **kwargs):
        receipts = []
        token = self._center_receipts.set(receipts)
        try:
            result = super().estimate(items, bid_date, *args, issue_date=issue_date, **kwargs)
        finally:
            self._center_receipts.reset(token)
        if result["market"] == "municipal":
            evaluated = (line for line in result["lines"] if "price_basis" in line)
            for line, receipt in zip(evaluated, receipts, strict=True):
                line.update(receipt)
        # Retain the existing primary control's receipt shape for ordinary requests.
        if not self._ledger and issue_date is None:
            result.pop("information_cutoff")
        return result

    def provenance(self):
        result = super().provenance()
        result.update(p50_center="Positive municipal reference median times sqrt(median project ratio). "
                      "Each project contributes its median same-family, same-payment-unit bidder-median/"
                      "uncorrected-as-of-P50, with at least ten prior independent projects. No borrowing "
                      "for P50. The source is eligible only after observed price availability.",
                      upper_percentiles="Use the existing family/unit and unit-group upper percentiles "
                      "from observed unit medians divided by each historical corrected as-of P50. "
                      "Project weights, P70/P80 floors and supporting-source requirements are unchanged.")
        return result
