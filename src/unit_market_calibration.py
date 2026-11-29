"""Fill missing upper municipal unit percentiles from prior dimensionless residuals.

The underlying prices, the strict-first reference selection, and the normal
unit-specific calibration come from UnitPricingExperiment without alteration.
"""
import bisect
from collections import defaultdict
from datetime import date
from functools import lru_cache
from statistics import median

from . import eligible_corpus as scope
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_source_identity import source_identity

POOL_SCOPE = "market_unit_residual_pool"
MIN_POOL_PROJECTS = 30
MIN_POOL_UNITS = 3


class MarketResidualExperiment(UnitPricingExperiment):
    def __init__(self, data_dir, price_basis="median", matching="safe_alias"):
        if (price_basis, matching) != ("median", "safe_alias"):
            raise ValueError("The registered municipal residual pool requires median pricing and safe_alias")
        super().__init__(data_dir, price_basis, matching)
        self._pool = lru_cache(maxsize=256)(self._pool)

    def _add_position(self, row):
        # The compiled observation file normally omits this panel-only column.
        role_flag = scope._normalized_text(row.get("is_engineer_estimate"))
        if role_flag and role_flag not in scope.FALSE:
            self.skip["noncontractor_estimate"] += 1
            return
        super()._add_position(row)

    def _pool(self, before, exclude):
        """Take one median across physical units per source before the cutoff."""
        unit_medians = defaultdict(list)
        distinct_units = 0
        for market, unit in self.by_unit:
            if market != "municipal":
                continue
            # Reuse the baseline's strictly forward P50 denominator, same-row
            # actual median numerator, unit key, and canonical source identity.
            self._advance(market, unit, before)
            records = self.residuals.get((market, unit, None), ())
            stop = bisect.bisect_left(records, before, key=lambda row: row[0])
            by_source = defaultdict(list)
            for _, source, ratio in records[:stop]:
                if source != exclude:
                    by_source[source].append(ratio)
            if by_source:
                distinct_units += 1
            for source, ratios in by_source.items():
                unit_medians[source].append(median(ratios))

        count = len(unit_medians)
        if count < MIN_POOL_PROJECTS or distinct_units < MIN_POOL_UNITS:
            return None, None, count, distinct_units
        votes = sorted(median(ratios) for ratios in unit_medians.values())
        # Exact nearest-rank quantiles, using integer tenths.
        p70 = max(1.0, votes[(count * 7 + 9) // 10 - 1])
        p80 = max(p70, votes[(count * 8 + 9) // 10 - 1])
        return p70, p80, count, distinct_units

    def _factors(self, market, unit, family, before, exclude):
        normal = super()._factors(market, unit, family, before, exclude)
        if normal[0] is not None or market != "municipal":
            return normal
        p70, p80, count, _ = self._pool(before, exclude)
        if p70 is None:
            return normal
        return p70, p80, count, POOL_SCOPE

    def estimate(self, items, bid_date, n_bidders=None, market="municipal",
                 project_key=None, owner=None, work_type=None):
        items = list(items)
        result = super().estimate(items, bid_date, n_bidders, market, project_key, owner, work_type)
        if market != "municipal":
            return result
        before = date.fromisoformat(bid_date)
        for row, line in zip(items, result["lines"], strict=True):
            group = line["calibration_scope"]
            if group not in (POOL_SCOPE, "insufficient_market_unit_history"):
                continue
            exclude = source_identity(market, row.get("project_key") or project_key)
            _, _, count, units = self._pool(before, exclude)
            if group == POOL_SCOPE:
                line["calibration_unit_n"] = units
            else:
                # Preserve the specific-unit count and reason for the old hold.
                line["market_residual_pool_attempt"] = dict(
                    calibration_scope=POOL_SCOPE, calibration_n=count, calibration_unit_n=units)
        return result

    def provenance(self):
        result = super().provenance()
        result["market_residual_fallback"] = (
            "Used only when the municipal P50 is positive and both existing specific-unit "
            "groups lack ten earlier independent sources. Divide each eligible historical "
            "pay position's bidder median by its strictly forward same-unit P50. Within each "
            "prior source take the median for each physical payment unit, then the median "
            "of those medians. At least thirty independent sources and three distinct units "
            "are required. Each source contributes one vote to nearest-rank P70/P80. "
            "Clamps are P70 >= P50 and P80 >= P70. Earlier dates only, excluding the "
            "target source, lump sums, uncovered items and all TxDOT observations.")
        return result
