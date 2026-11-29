"""Exercise the strict-first wording search with independent, synthetic openings."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .test_unit_only_estimator import estimate, obs
from .test_unit_pricing_experiment import paragraph_row, quoted
from .unit_only_estimator import position
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_wording_fallback import physical_key, wording_key


SHORT = "36 RCP"
LONG = "36 reinforced concrete pipe"


def historical(name, day, price, description=LONG, **changes):
    row = obs(name, day, price, description, unit="LF", quantity=250, size_in=36,
              item_family="storm_pipe", q25_unit_price=price)
    return dict(row, **changes)


class UnitWordingFallbackTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def engines(self, rows):
        quoted(self.folder, rows)
        return (UnitPricingExperiment(self.folder, "median", mode) for mode in ("strict", "safe_alias"))

    def line(self, engine, text=SHORT, **changes):
        return estimate(engine, [paragraph_row(text, **changes)])["lines"][0]

    def test_strict_reference_wins_even_over_newer_alias_and_even_at_zero(self):
        for exact in (30, 0):
            with self.subTest(exact=exact):
                rows = [historical("strict", "2024-04-01", exact, SHORT),
                        historical("newer", "2025-03-01", 2500),
                        historical("newest", "2025-03-30", 3500)]
                strict, safe = self.engines(rows)
                before, after = self.line(strict), self.line(safe)
                self.assertEqual(before["unit_price_p50"], exact)
                self.assertEqual(after["unit_price_p50"], exact)
                self.assertEqual(after["references"], before["references"])
                self.assertEqual([(r["project_key"], r["matching"]) for r in after["references"]],
                                 [("job-strict", "strict")])

    def test_abbreviation_adds_a_labelled_price_only_after_strict_abstains(self):
        strict, safe = self.engines([historical("source", "2025-01-02", 75)])
        self.assertIsNone(self.line(strict)["unit_price_p50"])
        short = self.line(safe)
        self.assertEqual((short["unit_price_p50"], short["reference_projects"]), (75, 1))
        ref, = short["references"]
        self.assertEqual((ref["project_key"], ref["description"], ref["matching"]),
                         ("job-source", LONG, "exact_alias_fallback"))
        self.assertIsNone(short["unit_price_p70"])

    def test_changed_scopes_and_numeric_punctuation_never_add_a_fallback(self):
        pairs = [
            ("Furnish only 36 reinforced concrete pipe", "Furnish and install 36 RCP"),
            ("Salvage and reinstall 36 reinforced concrete pipe", "Provide new 36 RCP"),
            ("Remove 36 reinforced concrete pipe", "Install 36 RCP"),
            ("36 reinforced concrete pipe by open cut", "36 RCP by HDD"),
            ("36 reinforced concrete pipe, 1/2 bedding", "36 RCP, 1-2 bedding"),
            ("36 reinforced concrete pipe, 1.2 cover", "36 RCP, 12 cover"),
            ("36 reinforced concrete pipe, +2 grade", "36 RCP, -2 grade"),
            ("36 reinforced concrete pipe, 2 x 4 cradle", "36 RCP, 4 x 2 cradle"),
            ("36 reinforced concrete pipe class II", "36 RCP class III"),
            ("36 reinforced concrete pipe lined", "36 RCP unlined"),
            ("36 reinforced concrete pipe", "36 PVC"),
        ]
        for earlier, target in pairs:
            with self.subTest(earlier=earlier, target=target):
                self.assertNotEqual(wording_key(earlier), wording_key(target))
                strict, safe = self.engines([historical("source", "2025-02-01", 50, earlier)])
                original, result = self.line(strict, target), self.line(safe, target)
                # A fuzzy match already issued by strict must remain distinguishable.
                self.assertEqual(result["unit_price_p50"], original["unit_price_p50"])
                self.assertEqual(result["references"], original["references"])
                self.assertTrue(all(r["matching"] == "strict" for r in result["references"]))

    def test_metadata_and_original_payment_scale_still_guard_the_exact_alias(self):
        strict, safe = self.engines([historical("source", "2025-02-01", 50)])
        for change in ({"material": "steel"}, {"size_in": 48}, {"unit": "100 LF"},
                       {"unit": "EA"}, {"family": "water_pipe"}, {"quantity": 1001}):
            with self.subTest(change=change):
                self.assertIsNone(self.line(strict, **change)["unit_price_p50"])
                self.assertIsNone(self.line(safe, **change)["unit_price_p50"])
        source = historical("source", "2025-02-01", 50, size_bucket="30-36")
        target = paragraph_row(SHORT, size_bucket="42-48")
        self.assertNotEqual(physical_key(position(source, "municipal", date(2025, 2, 1), "a", None)),
                            physical_key(position(target, "municipal", date(2025, 4, 1), "b", None)))

    def test_short_labels_do_not_override_known_normalized_specification_conflicts(self):
        for earlier, target in [
            (LONG + " class III", SHORT + " class IV"),
            (LONG + " by open cut", SHORT + " by directional drilling"),
            ("Remove " + LONG, "Install " + SHORT),
            (LONG + " at 12 feet depth", SHORT + " at 20 feet depth"),
        ]:
            with self.subTest(earlier=earlier, target=target):
                strict, safe = self.engines([historical("source", "2025-02-01", 50, desc_norm=earlier)])
                self.assertIsNone(self.line(strict, desc_norm=target)["unit_price_p50"])
                self.assertIsNone(self.line(safe, desc_norm=target)["unit_price_p50"])

    def test_exclusions_cutoff_independent_sources_and_target_sibling(self):
        file = "external/example/tender.pdf"
        rows = [
            historical("first", "2025-03-01", 20, project_key=file+"::p1t0"),
            historical("sibling", "2025-03-01", 200, project_key=file+"::p2t0"),
            historical("other", "2025-03-10", 40),
            historical("late", "2025-04-02", 9000),
            historical("same-day", "2025-04-01", 9001),
            historical("expired", "2023-03-31", 9002),
            historical("imprecise", "2025-03-30", 9003, date_precision="approx"),
            historical("highway", "2025-03-30", 9004, market="txdot"),
            historical("allowance", "2025-03-30", "unread", unit="LS"),
            historical("unsupported", "2025-03-30", "unread", status="Not Covered"),
        ]
        strict, safe = self.engines(rows)
        self.assertIsNone(self.line(strict)["unit_price_p50"])
        result = self.line(safe)
        self.assertEqual(result["available_projects"], 2)
        self.assertEqual(result["unit_price_p50"], 30)
        self.assertEqual([r["project_key"] for r in result["references"]], ["job-other", file+"::p1t0"])
        for change in ({"unit": "LS"}, {"status": "Not Covered"}):
            self.assertIsNone(self.line(safe, **change)["unit_price_p50"])
        with self.assertRaisesRegex(ValueError, "forecast must precede"):
            estimate(safe, [paragraph_row(SHORT)], project_key=file+"::p3t0")
        sibling = position(paragraph_row(SHORT), "municipal", date(2025,4,1), file+"::p3t0", None)
        rate, references, _ = safe._reference(sibling, True)
        self.assertEqual((rate, [r["project_key"] for r in references]), (40, ["job-other"]))

    def test_percentiles_use_the_fallbacks_own_preopening_unit_predictions(self):
        rows = [historical("seed", "2025-01-02", 10)]
        rows += [historical(str(i), "2025-02-02", 30+10*i, SHORT) for i in range(10)]
        strict, safe = self.engines(rows)
        before, result = self.line(strict), self.line(safe)
        self.assertEqual(result["unit_price_p50"], before["unit_price_p50"])
        self.assertEqual(result["references"], before["references"])
        self.assertIsNone(before["unit_price_p70"])
        # Ten same-day openings can each use January's alias. Their own unit
        # residuals are 3 through 12. Nearest-rank factors are 9 and 10.
        self.assertEqual(result["calibration_n"], 10)
        self.assertEqual((result["p70_factor"], result["p80_factor"]), (9, 10))
        self.assertEqual(result["unit_price_p70"], result["unit_price_p50"]*9)


if __name__ == "__main__":
    unittest.main()
