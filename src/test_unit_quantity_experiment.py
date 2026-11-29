import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .test_unit_only_estimator import obs
from .unit_quantity_experiment import UnitQuantityExperiment


class QuantityAdjustmentTest(unittest.TestCase):
    def build(self, root, rows):
        with (root / "unit_quote_observations.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=[*rows[0], "q25_unit_price"])
            writer.writeheader()
            writer.writerows(dict(r, q25_unit_price=r["median_unit_price"]) for r in rows)
        return UnitQuantityExperiment(root)

    def test_known_slope_uses_only_prior_projects_and_separate_units(self):
        rows = [obs(i, f"2025-01-{i:02}", 100 / qty, quantity=qty)
                for i, qty in enumerate([1, 2, 4, 8, 16, 32], 1)]
        rows += [obs(7, "2025-02-01", 1e6, quantity=8),
                 obs(8, "2025-01-22", 1e6, quantity=300, unit="LF")]
        target = dict(row_id="t", family="hydrant", description="Fire hydrant assembly", unit="EA", quantity=8)
        with TemporaryDirectory() as temp:
            engine = self.build(Path(temp), rows)
            line = engine.estimate([target], "2025-02-01")["lines"][0]
            self.assertEqual(len(line["references"]), 3)
            for ref in line["references"]:
                self.assertEqual(ref["quantity_projects"], 6)
                self.assertAlmostEqual(ref["quantity_slope"], -.5)
                self.assertAlmostEqual(ref["quantity_factor"], (8 / ref["quantity"]) ** -.5)
            self.assertAlmostEqual(line["unit_price_p50"], (100 / 16) * (8 / 16) ** -.5)
            early = engine.estimate([target], "2025-01-06")["lines"][0]
            self.assertTrue(all(ref["quantity_factor"] == 1 for ref in early["references"]))

    def test_repeated_bidders_or_positions_do_not_inflate_project_count(self):
        rows = [obs(1, "2025-01-01", 100 / i, quantity=i, row_id=str(i)) for i in range(1, 11)]
        with TemporaryDirectory() as temp:
            engine = self.build(Path(temp), rows)
            target = dict(family="hydrant", unit="EA", description="Fire hydrant assembly", quantity=5)
            ref, = engine.estimate([target], "2025-01-02")["lines"][0]["references"]
            self.assertEqual((ref["quantity_projects"], ref["quantity_factor"]), (1, 1))
