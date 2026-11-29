"""All scoring tests use invented contracts and bidder columns."""
import unittest

from src.strict_project_score import score_roster


def contract(key="A"):
    items = [
        ("1", "Concrete wall", "CY", 2, "base", None),
        ("2", "Fire hydrant assembly", "EA", 1, "base", "low_confidence"),
        ("3", "Mobilization", "L.S.", 1, "base", None),
        ("4", "Custom pump", "EA", 1, "base", "not_covered"),
        ("5", "Tree planting", "EA", 2, "alternate", None),
        ("6", "Extra concrete wall", "CY", 0, "base", None),
    ]
    rows = [dict(row_id=n, item_no=n, description=d, unit=u, quantity=z, bid_scope=s, status=t)
            for n, d, u, z, s, t in items]
    columns = {}
    totals = {}
    # Alpha is the original low contractor. Bravo would be cheaper on retained rows.
    for name, rates in (("Alpha", [30, 40, 5, 5, 5000, None]), ("Bravo", [15, 20, 100, 100, 1, None])):
        col = [dict(row_id=r["row_id"], quantity=r["quantity"], unit=r["unit"], unit_price=v,
                    extension=0 if v is None else r["quantity"] * v) for r, v in zip(rows, rates, strict=True)]
        columns[name] = col
        totals[name] = sum(o["extension"] for o, r in zip(col, rows, strict=True) if r["bid_scope"] == "base")
    return dict(project_key=key, official_low_bidder="Alpha", base_bid_totals=totals, quotes=columns, items=rows,
                opening="2020-04-10", opening_evidence="original_verified", original_base_scope_verified=True,
                source_url="https://example.org/issued", source_sha256="30" * 32)


def prediction(key="A", rate=30):
    lines = [dict(row_id="1", quantity=2, unit="CY", status="priced",
                  unit_price_p50=rate, unit_price_p70=rate + 1, unit_price_p80=rate + 2),
             dict(row_id="2", quantity=1, unit="EA", status="priced",
                  unit_price_p50=40, unit_price_p70=41, unit_price_p80=42),
             dict(row_id="6", quantity=0, unit="CY", status="zero_quantity", market_amount=0)]
    return dict(project_key=key, lines=lines, headline={"p50": 123456})


def single(case, receipt):
    return score_roster(["A"], {"A": case}, {"v": {"A": receipt}})["projects"]["A"]


