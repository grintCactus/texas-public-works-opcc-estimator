"""Test a prior, within-specification quantity adjustment for a quoted pay unit."""
from bisect import bisect_left
from collections import defaultdict
from functools import lru_cache
from itertools import combinations
import math
from statistics import median
from types import SimpleNamespace

from .unit_only_estimator import lookback
from .unit_pricing_experiment import UnitPricingExperiment


class UnitQuantityExperiment(UnitPricingExperiment):
    def __init__(self, data_dir, price_basis="median", matching="strict"):
        super().__init__(data_dir, price_basis, matching)
        self.positions = {(p.project, p.row_id): p for records in self.by_unit.values() for p in records}
        self._quantity_slope = lru_cache(maxsize=8192)(self._quantity_slope)

    def _quantity_slope(self, cell, before, target_project):
        records = self.by_spec[cell]
        first = lookback(before)
        lower = bisect_left(records, first, key=lambda p: p.day)
        upper = bisect_left(records, before, key=lambda p: p.day)
        projects = defaultdict(list)
        for p in reversed(records[lower:upper]):
            if p.source_id == target_project or p.rate <= 0:
                continue
            if p.source_id not in projects and len(projects) == 20:
                continue
            projects[p.source_id].append(p)
        count = len(projects)
        if count < 6:
            return 0.0, count, 0
        dated = SimpleNamespace(day=before, source_id=target_project)
        points = []
        for rows in projects.values():
            # Take a real observation near the project's median quantity.
            # Choose it without inspecting the price.
            midpoint = median(p.quantity for p in rows)
            p = min(rows, key=lambda r: (abs(r.quantity - midpoint), r.row_id))
            factor, _ = self._inflation(p, dated, first)
            points.append((p.quantity, p.rate * factor))
        slopes = []
        for (q1, u1), (q2, u2) in combinations(points, 2):
            if max(q1, q2) >= 2 * min(q1, q2):
                slopes.append(math.log(u2 / u1) / math.log(q2 / q1))
        if len(slopes) < 5:
            return 0.0, count, len(slopes)
        return 0.5 * min(0.0, max(-1.0, median(slopes))), count, len(slopes)

    def _reference(self, target, details):
        _, references, available = super()._reference(target, True)
        rates = []
        for ref in references:
            p = self.positions[ref["project_key"], ref["row_id"]]
            cell = p.market, p.unit, p.family, p.spec
            slope, n, pairs = self._quantity_slope(cell, target.day, target.source_id)
            factor = (target.quantity / p.quantity) ** slope
            before_quantity = ref["adjusted_unit_price"]
            adjusted = before_quantity * factor
            rates.append(adjusted)
            if details:
                ref.update(time_adjusted_unit_price=before_quantity, adjusted_unit_price=adjusted,
                           quantity_factor=factor, quantity_slope=slope, quantity_projects=n,
                           quantity_pairs=pairs)
        return (median(rates) if rates else None), (references if details else []), available

    def provenance(self):
        result = super().provenance()
        result["quantity_adjustment"] = (
            "Prior two years, same market, specification and payment unit. Up to 20 distinct "
            "projects, at least six, each contributing a time-adjusted unit rate. At least five "
            "pairs must differ in quantity by a factor of two. Half the median log-price/log-quantity "
            "slope clipped to [-1,0] before halving; neutral when unsupported."
        )
        return result
