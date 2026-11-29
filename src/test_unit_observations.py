import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import public_holdout, unit_observations as observations
from .test_eligible_corpus import fixture_rows, write_panel


class UnitObservationsTest(unittest.TestCase):
    def test_quartile_uses_one_vote_per_contractor_on_this_position(self):
        first, *rest = fixture_rows()
        for prices, expected in (([0], "0"), ([0, 20], "5"), ([4, 6, 14], "5"),
                                  ([4, 8, 14, 19], "7"), ([0, 3, 14, 17, 25], "3")):
            with self.subTest(prices=prices), TemporaryDirectory() as tmp:
                directory = Path(tmp)
                rows = [dict(first, bidder=f"Builder {i}", unit_price=p)
                        for i, p in enumerate(prices)]
                excluded = dict(first, item_no="excluded", unit="LS", unit_raw="LS", unit_price=999999)
                write_panel(rows + [dict(rows[0]), excluded], directory / "input.csv")
                observations.build(directory / "input.csv", directory / "out", with_quartile=True)
                with (directory / "out" / "unit_quote_observations.csv").open() as f:
                    quote, = csv.DictReader(f)
                self.assertEqual(quote["q25_unit_price"], expected)
                self.assertEqual(int(quote["n_bidders"]), len(prices))

    def run_case(self, rows):
        with TemporaryDirectory() as temp:
            folder=Path(temp)
            write_panel(rows,folder/"input.csv")
            report=observations.build(folder/"input.csv",folder/"out")
            with (folder/"out"/"unit_observations.csv").open() as f:
                values={r["row_id"]:r for r in csv.DictReader(f)}
            self.assertEqual(report,json.loads((folder/"out"/"quality.json").read_text()))
        return values,report

    def test_other_line_can_reverse_low_bid_without_moving_this_rate(self):
        rows=fixture_rows()
        units,_=self.run_case(rows)
        self.assertEqual(set(units),{"1","2"})
        self.assertEqual(units["1"]["median_unit_price"],"5")
        self.assertEqual(units["2"]["median_unit_price"],"24")
        # Eligible totals A/B/C originally 60, 74, 90. Raising A and B's
        # independent hydrant quote now makes C lowest. The CY sample is identical.
        for r in rows:
            if r["item_no"]=="2" and r["bidder"]!="Builder C":
                r["unit_price"]=900
            if r["item_no"] in {"3","4","5"}:
                r["unit_price"]="no value"
            r.update(is_low_bidder="legacy rank changed",n_bidders=876543,
                     competition_class="unusable legacy feature",award_basis="changed")
        changed,_=self.run_case(list(reversed(rows)))
        self.assertEqual(units["1"],changed["1"])
        self.assertEqual(changed["2"]["median_unit_price"],"900")

    def test_missing_other_positions_or_rank_ties_do_not_select_bidders(self):
        rows=fixture_rows()
        for r in rows:
            if r["item_no"]=="1":
                r["unit_price"]=1
            if r["item_no"]=="2":
                r["unit_price"]=""
        extra=[r for r in rows if not(r["bidder"]=="Builder B" and r["item_no"]=="2")]
        units,q=self.run_case(extra)
        self.assertEqual(units["1"]["n_bidders"],"3")
        self.assertEqual(units["1"]["median_unit_price"],"1")
        self.assertNotIn("2",units)

    def test_duplicate_treatments_only_affect_the_same_position(self):
        rows=fixture_rows()
        units,_=self.run_case(rows+[dict(rows[0])])
        self.assertEqual(units["1"]["n_bidders"],"3")
        conflicting,quality=self.run_case(rows+[dict(rows[0],unit_price=810)])
        self.assertNotIn("1",conflicting)
        self.assertEqual(conflicting["2"],units["2"])
        self.assertIn("ambiguous_repeated_contractor_quote",quality["position_hold_reasons"])
        rows[0]["quantity"]=1000
        mismatched,q=self.run_case(rows)
        self.assertNotIn("1",mismatched)
        self.assertEqual(q["position_hold_reasons"]["conflicting_item_identity"],1)

    def test_real_zero_votes_and_skip_unknown_origin_and_quantities(self):
        rows=fixture_rows()
        for r in rows:
            if r["item_no"]=="1":
                r["unit_price"]=0
            if r["item_no"]=="2":
                r["item_family"]="other"
        units,q=self.run_case(rows)
        self.assertEqual(units["1"]["median_unit_price"],"0")
        self.assertNotIn("2",units)
        self.assertIn("unconfirmed_construction_item",q["position_hold_reasons"])
        self.assertNotIn("5",units)

    def test_unpriced_contractor_does_not_create_a_zero_vote(self):
        rows=fixture_rows()
        rows[0]["unit_price"]=""
        units,_=self.run_case(rows)
        self.assertEqual(units["1"]["median_unit_price"],"5.5")
        self.assertEqual(units["1"]["n_bidders"],"2")

    def test_sealed_sources_cannot_supply_a_quote_or_move_a_median(self):
        allowed = fixture_rows()
        source = "external/fictional/tender.pdf"
        # Even an incorrectly tagged second worksheet in the same sealed
        # document must not enter. The visibly marked row shares a training
        # position to verify that it cannot move that position's own median.
        sealed = [
            dict(allowed[0], source_set="public_test", bidder="Extra builder", unit_price=91000),
            dict(allowed[0], project_key=source + "::tab1", item_no="101", unit_price=92000),
            dict(allowed[0], project_key=source + "::tab1", item_no="102", unit_price=93000),
            dict(allowed[0], project_key=source + "::tab2", item_no="201", unit_price=94000),
        ]
        with patch.object(public_holdout, "holdout_files", return_value={source}):
            baseline, _ = self.run_case(allowed)
            with patch.object(public_holdout, "is_holdout", wraps=public_holdout.is_holdout) as check:
                units, report = self.run_case(allowed + sealed)
        self.assertEqual(units, baseline)
        self.assertEqual(units["1"]["median_unit_price"], "5")
        self.assertEqual(units["1"]["n_bidders"], "3")
        self.assertEqual(report["skipped_source_rows"]["registered_holdout_source"], 3)
        self.assertEqual(check.call_count, 3)  # One training key and two sealed sheet keys.

    def test_disputed_section_holds_just_that_item(self):
        rows=fixture_rows()
        rows[0]["bid_scope"]="unclear"
        units,report=self.run_case(rows)
        self.assertEqual(set(units),{"2"})
        self.assertEqual(report["position_hold_reasons"]["unknown_bid_scope"],1)

if __name__ == "__main__":
    unittest.main()
