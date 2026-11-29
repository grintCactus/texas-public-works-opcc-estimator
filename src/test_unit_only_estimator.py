"""The only dollar observations are item medians; current-project totals cannot enter."""
import csv
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from .unit_only_estimator import UnitOnlyEstimator


def obs(i, day, rate, description="Fire hydrant assembly", **extra):
    row = dict(project_key="job-" + str(i), row_id="A", item_no="1", market="municipal",
               source="city_bidtab", unit="EA", quantity=5, bid_date=day, date_precision="precise",
               description=description, item_family="hydrant", owner="City", median_unit_price=rate)
    return dict(row, **extra)


def write_records(folder, rows):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "unit_observations.csv"
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fields)
        writer.writeheader()
        writer.writerows(rows)
    return UnitOnlyEstimator(folder)


def estimate(engine, rows=None, day="2025-04-01", **kwargs):
    default = dict(row_id="target", item_no="1", family="hydrant", quantity=5,
                   unit="EA", description="Fire hydrant assembly")
    return engine.estimate(rows if rows is not None else [default], day, **kwargs)


class UnitOnlyEstimatorTests(unittest.TestCase):
    def test_pages_of_same_municipal_tab_count_once_for_price_and_percentiles(self):
        rows = [obs(i, "2025-01-02", 10 + i,
                    project_key=f"external/city/one-tab.pdf::p{i}") for i in range(12)]
        rows += [obs(20, "2024-12-01", 20), obs(21, "2025-01-01", 40)]
        with TemporaryDirectory() as temp:
            engine = write_records(Path(temp), rows)
            line = estimate(engine)["lines"][0]
            self.assertEqual(line["reference_projects"], 3)
            self.assertEqual(line["available_projects"], 3)
            self.assertEqual(line["calibration_n"], 2)
            self.assertIsNone(line["unit_price_p70"])
            selected = [r["project_key"] for r in line["references"]]
            self.assertEqual(sum("one-tab.pdf" in k for k in selected), 1)
            with self.assertRaisesRegex(ValueError, "forecast must precede"):
                estimate(engine, project_key="external/city/one-tab.pdf::unseen-page")

    def test_two_pages_cannot_supply_two_annual_observations(self):
        rows = [obs(i, f"{year}-02-01", rate,
                    project_key=f"external/city/tab-{year}.pdf::p{i}")
                for year, rate in [(2024, 10), (2025, 30)] for i in range(3)]
        with TemporaryDirectory() as temp:
            engine = write_records(Path(temp), rows)
            line = estimate(engine)["lines"][0]
            self.assertEqual(line["reference_projects"], 2)
            prior_year = next(r for r in line["references"] if r["bid_date"].startswith("2024"))
            self.assertEqual(prior_year["inflation_basis"], "insufficient_matched_annual_rates")

    def test_cutoff_three_distinct_sources_and_simple_median(self):
        rows = [
            obs(1,"2023-04-01",1),
            obs(2,"2024-09-10",30),
            obs(3,"2025-03-01",60),
            obs(4,"2025-03-10",90),
            obs(4,"2025-03-10",8765, row_id="Z", quantity=17),
            obs(5,"2025-04-01",100000),
            obs(6,"2024-06-01",9600, date_precision="approx"),
            obs(7,"2025-03-29",8600, quantity=200),
            obs(8,"2025-03-30",7400, market="txdot"),
        ]
        with TemporaryDirectory() as tmp:
            engine=write_records(Path(tmp),rows)
            r=estimate(engine)
            line=r["lines"][0]
            self.assertEqual([x["project_key"] for x in line["references"]],["job-4","job-3","job-2"])
            self.assertEqual(line["reference_projects"],3)
            self.assertEqual(line["available_projects"],4)
            self.assertEqual(line["unit_price_p50"],60)
            self.assertEqual(r["headline"],dict(p50=300,p70=None,p80=None))
            self.assertEqual(line["hold_reason"],"insufficient_prior_unit_residuals")
            self.assertEqual(estimate(engine,day="2023-04-01")["lines"][0]["reference_projects"],0)
            self.assertEqual(len(engine.provenance()["inputs_sha256"]),1)
            dated=write_records(Path(tmp)/"dates",[obs(1,"2023-03-31",5),obs(2,"2023-04-01",15)])
            same=estimate(dated)["lines"][0]
            self.assertEqual(same["unit_price_p50"],15)
            self.assertTrue(same["thin_evidence"])

    def test_money_and_unrelated_lines_cannot_change_target_price(self):
        start = date(2025,1,1)
        rows=[obs(i,(start+timedelta(days=i)).isoformat(),100+i%5*20) for i in range(16)]
        lines=[dict(row_id="h",family="hydrant",description="Fire hydrant assembly",unit="EA",quantity=5)]
        excluded=[dict(row_id="mob",description="Mobilization",unit="LS",quantity=1,amount=1000000),
                  dict(row_id="nc",description="Pump equipment",unit="EA",quantity=1,status="Not Covered")]
        with TemporaryDirectory() as temp:
            root=Path(temp)
            base=write_records(root/"one",rows)
            first=estimate(base,lines,n_bidders=3)["lines"][0]
            self.assertGreaterEqual(first["calibration_n"],10)
            self.assertEqual(first["calibration_scope"],"market_family_unit")
            self.assertGreaterEqual(first["unit_price_p80"],first["unit_price_p70"])
            self.assertGreaterEqual(first["unit_price_p70"],first["unit_price_p50"])
            noise=[obs(i,(start+timedelta(days=i)).isoformat(),1000000-i**3,description="Sediment barrier",
                       unit="LF",item_family="erosion_control",row_id="B") for i in range(16)]
            changed=write_records(root/"two",list(reversed(rows+noise)))
            augmented=estimate(changed,lines+excluded,n_bidders=123)
            self.assertEqual(first,augmented["lines"][0])
            self.assertEqual([r["status"] for r in augmented["lines"][1:]],["excluded_ls","not_covered"])
            scaled=write_records(root/"three",[dict(r,median_unit_price=2*r["median_unit_price"]) for r in rows])
            doubled=estimate(scaled,lines)["lines"][0]
            for q in ("p50","p70","p80"):
                self.assertAlmostEqual(doubled["unit_price_"+q],2*first["unit_price_"+q])
                self.assertEqual(augmented["headline"][q],first["amount_"+q])

    def test_calibration_counts_projects_and_falls_back_to_same_payment_unit(self):
        rows=[obs(i,f"2025-01-{i+1:02d}",10+i) for i in range(12)]
        rows += [obs(13,"2025-02-07",70,description="Gate valve",item_family="water_valve"),
                 obs(14,"2025-02-08",80,description="Gate valve",item_family="water_valve")]
        rows.extend([dict(rows[7],row_id="extra-"+str(i),median_unit_price=25) for i in range(20)])
        with TemporaryDirectory() as tmp:
            e=write_records(Path(tmp),rows)
            line=estimate(e,[dict(row_id="v",family="water_valve",description="Gate valve",
                                  unit="EA",quantity=5)])["lines"][0]
            self.assertEqual(line["calibration_scope"],"market_unit")
            self.assertEqual(line["calibration_n"],12)
            self.assertEqual(line["unit_price_p50"],75)

    def test_matched_index_and_zero_quantity(self):
        rows=[obs(1,"2024-02-01",100),obs(2,"2024-05-01",100),
              obs(3,"2025-01-10",150),obs(4,"2025-01-20",150)]
        with TemporaryDirectory() as tmp:
            e=write_records(Path(tmp),rows)
            line=estimate(e)["lines"][0]
            ref=line["references"][-1]
            self.assertEqual(ref["inflation_factor"],1.5)
            self.assertEqual(ref["inflation_basis"],"matched_unit_rates")
            self.assertEqual(line["unit_price_p50"],150)
            self.assertEqual(estimate(e,day="2025-01-20")["lines"][0]["references"][-1]["inflation_factor"],1)
            invalid=dict(row_id="bad",family="hydrant",description="Fire hydrant assembly",unit="EA",quantity=None)
            self.assertEqual(estimate(e,[invalid])["hold_reason"],"missing_or_invalid_quantity")
            zero=estimate(e,[dict(invalid,quantity=0)])
            self.assertEqual(zero["headline"],dict.fromkeys(("p50","p70","p80"),0))
            for q in ("p50","p70","p80"):
                self.assertIsNone(zero["lines"][0]["unit_price_"+q])

    def test_incompatible_specifications_and_cli(self):
        records=[obs(1,"2024-08-15",200,description="8 inch class B PVC sewer pipe",item_family="sanitary_pipe",
                     unit="LF",quantity=450,size_in=8),
                 obs(2,"2024-10-15",400,description="6 inch class A PVC sewer pipe",item_family="sanitary_pipe",
                     unit="LF",quantity=450,size_in=6)]
        target=dict(row_id="T",description="8 inch class A PVC sewer pipe",family="sanitary_pipe",
                    unit="LF",quantity=450,size_in=8)
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            e=write_records(folder,records)
            req=folder/"request.json"
            out=folder/"receipt.json"
            req.write_text(json.dumps(dict(items=[target],bid_date="2025-04-01")))
            subprocess.run([sys.executable,"-m","src.unit_only_estimator",str(folder),str(req),
                            "--output",str(out)],check=True,cwd=Path(__file__).resolve().parents[1])
            self.assertIsNone(json.loads(out.read_text())["headline"]["p50"])
            self.assertEqual(estimate(e,[target])["hold_reason"],"missing_comparable_unit_price")
            b=estimate(e,[dict(target,description="8 inch class B PVC sewer pipe")])
            self.assertEqual(b["headline"]["p50"],90000)
            saved=e.provenance()["inputs_sha256"]["unit_observations.csv"]
            self.assertEqual(saved,hashlib.sha256((folder/"unit_observations.csv").read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
