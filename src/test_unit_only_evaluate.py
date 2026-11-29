"""Ensure unit diagnostics respect the observed physical row and percentile."""
import unittest

from src.eligible_evaluate import evaluate, predict_case
from src.test_eligible_evaluate import example, Fake
from src.unit_only_evaluate import bind_unit_evidence, independent_percentiles


class TestUnitOnlyDiagnostics(unittest.TestCase):
    def test_invoice_allowance_excluded_from_actual_and_prediction(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from src.test_unit_only_estimator import obs, write_records

        case = example()
        case["items"][0]["family"] = "excavation"
        case["items"][1].update(description="Water service repair allowance against invoices",
                                unit="ALLOW", unit_raw="AL")
        for column in case["quotes"].values():
            column[1]["unit"] = "AL"
        case["incumbent"]["lines"][1].update(unit="ALLOW", unit_raw="AL")
        history = obs(1, "2024-03-01", 5, description="Trench", item_family="excavation",
                      unit="CY", quantity=10)
        with TemporaryDirectory() as work:
            forecast = predict_case(case, write_records(Path(work), [history]))
        allowance = forecast["lines"][1]
        self.assertEqual(allowance["scope_reason"], "specified_allowance")
        self.assertEqual(allowance["references"], [])
        for label in ("p50", "p70", "p80"):
            self.assertIsNone(allowance["unit_price_" + label])
        self.assertEqual(forecast["headline"]["p50"], 50)
        result = evaluate(case, forecast)
        bind_unit_evidence(case, result, forecast)
        self.assertEqual((result["full_original_low"], result["official_eligible_subtotal"]), (51, 50))
        self.assertEqual(independent_percentiles([result])["p50"]["all_available_projects_by_arm"]["candidate"]["n"], 1)

    def test_each_percentile_uses_its_own_pairs(self):
        case = example()
        forecast = predict_case(case, Fake())
        forecast["lines"][0]["unit_price_p70"] = None
        forecast["headline"]["p70"] = None
        result = evaluate(case, forecast)
        self.assertEqual(result["status"], "held")
        metrics = independent_percentiles([result])
        for q in ("p50", "p80"):
            self.assertEqual(metrics[q]["paired_units"], 1)
            self.assertEqual(metrics[q]["same_projects"]["candidate"]["n"], 1)
        self.assertEqual(metrics["p70"]["unit_scope"]["comparable_original_units"], 1)
        self.assertEqual(metrics["p70"]["all_available_units_by_arm"]["incumbent"]["n"], 1)
        self.assertEqual(metrics["p70"]["paired_units"], 0)
        self.assertEqual(metrics["p70"]["units_missing_rates_by_arm"], {"candidate": 1})
        self.assertEqual(metrics["p70"]["same_projects"]["incumbent"]["n"], 0)

    def test_available_unit_denominator_does_not_shrink_with_model_coverage(self):
        case=example()
        forecast=predict_case(case,Fake())
        row=forecast["lines"][0]
        row.update(status="not_covered",market_unit=None)
        for q in ("p50","p70","p80"):
            row["unit_price_"+q]=None
            forecast["headline"][q]=None
        result=evaluate(case,forecast)
        bind_unit_evidence(case,result,forecast)
        for metrics in independent_percentiles([result]).values():
            self.assertEqual(metrics["unit_scope"]["comparable_original_units"],1)
            self.assertEqual(metrics["all_available_units_by_arm"]["incumbent"]["n"],1)
            self.assertEqual(metrics["paired_units"],0)
            self.assertEqual(metrics["all_available_projects_by_arm"]["incumbent"]["n"], 1)
            self.assertEqual(metrics["all_available_projects_by_arm"]["candidate"]["n"], 0)
        self.assertEqual(result["official_eligible_subtotal"], 50)

    def test_unresolved_printed_payment_cannot_be_removed_from_project_comparison(self):
        case = example()
        case["items"][0]["unit_raw"] = "?"
        forecast = predict_case(case, Fake())
        result = evaluate(case, forecast)
        bind_unit_evidence(case, result, forecast)
        self.assertIsNone(result["official_eligible_subtotal"])
        for metrics in independent_percentiles([result]).values():
            self.assertEqual(metrics["unit_scope"]["unverified_geometry_or_winning_cell"], 1)
            self.assertEqual(metrics["all_available_projects_by_arm"]["incumbent"]["n"], 0)
            self.assertEqual(metrics["all_available_projects_by_arm"]["candidate"]["n"], 0)

    def test_bad_winner_unit_can_never_enter_a_unit_metric(self):
        case = example()
        case["quotes"]["Alpha"][0]["unit"] = "SF"
        result = evaluate(case, predict_case(case, Fake()))
        for values in independent_percentiles([result]).values():
            self.assertEqual(values["paired_units"], 0)
            self.assertEqual(values["unit_scope"]["unverified_geometry_or_winning_cell"], 1)
            self.assertEqual(values["all_available_projects_by_arm"]["candidate"]["n"], 0)


class TestUnitPricingIndependentOfOtherWork(unittest.TestCase):
    def test_reference_and_coefficients_do_not_change_with_other_work_or_ranking(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from src.test_eligible_corpus import write_panel
        from src.test_eligible_evaluate import panel_example
        from src.unit_observations import build
        from src.unit_only_estimator import UnitOnlyEstimator

        observations = panel_example()
        changed = []
        for row in observations:
            r = dict(row)
            if r["item_no"] not in ("2", "5"):
                # Preserve the zero-quantity spare; turning it into real hydrant work changes the subject.
                # Same set of source lettings, radically different project sizes and winner rankings.
                r.update(quantity=100_000, unit_price=1 if r["bidder"]=="Builder C" else 90_000)
            r.update(is_low_bidder=r["bidder"]=="Builder C", n_bidders=99)
            changed.append(r)
        positive = [dict(r,unit_price=4*r["unit_price"]) if r["item_no"]=="2" else r
                    for r in observations]
        target = dict(row_id="hydrant", item_no="2", description="Fire hydrant assembly",
                      family="hydrant", unit="EA", unit_raw="EA", quantity=1)
        other = dict(row_id="earthwork", item_no="1", description="Earth excavation",
                     family="excavation", unit="CY", quantity=1_000_000, unit_price=999_999)
        with TemporaryDirectory() as work:
            examples=[]
            for i, rows in enumerate((observations, changed, positive)):
                folder=Path(work)/str(i)
                folder.mkdir()
                write_panel(rows,folder/"panel.csv")
                build(folder/"panel.csv",folder/"observations")
                engine=UnitOnlyEstimator(folder/"observations")
                common=dict(bid_date="2022-04-01", market="municipal", project_key="new-city-job")
                first=engine.estimate([target], n_bidders=2, **common)["lines"][0]
                mixed=engine.estimate([other,dict(target,project_total=999_999_999,
                                                  engineer_amount=666_666)], n_bidders=99, **common)
                self.assertEqual(first,mixed["lines"][1])
                self.assertTrue(all(first["unit_price_"+q]>0 for q in ("p50","p70","p80")))
                examples.append(first)
        self.assertEqual(examples[0],examples[1])
        self.assertGreater(examples[2]["unit_price_p50"],3*examples[0]["unit_price_p50"])
