"""Municipal unit experiment preferring the newest near-identical source among the control's three."""
from contextvars import ContextVar
from decimal import Decimal
from functools import lru_cache

from .unit_pricing_experiment import UnitPricingExperiment


ORIGINAL_OBSERVATION_SHA256 = "b43558ce42b4725a0b70f5e6efcfc4e1f4340c3ebfc29141a04bdedd5b643320"
MAX_AGE_DAYS = 365
MAX_QUANTITY_RATIO = Decimal("1.25")


@lru_cache(maxsize=16384)
def full_description(text):
    """Normalize case and whitespace only. Specifications and payment actions remain literal."""
    return " ".join(text.casefold().split())


class RecentCloseExperiment(UnitPricingExperiment):
    def __init__(self, data_dir, price_basis="median", matching="safe_alias"):
        if (price_basis, matching) != ("median", "safe_alias"):
            raise ValueError("The registered recent-unit experiment requires median and safe_alias")
        self._without_original_text = set()
        super().__init__(data_dir, price_basis, matching)
        self._municipal = {(p.project, p.row_id): p for (market, _), rows in self.by_unit.items()
                           if market == "municipal" for p in rows}
        self._request = ContextVar("recent_close_target", default=None)

    def _add_position(self, row):
        if row.get("availability_class") == "verified_addition":
            raise ValueError("Use the original unit quotation table in the recent-unit experiment")
        if str(row.get("is_engineer_estimate") or "").strip().lower() in {"true", "yes", "1", "y"}:
            self.skip["noncontractor_observation"] += 1
            return
        if not str(row.get("description") or "").strip():
            self._without_original_text.add((row["project_key"], row["row_id"]))
        super()._add_position(row)

    def _preferred(self, target, references):
        candidates = []
        target_words = full_description(target.description)
        if not target_words:
            return None
        target_qty = Decimal(str(target.quantity))
        for order, ref in enumerate(references):
            key = ref["project_key"], ref["row_id"]
            source = self._municipal[key]
            age = (target.day - source.day).days
            if (not 0 < age <= MAX_AGE_DAYS or key in self._without_original_text or
                    source.owner != target.owner or source.family != target.family or source.unit != target.unit or
                    full_description(source.description) != target_words):
                continue
            source_qty = Decimal(str(source.quantity))
            low, high = sorted((target_qty, source_qty))
            if high > low * MAX_QUANTITY_RATIO:
                continue
            ratio = high / low
            candidates.append((age, ratio, order))
        return min(candidates) if candidates else None

    def _reference(self, target, details):
        if target.market != "municipal":
            return super()._reference(target, details)
        state = self._request.get()
        if target.rate is None:
            has_text = state["raw_text_supplied"] if state else bool(target.description)
        else:
            has_text = (target.project, target.row_id) not in self._without_original_text
        can_prefer = bool(target.owner) and has_text
        # Calibration also needs the selected sources: historical targets must reproduce
        # the price this same rule would have issued before their bid opening.
        raw, refs, available = super()._reference(target, details or can_prefer)
        pick = self._preferred(target, refs) if can_prefer else None
        used = refs
        rate = raw
        selected = None
        if pick is not None:
            age, ratio, order = pick
            ref = refs[order]
            rate = ref["adjusted_unit_price"]
            used = [ref]
            if details:
                selected = dict(ref, age_days=age, quantity_ratio=float(ratio), control_order=order+1)
        if details and state is not None:
            state["receipts"].append(dict(p50_control=raw, p50_control_references=refs,
                                          recent_close_applied=pick is not None,
                                          recent_close_reference=selected))
        return rate, used if details else [], available

    def estimate(self, items, bid_date, *args, **kwargs):
        state = {"raw_text_supplied": False, "receipts": []}

        def supplied_items():
            # The base estimator can also match a shortened normalized description if the
            # supplied original is missing. Such an item keeps its complete control behavior.
            for item in items:
                state["raw_text_supplied"] = bool(str(item.get("description") or "").strip())
                yield item

        token = self._request.set(state)
        try:
            result = super().estimate(supplied_items(), bid_date, *args, **kwargs)
        finally:
            self._request.reset(token)
        if result["market"] == "municipal":
            evaluated = (line for line in result["lines"] if "price_basis" in line)
            for line, receipt in zip(evaluated, state["receipts"], strict=True):
                line.update(receipt)
        return result

    def provenance(self):
        result = super().provenance()
        result.update(
            registered_observation_sha256=ORIGINAL_OBSERVATION_SHA256,
            preferred_unit_price="From the existing selected sources only, take the newest same-owner "
            "municipal rate with a matching complete description, family and paid unit, at most 365 days "
            "old and with a quantity ratio at most 1.25. Break opening-date ties by closest quantity then "
            "existing control order. Use that contractor median after the existing annual adjustment. "
            "Otherwise keep the original peer median. Earlier P50s for upper calibration use this same rule.")
        return result