class StrictProjectScoreTests(unittest.TestCase):
    def test_full_original_winner_not_scoped_winner_and_no_headline_allocation(self):
        case, predicted = contract(), prediction()
        r = single(case, predicted)
        self.assertEqual(r["actual"], 100)
        self.assertEqual(r["eligible_row_ids"], ["1", "2", "6"])
        self.assertEqual(set(r["excluded"]), {"3", "4", "5"})
        self.assertEqual([v["subtotal"] for v in r["versions"]["v"].values()], [100, 103, 106])
        case["quotes"]["Alpha"][4]["extension"] = 900000
        self.assertEqual(single(case, predicted)["actual"], 100)
        case["official_low_bidder"] = "Bravo"
        self.assertIn("original_hold", single(case, predicted))

    def test_project_is_one_vote_and_overlaps_are_explicit(self):
        keys = ["A", "B", "C", "D", "E"]
        cases = {k: contract(k) for k in keys[:-1]}
        early = {k: prediction(k, rate) for k, rate in (("A", 20), ("B", 45), ("C", 30))}
        later = {k: prediction(k, rate) for k, rate in (("A", 50), ("B", 35), ("D", 30))}
        later["B"]["lines"][0]["unit_price_p80"] = None
        out = score_roster(keys, cases, {"first": early, "second": later})
        self.assertEqual(out["roster_size"], 5)
        p50 = out["summary"]["p50"]["pairwise"][0]
        self.assertEqual(p50["projects"], ["A", "B"])
        self.assertEqual(p50["only_complete"], {"first": ["C"], "second": ["D"]})
        self.assertEqual(p50["neither_complete"], ["E"])
        self.assertEqual(p50["metrics"]["first"], {"n": 2, "median_absolute_error": .25,
                                                   "median_signed_error": (.3 - .2) / 2, "at_or_above": 1,
                                                   "not_under_rate": .5, "under": 1,
                                                   "median_overshoot_when_not_under": .3,
                                                   "median_shortfall_when_under": .2})
        self.assertEqual(p50["metrics"]["second"]["not_under_rate"], 1)
        self.assertEqual(p50["change_counts"], {"improved": 1, "worsened": 1, "tied": 0})
        p80 = out["summary"]["p80"]["pairwise"][0]
        self.assertEqual(p80["projects"], ["A"])
        self.assertEqual(p80["only_complete"]["first"], ["B", "C"])
        self.assertEqual(out["projects"]["E"]["original_hold"], "missing_original")

    def test_eligible_unit_accuracy_is_separate_from_complete_project_accuracy(self):
        case = contract()
        case["quotes"]["Alpha"][1].update(unit_price=0, extension=0)
        case["base_bid_totals"]["Alpha"] -= 40
        control, candidate = prediction(rate=27), prediction(rate=24)
        candidate["lines"].pop(1)
        result = score_roster(["A"], {"A": case}, {"control": {"A": control},
                                                  "candidate": {"A": candidate}})
        pair = result["summary"]["p50"]["pairwise"][0]
        self.assertFalse(pair["projects"])
        self.assertIsNone(pair["metrics"]["candidate"]["median_overshoot_when_not_under"])
        self.assertEqual(pair["unit_accuracy"], {
            "verified_positive_positions": 1, "common_positive_positions": 1,
            "verified_zero_positions": 1, "projects_with_comparable_positions": 1,
            "project_balanced_median_absolute_unit_error": {"control": .1, "candidate": .2},
        })

    def test_held_source_and_unpriced_or_declined_line_never_become_partial(self):
        receive = prediction()
        for value in (None, "UNKNOWN", "100 CY", "LF"):
            c = contract()
            c["quotes"]["Alpha"][0]["unit"] = value
            self.assertIn("original_hold", single(c, receive))
        c = contract()
        c["items"][0]["bid_scope"] = "unexplained"
        self.assertIn("original_hold", single(c, receive))
        c = contract()
        del c["items"][0]["bid_scope"]
        self.assertIn("original_hold", single(c, receive))
        c = contract()
        c["base_bid_totals"]["Alpha"] += 1
        self.assertIn("original_hold", single(c, receive))
        c = contract()
        c["items"][0]["quantity"] = None
        self.assertIn("original_hold", single(c, receive))
        c = contract()
        c["original_base_scope_verified"] = False
        self.assertIn("original_hold", single(c, receive))
        for change in ({"unit_price_p50": None}, {"status": "not_covered"}, {"unit": "CF"},
                       {"quantity": 1}, {"amount_p50": 999}):
            p = prediction()
            p["lines"][0].update(change)
            result = single(contract(), p)["versions"]["v"]["p50"]
            self.assertNotIn("subtotal", result)
            self.assertIn("1", result["positions"])
        p = prediction()
        p["lines"].pop(1)
        self.assertIn("2", single(contract(), p)["versions"]["v"]["p80"]["positions"])

    def test_unknown_and_zero_quantity_and_printed_zero_price(self):
        c, p = contract(), prediction()
        p["lines"][-1]["market_amount"] = 1
        self.assertIn("6", single(c, p)["versions"]["v"]["p50"]["positions"])
        p = prediction()
        p["lines"][0].update(unit_price_p50=0, amount_p50=0)
        self.assertEqual(single(c, p)["versions"]["v"]["p50"]["subtotal"], 40)
        c["quotes"]["Alpha"][1].update(unit_price=0, extension=0)
        c["base_bid_totals"]["Alpha"] -= 40
        self.assertEqual(single(c, p)["actual"], 60)
        c["quotes"]["Alpha"][0].update(unit_price=0, extension=0)
        c["base_bid_totals"]["Alpha"] -= 60
        self.assertEqual(single(c, p)["original_hold"], "nonpositive_actual_eligible_subtotal")

    def test_verified_issued_extensions_validate_unrounded_unit_multiplication(self):
        p = prediction()
        p["lines"][0].update(unit_price_p50=29.998, amount_p50=60)
        self.assertAlmostEqual(single(contract(), p)["versions"]["v"]["p50"]["subtotal"], 99.996)
        p["eligible_subtotal"] = {"p50": 90}
        self.assertEqual(single(contract(), p)["versions"]["v"]["p50"]["held"],
                         "issued_eligible_subtotal_does_not_reconcile")

    def test_explicit_base_only_attestation_and_conflicting_units(self):
        case = contract()
        case["scope_form"] = "base_only"
        self.assertIn("original_hold", single(case, prediction()))
        case["items"].pop(4)
        for column in case["quotes"].values():
            column.pop(4)
        for item in case["items"]:
            del item["bid_scope"]
        self.assertEqual(single(case, prediction())["actual"], 100)
        case["items"][2]["unit_raw"] = "EA"
        self.assertIn("original_hold", single(case, prediction()))

    def test_missing_or_misdirected_receipt_and_no_paired_jobs(self):
        c = contract()
        wrong = prediction("other")
        out = score_roster(["A"], {"A": c}, {"u": {"A": wrong}, "v": {}})
        self.assertEqual(out["summary"]["p50"]["all_common"]["metrics"]["u"]["median_absolute_error"], None)
        self.assertEqual(out["projects"]["A"]["versions"]["u"]["p50"]["held"], "forecast_project_key_mismatch")
        self.assertRaises(ValueError, score_roster, ["A", "A"], {"A": c}, {"v": {}})
        self.assertRaises(ValueError, score_roster, ["A"], {"B": c}, {"v": {}})
