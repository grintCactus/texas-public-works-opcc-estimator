"""The recent compatible unit price is selected without using any quotation to rank references."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .test_unit_pricing_experiment import paragraph_row, quoted
from .test_unit_wording_fallback import historical
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_recent_close_experiment import RecentCloseExperiment


PIPE = "36 inch Class III RCP"


def bid(name, day, price, **changes):
    description = changes.pop("description", PIPE)
    return historical(name, day, price, description, **changes)


class RecentCloseTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def engines(self, rows):
        quoted(self.folder, rows)
        return UnitPricingExperiment(self.folder, "median", "safe_alias"), RecentCloseExperiment(self.folder)

    def line(self, engine, day="2025-04-01", owner="City", description=PIPE, **changes):
        return engine.estimate([paragraph_row(description, **changes)], day, owner=owner)["lines"][0]

    def test_newer_close_printed_quantity_beats_older_exact_quantity_without_rounding(self):
        rows=[bid("old","2025-01-01",10),bid("middle","2025-01-02",20),
              bid("chosen","2025-03-01",312.4567,quantity=300)]
        control, new=self.engines(rows)
        old=self.line(control)
        result=self.line(new)
        self.assertEqual((result["p50_control"],result["unit_price_p50"]),(20,312.4567))
        self.assertEqual(result["amount_p50"],250*312.4567)
        self.assertEqual(result["p50_control_references"],old["references"])
        self.assertEqual((result["reference_projects"],result["available_projects"]),(1,3))
        chosen=result["recent_close_reference"]
        self.assertEqual((chosen["project_key"],chosen["age_days"],chosen["quantity_ratio"]),("job-chosen",31,1.2))
        rows[-1].update(median_unit_price=0,q25_unit_price=0)
        _,new=self.engines(rows)
        zero=self.line(new)
        self.assertEqual(zero["unit_price_p50"],0)
        self.assertEqual(zero["recent_close_reference"]["project_key"],"job-chosen")
        self.assertIsNone(zero["unit_price_p70"])

    def test_only_selected_three_may_participate(self):
        rows=[bid("past","2025-02-01",1000)]
        rows.extend(bid(i, "2025-03-0"+str(i), 10*i, owner="Other City") for i in (1,2,3))
        control,new=self.engines(rows)
        line=self.line(new)
        self.assertFalse(line["recent_close_applied"])
        self.assertEqual(line["available_projects"],4)
        self.assertEqual(line["unit_price_p50"],20)
        self.assertEqual(line["references"],self.line(control)["references"])
        self.assertEqual(line["p50_control_references"],line["references"])

    def test_365_day_125_percent_limits_and_nonblank_owner(self):
        for day,qty,owner,expected in (("2024-04-01",312.5,"City",True),
                                       ("2024-03-31",312.5,"City",False),
                                       ("2024-04-01",312.500001,"City",False),
                                       ("2024-04-01",200,"City",True),
                                       ("2024-04-01",199.9999,"City",False),
                                       ("2024-04-01",250,"",False),
                                       ("2024-04-01",250,"County",False),
                                       ("2025-04-01",250,"City",False),
                                       ("2025-04-02",250,"City",False)):
            with self.subTest(day=day,qty=qty,owner=owner):
                control,new=self.engines([bid("a",day,33,owner="   CITY  ",quantity=qty)])
                line=self.line(new,owner=owner)
                self.assertEqual(line["recent_close_applied"],expected)
                self.assertEqual(self.line(control,owner=owner)["unit_price_p50"],line["unit_price_p50"])
        _,new=self.engines([bid("edge","2025-01-01",40,quantity=.07)])
        self.assertTrue(self.line(new,quantity=.056)["recent_close_applied"])

    def test_full_source_wording_not_shortened_matching_text(self):
        normalized="36 rcp"
        cases=[("Furnish 36-inch RCP","  FURNISH   36-inch   RCP ",True),
               ("Furnish 36-inch RCP","Furnish 36 inch RCP",False),
               ("36 RCP, 1/2 bedding","36 RCP, 1-2 bedding",False),
               ("Supply only 36 RCP","Supply and install 36 RCP",False),
               ("Complete Straße pipe","Complete STRASSE pipe",True),
               ("","36 rcp",False),("36 rcp","",False)]
        for source,target,expected in cases:
            with self.subTest(source=source,target=target):
                control,new=self.engines([bid("a","2025-02-02",84,description=source,desc_norm=normalized)])
                a=self.line(control,description=target,desc_norm=normalized)
                b=self.line(new,description=target,desc_norm=normalized)
                self.assertEqual((a["unit_price_p50"], b["unit_price_p50"]),(84,84))
                self.assertEqual(b["recent_close_applied"],expected)
        _,new=self.engines([bid("a","2025-02-02",84)])
        self.assertFalse(self.line(new,family="unrelated")["recent_close_applied"])
        scaled = self.line(new,unit="100 LF")
        self.assertIsNone(scaled["unit_price_p50"])
        self.assertFalse(scaled.get("recent_close_applied"))

    def test_same_day_ties_use_quantity_then_original_order(self):
        rows=[bid("c","2025-03-01",70,quantity=250),bid("a","2025-03-01",90,quantity=300),
              bid("b","2025-03-01",30,quantity=250)]
        for order in (rows,list(reversed(rows))):
            control,new=self.engines(order)
            old=self.line(control)
            line=self.line(new)
            # Both b and c match the quantity exactly and share an opening;
            # the control's existing deterministic order lists b first.
            self.assertEqual([r["project_key"] for r in old["references"]],["job-b","job-c","job-a"])
            self.assertEqual(line["recent_close_reference"]["project_key"],"job-b")
            self.assertEqual(line["unit_price_p50"],30)

    def test_selected_reference_is_adjusted_to_target_year_before_use(self):
        rows=[bid("old1","2024-10-01",80),bid("old2","2024-12-01",100),
              bid("this1","2025-01-01",200,owner="Elsewhere"),
              bid("this2","2025-02-01",250,owner="Elsewhere")]
        control,new=self.engines(rows)
        line=self.line(new)
        old=self.line(control)
        self.assertEqual(line["p50_control_references"],old["references"])
        source=line["recent_close_reference"]
        self.assertEqual((source["project_key"],source["historical_median_unit_price"]),("job-old2",100))
        self.assertEqual((source["inflation_factor"],line["unit_price_p50"]),(2.5,250))
        self.assertEqual(source["adjusted_unit_price"],line["unit_price_p50"])

    def test_historical_upper_denominators_are_rebuilt_on_strictly_previous_preferred_rates(self):
        rows=[bid("seed1","2025-01-01",100),bid("seed2","2025-01-02",200),bid("seed3","2025-01-03",400)]
        rows.extend(bid(str(i),"2025-02-01",300) for i in range(10))
        control,new=self.engines(rows)
        old=self.line(control)
        after=self.line(new)
        self.assertEqual((old["p70_factor"],old["p80_factor"],after["p70_factor"],after["p80_factor"]),
                         (1.5,1.5,1,1))
        self.assertEqual((old["calibration_n"],after["calibration_n"]),(12,12))
        self.assertEqual((old["unit_price_p50"],after["unit_price_p50"]),(300,300))
        # On Feb 1 simultaneous submitted rates cannot affect any of the ten predictions,
        # even when we have already queried the same engine for the following April.
        early=self.line(new,day="2025-02-01")
        self.assertEqual((early["unit_price_p50"],early["calibration_n"]),(400,2))
        self.assertIsNone(early["unit_price_p80"])

    def test_duplicate_source_exclusion_unknown_zero_and_highway_control(self):
        file="external/example/one.pdf"
        rows=[bid("1","2025-01-01",25,project_key=file+"::p1t0"),
              bid("2","2025-01-01",2000,project_key=file+"::p2t0"),
              bid("ls","2025-03-01","unread",unit="LS"),bid("nc","2025-03-01","unread",status="Not Covered"),
              bid("engineer","2025-03-01","unread",is_engineer_estimate="true"),
              bid("approx","2025-03-01","unread",date_precision="approx")]
        # The established quote distribution has already removed engineers.
        quoted(self.folder,rows)
        new=RecentCloseExperiment(self.folder)
        result=self.line(new)
        self.assertEqual((result["available_projects"],result["unit_price_p50"]),(1,25))
        with self.assertRaisesRegex(ValueError,"must precede"):
            new.estimate([paragraph_row(PIPE)],"2025-04-01",project_key=file+"::p9t0",owner="City")
        schedule=[paragraph_row(PIPE,unit="LS"),paragraph_row(PIPE,status="Not Covered"),
                  paragraph_row(PIPE,quantity=None),paragraph_row(PIPE,quantity=0),paragraph_row(PIPE)]
        result=new.estimate(schedule,"2025-04-01",owner="City")
        self.assertEqual([line["unit_price_p50"] for line in result["lines"]],[None,None,None,None,25])
        self.assertEqual(result["lines"][3]["amount_p50"],0)
        self.assertIsNone(result["headline"]["p50"])
        highway=[bid(str(i),f"2025-01-{i+1:02}",20+3*i,market="txdot") for i in range(16)]
        control,new=self.engines(highway)
        self.assertEqual(control.estimate(schedule[4:],"2025-04-01",market="txdot",owner="City"),
                         new.estimate(schedule[4:],"2025-04-01",market="txdot",owner="City"))

    def test_full_receipt_is_independent_of_target_worksheet_amounts(self):
        _,new=self.engines([bid("old","2025-01-01",120),bid("new","2025-02-01",150)])
        a=self.line(new)
        b=self.line(new,unit_price=1.01,engineer_estimate=1000000,
                    manual_unit=9090,owner_fixed_amount=18000)
        self.assertEqual(a,b)

    def test_preferred_tie_can_override_first_control_rank_on_quantity(self):
        rows=[bid("high-similarity","2025-01-02",500,desc_norm=PIPE,quantity=300),
              bid("closer-quantity","2025-01-02",100,desc_norm=PIPE+" barrel",quantity=250)]
        control,new=self.engines(rows)
        a,b=self.line(control),self.line(new)
        self.assertEqual([r["project_key"] for r in a["references"]],
                         ["job-high-similarity","job-closer-quantity"])
        self.assertEqual(b["recent_close_reference"]["control_order"],2)
        self.assertEqual((b["p50_control"],b["unit_price_p50"]),(300,100))
