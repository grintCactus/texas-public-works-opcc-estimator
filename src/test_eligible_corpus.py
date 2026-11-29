"""Regression checks for a price-independent physical work basket."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

if __package__:
    from . import eligible_corpus as corpus
else:
    import eligible_corpus as corpus


def fixture_rows():
    rows = []
    specs = [
        ("1", "Pipe trench", "borrow_backfill", "CY", 10, [4, 5, 6]),
        ("2", "Fire hydrant assembly", "hydrant", "EA", 1, [20, 24, 30]),
        ("3", "Mobilization", "mobilization", "LS", 1, [900, 3, 999]),
        ("4", "Furnish 250 hp vertical turbine pumps", "other", "EA", 1, [4, 1, 900]),
        ("5", "Spare hydrant", "hydrant", "EA", 0, [42, 20, 10]),
    ]
    for index, bidder in enumerate(["Builder A", "Builder B", "Builder C"]):
        for no, desc, family, unit, qty, quotes in specs:
            rows.append(dict(source="city_bidtab",source_set="external",project_key="tx-county-job",
                             bid_date="2024-02-01",date_precision="precise",item_no=no,
                             description=desc,desc_norm=desc.lower(),item_family=family,
                             bidder=bidder,unit=unit,unit_raw=unit,quantity=qty,unit_price=quotes[index],
                             is_engineer_estimate=False,is_low_bidder=index==1,
                             competition_class="sole",n_bidders=50,project_kind="non_construction",
                             bidder_norm="wrong",bid_scope="base",award_basis="old",price_basis="old"))
    return rows


def write_panel(rows, path):
    with path.open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


class TestEligible(unittest.TestCase):
    def test_printed_al_requires_explicit_allowance_evidence_before_exclusion(self):
        row = dict(description="Irrigation repair allowance against invoices",
                   unit="ALLOW", unit_raw="AL", quantity=1)
        for price in (None, 0, 10000, 43210):
            self.assertEqual(corpus.exclusion_reason(dict(row, unit_price=price)), "specified_allowance")
        self.assertEqual(corpus.exclusion_reason(dict(row, description="Irrigation repair")),
                         "unknown_payment_unit")
        self.assertEqual(corpus.exclusion_reason(dict(row, unit="EA")), "unknown_payment_unit")
        self.assertEqual(corpus.exclusion_reason(dict(row, printed_unit="LF")), "unit_conflict")

    def test_printed_unit_abbreviations_preserve_payment_scale_and_scope(self):
        for printed in ("Ea.", "Sta.", "Ac.", "Mo.", "Lf."):
            with self.subTest(printed=printed):
                item = dict(description="Construction work", unit=printed,
                            unit_raw=printed, quantity=3)
                self.assertEqual(corpus._canonical_unit(printed), printed[:-1].upper())
                self.assertTrue(corpus.eligible_item(item))
        item = dict(description="Construction work", unit="Ea.", quantity=3)
        self.assertEqual(corpus.exclusion_reason(dict(item, unit_raw="LF.")), "unit_conflict")
        for raw in ("100 LF.", "EA/LF.", "EA..", "XYZ."):
            self.assertEqual(corpus.exclusion_reason(dict(item, unit_raw=raw)), "unknown_payment_unit")
        self.assertEqual(corpus.exclusion_reason(dict(item, unit_raw="L.S.")), "lump_sum")
        equipment = dict(item, description="Furnish 250 hp vertical turbine pumps", family="pipe")
        self.assertEqual(corpus.exclusion_reason(equipment), "outside_model")

    def build(self, rows, base):
        panel = base / "input.csv"
        write_panel(rows,panel)
        return corpus.build(panel,base / "out")

    def test_excluded_quote_metamorphism_and_scoped_winner(self):
        with TemporaryDirectory() as a, TemporaryDirectory() as b:
            a,b=Path(a),Path(b)
            rows=fixture_rows()
            first=self.build(rows,a)
            self.assertEqual(first["accepted_rows"],9)
            self.assertEqual(first["retained_zero_quantity_rows"],3)
            with (a/"out"/"master_panel.csv").open(encoding="utf-8-sig") as f:
                self.assertEqual([r["unit_price"] for r in csv.DictReader(f) if r["item_no"]=="5"],["","",""])
            self.assertEqual(first["accepted_bidders"],3)
            with (a/"out"/"eligible_bids.csv").open() as f:
                bids=list(csv.DictReader(f))
            self.assertEqual([(r["bidder"],r["subtotal"],r["is_scoped_low"]) for r in bids],
                             [("buildera","60","True"),("builderb","74","False"),("builderc","90","False")])
            for row in rows:
                if row["item_no"] in ("3","4","5"):
                    row["unit_price"]="not even numeric"
                row.update(is_low_bidder="flipped",n_bidders="9000",competition_class="wrong",
                           project_kind="old",award_basis="old award modified",bidder_norm="old key modified")
            second=self.build(list(reversed(rows)),b)
            self.assertEqual(first,second)
            for name in ["master_panel.csv","eligible_bids.csv","quality.json"]:
                self.assertEqual((a/"out"/name).read_bytes(),(b/"out"/name).read_bytes())

    def test_missing_price_and_incomplete_basket_are_not_zero(self):
        for remove, code in [(False,"missing_or_invalid_eligible_quote"),(True,"incomplete_eligible_basket")]:
            with self.subTest(remove=remove),TemporaryDirectory() as d:
                rows=fixture_rows()
                if remove:rows.pop(0)
                else:rows[0]["unit_price"]=""
                result=self.build(rows,Path(d))
                self.assertEqual(result["held_projects"]["tx-county-job"],code)
                self.assertEqual(result["accepted_rows"],0)

    def test_unit_evidence_and_status(self):
        b=dict(quantity=1,unit="EA",description="Bid item",family="other")
        self.assertTrue(corpus.eligible_item(b))
        self.assertTrue(corpus.eligible_item(dict(b,unit_raw="Each")))
        self.assertTrue(corpus.eligible_item(dict(b,quantity="")))
        self.assertTrue(corpus.eligible_item(dict(b,quantity=0)))
        self.assertFalse(corpus.eligible_item(dict(b,unit="SY",unit_raw="SF")))
        self.assertTrue(corpus.eligible_item(dict(b,unit="VF",unit_raw="VLF")))
        for patch in [dict(unit_raw="L.S. (approximate 100 SY)"),dict(unit="Lump Sum"),
                      dict(unit="", description="Payment unit is lump sum"),dict(status="Not Covered"),
                      dict(pricing_mode="engineer",family_src="user"),dict(bid_scope="alternate"),
                      dict(unit_raw=""),dict(description="Additive alternate 1")]:
            self.assertFalse(corpus.eligible_item(dict(b,**patch)),patch)

    def test_covered_low_confidence_physical_rate(self):
        item = dict(quantity=1,unit="EA",unit_raw="EA",family="hydrant",
                    description="Fire hydrant; asphalt restoration is paid by lump sum")
        for patch in [dict(coverage_class="covered",status="low_confidence"),
                      dict(coverage_class="priced",status="engineer_input",pricing_mode="engineer"),
                      dict(description="Valve assembly; payment unit is lump sum for mobilization"),
                      dict(description="Valve assembly, excludes labor allowance")]:
            self.assertTrue(corpus.eligible_item(dict(item,**patch)),patch)
        for patch in [dict(coverage_class="pump_equipment"),dict(uncovered=True),
                      dict(status="uncovered"),dict(coverage_status="Not Covered"),
                      dict(covered=False),dict(pricing_status="New item / Other")]:
            self.assertFalse(corpus.eligible_item(dict(item,**patch)),patch)

    def test_held_tie_and_finite_priced_zero(self):
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            rows[0]["unit_price"]=0
            self.assertEqual(self.build(rows,Path(d))["accepted_rows"],9)
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            rows[0]["unit_price"]=5
            rows[1]["unit_price"]=24
            self.assertEqual(self.build(rows,Path(d))["held_by_reason"],{"tied_scoped_low":1})

    def test_section_labels_and_unresolved_sections(self):
        base = dict(unit="EA", quantity=1, description="Valve")
        self.assertEqual(corpus.bid_scope_reason(base), "")
        for field in corpus.SCOPE_FIELDS:
            for label in ("base", "BASE_BID"):
                self.assertEqual(corpus.bid_scope_reason(dict(base, **{field:label})), "")
            for label in ("alternate", "ALT #2", "Additive", "Deductive Alternate B",
                          "optional", "Option A", "non-base", "Additive Alternate 2"):
                self.assertEqual(corpus.bid_scope_reason(dict(base, **{field:label})), "alternate")
            for label in (None, "", "other", "section B", "base or alternate", "pending"):
                self.assertEqual(corpus.bid_scope_reason(dict(base, **{field:label})), "unknown_bid_scope")
        self.assertEqual(corpus.bid_scope_reason(dict(base,bid_scope="base",scope="alternate")), "unknown_bid_scope")
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            rows[-1]["bid_scope"]="unverified"
            self.assertEqual(self.build(rows,Path(d))["held_by_reason"],{"unknown_bid_scope":1})
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            for r in rows:
                del r["bid_scope"]
            summary=self.build(rows,Path(d))
            self.assertEqual(summary["accepted_projects"],1)
            self.assertEqual(summary["scope_evidence"],"archive_base_provenance_only")

    def test_original_payment_evidence_and_monetary_items(self):
        r = dict(item_no="24",description="Excavation (Roadway) (28,731 Cy)",quantity=28731,
                 source="city_bidtab",unit="CY",item_family="excavation")
        self.assertEqual(corpus.exclusion_reason(r),"ambiguous_original_payment_unit")
        self.assertEqual(corpus.exclusion_reason(dict(r,unit_raw="CY")),"")
        self.assertEqual(corpus.exclusion_reason(dict(r,source="txdot")),"")
        for patch in [dict(unit_raw="LS"),dict(printed_unit="LS"),dict(qty_source="ls_description"),
                      dict(unit_note="ls_quantity_in_description"),dict(unit_note="lump_sum_with_quantity"),
                      dict(project_key="external/legistar/mesquite/2025-11-14_25-8014_Bid_Tabulation.pdf::p4t0")]:
            self.assertEqual(corpus.exclusion_reason(dict(r,**patch)),"lump_sum",patch)
        self.assertEqual(corpus.exclusion_reason(dict(r,unit_raw="SY")),"unit_conflict")
        plant=dict(description="COLOR GUARD YUCCA (7 GALLON)",unit="EA",quantity=7)
        self.assertTrue(corpus.eligible_item(plant))
        self.assertEqual(corpus.exclusion_reason(dict(plant,unit="FEE")),"nonbid_fee")
        self.assertEqual(corpus.exclusion_reason(dict(plant,description="Minimum Fee per Work Order")),"nonbid_fee")
        self.assertTrue(corpus.eligible_item(dict(plant,description="Remove valve, including disposal fees")))
        self.assertEqual(corpus.bid_scope_reason(dict(plant,bid_scope="base",is_alternate=True)), "unknown_bid_scope")

    def test_suspected_archive_conversion_holds_common_basket(self):
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            for r in rows:
                del r["unit_raw"]
                if r["item_no"]=="1":
                    r["description"]="Excavation (10 CY)"
                    r["desc_norm"]=r["description"].lower()
            result=self.build(rows,Path(d))
            self.assertEqual(result["held_by_reason"],{"ambiguous_original_payment_unit":1})
            self.assertEqual(result["accepted_rows"],0)

    def test_missing_eligible_quantity_holds_project(self):
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            rows[0]["quantity"]=None
            self.assertTrue(corpus.eligible_item(rows[0]))
            result=self.build(rows,Path(d))
            self.assertEqual(result["held_by_reason"],{"missing_or_invalid_quantity":1})

    def test_known_optional_section_in_source_is_held(self):
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            for row in rows:
                row["project_key"]="external/arlington/WU_2022_Water_Sanitary_Sewer_Improvements.pdf::p4t1"
            self.assertEqual(self.build(rows,Path(d))["held_by_reason"],
                             {"original_document_scope_or_quantity_conflict":1})

    def test_excluded_project_is_empty(self):
        with TemporaryDirectory() as d:
            rows=[r for r in fixture_rows() if r["item_no"]=="3"]
            self.assertEqual(self.build(rows,Path(d))["accepted_rows"],0)
        with TemporaryDirectory() as d:
            rows=fixture_rows()
            for row in rows:
                row["is_engineer_estimate"]=True
            self.assertEqual(self.build(rows,Path(d))["accepted_bidders"],0)


if __name__ == "__main__":
    unittest.main()
