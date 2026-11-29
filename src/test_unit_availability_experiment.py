"""Time, provenance and unit pricing invariants for witnessed additional bid grids."""
from datetime import date
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .test_unit_only_estimator import estimate
from .test_unit_pricing_experiment import paragraph_row, quoted
from .test_unit_wording_fallback import historical
from .unit_availability_experiment import AvailabilityExperiment, REGISTERED_LOOKUP, VERIFIED_POSITIONS
from .unit_only_estimator import lookback, position
from .unit_pricing_experiment import UnitPricingExperiment
from .unit_source_identity import source_identity


PIPE = "36 RCP"


def digest(records):
    payload = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def added(key, opening, release, price, description=PIPE, **more):
    return historical(key, opening, price, description, availability_class="verified_addition",
                      available_by=release, original_bid_date=opening[:4] + "-01-01",
                      original_date_precision="approx", **more)


def write_inputs(folder, rows):
    ledger = {}
    for row in rows:
        if row.get("availability_class") not in VERIFIED_POSITIONS:
            row.setdefault("availability_class", "baseline_proxy")
            row.setdefault("original_bid_date", row["bid_date"])
            row.setdefault("original_date_precision", row["date_precision"])
            continue
        project = row["project_key"]
        grid = [{"exhibit": "Public bid grid", "key": project, "date": row["available_by"]}]
        opening = [{"exhibit": "Public opening record", "key": project, "date": row["bid_date"]}]
        row.update(availability_provenance=digest(grid), verified_opening_provenance=digest(opening))
        ids = ledger.get(project, {}).get("admitted_row_ids", []) + [row["row_id"]]
        ledger[project] = dict(admitted_row_ids=ids, positions=len(ids), project_key=project, bid_date=row["bid_date"], available_by=row["available_by"],
                               source_identity=source_identity("municipal", project), opening_evidence=opening,
                               availability_evidence=grid, availability_provenance=digest(grid),
                               verified_opening_provenance=digest(opening),
                               new_original_positions=row["availability_class"] == "verified_new_position")
    quoted(folder, rows)
    content = dict(preregistered_lookup_sha256=REGISTERED_LOOKUP, admitted_sources=ledger)
    (folder / "source-ledger.json").write_text(json.dumps(content))
    return content


class UnitAvailabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def engine(self, rows):
        write_inputs(self.folder, rows)
        return AvailabilityExperiment(self.folder)

    def line(self, engine, day, issue=None, desc=PIPE, **kwargs):
        return estimate(engine, [paragraph_row(desc)], day=day, issue_date=issue, **kwargs)["lines"][0]

    def test_recovered_position_in_an_existing_project_waits_for_publication(self):
        original = historical("source", "2024-06-01", 97, "24 RCP")
        new = added("source", "2024-06-01", "2024-07-01", 123, row_id="restored")
        new.update(availability_class="verified_new_position", original_bid_date="",
                   original_date_precision="")
        engine = self.engine([original, new])
        self.assertEqual(self.line(engine, "2024-07-01", desc="24 RCP")["unit_price_p50"], 97)
        self.assertIsNone(self.line(engine, "2024-07-01")["unit_price_p50"])
        line = self.line(engine, "2024-07-02")
        self.assertEqual(line["unit_price_p50"], 123)
        ref, = line["references"]
        self.assertEqual(ref["availability_class"], "verified_new_position")
        self.assertEqual(ref["original_date_precision"], "")

        with self.assertRaisesRegex(ValueError, "cannot replace an observation"):
            self.engine([dict(new, original_date_precision="precise")])

    def test_delayed_publication_cannot_supply_a_direct_or_alias_quote_on_or_before_release(self):
        for desc, mode in ((PIPE, "strict"), ("36 reinforced concrete pipe", "exact_alias_fallback")):
            with self.subTest(mode=mode):
                engine=self.engine([added("addition","2024-12-01","2025-03-01",33.123456789,desc)])
                for day, issue in (("2024-11-30",None),("2024-12-01",None),("2025-03-01",None),
                                   ("2025-05-01","2025-03-01"),("2025-03-01","2025-12-01")):
                    self.assertIsNone(self.line(engine,day,issue)["unit_price_p50"])
                line=self.line(engine,"2025-05-01","2025-03-02")
                ref,=line["references"]
                self.assertEqual(line["unit_price_p50"],33.123456789)
                self.assertEqual((ref["matching"],ref["bid_date"],ref["available_by"],ref["availability_class"]),
                                 (mode,"2024-12-01","2025-03-01","verified_addition"))
                self.assertEqual(ref["original_date_precision"],"approx")
                self.assertEqual(len(ref["availability_provenance"]),64)

    def test_rank_and_two_year_window_use_opening_not_recent_release_or_early_forecast_issue(self):
        rows=[added("stale","2023-03-31","2025-02-01",900),
              added("old","2024-03-01","2025-03-20",800),
              historical("a","2024-11-01",10,PIPE),historical("b","2024-12-01",20,PIPE),
              historical("c","2025-01-01",30,PIPE),historical("issue-day","2025-03-28",1000,PIPE),
              historical("future","2025-03-30",1000,PIPE)]
        engine=self.engine(rows)
        line=self.line(engine,"2025-04-01","2025-03-28")
        self.assertEqual(line["available_projects"],4)
        self.assertEqual([r["project_key"] for r in line["references"]],["job-c","job-b","job-a"])
        self.assertEqual(line["unit_price_p50"],20)
        result=estimate(engine,[paragraph_row(PIPE)],day="2025-04-01",issue_date="2025-03-28")
        self.assertEqual(result["information_cutoff"],"2025-03-28")

    def test_adjacent_year_index_requires_every_grid_to_be_public_at_the_actual_issue(self):
        rows=[historical("old1","2024-11-01",100,PIPE),historical("old2","2024-12-01",100,PIPE),
              historical("recent1","2025-01-01",110,PIPE),historical("recent2","2025-01-02",130,PIPE),
              added("soon","2025-01-03","2025-04-01",400),
              added("late","2025-01-04","2025-04-30",600)]
        engine=self.engine(rows)
        # This forecast is for May, but the same-day April release must not enter its March/April issue.
        before=self.line(engine,"2025-05-01","2025-04-01")
        old=next(r for r in before["references"] if r["bid_date"].startswith("2024"))
        self.assertEqual((old["inflation_factor"],old["inflation_basis"]), (1.2,"matched_unit_rates"))
        reference=engine.by_unit["municipal","LF"][0]
        for month, day, expected in ((4,1,1.2),(4,2,1.3),(5,1,2.65)):
            target=position(paragraph_row(PIPE),"municipal",date(2025,month,day),"target",None)
            self.assertEqual(engine._inflation(reference,target,lookback(target.day))[0], expected)

    def test_historical_denominators_use_original_openings_and_numerators_release_in_order(self):
        rows=[historical("anchor","2025-01-01",10,PIPE),
              added("opens-first","2025-01-02","2025-01-30",90),
              added("delayed","2025-01-10","2025-03-01",100),
              historical("timely","2025-02-05",100,PIPE)]
        engine=self.engine(rows)
        line=self.line(engine,"2025-04-02","2025-03-01")
        self.assertEqual(line["calibration_n"],2)
        early=list(engine.residuals["municipal","LF","storm_pipe"])
        self.assertEqual([(day.isoformat(),ratio) for day,_,ratio in early],[("2025-01-30",9),("2025-02-05",2)])
        # On March 2 the delayed numerator becomes available. Its January 10
        # denominator was 10, even though January's later-issued grid has since arrived.
        self.assertEqual(self.line(engine,"2025-04-02","2025-03-02")["calibration_n"],3)
        later=engine.residuals["municipal","LF","storm_pipe"]
        self.assertEqual((later[-1][0].isoformat(), later[-1][2]),("2025-03-01",10))
        self.assertEqual(self.line(engine,"2025-04-02","2025-01-30")["calibration_n"],0)
        self.assertEqual(self.line(engine,"2025-03-01")["calibration_n"],2)

    def test_genuine_upper_percentiles_do_not_use_late_numerators(self):
        rows=[historical("anchor","2025-01-01",10,PIPE)]
        rows.extend(added(str(i),"2025-02-01","2025-03-15" if i==9 else "2025-02-09",20+i)
                    for i in range(10))
        engine=self.engine(rows)
        line=self.line(engine,"2025-04-02","2025-03-15")
        self.assertEqual(line["calibration_n"],9)
        self.assertIsNone(line["unit_price_p80"])
        line=self.line(engine,"2025-04-02","2025-03-16")
        self.assertEqual(line["calibration_n"],10)
        self.assertEqual((line["p70_factor"],line["p80_factor"]),(2.6,2.7))

    def test_verified_additions_share_contract_identity_across_pages_and_avoid_self_references(self):
        packet="external/example/tab.pdf"
        rows=[added("a","2025-01-04","2025-02-14",100,project_key=packet+"::p1t0"),
              added("b","2025-01-04","2025-02-14",500,project_key=packet+"::p2t0"),
              historical("anchor","2025-01-01",50,PIPE)]
        engine=self.engine(rows)
        result=self.line(engine,"2025-04-02")
        self.assertEqual((result["reference_projects"],result["unit_price_p50"],result["calibration_n"]),(2,75,1))
        with self.assertRaisesRegex(ValueError,"must precede"):
            self.line(engine,"2025-04-02",project_key=packet+"::p3t0")
        target=position(paragraph_row(PIPE),"municipal",date(2025,4,2),packet+"::p3t0",None)
        self.assertEqual(engine._reference(target,True)[0],50)
        self.assertEqual(engine._as_of_factors("municipal","LF","storm_pipe",target.day,target.source_id)[2],0)

    def test_unknown_source_bad_date_or_tampered_evidence_fails_closed_before_reading_rates(self):
        row=added("x","2025-01-04","2025-02-01","unread")
        ledger=write_inputs(self.folder,[row])
        for changed,pattern in ((dict(available_by="2025-01-04"),"disagrees"),
                                (dict(project_key="not-in-ledger"),"outside"),
                                (dict(row_id="alternate"),"outside its witnessed base schedule"),
                                (dict(availability_class="baseline_proxy"),"altered dates"),
                                (dict(original_date_precision="precise"),"imprecise"),
                                (dict(market="txdot"),"municipal")):
            with self.subTest(changed=changed):
                quoted(self.folder,[dict(row,**changed)])
                with self.assertRaisesRegex(ValueError,pattern):
                    AvailabilityExperiment(self.folder)
        ledger["admitted_sources"]["job-x"]["availability_evidence"]=[{"unrelated":True}]
        (self.folder/"source-ledger.json").write_text(json.dumps(ledger))
        with self.assertRaisesRegex(ValueError,"digest disagrees"):
            AvailabilityExperiment(self.folder)
        with self.assertRaisesRegex(ValueError,"before opening"):
            self.engine([added("x","2025-02-02","2025-01-01","unread")])

    def test_no_additions_reproduces_every_existing_price_factor_and_reference(self):
        rows=[historical(str(i),"2025-01-%02d"%(i+1),100+i,PIPE) for i in range(22)]
        rows.extend((historical("ls","2025-02-01","unread",PIPE,unit="LS"),
                     historical("nc","2025-02-02","unread",PIPE,status="Not Covered"),
                     historical("approx","2025-02-02","unread",PIPE,date_precision="approx")))
        engine=self.engine(rows)
        baseline=UnitPricingExperiment(self.folder,"median","safe_alias")
        a=estimate(engine,[paragraph_row(PIPE)])
        a.pop("information_cutoff")
        self.assertEqual(a, estimate(baseline,[paragraph_row(PIPE)]))
        self.assertIsNotNone(a["headline"]["p80"])

    def test_scope_and_two_year_boundary_apply_after_source_identity_is_witnessed(self):
        valid = added("boundary","2023-04-01","2024-01-01",87)
        rows = [valid, added("outside","2023-03-31","2025-01-01",555),
                added("ls","2025-01-04","2025-01-20","unread",unit="LS"),
                added("uncovered","2025-01-05","2025-01-20","unread",status="Not Covered")]
        engine = self.engine(rows)
        line = self.line(engine,"2025-04-01","2025-03-01")
        self.assertEqual((line["reference_projects"],line["unit_price_p50"]),(1,87))
        self.assertEqual(engine.provenance()["verified_added_rows"],2)

    def test_conflicting_contract_openings_cannot_be_reconciled_by_an_alternate_page_id(self):
        rows = [added("a","2025-01-01","2025-02-01",80,project_key="external/sample/job.pdf::p1"),
                added("b","2025-01-03","2025-02-01",90,project_key="external/sample/job.pdf::p2")]
        with self.assertRaisesRegex(ValueError,"conflicting bid openings"):
            self.engine(rows)
