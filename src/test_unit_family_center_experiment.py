"""Verify that municipal P50 and upper percentiles each learn from their own as-of unit denominators."""
from pathlib import Path
from tempfile import TemporaryDirectory
import math
import unittest

from .test_unit_availability_experiment import added, write_inputs
from .test_unit_only_estimator import estimate
from .test_unit_pricing_experiment import paragraph_row, quoted
from .test_unit_wording_fallback import historical
from .unit_availability_experiment import AvailabilityExperiment
from .unit_family_center_experiment import FamilyCenterExperiment
from .unit_pricing_experiment import UnitPricingExperiment


PIPE = "36 RCP"


def rows_for_family(family, prefix, seed, later, unit="LF"):
    metadata = dict(item_family=family, unit=unit)
    return [historical(prefix+"-seed","2025-01-01",seed,PIPE,**metadata)] + [
        historical(prefix+str(i),"2025-02-01",later,PIPE,**metadata) for i in range(10)]


class FamilyCenterTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)

    def engine(self, rows, additions=False):
        if additions:
            write_inputs(self.folder,rows)
        else:
            quoted(self.folder,rows)
        return FamilyCenterExperiment(self.folder,"median","safe_alias")

    def line(self, engine, day="2025-04-01", family="storm_pipe", market="municipal", issue=None, **changes):
        item=paragraph_row(PIPE,family=family,**changes)
        return engine.estimate([item],day,market=market,issue_date=issue)["lines"][0]

    def test_raw_correction_uses_uncorrected_ratios_and_upper_factors_use_corrected_ratios(self):
        rows=rows_for_family("storm_pipe","a",10,40)
        rows.extend(historical("b"+str(i),"2025-03-01",80,PIPE) for i in range(32))
        engine=self.engine(rows)
        # Feb 1: the ten projects' uncorrected forecasts were 10, so each raw ratio is 4.
        # Mar 1: the 32 projects' raw peer medians were 40 and issued P50s 80.
        # Each March project adds 2 to raw learning and 1 to upper learning.
        line=self.line(engine)
        self.assertEqual((line["p50_uncorrected"],line["p50_center_projects"],line["p50_center_median_ratio"]),
                         (80,42,2))
        self.assertAlmostEqual(line["unit_price_p50"],80*math.sqrt(2))
        self.assertEqual((line["p70_factor"],line["p80_factor"],line["calibration_n"]),(1,4,42))
        self.assertEqual(line["unit_price_p70"],line["unit_price_p50"])
        self.assertEqual(line["unit_price_p80"],line["unit_price_p50"]*4)
        self.assertEqual(line["references"],estimate(UnitPricingExperiment(self.folder,"median","safe_alias"),
                         [paragraph_row(PIPE)])["lines"][0]["references"])
        votes=engine.center_sample("storm_pipe","LF","2025-04-01")
        self.assertEqual(sorted(votes.values()),[2]*32+[4]*10)

    def test_same_unit_different_families_and_reversing_input_order(self):
        rows=(rows_for_family("storm_pipe","a",10,40) + rows_for_family("water_pipe","b",40,10)
              + rows_for_family("storm_pipe","c",10,90,unit="EA"))
        rows.append(historical("one", "2025-02-01", 37, PIPE, item_family="isolated"))
        engine=self.engine(rows)
        targets=[paragraph_row(PIPE,family=fam,row_id=fam) for fam in ("water_pipe","storm_pipe","isolated")]
        for order in (targets, list(reversed(targets))):
            result={line["row_id"]:line for line in engine.estimate(order,"2025-04-01")["lines"]}
            self.assertEqual((result["water_pipe"]["unit_price_p50"],result["storm_pipe"]["unit_price_p50"]),(5,80))
            self.assertEqual(result["isolated"]["p50_center_projects"],0)
            self.assertEqual(result["isolated"]["unit_price_p50"],37)
            self.assertEqual(result["isolated"]["calibration_scope"],"market_unit")
        ea=self.line(engine,unit="EA")
        self.assertEqual((ea["p50_center_factor"],ea["unit_price_p50"]),(3,270))

    def test_release_delay_strict_cutoff_and_source_exclusion_when_replaying_out_of_order(self):
        rows=rows_for_family("storm_pipe","a",10,40)[:-1]
        rows.append(added("tenth","2025-02-01","2025-02-20",40))
        rows.append(added("slow","2025-02-10","2025-03-20",90))
        engine=self.engine(rows,True)
        for day,n,factor in (("2025-03-21",11,2),("2025-02-20",9,1),("2025-03-20",10,2),
                             ("2025-02-21",10,2),("2025-03-21",11,2)):
            line=self.line(engine,day="2025-04-01",issue=day)
            self.assertEqual((line["p50_center_projects"],line["p50_center_factor"]),(n,factor))
        # At its Feb 10 opening only nine completed comparisons were public, so the slow
        # observation enters March calibration against an unchanged raw and corrected P50 of 40.
        slow=[x for x in engine.residuals["municipal","LF","storm_pipe"] if x[1].endswith("job-slow")]
        self.assertEqual(len(slow),1)
        self.assertEqual((slow[0][0].isoformat(),slow[0][2]),("2025-03-20",2.25))
        older=self.line(engine,day="2025-04-01",issue="2025-02-20")
        fresh=self.engine(rows,True)
        self.assertEqual(older,self.line(fresh,day="2025-04-01",issue="2025-02-20"))

    def test_pages_and_sibling_rows_supply_one_vote_and_target_source_is_excluded(self):
        packet="external/sample/contract.pdf"
        rows=rows_for_family("storm_pipe","a",10,40)[:-1]
        rows += [historical("p1","2025-02-02",30,PIPE,project_key=packet+"::p1t0"),
                 historical("p2","2025-02-02",50,PIPE,project_key=packet+"::p2t0"),
                 historical("p2","2025-02-02",80,PIPE,project_key=packet+"::p2t0",row_id="B")]
        engine=self.engine(rows)
        values=engine.center_sample("storm_pipe","LF","2025-04-01")
        who=next(k for k in values if "contract.pdf" in k)
        self.assertEqual((len(values),values[who]),(10,50/40))
        fewer=engine.center_sample("storm_pipe","LF","2025-04-01",packet+"::p99t0")
        self.assertEqual(len(fewer),9)
        self.assertNotIn(who,fewer)
        self.assertEqual(self.line(engine)["p50_center_projects"],10)

    def test_zero_observations_cannot_turn_an_existing_positive_price_into_zero(self):
        rows=rows_for_family("storm_pipe","a",10,0)
        # Most recent three raw donors then yield 0, so switch those three rates in
        # a separate, exactly specified target family member while retaining 10 zero ratios.
        new_desc="36 RCP Class III"
        rows += [historical("positive","2025-03-01",30,new_desc)]
        engine=self.engine(rows)
        zero=self.line(engine)
        self.assertEqual((zero["unit_price_p50"],zero["p50_center_reason"]),(0,"zero_reference_price"))
        line=estimate(engine,[paragraph_row(new_desc)])["lines"][0]
        self.assertEqual((line["p50_center_median_ratio"],line["unit_price_p50"],line["p50_center_factor"]),(0,30,1))
        self.assertEqual(line["p50_center_reason"],"nonpositive_or_invalid_median_ratio")
        self.assertEqual(engine.center_sample("unknown","LF","2025-04-01"),{})

    def test_unknown_family_missing_references_and_excluded_payments_preserve_availability(self):
        rows=rows_for_family("other","a",10,40)
        for r in rows:
            r["is_engineer_estimate"]="false"
        rows.extend((historical("ls","2025-02-01","unread",PIPE,unit="LS",is_engineer_estimate="false"),
                     historical("unsupported","2025-02-01","unread",PIPE,status="Not Covered",is_engineer_estimate="false"),
                     historical("engineer","2025-03-01","unread",PIPE,item_family="other",is_engineer_estimate="true")))
        engine=self.engine(rows)
        self.assertEqual((self.line(engine,family="other")["unit_price_p50"],
                          self.line(engine,family="other")["p50_center_reason"]),(40,"unknown_family"))
        targets=[paragraph_row(PIPE,unit="LS"),paragraph_row(PIPE,status="Not Covered"),paragraph_row(PIPE,quantity=0),
                 paragraph_row(PIPE,quantity=None),paragraph_row(PIPE,unit="TON")]
        lines=engine.estimate(targets,"2025-04-01")["lines"]
        self.assertEqual([r["unit_price_p50"] for r in lines],[None]*5)
        self.assertEqual(lines[-1]["p50_center_reason"],"no_reference_price")
        self.assertEqual(lines[2]["amount_p50"],0)
        self.assertEqual(lines[3]["hold_reason"],"missing_or_invalid_quantity")

    def test_highway_prices_and_full_receipts_preserve_primary_and_dated_controls(self):
        for augmented in (False,True):
            rows=[dict(row,market="txdot") for row in rows_for_family("storm_pipe","highway",10,40)]
            if augmented:
                rows.append(added("municipal","2025-03-01","2025-03-02",1400))
            candidate=self.engine(rows,augmented)
            control=(AvailabilityExperiment(self.folder) if augmented
                     else UnitPricingExperiment(self.folder,"median","safe_alias"))
            args=([paragraph_row(PIPE)],"2025-04-01")
            self.assertEqual(candidate.estimate(*args,market="txdot"),control.estimate(*args,market="txdot"))
