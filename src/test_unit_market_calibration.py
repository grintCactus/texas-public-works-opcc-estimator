"""Synthetic verification of municipal, within-source/within-unit residual pooling."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .test_unit_pricing_experiment import quoted
from .unit_market_calibration import MarketResidualExperiment, POOL_SCOPE
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_source_identity import source_identity


ITEMS = {
    "EA": ("hydrant", "Fire hydrant assembly"),
    "LF": ("water_pipe", "Ductile iron pipe"),
    "CY": ("excavation", "Unclassified excavation"),
    "WK": ("traffic_control", "Maintain flashing arrow board"),
}


def item(unit):
    family, desc = ITEMS[unit]
    return dict(row_id=unit, item_no=unit, description=desc, unit=unit,
                quantity=10, family=family)


def observed(key, unit, day, rate, **extra):
    target = item(unit)
    target["item_family"] = target.pop("family")
    target.update(project_key=key, source="city_bidtab", market="municipal", owner="City",
                  bid_date=day, date_precision="precise", median_unit_price=rate,
                  q25_unit_price=rate)
    target.update(extra)
    return target


def history(n=30, units=("EA", "LF", "CY")):
    rows = [observed("seed.pdf", u, "2020-01-01", 100) for u in units]
    rows.append(observed("arrow.pdf", "WK", "2025-01-01", 40))
    for i in range(n):
        project = f"project-{i}.pdf::p1t0"
        # The same-day cohorts cannot see one another. Each denominator is the
        # original $100 rate. Repeated EA rows must not outweigh LF and CY.
        rates = {"EA": [550+i*10, 600+i*10, 650+i*10], "LF": [100+i*10], "CY": [200+i*10]}
        for u in units:
            for j, rate in enumerate(rates[u]):
                rows.append(observed(project, u, "2020-02-01", rate, row_id=f"{u}-{j}"))
    return rows


class MarketResidualTests(unittest.TestCase):
    def test_nested_medians_ranks_all_prior_and_existing_receipts(self):
        rows = history()
        # Ensure the normal EA group can also issue a target P50 in 2025.
        rows.append(observed("hydrant.pdf", "EA", "2025-01-01", 28))
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            quoted(folder, rows)
            baseline = UnitPricingExperiment(folder, "median", "safe_alias")
            candidate = MarketResidualExperiment(folder)
            ask = [item("WK"), item("EA")]
            control = baseline.estimate(ask, "2025-03-01")
            result = candidate.estimate(ask, "2025-03-01")
            old, new = control["lines"][0], result["lines"][0]
            self.assertEqual(result["lines"][1], control["lines"][1])
            self.assertEqual(result["headline"]["p50"], control["headline"]["p50"])
            self.assertEqual(old["references"], new["references"])
            self.assertIsNone(old["unit_price_p70"])
            self.assertEqual(new["unit_price_p50"], 40)
            # Source i has median(LF 1+.1i, CY 2+.1i, EA 6+.1i) = 2+.1i.
            self.assertEqual((new["calibration_scope"], new["calibration_n"],
                              new["calibration_unit_n"]), (POOL_SCOPE, 30, 3))
            self.assertEqual((new["p70_factor"], new["p80_factor"]), (4, 4.3))
            self.assertEqual((new["unit_price_p70"], new["unit_price_p80"]), (160, 172))
            self.assertEqual(result["headline"]["p70"], sum(l["amount_p70"] for l in result["lines"]))

    def test_within_unit_median_actual_zero_and_lower_bound(self):
        rows = history()
        for r in rows:
            if not r["project_key"].startswith("project-"):
                continue
            index = int(r["project_key"].split("-")[1].split(".")[0])
            # Make EA the middle unit. The three rates in its individual
            # positions cannot be collapsed with the LF and CY positions.
            rates = {"LF": 0, "CY": 990, "EA-0": 0, "EA-1": 200+10*index, "EA-2": 950}
            rate = rates[r["row_id"]] if r["unit"] == "EA" else rates[r["unit"]]
            r.update(median_unit_price=rate, q25_unit_price=0)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            quoted(folder, rows)
            line = MarketResidualExperiment(folder).estimate([item("WK")], "2025-03-01")["lines"][0]
            self.assertEqual((line["p70_factor"], line["p80_factor"]), (4, 4.3))
            for r in rows:
                if r["project_key"].startswith("project-"):
                    r.update(median_unit_price=0, q25_unit_price=0)
            quoted(folder, rows)
            line = MarketResidualExperiment(folder).estimate([item("WK")], "2025-03-01")["lines"][0]
            self.assertEqual((line["calibration_n"], line["calibration_unit_n"]), (30, 3))
            self.assertEqual((line["p70_factor"], line["p80_factor"]), (1, 1))

    def test_minimum_sources_or_distinct_units_and_target_source(self):
        for rows, count, units in ((history(29), 29, 3), (history(30, ("EA", "LF")), 30, 2)):
            # Another page of an existing contract cannot provide vote number thirty.
            rows.append(observed("project-0.pdf::p2t0", "EA", "2020-02-01", 800))
            with self.subTest(projects=count, distinct=units), TemporaryDirectory() as tmp:
                folder = Path(tmp)
                quoted(folder, rows)
                engine = MarketResidualExperiment(folder)
                line = engine.estimate([item("WK")], "2025-03-01")["lines"][0]
                self.assertIsNone(line["unit_price_p70"])
                self.assertIsNone(line["unit_price_p80"])
                attempt = line["market_residual_pool_attempt"]
                self.assertEqual((attempt["calibration_n"], attempt["calibration_unit_n"]), (count, units))
                # Exercise the pool's own exclusion guard for any page of this source.
                source = source_identity("municipal", "project-0.pdf::p9t0")
                self.assertEqual(engine._pool(date(2025, 3, 1), source)[2], count-1)
                with self.assertRaisesRegex(ValueError, "forecast must precede"):
                    engine.estimate([item("WK")], "2025-03-01", project_key="project-0.pdf::p7t0")

    def test_cutoff_excluded_prices_and_market_invariance(self):
        clean = history()
        hostile = [
            observed("lump", "EA", "2020-02-01", "unread", unit_raw="LS"),
            observed("no-cover", "EA", "2020-02-01", "unread", status="Not Covered"),
            observed("engineer", "EA", "2020-02-01", "unread", is_engineer_estimate="1"),
            observed("imprecise", "EA", "2020-02-01", "unread", date_precision="approx"),
            observed("same-day", "EA", "2025-03-01", 9000),
            observed("future", "EA", "2025-03-02", 20000),
        ]
        # The extra future-position anchors make the date guard observable even
        # after the residual state has advanced past the date under comparison.
        hostile.extend([observed("current-anchor", "EA", "2025-02-02", 100),
                        observed("tx-anchor", "LF", "2025-01-02", 10, market="txdot"),
                        observed("tx-huge", "LF", "2025-02-02", 90000, market="txdot"),
                        observed("tx-arrow", "WK", "2025-01-02", 33, market="txdot")])
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            quoted(folder, clean)
            expected = MarketResidualExperiment(folder).estimate([item("WK")], "2025-03-01")
            quoted(folder, clean+hostile)
            engine = MarketResidualExperiment(folder)
            future = engine.estimate([item("WK")], "2025-04-01")["lines"][0]
            self.assertEqual(future["calibration_n"], 32)
            actual = engine.estimate([item("WK")], "2025-03-01", project_key="same-day")
            self.assertEqual(expected, actual)
            tx = engine.estimate([item("WK")], "2025-03-01", market="txdot")["lines"][0]
            self.assertIsNone(tx["unit_price_p80"])
            self.assertEqual(tx["calibration_scope"], "insufficient_market_unit_history")
            self.assertNotIn("market_residual_pool_attempt", tx)

    def test_without_positive_p50_never_draws_from_market_pool(self):
        rows = history()
        rows.append(observed("zero", "WK", "2025-02-15", 0, description="Unrelated flagging service"))
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            quoted(folder, rows)
            engine = MarketResidualExperiment(folder)
            targets = [dict(item("WK"), description="Unrelated flagging service"),
                       dict(item("WK"), description="Galvanized bridge bearing"),
                       dict(item("WK"), quantity=0), dict(item("WK"), unit="LS"),
                       dict(item("WK"), status="Not Covered")]
            lines = engine.estimate(targets, "2025-03-01")["lines"]
            self.assertEqual([l["unit_price_p50"] for l in lines], [0, None, None, None, None])
            for line in lines:
                self.assertIsNone(line["unit_price_p80"])
                self.assertIsNone(line["calibration_scope"])
                self.assertNotIn("market_residual_pool_attempt", line)


if __name__ == "__main__":
    unittest.main()
