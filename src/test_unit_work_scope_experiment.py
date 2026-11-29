"""Check the registered municipal work-scope filter on synthetic pre-opening histories."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .test_unit_only_estimator import estimate
from .test_unit_pricing_experiment import paragraph_row, quoted
from .test_unit_wording_fallback import historical
from .unit_only_estimator import lookback, position
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_work_scope_experiment import WorkScopeExperiment, refusal, signature


PIPE = "36 inch Class III RCP"
SUPPLY = "Furnish only " + PIPE
INSTALL = "Furnish and install " + PIPE


def scope_check(left, right):
    return refusal(signature(left, left), signature(right, right))


class WorkScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def engines(self, history):
        quoted(self.folder, history)
        return UnitPricingExperiment(self.folder, "median", "safe_alias"), WorkScopeExperiment(self.folder)

    def line(self, engine, text, **more):
        return estimate(engine, [paragraph_row(text, **more)])["lines"][0]

    def test_registered_counterexamples_previously_priced_and_now_refused(self):
        pairs = [
            (SUPPLY, INSTALL, "supply_only_scope"),
            ("Salvage and reinstall " + PIPE, "Provide new " + PIPE, "salvage_or_reinstallation_scope"),
            ("36 reinforced concrete pipe, 1/2 bedding", "36 RCP, 1-2 bedding", "fraction_range_conflict"),
        ]
        for left, right, reason in pairs:
            for source, target in ((left, right), (right, left)):
                with self.subTest(source=source, target=target):
                    baseline, new = self.engines([historical("x", "2025-01-03", 100, source)])
                    self.assertEqual(self.line(baseline, target)["unit_price_p50"], 100)
                    line = self.line(new, target)
                    self.assertIsNone(line["unit_price_p50"])
                    row, = line["work_scope_refusals"]
                    self.assertEqual((row["project_key"],row["row_id"],row["reason"],row["matching"]),
                                     ("job-x","A",reason,"strict"))
                    self.assertEqual(row["description"],source)

    def test_guard_recognizes_contract_work_without_treating_every_only_or_new_as_a_scope(self):
        control = "SQUARE CONCRETE PAVERS"
        supply = control + " (MATERIAL AND DELIVERY ONLY)"
        self.assertEqual(scope_check(supply, control), "supply_only_scope")
        self.assertIsNone(scope_check(supply, "Furnish only square concrete pavers"))
        for marking in ('Type I White Thermoplastic Word "ONLY"', "8″ Reinf. Concrete Pavement (Milam Way Only)",
                        "Furnish only when installation is ordered", "8-inch pipe"):
            self.assertIsNone(scope_check(marking, "ordinary scheduled work"))
        reused = "EXISTING L-861T TAXIWAY EDGE LIGHT, RE-INSTALLED ON NEW BASE"
        self.assertIsNone(scope_check(reused, "Salvage and reinstall existing L-861T taxiway edge light"))
        self.assertEqual(scope_check(reused, "Furnish new L-861T taxiway edge light"),
                         "salvage_or_reinstallation_scope")
        self.assertEqual(scope_check("Salvage " + PIPE, PIPE), "salvage_or_reinstallation_scope")
        self.assertTrue(signature(SUPPLY, INSTALL).conflict)
        for left, right in (('2-1/2″ Irrigation Tap w/ 1 1/2″ Meter', '2 1/2″ Irrigation Tap w/ 1½″ Meter'),
                            ('½″ cover','1/2″ cover'), ('120/240 VAC','120-240 VAC'),
                            ('240/480','240-480'), ('sheet 1/2','sheet 1-2')):
            with self.subTest(left=left,right=right):
                self.assertIsNone(scope_check(left, right))
        self.assertEqual(scope_check("½″ bedding","1–2″ bedding"),"fraction_range_conflict")

    def test_fill_three_compatible_contracts_after_rejecting_poisoned_and_duplicate_rows(self):
        def donor(key, day, price, desc, **changes):
            return historical(key, day, price, desc, desc_norm=PIPE, **changes)
        rows = [
            donor("a","2025-01-01",40,INSTALL), donor("b","2025-01-02",50,INSTALL),
            donor("c","2025-01-03",60,INSTALL), donor("c","2025-01-03",800,SUPPLY,row_id="B"),
            donor("bad","2025-03-01",1000,SUPPLY), donor("future","2025-04-02",900,SUPPLY),
            donor("today","2025-04-01",900,SUPPLY), donor("stale","2022-01-02",900,SUPPLY),
            donor("large","2025-03-23",900,SUPPLY,quantity=1250),
            donor("uncovered","2025-03-23","unread",SUPPLY,status="Not Covered"),
            donor("ls","2025-03-23","unread",SUPPLY,unit="LS"),
        ]
        baseline, new = self.engines(rows)
        self.assertNotEqual(self.line(baseline, INSTALL,desc_norm=PIPE)["unit_price_p50"],50)
        items = [paragraph_row(INSTALL, desc_norm=PIPE, unit="LS"),
                 paragraph_row(INSTALL, desc_norm=PIPE, quantity=0),
                 paragraph_row(INSTALL, desc_norm=PIPE)]
        result = estimate(new, items)
        line = result["lines"][-1]
        self.assertEqual(line["unit_price_p50"],50)
        self.assertEqual([ref["project_key"] for ref in line["references"]],["job-c","job-b","job-a"])
        self.assertEqual([(r["project_key"],r["row_id"]) for r in line["work_scope_refusals"]],
                         [("job-bad","A"),("job-c","B")])
        self.assertFalse(any("work_scope_refusals" in row for row in result["lines"][:2]))

    def test_unchanged_search_preserves_every_reference_and_exact_alias_receipt(self):
        for source, target in ((PIPE, PIPE), ("36 reinforced concrete pipe","36 RCP")):
            with self.subTest(source=source):
                baseline,new=self.engines([historical("x","2025-02-02",80,source)])
                self.assertEqual(self.line(baseline,target), self.line(new,target))
                self.assertIsNone(self.line(new, target, unit="100 LF")["unit_price_p50"])

    def test_annual_rates_ignore_disallowed_contract_work_and_keep_one_vote_per_source(self):
        rows = [historical(k, day, price, raw, desc_norm=PIPE) for k,day,price,raw in (
            ("old1","2024-01-02",100,INSTALL), ("old2","2024-02-02",100,INSTALL),
            ("new1","2025-01-02",120,INSTALL), ("bad1","2025-01-05",400,SUPPLY),
            ("bad2","2025-02-05",400,SUPPLY))]
        baseline,new=self.engines(rows)
        target = position(paragraph_row(INSTALL, desc_norm=PIPE), "municipal", date(2025,4,1), "target", "")
        ref = baseline.by_unit["municipal","LF"][0]
        self.assertEqual(baseline._inflation(ref,target,lookback(target.day)), (4.0,"matched_unit_rates"))
        self.assertEqual(new._inflation(ref,target,lookback(target.day)),(1.0,"insufficient_matched_annual_rates"))
        rows.append(historical("new2","2025-02-05",140,INSTALL,desc_norm=PIPE))
        rows.append(historical("new2","2025-02-05",180,INSTALL,desc_norm=PIPE,row_id="B"))
        _,new=self.engines(rows)
        self.assertEqual(new._inflation(ref,target,lookback(target.day)),(1.4,"matched_unit_rates"))

    def test_years_cannot_compare_a_fraction_with_a_range_even_if_reference_wording_is_silent(self):
        rows=[historical(k, day, price, PIPE+suffix, desc_norm=PIPE) for k, day, price, suffix in (
            ("selected","2024-01-02",100,""),("left1","2024-02-02",100," 1/2 bedding"),
            ("left2","2024-03-02",100," 1/2 bedding"),("right1","2025-01-02",400," 1-2 bedding"),
            ("right2","2025-02-02",400," 1-2 bedding"))]
        _,new=self.engines(rows)
        target=position(paragraph_row(PIPE),"municipal",date(2025,4,1),"target","")
        self.assertEqual(new._inflation(new.by_unit["municipal","LF"][0],target,lookback(target.day)),
                         (1.0,"incompatible_annual_work_scopes"))

    def test_percentiles_are_refit_with_compatible_earlier_unit_prices(self):
        rows=[historical("seed","2025-01-01",10,SUPPLY,desc_norm=PIPE)]
        rows.extend(historical(str(i),"2025-02-01",100+i,INSTALL,desc_norm=PIPE) for i in range(10))
        baseline,new=self.engines(rows)
        old_line=self.line(baseline, INSTALL,desc_norm=PIPE)
        line=self.line(new, INSTALL,desc_norm=PIPE)
        self.assertEqual(old_line["calibration_n"],10)
        self.assertIsNotNone(old_line["unit_price_p80"])
        self.assertEqual(line["calibration_n"],0)
        self.assertIsNone(line["unit_price_p80"])
        rows.extend(historical("observed-"+str(i),"2025-03-01",110+i,INSTALL,desc_norm=PIPE) for i in range(10))
        _,new=self.engines(rows)
        line=self.line(new,INSTALL,desc_norm=PIPE)
        self.assertEqual(line["calibration_n"],10)
        self.assertGreaterEqual(line["unit_price_p80"],line["unit_price_p70"])

    def test_calibration_caches_same_family_and_unit_separately_by_target_work(self):
        rows=[historical("seed-s","2025-01-01",100,SUPPLY,desc_norm=PIPE),
              historical("seed-i","2025-01-01",100,INSTALL,desc_norm=PIPE)]
        for i in range(10):
            # Separate positions in the same source and the same unit/family.
            rows += [historical(str(i),"2025-02-01",200,SUPPLY,desc_norm=PIPE,row_id="s"),
                     historical(str(i),"2025-02-01",1500,INSTALL,desc_norm=PIPE,row_id="i")]
        a=paragraph_row(SUPPLY,desc_norm=PIPE,row_id="s")
        b=paragraph_row(INSTALL,desc_norm=PIPE,row_id="i")
        for targets in ((a,b),(b,a)):
            _,new=self.engines(rows)
            output=estimate(new,list(targets))["lines"]
            result={row["row_id"]:row for row in output}
            for label, factor in (("s",2.0),("i",15.0)):
                line=result[label]
                self.assertEqual((line["calibration_n"],line["p70_factor"],line["p80_factor"]),(10,factor,factor))
                self.assertEqual(line["calibration_work_scope_refusals"],
                                 {"market_family_unit":{"supply_only_scope":10}})
        # Replacing only supply quotations cannot affect the compatible installed-line factors.
        for r in rows:
            if r["row_id"] == "s":
                r.update(median_unit_price=5000,q25_unit_price=5000)
        _,new=self.engines(rows)
        self.assertEqual(self.line(new,INSTALL,desc_norm=PIPE)["p80_factor"],15)

    def test_unmarked_municipal_and_highway_preserve_baseline_price_and_factor_receipts(self):
        for market in ("municipal","txdot"):
            with self.subTest(market=market):
                rows=[historical(str(i),"2025-01-%02d"%(i+1),100+i,PIPE,desc_norm=PIPE,market=market)
                      for i in range(15)]
                if market == "txdot":
                    rows.append(historical("supply","2025-03-01",1000,SUPPLY,desc_norm=PIPE,market=market))
                baseline,new=self.engines(rows)
                target=[paragraph_row(PIPE,desc_norm=PIPE)]
                a=estimate(baseline,target,market=market)
                b=estimate(new,target,market=market)
                self.assertEqual(a,b)
                self.assertIsNotNone(b["lines"][0]["unit_price_p70"])

    def test_annual_refusal_identifies_the_original_payment_row(self):
        rows = [historical(k,day,price,raw,desc_norm=PIPE) for k,day,price,raw in (
            ("old1","2024-01-02",100,INSTALL),("old2","2024-02-02",100,INSTALL),
            ("new1","2025-01-02",120,INSTALL),("bad1","2025-01-05",400,SUPPLY))]
        _,new=self.engines(rows)
        line=self.line(new,INSTALL,desc_norm=PIPE)
        for ref in line["references"]:
            if ref["bid_date"].startswith("2024"):
                row,=ref["annual_work_scope_refusals"]
                self.assertEqual((row["project_key"],row["row_id"],row["matching"],row["reason"]),
                                 ("job-bad1","A","annual_adjustment","supply_only_scope"))
                self.assertEqual(ref["inflation_factor"],1.0)

    def test_corpus_text_must_agree_where_both_versions_state_incompatible_work(self):
        rows=[historical("x","2025-01-02",100,"Salvage and reinstall "+PIPE,desc_norm="Provide new "+PIPE)]
        _,new=self.engines(rows)
        result=self.line(new,"Provide new "+PIPE)
        self.assertIsNone(result["unit_price_p50"])
        self.assertEqual(result["work_scope_refusals"][0]["reason"],"conflicting_source_wording")

    def test_distinct_measurements_with_both_punctuation_forms_can_match_themselves(self):
        text = "36 RCP, 1/2 bedding with 1-2 rock"
        self.assertIsNone(scope_check(text,text))
        self.assertTrue(signature("36 RCP 1/2 bedding","36 RCP 1-2 bedding").conflict)
        self.assertEqual(scope_check(text,"36 RCP, 1-2 bedding"),"fraction_range_conflict")

    def test_one_year_cannot_pool_incompatible_physical_specifications(self):
        rows=[historical(k,day,price,PIPE+suffix,desc_norm=PIPE) for k,day,price,suffix in (
            ("ref","2024-02-02",100,""),("f","2024-03-02",60," 1/2 bedding"),
            ("r","2024-04-02",200," 1-2 bedding"),("a","2025-01-02",300,""),
            ("b","2025-02-02",300,""))]
        _,new=self.engines(rows)
        target=position(paragraph_row(PIPE),"municipal",date(2025,4,1),"target","")
        self.assertEqual(new._inflation(new.by_unit["municipal","LF"][0],target,lookback(target.day)),
                         (1.0,"incompatible_annual_work_scopes"))
