"""Verify the separation of municipal unit prices and project risk."""
import unittest
from datetime import date

from src.test_strict_project_score import contract, prediction
from src.strict_project_score import score_roster
from src.unit_project_risk import ProjectVote, development_votes, recommend_project


def project_key(name):
    return f"external/municipal/{name}.pdf"


def vote(name, ratio, opening="2024-01-01", available="2024-01-01"):
    return ProjectVote(project_key(name), date.fromisoformat(opening),
                       date.fromisoformat(available), ratio)


class UnitProjectRiskTests(unittest.TestCase):
    def test_exact_registered_ranks_and_separate_allowance(self):
        votes = [vote(str(i), i / 10) for i in range(5, 15)]
        result = recommend_project(1000, "2024-02-01", votes, market="municipal")
        self.assertEqual(result["prior_complete_projects"], 10)
        self.assertEqual(result["base_subtotal"], 1000)
        self.assertEqual(result["recommendations"]["p70"],
                         {"total": 1100, "multiplier": 1.1, "risk_allowance": 100})
        self.assertEqual(result["recommendations"]["p80"],
                         {"total": 1200, "multiplier": 1.2, "risk_allowance": 200})

    def test_same_day_future_and_self_are_unavailable(self):
        target = project_key("same")
        records = [vote(str(i), 1.2) for i in range(9)]
        records += [vote("late-publication", 1.2, available="2024-02-01"),
                    vote("future", 1.2, opening="2024-02-03", available="2024-02-03"),
                    vote("same", 1.2)]
        result = recommend_project(1000, "2024-02-01", records, market="municipal", project_key=target + "::p2t0")
        self.assertEqual(result["prior_complete_projects"], 9)
        self.assertEqual(result["recommendations"]["p70"]["held"], "insufficient_prior_complete_projects")
        result = recommend_project(None, "2024-02-02", records, market="municipal")
        self.assertIsNone(result["base_subtotal"])
        self.assertEqual(result["recommendations"]["p80"]["held"], "incomplete_eligible_subtotal")

    def test_margin_never_decreases_the_subtotal(self):
        result = recommend_project(1000, "2024-02-01", [vote(str(i), .8) for i in range(10)], market="municipal")
        self.assertEqual(result["recommendations"]["p80"],
                         {"total": 1000, "multiplier": 1, "risk_allowance": 0})

    def test_votes_use_only_complete_strict_p50_and_verified_availability(self):
        a, b = (project_key(x) for x in ("valid", "partial"))
        cases = {k: dict(contract(k), market="municipal", outcome_available="2020-05-12",
                         outcome_availability_source="Original public opening record") for k in (a, b)}
        forecasts = {a: prediction(a, 20), b: prediction(b)}
        forecasts[b]["lines"].pop(1)
        scores = score_roster([a, b], cases, {"control": forecasts})
        observed = development_votes(scores, cases, [project_key("reserved")])
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].actual_to_estimate, 100 / 80)
        self.assertEqual(observed[0].available, date(2020, 5, 12))
        with self.assertRaisesRegex(ValueError, "Reserved source"):
            development_votes(scores, cases, [a + "::p1t0"])
        del cases[a]["outcome_available"]
        self.assertFalse(development_votes(scores, cases, [project_key("reserved")]))

    def test_aliases_do_not_create_an_extra_vote(self):
        a, b = (project_key("duplicate") + s for s in ("::p1t0", "::p2t0"))
        cases = {k: dict(contract(k), market="municipal", outcome_available="2020-05-12",
                         outcome_availability_source="Original public opening record") for k in (a, b)}
        scores = score_roster([a, b], cases, {"control": {k: prediction(k) for k in cases}})
        with self.assertRaisesRegex(ValueError, "only one vote"):
            development_votes(scores, cases, [project_key("reserved")])
