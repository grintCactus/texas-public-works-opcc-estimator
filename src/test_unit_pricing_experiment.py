"""Verify both experiments without selecting policies on the review cases."""
import csv
from datetime import date, timedelta
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .test_unit_only_estimator import estimate, obs, write_records
from .unit_pricing_experiment import UnitPricingExperiment


def quoted(folder, rows):
    with (folder / "unit_quote_observations.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)


def paragraph_row(description, **values):
    item = dict(row_id="new", item_no="4", family="storm_pipe", unit="LF",
                description=description, quantity=250, size_in=36)
    return dict(item, **values)


class UnitPricingExperimentTests(unittest.TestCase):
    def test_strict_median_reproduces_existing_pay_item_estimator(self):
        rows = [obs(i, date(2025, 1, i+1).isoformat(), 100+i%4*10, q25_unit_price=10+i%5)
                for i in range(18)]
        with TemporaryDirectory() as name:
            folder=Path(name)
            baseline=write_records(folder,rows)
            quoted(folder, rows)
            r=estimate(UnitPricingExperiment(folder))
            expected=estimate(baseline)
            self.assertEqual(r["headline"],expected["headline"])
            a,b=r["lines"][0],expected["lines"][0]
            for field in ("p70_factor","p80_factor","calibration_n","unit_price_p50",
                          "unit_price_p70","unit_price_p80"):
                self.assertEqual(a[field],b[field])
            self.assertEqual([ref["project_key"] for ref in a["references"]],
                             [ref["project_key"] for ref in b["references"]])

    def test_quartile_and_midpoint_refit_their_own_inflation(self):
        rows=[obs(1,"2024-02-01",100,q25_unit_price=20),obs(2,"2024-04-01",100,q25_unit_price=20),
              obs(3,"2025-01-01",100,q25_unit_price=80),obs(4,"2025-01-09",100,q25_unit_price=80)]
        with TemporaryDirectory() as name:
            folder=Path(name)
            quoted(folder,rows)
            for basis,r0,raw,time_factor in (("median",100,100,1),("q25",80,20,4),
                                            ("geometric",math.sqrt(8000),math.sqrt(2000),2)):
                with self.subTest(basis=basis):
                    line=estimate(UnitPricingExperiment(folder,basis))["lines"][0]
                    ref=line["references"][-1]
                    self.assertEqual(ref["historical_median_unit_price"],100)
                    self.assertEqual(ref["historical_q25_unit_price"],20)
                    self.assertAlmostEqual(ref["historical_basis_unit_price"],raw)
                    self.assertAlmostEqual(ref["inflation_factor"],time_factor)
                    self.assertAlmostEqual(line["unit_price_p50"],r0)

    def test_each_arm_uses_its_own_contemporaneous_unit_target(self):
        rows=[obs(i,(date(2025,1,1)+timedelta(days=i)).isoformat(),100,
                  q25_unit_price=(15,15,30,60,80)[i%5]) for i in range(35)]
        with TemporaryDirectory() as name:
            folder=Path(name)
            quoted(folder,rows)
            factors=[]
            for basis in ("median","geometric","q25"):
                engine=UnitPricingExperiment(folder,basis)
                line=estimate(engine)["lines"][0]
                self.assertEqual(line["calibration_n"],34)
                factors.append(line["p80_factor"])
                self.assertGreaterEqual(line["p80_factor"],line["p70_factor"])
                self.assertGreaterEqual(line["p70_factor"],1)
                # Changing even the bidder count assumption leaves each arm unchanged.
                self.assertEqual(line,estimate(engine,n_bidders=100)["lines"][0])
            self.assertEqual(factors[0],1)
            self.assertGreater(factors[1],factors[0])
            self.assertGreater(factors[2],factors[1])

    def test_equivalence_adds_auditable_matches_without_crossing_specifications(self):
        row=obs(1,"2025-01-01",80,description="36 reinforced concrete pipe",unit="LF",quantity=250,
                item_family="storm_pipe",size_in=36,q25_unit_price=45)
        target=paragraph_row("36 RCP")
        with TemporaryDirectory() as name:
            folder=Path(name)
            quoted(folder,[row])
            self.assertIsNone(estimate(UnitPricingExperiment(folder),[target])["headline"]["p50"])
            engine=UnitPricingExperiment(folder,"q25","equivalent")
            for q in (target,dict(target,description="Furnish and install 36 RCP per plans")):
                line=estimate(engine,[q])["lines"][0]
                self.assertEqual(line["unit_price_p50"],45)
                self.assertFalse(line["references"][0]["eligible_under_original_wording"])
                self.assertEqual(line["references"][0]["matching"],"equivalent")
            for conflict in (dict(description="36 PVC sewer pipe"),dict(quantity=2500),
                             dict(size_in=24),dict(unit="SF"),dict(description="Remove 36 RCP"),
                             dict(description="Repair 36 RCP"),dict(description="36 RCP by open cut"),
                             dict(description="36 RCP by HDD"),dict(description="36 class III RCP")):
                self.assertIsNone(estimate(engine,[dict(target,**conflict)])["lines"][0]["unit_price_p50"])
            with_zero=dict(row,median_unit_price=0,q25_unit_price=0)
            quoted(folder,[with_zero])
            zero=estimate(UnitPricingExperiment(folder,"geometric","equivalent"),[target])
            self.assertEqual(zero["headline"]["p50"],0)
            self.assertIsNone(zero["headline"]["p80"])

    def test_excluded_and_later_quotes_do_not_enter_the_experiment(self):
        history=[obs(1,"2025-02-01",70,q25_unit_price=35)]
        excluded=[obs(2,"2025-03-01","unread",q25_unit_price="unread",unit="LS"),
                  obs(3,"2025-03-01","unread",q25_unit_price="unread",status="Not Covered"),
                  obs(4,"2025-04-01",444,q25_unit_price=400)]
        with TemporaryDirectory() as name:
            folder=Path(name)
            quoted(folder,history+excluded)
            a=estimate(UnitPricingExperiment(folder,"q25","equivalent"))
            quoted(folder,history)
            b=estimate(UnitPricingExperiment(folder,"q25","equivalent"))
            self.assertEqual(a,b)


if __name__ == "__main__":
    unittest.main()
