"""Synthetic tests for the eligible estimator and its strict availability boundary."""
import csv
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import eligible_corpus as corpus, eligible_estimator as model

SPECS = [
    ("101", "12 inch sanitary sewer pipe", "sanitary_pipe", "LF", 100, 45),
    ("107", "Unclassified excavation", "excavation", "CY", 85, 35),
    ("113", "Fire hydrant assembly", "hydrant", "EA", 2, 750),
]
EXCLUDED = [
    ("121", "Mobilization", "mobilization", "LS", 1, 5700),
    ("141", "250 HP vertical turbine pump", "other", "EA", 1, 80000),
]


def opening(i):
    return (date(2021, 1, 1) + timedelta(days=i)).isoformat()


def schedule():
    return [dict(row_id="row-" + no, item_no=no, description=desc, family=fam,
                 unit=u, unit_raw=u, quantity=q, bid_scope="base")
            for no, desc, fam, u, q, _ in SPECS + EXCLUDED]


def synthetic_panel(folder, count=62, change_day=None, excluded_multiplier=1):
    rows = []
    for i in range(count):
        for b in range(3):
            for no, desc, fam, u, q, unit_price in SPECS + EXCLUDED:
                multiplier = (1 + .1*b) * (1 + .1*(i % 3))
                if (change_day is not None and i >= change_day):
                    multiplier *= 11
                if no in {"121", "141"}:
                    multiplier *= excluded_multiplier
                rows.append(dict(project_key=f"job-{i:02d}", bid_date=opening(i), date_precision="precise",
                    source_set="external", source="city_bidtab", bidder=f"Builder {b}", bidder_norm="",
                    owner="city", work_type="utility", item_no=no, description=desc, desc_norm=desc.lower(),
                    item_family=fam, size_bucket="", size_in="", unit=u, unit_raw=u, quantity=q,
                    bid_scope="base", item_key=fam + "|" + u, is_engineer_estimate=False,
                    unit_price=round(unit_price * multiplier, 4), is_low_bidder=False,
                    n_bidders=0, competition_class="", project_kind="", price_basis=""))
    path = folder / "raw.csv"
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    corpus.build(path, folder / "scoped")
    return folder / "scoped"


