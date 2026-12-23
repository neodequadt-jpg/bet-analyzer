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


class TestLiveTotalsSourceAndMenu(unittest.TestCase):
    def _snapshot(self):
        import time as _time
        now = int(_time.time())
        return {
            "sports": [
                {"id": 1, "name": "Football"},
                {"id": 100, "kind": "segment", "parentId": 1,
                 "name": "Test League"},
            ],
            "events": [{
                "id": 501, "kind": 1, "level": 1, "sportId": 100,
                "team1": "Home", "team2": "Away",
                "startTime": now + 1800, "place": "Stadium",
            }],
            "customFactors": [{
                "e": 501,
                "factors": [
                    {"f": 921, "v": 2.1},
                    {"f": 923, "v": 1.8},
                    {"f": 930, "v": 1.9, "pt": "3.5", "p": 350},
                    {"f": 931, "v": 1.9, "pt": "3.5", "p": 350},
                    {"f": 930, "v": 2.0, "pt": "2.5", "p": 250},
                    {"f": 931, "v": 1.8, "pt": "2.5", "p": 250},
                ],
            }],
        }

    def test_fetch_events_by_sport_returns_totals(self):
        from unittest import mock
        import bookmakers.fonbet_extended as fx
        with mock.patch.object(fx, "fetch_list_base", return_value=self._snapshot()):
            events = fx.fetch_events_by_sport(1, hours=1)
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual(ev["odds_home"], 2.1)
        self.assertEqual(ev["odds_away"], 1.8)
        self.assertEqual(ev["odds_total_over"], 2.0)
        self.assertEqual(ev["odds_total_under"], 1.8)
        self.assertEqual(ev["total_line"], 2.5)

    def test_format_matches_shows_total_only_when_present(self):
        import live_menu
        ev = {
            "start_ts": 1700000000, "home": "A", "away": "B",
            "league": "L", "odds_home": 2.0, "odds_away": 3.0,
            "odds_total_over": 1.95, "odds_total_under": 1.85,
            "total_line": 2.5,
        }
        text = live_menu.format_matches([ev], "football", 1)
        self.assertIn("\u0422\u043e\u0442\u0430\u043b 2.5", text)
        self.assertIn("\u0422\u0411 <code>1.95</code>", text)
        self.assertIn("\u0422\u041c <code>1.85</code>", text)
        no_total = dict(ev, odds_total_over=None, odds_total_under=None,
                        total_line=None)
        text2 = live_menu.format_matches([no_total], "football", 1)
        self.assertNotIn("\u0422\u043e\u0442\u0430\u043b", text2)

    def test_totals_keyboards_and_format(self):
        import live_menu
        sk = live_menu.totals_sport_keyboard()
        cbs = [b["callback_data"] for row in sk["inline_keyboard"] for b in row]
        self.assertIn("totals_sport:football", cbs)
        self.assertIn("back:main", cbs)
        tk = live_menu.totals_time_keyboard("football")
        tcb = [b["callback_data"] for row in tk["inline_keyboard"] for b in row]
        self.assertIn("totals_run:football:24", tcb)
        self.assertIn("totals_sport:root", tcb)
        ev = {
            "start_ts": 1700000000, "home": "A", "away": "B",
            "league": "L", "odds_total_over": 1.95,
            "odds_total_under": 1.85, "total_line": 2.5,
        }
        text = live_menu.format_totals_matches([ev], "football", 24)
        self.assertIn("\u0422\u043e\u0442\u0430\u043b 2.5", text)
        self.assertIn("\u0422\u0411 <code>1.95</code>", text)

    def test_fetch_totals_matches_filters_without_totals(self):
        import live_menu
        from unittest import mock
        with_total = {
            "start_ts": 1700000000, "home": "A", "away": "B",
            "odds_total_over": 1.95, "odds_total_under": 1.85,
            "total_line": 2.5,
        }
        without = {"start_ts": 1700000100, "home": "C", "away": "D"}
        with mock.patch.object(live_menu, "fetch_matches",
                               return_value=[with_total, without]):
            events = live_menu.fetch_totals_matches("football", 24)
        self.assertEqual(events, [with_total])

    def test_cmd_live_includes_totals(self):
        import tg_bot
        from unittest import mock
        import time as _time
        ev = {
            "home": "A", "away": "B", "start_ts": int(_time.time()) + 900,
            "odds_home": 2.0, "odds_away": 3.0,
            "odds_total_over": 1.95, "odds_total_under": 1.85,
            "total_line": 2.5, "league": "L", "place": "P",
        }
        with mock.patch.object(tg_bot, "fetch_events_by_sport",
                               return_value=[ev]):
            out = tg_bot.cmd_live(["football", "1"])
        self.assertIn("\u0422\u043e\u0442\u0430\u043b 2.5", out)
        self.assertIn("\u0422\u0411 <code>1.95</code>", out)

    def test_cmd_totals_usage_and_output(self):
        import tg_bot
        from unittest import mock
        import time as _time
        self.assertIn("\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435",
                      tg_bot.cmd_totals(["nonsense"]))
        ev = {
            "home": "A", "away": "B", "start_ts": int(_time.time()) + 900,
            "odds_total_over": 1.95, "odds_total_under": 1.85,
            "total_line": 2.5, "league": "L",
        }
        import live_menu
        with mock.patch.object(live_menu, "fetch_totals_matches",
                               return_value=[ev]):
            out = tg_bot.cmd_totals(["football", "2"])
        self.assertIn("\u0422\u043e\u0442\u0430\u043b 2.5", out)
        self.assertIn("\u0422\u0411 <code>1.95</code>", out)
        self.assertIn("A vs B", out)

    def test_totals_callback_opens_menu(self):
        import tg_bot
        from unittest import mock
        calls = []
        def fake_post(method, json_data=None, timeout=None):
            calls.append((method, json_data))
            return {"ok": True}
        with mock.patch.object(tg_bot, "tg_post", fake_post), \
             mock.patch.object(tg_bot, "TG_ADMIN_IDS", set()), \
             mock.patch.object(tg_bot, "is_premium", lambda cid: True), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True):
            tg_bot._handle_callback({
                "id": "cb1", "data": "totals_sport:root",
                "message": {"chat": {"id": 42}},
            })
        self.assertEqual([m for m, _ in calls],
                         ["answerCallbackQuery", "sendMessage"])
        kb = calls[1][1]["reply_markup"]
        cbs = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("totals_sport:football", cbs)


