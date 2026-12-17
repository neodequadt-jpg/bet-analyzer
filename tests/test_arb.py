import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scoring.arb import find_arbitrage, filter_new_arbs, cleanup_seen, format_arbitrage


def _market():
    return {
        "status": "ok",
        "event": {"home": "A", "away": "B", "league": "L", "sport": "football", "kickoff": "2026-12-17T19:00:00Z"},
        "consensus": {
            "home": {"bookmaker_odds": {"Bk1": 2.2, "Bk2": 2.1}, "line": None},
            "draw": {"bookmaker_odds": {"Bk1": 3.6, "Bk2": 3.5}, "line": None},
            "away": {"bookmaker_odds": {"Bk1": 3.5, "Bk2": 3.8}, "line": None},
        },
    }


class TestArb(unittest.TestCase):
    def test_finds_1x2_arb(self):
        arbs = find_arbitrage([_market()], bank=1000)
        self.assertEqual(len(arbs), 1)
        a = arbs[0]
        self.assertEqual(a.market, "1x2")
        self.assertGreater(a.edge, 0)
        self.assertAlmostEqual(sum(l.stake for l in a.legs), 1000, places=0)
        self.assertTrue(all(l.payout > 1000 for l in a.legs))

    def test_no_arb_when_margin_positive(self):
        m = _market()
        m["consensus"]["home"]["bookmaker_odds"] = {"Bk1": 1.9}
        m["consensus"]["draw"]["bookmaker_odds"] = {"Bk1": 3.2}
        m["consensus"]["away"]["bookmaker_odds"] = {"Bk1": 3.2}
        self.assertEqual(find_arbitrage([m]), [])

    def test_finds_total_arb(self):
        m = {
            "status": "ok",
            "event": {"home": "C", "away": "D", "league": "L2", "sport": "football", "kickoff": "2026-12-17T20:00:00Z"},
            "consensus": {
                "over_2.5": {"bookmaker_odds": {"Bk1": 2.15}, "line": 2.5},
                "under_2.5": {"bookmaker_odds": {"Bk2": 2.05}, "line": 2.5},
            },
        }
        arbs = find_arbitrage([m], bank=1000)
        self.assertEqual(len(arbs), 1)
        self.assertEqual(arbs[0].market, "total")
        self.assertEqual(arbs[0].line, 2.5)

    def test_dedup_filters_seen(self):
        arbs = find_arbitrage([_market()], bank=1000)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "seen.json")
            fresh1 = filter_new_arbs(arbs, path=path, now=1000.0, ttl=1800)
            fresh2 = filter_new_arbs(arbs, path=path, now=1100.0, ttl=1800)
            fresh3 = filter_new_arbs(arbs, path=path, now=3000.0, ttl=1800)
        self.assertEqual(len(fresh1), 1)
        self.assertEqual(len(fresh2), 0)
        self.assertEqual(len(fresh3), 1)

    def test_cleanup_seen(self):
        seen = {"a": 100.0, "b": 2000.0}
        self.assertEqual(cleanup_seen(seen, now=2001.0, ttl=100), {"b": 2000.0})

    def test_format_empty(self):
        text = format_arbitrage([], bank=1000)
        self.assertIn("вилок не найдено", text.lower())


if __name__ == "__main__":
    unittest.main()
