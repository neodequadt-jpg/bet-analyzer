"""Unit tests for over/under totals market support (no network)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bookmakers.parser import OddsEvent
from bookmakers.fonbet_api import extract_total_market
from bookmakers.theoddsapi_provider import _convert_events
from market.consensus import (
    build_consensus,
    consensus_per_bookmaker,
    evaluate_event,
)
from scoring.ev import evaluate_value


def make_event(bk, h=2.0, d=4.0, a=4.0, over=None, under=None, line=None):
    return OddsEvent(
        event_id="total_test",
        sport="football",
        league="EPL",
        home="Arsenal",
        away="Chelsea",
        kickoff_iso="2026-12-20T15:00:00+03:00",
        bookmaker=bk,
        odds_home=h,
        odds_draw=d,
        odds_away=a,
        odds_total_over=over,
        odds_total_under=under,
        total_line=line,
    )


class TestTotalConsensus(unittest.TestCase):
    def test_total_consensus_keys_and_probs(self):
        events = [
            make_event("Фонбет", over=2.0, under=2.0, line=2.5),
            make_event("Винлайн", over=2.0, under=2.0, line=2.5),
        ]
        result = build_consensus(events)
        self.assertIn("over_2.5", result)
        self.assertIn("under_2.5", result)
        self.assertAlmostEqual(result["over_2.5"].consensus_prob, 0.5, places=4)
        self.assertAlmostEqual(result["under_2.5"].consensus_prob, 0.5, places=4)
        self.assertEqual(result["over_2.5"].sources, 2)
        self.assertEqual(result["over_2.5"].line, 2.5)
        self.assertEqual(result["over_2.5"].bookmaker_odds["Фонбет"], 2.0)

    def test_total_two_way_devig(self):
        events = [
            make_event("Фонбет", over=1.8, under=2.2, line=2.5),
            make_event("Винлайн", over=1.8, under=2.2, line=2.5),
        ]
        result = build_consensus(events)
        raw = [1 / 1.8, 1 / 2.2]
        expected_over = raw[0] / sum(raw)
        self.assertAlmostEqual(result["over_2.5"].consensus_prob, round(expected_over, 4), places=4)
        self.assertAlmostEqual(
            result["over_2.5"].consensus_prob + result["under_2.5"].consensus_prob,
            1.0,
            places=3,
        )

    def test_multiple_lines_are_separate(self):
        events = [
            make_event("Фонбет", over=1.9, under=1.9, line=2.5),
            make_event("Винлайн", over=1.9, under=1.9, line=2.5),
            make_event("Лига Ставок", over=2.1, under=1.7, line=3.5),
            make_event("PARI", over=2.1, under=1.7, line=3.5),
        ]
        result = build_consensus(events)
        self.assertIn("over_2.5", result)
        self.assertIn("over_3.5", result)
        self.assertEqual(result["over_3.5"].sources, 2)
        self.assertEqual(result["over_3.5"].line, 3.5)

    def test_total_left_one_out(self):
        events = [
            make_event("Фонбет", over=2.0, under=2.0, line=2.5),
            make_event("Винлайн", over=2.0, under=2.0, line=2.5),
            make_event("PARI", over=2.0, under=2.0, line=2.5),
        ]
        result = consensus_per_bookmaker(events)
        self.assertIn("over_2.5", result["Фонбет"])
        self.assertEqual(result["Фонбет"]["over_2.5"].sources, 2)
        self.assertEqual(set(result["Фонбет"]["over_2.5"].bookmaker_odds), {"Винлайн", "PARI"})

    def test_best_odds_total_excludes_exchange(self):
        events = [
            make_event("Фонбет", over=2.0, under=2.0, line=2.5),
            make_event("Smarkets", over=2.2, under=2.2, line=2.5),
        ]
        out = evaluate_event(events)
        self.assertIn("over_2.5", out["best_odds"])
        self.assertEqual(out["best_odds"]["over_2.5"]["bookmaker"], "Фонбет")


class TestTotalValue(unittest.TestCase):
    def _four_bk_total_events(self):
        # Pinnacle/others fair 50/50; Фонбет gives 2.12 on over -> EV=6%.
        return [
            make_event("Pinnacle", h=2.0, d=4.0, a=4.0, over=2.0, under=2.0, line=2.5),
            make_event("Винлайн", h=2.0, d=4.0, a=4.0, over=2.0, under=2.0, line=2.5),
            make_event("PARI", h=2.0, d=4.0, a=4.0, over=2.0, under=2.0, line=2.5),
            make_event("Фонбет", h=2.0, d=4.0, a=4.0, over=2.12, under=1.88, line=2.5),
        ]

    def test_total_value_with_sharp_book(self):
        market = evaluate_event(self._four_bk_total_events())
        vbs = evaluate_value(market)
        total_vbs = [vb for vb in vbs if vb.outcome == "over_2.5"]
        self.assertEqual(len(total_vbs), 1)
        vb = total_vbs[0]
        self.assertEqual(vb.bookmaker, "Фонбет")
        self.assertAlmostEqual(vb.ev, 0.06, places=2)
        self.assertEqual(vb.line, 2.5)

    def test_mixed_markets_do_not_contaminate_devig(self):
        market = evaluate_event(self._four_bk_total_events())
        vbs = evaluate_value(market)
        over_vb = next(vb for vb in vbs if vb.outcome == "over_2.5")
        self.assertAlmostEqual(over_vb.true_prob, 0.5, places=4)
        self.assertAlmostEqual(over_vb.ev, 0.06, places=2)


class TestSourceParsing(unittest.TestCase):
    def test_fonbet_extract_total_prefers_2_5(self):
        factors = [
            {"f": 930, "v": 1.8, "pt": "3.5", "p": 350},
            {"f": 931, "v": 2.0, "pt": "3.5", "p": 350},
            {"f": 930, "v": 1.95, "pt": "2.5", "p": 250},
            {"f": 931, "v": 1.85, "pt": "2.5", "p": 250},
        ]
        over, under, line = extract_total_market(factors, 2.5)
        self.assertEqual((over, under, line), (1.95, 1.85, 2.5))

    def test_fonbet_extract_missing_pair(self):
        factors = [{"f": 930, "v": 1.95, "pt": "2.5", "p": 250}]
        self.assertEqual(extract_total_market(factors, 2.5), (None, None, None))

    def test_theoddsapi_parses_totals(self):
        data = [
            {
                "id": "m1",
                "sport_key": "soccer_epl",
                "home_team": "Everton",
                "away_team": "Chelsea",
                "commence_time": "2026-10-20T16:00:00Z",
                "bookmakers": [
                    {
                        "key": "pinnacle",
                        "title": "Pinnacle",
                        "markets": [
                            {
                                "key": "h2h",
                                "outcomes": [
                                    {"name": "Everton", "price": 3.29},
                                    {"name": "Draw", "price": 3.70},
                                    {"name": "Chelsea", "price": 2.18},
                                ],
                            },
                            {
                                "key": "totals",
                                "outcomes": [
                                    {"name": "Over", "price": 1.95, "point": 2.5},
                                    {"name": "Under", "price": 1.85, "point": 2.5},
                                ],
                            },
                        ],
                    }
                ],
            }
        ]
        events = _convert_events(data)
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertEqual(e.odds_total_over, 1.95)
        self.assertEqual(e.odds_total_under, 1.85)
        self.assertEqual(e.total_line, 2.5)

    def test_human_outcome_total_label(self):
        import tg_bot
        self.assertEqual(tg_bot._human_outcome("over_2.5", "A", "B"), "тотал больше 2.5")
        self.assertEqual(tg_bot._human_outcome("under_3.5", "A", "B"), "тотал меньше 3.5")


if __name__ == "__main__":
    unittest.main()