class TestLiveExpressChoice(unittest.TestCase):
    def _event(self, i, over=1.9, under=1.9, line=2.5):
        return {
            "home": f"H{i}", "away": f"A{i}", "start_ts": 1700000000 + i * 3600,
            "odds_home": 1.7 + i * 0.1, "odds_away": 2.2 - i * 0.05,
            "odds_total_over": over, "odds_total_under": under,
            "total_line": line, "league": "L",
        }

    def test_build_express_win_default(self):
        import live_menu
        events = [self._event(1), self._event(2), self._event(3)]
        text, legs, total = live_menu.build_express(events, "football", 24)
        self.assertIn("ЭКСПРЕСС", text)
        self.assertIn("победа", text)
        self.assertNotIn("тотал", text.lower().split("не value")[0])
        self.assertEqual(len(legs), 3)
        self.assertGreater(total, 1)

    def test_build_express_total_market(self):
        import live_menu
        events = [
            self._event(1, over=1.75, under=2.05, line=2.5),
            self._event(2, over=2.1, under=1.72, line=3.5),
            self._event(3, over=1.8, under=2.0, line=2.5),
        ]
        text, legs, total = live_menu.build_express(events, "football", 24, market="total")
        self.assertIn("ЭКСПРЕСС НА ТОТАЛ", text)
        self.assertIn("тотал больше 2.5", text)
        self.assertIn("тотал меньше 3.5", text)
        self.assertEqual(len(legs), 3)
        self.assertGreater(total, 1)
        self.assertNotIn(chr(92), text)

    def test_build_express_total_needs_totals(self):
        import live_menu
        events = [
            {"home": "A", "away": "B", "start_ts": 1, "odds_home": 1.8, "odds_away": 2.0},
            {"home": "C", "away": "D", "start_ts": 2, "odds_home": 1.9, "odds_away": 1.9},
        ]
        self.assertIsNone(live_menu.build_express(events, "football", 24, market="total"))

    def test_express_choice_keyboard(self):
        import live_menu
        kb = live_menu.express_choice_keyboard("football", 24)
        cbs = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("live_express_win:football:24", cbs)
        self.assertIn("live_express_total:football:24", cbs)
        self.assertIn("live_run:football:24", cbs)

    def test_live_express_callback_shows_choice(self):
        import tg_bot
        from unittest import mock
        calls = []
        def fake_post(method, json_data=None, timeout=None):
            calls.append((method, json_data))
            return {"ok": True}
        with mock.patch.object(tg_bot, "tg_post", fake_post), \
             mock.patch.object(tg_bot, "TG_ADMIN_IDS", set()), \
             mock.patch.object(tg_bot, "is_premium", lambda cid: True), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True):
            tg_bot._handle_callback({
                "id": "cb1", "data": "live_express:football:24",
                "message": {"chat": {"id": 42}},
            })
        self.assertEqual([m for m, _ in calls], ["answerCallbackQuery", "sendMessage"])
        kb = calls[1][1]["reply_markup"]
        cbs = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("live_express_win:football:24", cbs)
        self.assertIn("live_express_total:football:24", cbs)

    def test_live_express_total_callback_builds_total(self):
        import tg_bot
        from unittest import mock
        calls = []
        events = [self._event(1, over=1.75, under=2.05, line=2.5),
                  self._event(2, over=2.1, under=1.72, line=3.5),
                  self._event(3, over=1.8, under=2.0, line=2.5)]
        def fake_post(method, json_data=None, timeout=None):
            calls.append((method, json_data))
            return {"ok": True}
        import live_menu
        with mock.patch.object(tg_bot, "tg_post", fake_post), \
             mock.patch.object(tg_bot, "TG_ADMIN_IDS", set()), \
             mock.patch.object(tg_bot, "is_premium", lambda cid: True), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_save_express_ticket") as save_ticket, \
             mock.patch.object(live_menu, "fetch_totals_matches", return_value=events):
            tg_bot._handle_callback({
                "id": "cb2", "data": "live_express_total:football:24",
                "message": {"chat": {"id": 42}},
            })
        msg = calls[1][1]["text"]
        self.assertIn("ЭКСПРЕСС НА ТОТАЛ", msg)
        self.assertIn("тотал", msg.lower())
        save_ticket.assert_called_once()