class EligibleEstimatorTests(unittest.TestCase):
    def test_cold_start_and_full_percentile_allocation(self):
        with TemporaryDirectory() as tmp:
            data_dir = synthetic_panel(Path(tmp))
            with patch.object(model.E, "Tables", side_effect=AssertionError("production data")), \
                 patch.object(model.E, "_read", side_effect=AssertionError("production data")):
                model_instance = model.EligibleEstimator(data_dir)
                cold = model_instance.estimate(schedule(), opening(1), 3)
                self.assertTrue(all(v is None for v in cold["headline"].values()))
                warm = model_instance.estimate(schedule(), opening(70), 3)
            self.assertIsNone(warm["hold_reason"], warm["hold_reason"])
            self.assertGreaterEqual(warm["calibration"]["prior_jobs"], model.E.FORWARD_MIN_PRIOR)
            self.assertEqual([r["row_id"] for r in warm["lines"]], [r["row_id"] for r in schedule()])
            self.assertEqual([r["status"] for r in warm["lines"]],
                             ["priced", "priced", "priced", "excluded_ls", "not_covered"])
            for q in model.LEVELS:
                for line in warm["lines"][3:]:
                    self.assertIsNone(line["unit_price_" + q])
                self.assertAlmostEqual(warm["headline"][q], sum(line["quantity"] * line["unit_price_" + q]
                    for line in warm["lines"][:3]), places=7)
            self.assertLessEqual(warm["headline"]["p50"], warm["headline"]["p70"])
            self.assertEqual(model_instance.estimate(schedule(), opening(1), 3), cold)
            with self.assertRaisesRegex(ValueError, "after its own"):
                model_instance.estimate(schedule(), opening(61), 3, project_key="job-58")

    def test_future_and_excluded_amounts_cannot_change_any_parameter(self):
        with TemporaryDirectory() as a, TemporaryDirectory() as b:
            original = model.EligibleEstimator(synthetic_panel(Path(a)))
            changed = model.EligibleEstimator(synthetic_panel(Path(b), change_day=57, excluded_multiplier=1e5))
            rows = schedule()
            altered = [dict(line, amount=900000, unit_price=373,
                            quoted_amount=120000, is_low_bidder=False) for line in rows]
            # Target date equals the first changed opening. Its own and future
            # source prices must not affect any outputs, including calibration.
            first = original.estimate(rows, opening(57), 3)
            self.assertIsNone(first["hold_reason"])
            self.assertEqual(first, changed.estimate(altered, opening(57), 3))
            self.assertEqual(original.inputs.index.at(opening(57)), changed.inputs.index.at(opening(57)))
            self.assertEqual(original.inputs.discount.at(opening(57)), changed.inputs.discount.at(opening(57)))
            self.assertEqual(original.rules.pools["municipal"].bg.at(opening(57)),
                             changed.rules.pools["municipal"].bg.at(opening(57)))
            self.assertEqual(original.inputs.shape.at(opening(57)).get(("excavation", "CY", "50-200")),
                             changed.inputs.shape.at(opening(57)).get(("excavation", "CY", "50-200")))

    def test_zero_missing_and_excluded_lines(self):
        with TemporaryDirectory() as tmp:
            estimator = model.EligibleEstimator(synthetic_panel(Path(tmp)))
            base = schedule()[:3]
            predict = lambda rows: estimator.estimate(rows, opening(70), 3)
            regular = predict(base)
            zero = dict(base[0], row_id="zero", quantity=0)
            with_zero = predict([zero] + base)
            self.assertEqual(with_zero["headline"], regular["headline"])
            self.assertEqual(with_zero["comparables"], regular["comparables"])
            line = with_zero["lines"][0]
            self.assertEqual(line["status"], "zero_quantity")
            self.assertEqual(line["market_amount"], 0)
            for q in model.LEVELS:
                self.assertIsNone(line["unit_price_" + q])
                self.assertEqual(line["amount_" + q], 0)
            only_zero = predict([zero])
            self.assertEqual(only_zero["headline"], dict.fromkeys(model.LEVELS, 0.0))
            self.assertEqual(only_zero["hold_reason"], "only_zero_quantity_lines")
            excluded = predict(schedule()[3:])
            self.assertEqual(excluded["hold_reason"], "no_eligible_lines")
            self.assertTrue(all(value is None for value in excluded["headline"].values()))
            for qty in ("", None, "unreadable", -1):
                with self.subTest(qty=qty):
                    missing = predict([dict(zero, quantity=qty)] + base)
                    self.assertEqual(missing["hold_reason"], "missing_or_invalid_quantity")
                    self.assertEqual(missing["lines"][0]["status"], "unpriced")
                    self.assertTrue(all(value is None for value in missing["headline"].values()))
            wrong_unit = predict([dict(zero, unit="SF", unit_raw="SY")] + base)
            self.assertEqual(wrong_unit["hold_reason"], "unit_conflict")
            self.assertTrue(all(value is None for value in wrong_unit["headline"].values()))
            uncertain = dict(zero, quantity=10, bid_scope="unknown")
            unresolved = predict([uncertain] + base)
            self.assertEqual(unresolved["hold_reason"], "unknown_bid_scope")
            self.assertTrue(all(v is None for v in unresolved["headline"].values()))
            for raw, normalized, reason in (("100 LF", "LF", "unknown_payment_unit"),
                                            ("200 LF", "LF", "unknown_payment_unit"),
                                            ("1000 GAL", "GAL", "unit_conflict")):
                invalid = predict([dict(zero, unit=normalized, unit_raw=raw, quantity=3)] + base)
                self.assertEqual(invalid["hold_reason"], reason)
                self.assertEqual(invalid["lines"][0]["status"], "unpriced")
                self.assertTrue(all(v is None for v in invalid["headline"].values()))
            self.assertEqual(corpus.exclusion_reason(dict(zero, unit="MG", unit_raw="1000 GAL")), "")
            aliases = [dict(base[0], unit="Feet", unit_raw="FT")] + base[1:]
            self.assertEqual(predict(aliases)["headline"], regular["headline"])

    def test_quantity_shapes_and_escalation_wait_for_their_input_dates(self):
        obs = {}
        for index in range(4):
            for identity in range(3):
                for band, multiplier in (("10-50", 1.0), ("200-1000", 0.6)):
                    obs[opening(index), "pipe", "LF", str(index), str(identity), band] = [
                        (identity + 1) * 10 * multiplier
                    ]
        shape = model.P.ShapeHistory(obs)
        key = ("pipe", "LF", "200-1000")
        self.assertIsNone(shape.at(opening(1)).get(key))
        params = shape.at(opening(2))
        ratio = params.get(key)["shape_multiplier"] / params.get(("pipe", "LF", "10-50"))["shape_multiplier"]
        self.assertAlmostEqual(ratio, .6)
        n = model.E.FORWARD_MIN_PAIRS
        marks = {(day, arm, str(i), year, year + str(i)): [float(100 * factor)]
                 for day, year, factor in (("2019-01-02", "2019", 1), ("2020-02-01", "2020", 1.1))
                 for arm in ("Municipal", "_default") for i in range(n)}
        index = model.P.Index(marks)
        self.assertEqual(index.at("2020-02-01"), {})
        self.assertAlmostEqual(index.at("2020-02-02")["Municipal"]["2020"], 110)

    def test_municipal_escalation_does_not_match_across_payment_units(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            n = model.E.FORWARD_MIN_PAIRS
            rows = []
            for year, unit, level in ((2019, "LF", 20), (2020, "CY", 400)):
                for bidder in range(3):
                    for idx in range(n):
                        desc = f"Pay position {idx}"
                        rows.append(dict(
                            project_key=str(year), bid_date=f"{year}-01-01", date_precision="precise",
                            source_set="external", source="city_bidtab", bidder=f"Builder {bidder}",
                            bidder_norm="", owner="city", work_type="", item_no=str(idx),
                            description=desc, desc_norm=desc.lower(), item_family="excavation",
                            size_bucket="", size_in="", unit=unit, unit_raw=unit, quantity=100,
                            item_key=f"city|city|{desc}", is_engineer_estimate=False,
                            unit_price=level * (bidder + 1), is_low_bidder=False,
                            n_bidders="", competition_class="", project_kind="", price_basis="",
                        ))
            with (folder / "rows.csv").open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=rows[0])
                writer.writeheader()
                writer.writerows(rows)
            corpus.build(folder / "rows.csv", folder / "scoped")
            indexes = model.P.ScopedInputs(folder / "scoped").index.at("2021-01-01")
            # Each key changed from feet to cubic yards. Comparing the prices
            # would manufacture a twentyfold price increase for every item.
            self.assertEqual(indexes["Municipal"]["2020"], 100)
            self.assertEqual(indexes["_default"]["2020"], 100)

    def test_guard_uses_eligible_prior_year_count_and_no_published_settings(self):
        def make_guard():
            cal = model.Calibration("municipal")
            cal.add_day("2019-01-01", [1.0] * 150)
            cal.add_day("2021-01-01", [1.0] * 50)
            cal.add_day("2021-04-01", [0.5])
            # Only the fifty observations from January are in the past year.
            expected = .2 - .8 / 50
            self.assertAlmostEqual(cal.at("2021-04-02")["alpha"], expected)
            self.assertEqual(cal.at("2021-04-01")["alpha"], .2)
            cal.add_day("2022-04-02", [0.02])
            self.assertAlmostEqual(cal.at("2022-04-03")["alpha"], expected - .8 / 40)
            cal.add_day("2022-05-01", [.001] * 200)
            self.assertEqual(cal.at("2022-05-02")["alpha"], 0)
            cal.add_day("2022-06-01", [2.0] * 1000)
            self.assertEqual(cal.at("2022-06-02")["alpha"], .2)
            return cal.ratios, cal.alpha
        expected = make_guard()
        with ExitStack() as stack:
            for name in ("GUARD_TARGET", "GUARD_GAMMA", "GUARD_ALPHA_MIN", "NOT_UNDER_FLOOR"):
                stack.enter_context(patch.object(model.E, name, None))
            stack.enter_context(patch.object(model.E, "_guard_step", side_effect=AssertionError("old guard")))
            self.assertEqual(make_guard(), expected)

    def test_uncertain_availability(self):
        known_by = model.P.known_by
        self.assertEqual(known_by("2024-02-01", "month"), "2024-02-29")
        self.assertEqual(known_by("2022-01-01", "approx"), "2022-12-31")
        self.assertEqual(known_by("2022-01-01", "unknown"), model.E.NEVER)


if __name__ == "__main__":
    unittest.main()
