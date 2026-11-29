"""Scope, original outcome, date isolation and end-to-end exclusion checks."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src import eligible_corpus
from src.eligible_evaluate import evaluate, predict_case, source_cell_error, summarize
from src.test_eligible_corpus import fixture_rows, write_panel


def example():
    items = [dict(row_id="1", item_no="1", description="Trench", unit="CY", quantity=10),
             dict(row_id="2", item_no="2", description="Mobilization", unit="LS", quantity=1)]
    quotes = {b:[dict(row_id=r["row_id"], quantity=r["quantity"], unit=r["unit"],
                      unit_price=v, extension=v*r["quantity"]) for r,v in zip(items, rates, strict=True)]
              for b,rates in {"Alpha":[5,1], "Bravo":[3,30]}.items()}
    return dict(cohort="development_replay", opening="2024-05-01", opening_evidence="original_verified",
                incumbent_evidence="prior_date_frozen", project_key="test", market="municipal", assumed_bidders=5,
                source_url="https://example.org/original",source_sha256="ab"*32, items=items,quotes=quotes,
                official_low_bidder="Alpha", base_bid_totals={"Alpha":51,"Bravo":60},
                incumbent={"lines":[dict(row_id="1",unit="CY",quantity=10,market_amount=60,status="priced"),
                                    dict(row_id="2",unit="LS",quantity=1,market_amount=40,status="priced")],
                           "headline":{"p50":100, "p70":110, "p80":120}})


class Fake:
    def estimate(self, items, **k):
        assert not any("winner_unit_price" in r or "unit_price" in r for r in items)
        return dict(lines=[dict(r, status="priced" if r["row_id"] == "1" else "excluded_ls",
                               market_unit=5 if r["row_id"]=="1" else None,
                               **{"unit_price_"+q: v if r["row_id"]=="1" else None
                                  for q,v in [("p50",5),("p70",6),("p80",7)]}) for r in items],
                    headline=dict(p50=50,p70=60,p80=70))


def evaluate_example(case):
    return evaluate(case, predict_case(case, Fake()))


class TestEvaluation(unittest.TestCase):
    def test_verified_original_cell_accepts_only_same_payment_scale(self):
        item = dict(unit_raw="Ea.", quantity=3)
        quote = dict(unit="EA", quantity=3, unit_price=2, extension=6)
        self.assertIsNone(source_cell_error(item, quote))
        self.assertEqual(source_cell_error(item, dict(quote, unit="LF.")), "original_unit_missing_or_differs")
        self.assertEqual(source_cell_error(item, dict(quote, unit="100 EA")), "original_unit_missing_or_differs")
        self.assertEqual(source_cell_error(item, dict(quote, quantity=1)), "original_quantity_missing_or_differs")

    def test_official_bidder_controls_even_if_scoped_ranking_changes(self):
        c = example()
        out = evaluate_example(c)
        self.assertEqual(out["status"],"paired",out["reasons"])
        self.assertEqual(out["official_eligible_subtotal"],50)
        self.assertEqual(list(out["eligible_basket_subtotals"].items()),[("Bravo",30),("Alpha",50)])
        self.assertAlmostEqual(out["predictions"]["incumbent"]["p80"],72)
        metrics = summarize([out])
        self.assertEqual(metrics["eligible_paired_rows"],1)
        self.assertEqual(metrics["candidate"]["project"]["p80"]["not_under_rate"],1)
        self.assertEqual(metrics["candidate"]["unit"]["p50"]["median_absolute_error"],0)
        self.assertAlmostEqual(metrics["incumbent"]["unit"]["p50"]["median_absolute_error"],0.2)

    def test_incomplete_evidence_stays_held(self):
        for field,value in (("unit_price",None),("unit","LS"),("quantity",12),("extension",0)):
            c=example()
            c["quotes"]["Alpha"][0][field]=value
            result=evaluate_example(c)
            self.assertEqual(result["status"],"held", field)
            self.assertEqual(summarize([result])["eligible_paired_rows"],0)
        c=example()
        c["incumbent"]["lines"][0]["quantity"]=3
        self.assertIn("incumbent_quantity_missing_or_differs",evaluate_example(c)["reasons"])
        c=example()
        c["incumbent"]["headline"]["p70"]=None
        result=evaluate_example(c)
        self.assertIn("incumbent_percentile_unavailable",result["reasons"])

    def test_pricing_keeps_estimate_time_coverage_and_drops_outcome_fields(self):
        class Capture:
            def estimate(self, items, **options):
                return items[0]
        for fields in ({"covered": False}, {"is_uncovered": True}, {"uncovered": True},
                       {"pricing_status": "Not Covered"}, {"coverage_status": "Not Covered"},
                       {"family": "other", "pricing_mode": "engineer", "family_src": "user"}):
            case = example()
            case["items"][0].update(fields, winner_unit_price=10**9, engineer_amount=1, unit_price=25)
            received = predict_case(case, Capture())
            self.assertEqual(eligible_corpus.exclusion_reason(received), "outside_model")
            self.assertTrue(all(received[k] == v for k, v in fields.items()))
            self.assertTrue({"winner_unit_price", "engineer_amount", "unit_price"}.isdisjoint(received))

    def test_suspected_converted_lump_sum_requires_original_payment_evidence(self):
        class Capture:
            def estimate(self, items, **options):
                return items[0]
        c=example()
        c["items"][0].update(description="Excavation (Roadway) (550 CY)", quantity=550,
                             source="city_bidtab", winner_unit="LS")
        sent = predict_case(c,Capture())
        self.assertEqual(sent["project_key"],c["project_key"])
        self.assertNotIn("winner_unit",sent)
        self.assertEqual(eligible_corpus.exclusion_reason(sent),"ambiguous_original_payment_unit")
        out=evaluate_example(c)
        self.assertEqual(out["status"],"held")
        self.assertIn("ambiguous_original_payment_unit",out["reasons"])
        for proof, expected in (({"printed_unit":"CY"},""),({"original_unit":"LS"},"lump_sum"),
                                ({"unit_note":"ls_quantity_in_description"},"lump_sum"),
                                ({"qty_source":"ls_description"},"lump_sum")):
            c["items"][0].update(proof)
            self.assertEqual(eligible_corpus.exclusion_reason(predict_case(c,Capture())),expected)
            for field in proof:
                del c["items"][0][field]

    def test_verified_zero_quantity_has_zero_extension_and_no_unit_error(self):
        c = example()
        target = dict(row_id="3", item_no="3", description="Extra excavation", unit="CY", quantity=0)
        c["items"].append(target)
        for col in c["quotes"].values():
            col.append(dict(row_id="3", quantity=0, unit="CY", unit_price=None, extension=0))
        c["incumbent"]["lines"].append(dict(row_id="3", quantity=0, unit="CY", market_amount=0,
                                             status="unpriced"))
        forecasts = predict_case(c,Fake())
        forecasts["lines"][-1].update(status="zero_quantity",market_amount=0)
        out = evaluate(c,forecasts)
        self.assertEqual(out["status"],"paired",out["reasons"])
        stats=summarize([out])
        self.assertEqual(stats["eligible_paired_rows"],2)
        self.assertEqual(stats["zero_quantity_rows_omitted_from_unit_accuracy"],1)
        self.assertEqual(stats["candidate"]["unit"]["p50"]["n"],1)
        self.assertEqual(out["official_eligible_subtotal"],50)
        c["quotes"]["Alpha"][-1]["quantity"]=None
        self.assertIn("original_quantity_missing_or_differs",evaluate(c,forecasts)["reasons"])

    def test_unconfirmed_base_section_holds_the_entire_comparison(self):
        c = example()
        c["items"][0]["bid_scope"] = "not verified"
        out = evaluate_example(c)
        self.assertEqual(out["status"], "held")
        self.assertIn("unknown_bid_scope", out["reasons"])
        self.assertEqual(out["unresolved_base_positions"], ["1"])
        self.assertEqual(summarize([out])["eligible_paired_rows"], 0)

    def test_original_base_totals_do_not_include_confirmed_alternates(self):
        case = example()
        case["items"].append(dict(row_id="3", item_no="3", description="Alternate mobilization", unit="LS",
                                  quantity=1, bid_scope="alternate"))
        case["incumbent"]["lines"].append(dict(row_id="3", quantity=1, unit="LS", status="priced",
                                               market_amount=20))
        case["quotes"]["Alpha"].append(dict(row_id="3", quantity=1, unit="LS", unit_price=2000,
                                             extension=2000))
        forecasts = predict_case(case,Fake())
        forecasts["lines"][-1].update(status="not_covered")
        out = evaluate(case,forecasts)
        self.assertEqual(out["status"], "paired", out["reasons"])
        self.assertEqual(out["full_original_low"], 51)
        self.assertEqual(out["official_eligible_subtotal"], 50)
        self.assertEqual(out["basket_bidder_columns_held"], [])

    def test_new_basket_scope_cannot_make_a_bad_original_low_valid(self):
        c=example()
        c["official_low_bidder"]="Bravo"
        self.assertIn("unconfirmed_original_base_low_bidder",evaluate_example(c)["reasons"])

    def test_nonwinner_missing_cells_omitted_from_secondary_ranking(self):
        c=example()
        c["quotes"]["Bravo"].pop(0)
        out=evaluate_example(c)
        self.assertEqual(out["status"],"paired")
        self.assertEqual(out["basket_bidder_columns_held"],["Bravo"])


def panel_example():
    # Three eligible pay positions and three bidders per letting. More than 40
    # different openings are needed for an observable non-null percentile guard.
    base = fixture_rows()
    more = [dict(r,item_no="6", description="Earth excavation", desc_norm="earth excavation",
                 item_family="excavation",quantity=15) for r in base if r["item_no"]=="1"]
    rows = []
    for i in range(54):
        for row in base+more:
            rows.append(dict(row, project_key="public-"+str(i),
                             bid_date=(date(2021,1,1)+timedelta(days=7*i)).isoformat(),
                             owner="Test City",work_type="utility",material="",size_in="",size_bucket="",
                             item_key=row["desc_norm"]+"|"+row["unit"], unit_price=row["unit_price"]*(1+i/200)))
    return rows


class TestExcludedDataIsolation(unittest.TestCase):
    def test_parameters_and_outputs_after_amplification_and_deletion(self):
        from src.eligible_estimator import EligibleEstimator
        original = panel_example()
        before = "2022-04-01"
        target = [dict(r,row_id=r["item_no"]) for r in original if r["project_key"]=="public-0" and r["bidder"]=="Builder A"]
        changed = [dict(r,unit_price=10**12,quantity=10**8) if r["item_no"] in ("3","4")
                   else r for r in original]
        removed = [r for r in original if r["item_no"] not in ("3","4")]
        targets = [target, [dict(r, unit_price=10**12, quantity=10**8)
                            if r["item_no"] in ("3","4") else r for r in target],
                   [r for r in target if r["item_no"] not in ("3","4")]]
        with TemporaryDirectory() as scratch:
            fingerprints, receipts = [], []
            for i,rows in enumerate((original,changed,removed)):
                root = Path(scratch)/str(i)
                root.mkdir()
                write_panel(rows,root/"panel.csv")
                eligible_corpus.build(root/"panel.csv",root/"filtered")
                files = [root/"filtered"/p for p in ("master_panel.csv","eligible_bids.csv")]
                fingerprints.append(tuple(p.read_bytes() for p in files))
                outcome = EligibleEstimator(root/"filtered").estimate(targets[i],bid_date=before)
                for r in outcome["lines"]:
                    if r["status"] in ("excluded_ls","not_covered"):
                        self.assertTrue(all(r[k] is None for k in
                                        ("market_unit","unit_price_p50","unit_price_p70","unit_price_p80")))
                outcome["lines"] = [r for r in outcome["lines"] if r["status"]=="priced"]
                self.assertEqual(len(outcome["lines"]),3)
                for q in ("p50","p70","p80"):
                    self.assertGreater(outcome["headline"][q],0)
                    self.assertTrue(all(r["unit_price_"+q] > 0 for r in outcome["lines"]))
                self.assertGreaterEqual(outcome["calibration"]["prior_jobs"],40)
                receipts.append(outcome)
            # Only the two byte-identical files enter the estimator; also compare
            # all observable calibrated parameters, comparable choices, and rates.
            self.assertEqual(fingerprints[0],fingerprints[1])
            self.assertEqual(fingerprints[0],fingerprints[2])
            self.assertEqual(receipts[0],receipts[1])
            self.assertEqual(receipts[0],receipts[2])

    def test_order_future_prices_and_positive_control(self):
        from src.eligible_estimator import EligibleEstimator
        history = panel_example()
        target = [dict(r,row_id=r["item_no"]) for r in history
                  if r["project_key"] == "public-0" and r["bidder"] == "Builder A"]
        day = "2021-12-20"
        future = [dict(r,unit_price=r["unit_price"]*1000) if r["bid_date"] >= day else r for r in history]
        earlier = [dict(r,unit_price=r["unit_price"]*10) if eligible_corpus.eligible_item(r)
                   and r["bid_date"] < day else r for r in history]
        with TemporaryDirectory() as scratch:
            outcomes=[]
            for i,rows in enumerate((history,list(reversed(future)),earlier)):
                root=Path(scratch)/str(i)
                root.mkdir()
                write_panel(rows,root/"panel.csv")
                eligible_corpus.build(root/"panel.csv", root/"filtered")
                outcomes.append(EligibleEstimator(root/"filtered").estimate(target,bid_date=day))
        self.assertGreater(outcomes[0]["headline"]["p50"],0)
        self.assertEqual(outcomes[0],outcomes[1])
        self.assertGreater(outcomes[2]["headline"]["p50"],5*outcomes[0]["headline"]["p50"])
        self.assertGreater(outcomes[2]["lines"][0]["unit_price_p50"],
                           5*outcomes[0]["lines"][0]["unit_price_p50"])


if __name__ == "__main__":
    unittest.main()
