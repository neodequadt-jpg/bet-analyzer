"""Offline tests for the odds x stake payout calculator."""

import json
import os
import sys
import unittest
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tg_bot
import live_menu
from scoring.calculator import (
    CalculatorError,
    PayoutResult,
    calc_payout,
    parse_calc_input,
)


def _callbacks(kb):
    return [b["callback_data"] for row in kb["inline_keyboard"] for b in row]


class TestParseCalcInput(unittest.TestCase):
    def test_space_separated(self):
        self.assertEqual(parse_calc_input("2.5 1000"), (2.5, 1000.0))

    def test_star(self):
        self.assertEqual(parse_calc_input("2.5 * 1000"), (2.5, 1000.0))

    def test_multiply_sign_comma_decimal(self):
        self.assertEqual(parse_calc_input("2,5 × 1000"), (2.5, 1000.0))

    def test_command_prefix(self):
        self.assertEqual(parse_calc_input("/calc 2.5 * 1000"), (2.5, 1000.0))

    def test_x_and_cyrillic_ha(self):
        self.assertEqual(parse_calc_input("2.5x1000"), (2.5, 1000.0))
        self.assertEqual(parse_calc_input("2.5 х 1000"), (2.5, 1000.0))

    def test_currency_suffix(self):
        self.assertEqual(parse_calc_input("2.5 * 1000 ₽"), (2.5, 1000.0))
        self.assertEqual(parse_calc_input("2.5 1000 руб"), (2.5, 1000.0))

    def test_invalid_shapes_raise_format(self):
        for raw in ("", "2.5", "2.5 1000 3", "abc 100", "2.5 1000 extra", "/calc"):
            with self.subTest(raw=raw):
                with self.assertRaises(CalculatorError) as ctx:
                    parse_calc_input(raw)
                self.assertEqual(ctx.exception.code, "format")


class TestCalcPayout(unittest.TestCase):
    def test_basic_payout(self):
        res = calc_payout(2.5, 1000)
        self.assertIsInstance(res, PayoutResult)
        self.assertAlmostEqual(res.total, 2500.0)
        self.assertAlmostEqual(res.profit, 1500.0)

    def test_decimal_payout(self):
        res = calc_payout(1.8, 500)
        self.assertAlmostEqual(res.total, 900.0)
        self.assertAlmostEqual(res.profit, 400.0)

    def test_invalid_odds(self):
        for odds in (1, 0, -2, float("nan"), float("inf")):
            with self.subTest(odds=odds):
                with self.assertRaises(CalculatorError) as ctx:
                    calc_payout(odds, 100)
                self.assertEqual(ctx.exception.code, "odds")

    def test_invalid_stake(self):
        for stake in (0, -100, float("nan"), float("inf")):
            with self.subTest(stake=stake):
                with self.assertRaises(CalculatorError) as ctx:
                    calc_payout(2.5, stake)
                self.assertEqual(ctx.exception.code, "stake")

    def test_overflow_is_rejected(self):
        with self.assertRaises(CalculatorError) as ctx:
            calc_payout(1e308, 1e308)
        self.assertEqual(ctx.exception.code, "format")


class TestCmdCalc(unittest.TestCase):
    def setUp(self):
        tg_bot._LANG.clear()

    def tearDown(self):
        tg_bot._LANG.clear()

    def test_result_contains_formula_and_profit(self):
        out = tg_bot.cmd_calc("/calc 2.5 1000", chat_id=1)
        self.assertIn("2.5 × 1000 = 2500", out)
        self.assertIn("+1500", out)

    def test_result_comma_decimal(self):
        out = tg_bot.cmd_calc("/calc 2,5 * 1000", chat_id=1)
        self.assertIn("2.5 × 1000 = 2500", out)

    def test_usage_when_no_args(self):
        out = tg_bot.cmd_calc("/calc", chat_id=1)
        self.assertIn("Формула", out)
        self.assertIn("/calc 2.5 1000", out)

    def test_error_format(self):
        out = tg_bot.cmd_calc("/calc only-one", chat_id=1)
        self.assertIn("Нужны два числа", out)

    def test_error_odds(self):
        out = tg_bot.cmd_calc("/calc 1 1000", chat_id=1)
        self.assertIn("больше 1", out)

    def test_error_stake(self):
        out = tg_bot.cmd_calc("/calc 2.5 0", chat_id=1)
        self.assertIn("больше 0", out)

    def test_english_localization(self):
        tg_bot._set_lang(55, "en")
        out = tg_bot.cmd_calc("/calc 2 500", chat_id=55)
        self.assertIn("Total", out)
        self.assertIn("2 × 500 = 1000", out)

    def test_dispatch_passes_calc_args(self):
        with mock.patch.object(tg_bot, "_LAST_CHAT_ID", 1):
            out = tg_bot.dispatch("/calc 2.5 * 1000")
        self.assertIn("2.5 × 1000 = 2500", out)


class TestCalculatorUI(unittest.TestCase):
    def setUp(self):
        tg_bot._LANG.clear()

    def tearDown(self):
        tg_bot._LANG.clear()

    def test_main_keyboard_has_calc_button(self):
        kb = tg_bot.get_main_keyboard(1)
        self.assertIn("calc", _callbacks(kb))

    def test_main_keyboard_calc_label_changes_with_lang(self):
        ru = [b["text"] for row in tg_bot.get_main_keyboard(1)["inline_keyboard"]
              for b in row if b["callback_data"] == "calc"]
        tg_bot._set_lang(1, "en")
        en = [b["text"] for row in tg_bot.get_main_keyboard(1)["inline_keyboard"]
              for b in row if b["callback_data"] == "calc"]
        self.assertEqual(len(ru), 1)
        self.assertEqual(len(en), 1)
        self.assertNotEqual(ru, en)

    def test_welcome_mentions_calc(self):
        self.assertIn("/calc", tg_bot.WELCOME_TEXT)
        self.assertIn("/calc", tg_bot.get_welcome_text(1))
        tg_bot._set_lang(1, "en")
        self.assertIn("/calc", tg_bot.get_welcome_text(1))

    def test_express_keyboard_has_calc(self):
        kb = tg_bot._express_keyboard()
        self.assertIn("justify_last", _callbacks(kb))
        self.assertIn("calc", _callbacks(kb))

    def test_live_menu_keyboards_have_calc(self):
        keyboards = [
            live_menu.sport_keyboard(),
            live_menu.totals_sport_keyboard(),
            live_menu.time_keyboard("football"),
            live_menu.totals_time_keyboard("football"),
            live_menu.result_keyboard("football", 24),
            live_menu.totals_result_keyboard("football", 24),
            live_menu.express_choice_keyboard("football", 24),
        ]
        for kb in keyboards:
            self.assertIn("calc", _callbacks(kb))

    def test_value_keyboard_keeps_calc_pinned_under_limit(self):
        now = int(__import__("time").time()) + 3600
        results = [{
            "event": {
                "home": f"Команда {i}", "away": f"Гости {i}",
                "league": "Test League", "kickoff": now + i * 60,
            },
            "value_bets": [],
        } for i in range(120)]
        with mock.patch.object(tg_bot, "build_pipeline", lambda: results):
            _text, kb = tg_bot.cmd_value()
        size = len(json.dumps(kb, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8"))
        self.assertLessEqual(size, tg_bot.MAX_INLINE_KEYBOARD_BYTES)
        self.assertLessEqual(len(kb["inline_keyboard"]), tg_bot.MAX_INLINE_KEYBOARD_ROWS)
        self.assertEqual(kb["inline_keyboard"][0][0]["callback_data"], "/value_match 0")
        self.assertIn("calc", _callbacks(kb))
        self.assertEqual(kb["inline_keyboard"][-1][-1]["callback_data"], "calc")


class TestCalculatorFlow(unittest.TestCase):
    def setUp(self):
        tg_bot._CALC_PENDING.clear()
        tg_bot._LANG.clear()

    def tearDown(self):
        tg_bot._CALC_PENDING.clear()
        tg_bot._LANG.clear()

    def _fake_post(self, calls):
        def fake_post(method, json_data=None, timeout=None):
            calls.append((method, json_data))
            return {"ok": True}
        return fake_post

    def test_calc_callback_prompts_and_arms_calculator(self):
        calls = []
        with mock.patch.object(tg_bot, "tg_post", self._fake_post(calls)), \
             mock.patch.object(tg_bot, "TG_ADMIN_IDS", set()), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_track_callback", lambda cid, data: None):
            tg_bot._handle_callback({
                "id": "cb-calc", "data": "calc",
                "message": {"chat": {"id": 42}},
            })
        self.assertEqual([m for m, _ in calls], ["answerCallbackQuery", "sendMessage"])
        self.assertIn("2.5 * 1000", calls[1][1]["text"])
        self.assertIn("calc", _callbacks(calls[1][1]["reply_markup"]))
        self.assertTrue(tg_bot._calc_is_pending(42))

    def test_pending_text_calculates_and_clears(self):
        calls = []
        tg_bot._calc_set_pending(42)
        with mock.patch.object(tg_bot, "tg_post", self._fake_post(calls)), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_track_command", lambda cid, cmd: None), \
             mock.patch.object(tg_bot, "ai_chat", side_effect=AssertionError("AI must not be called")):
            tg_bot.handle({"message": {"chat": {"id": 42}, "text": "2.5 * 1000"}})
        self.assertEqual(len(calls), 1)
        self.assertIn("2.5 × 1000 = 2500", calls[0][1]["text"])
        self.assertIn("calc", _callbacks(calls[0][1]["reply_markup"]))
        self.assertFalse(tg_bot._calc_is_pending(42))

    def test_pending_invalid_keeps_waiting_then_valid(self):
        calls = []
        tg_bot._calc_set_pending(42)
        with mock.patch.object(tg_bot, "tg_post", self._fake_post(calls)), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_track_command", lambda cid, cmd: None), \
             mock.patch.object(tg_bot, "ai_chat", side_effect=AssertionError("AI must not be called")):
            tg_bot.handle({"message": {"chat": {"id": 42}, "text": "hello"}})
            self.assertTrue(tg_bot._calc_is_pending(42))
            tg_bot.handle({"message": {"chat": {"id": 42}, "text": "2,5 × 1000"}})
        self.assertIn("Нужны два числа", calls[0][1]["text"])
        self.assertIn("2.5 × 1000 = 2500", calls[1][1]["text"])
        self.assertFalse(tg_bot._calc_is_pending(42))

    def test_slash_calc_with_args(self):
        calls = []
        with mock.patch.object(tg_bot, "tg_post", self._fake_post(calls)), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_track_command", lambda cid, cmd: None):
            tg_bot.handle({"message": {"chat": {"id": 43}, "text": "/calc 2.5 1000"}})
        self.assertEqual(len(calls), 1)
        self.assertIn("2.5 × 1000 = 2500", calls[0][1]["text"])
        self.assertIn("calc", _callbacks(calls[0][1]["reply_markup"]))
        self.assertFalse(tg_bot._calc_is_pending(43))

    def test_slash_calc_bare_arms_pending(self):
        calls = []
        with mock.patch.object(tg_bot, "tg_post", self._fake_post(calls)), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_track_command", lambda cid, cmd: None):
            tg_bot.handle({"message": {"chat": {"id": 44}, "text": "/calc"}})
        self.assertEqual(len(calls), 1)
        self.assertIn("Формула", calls[0][1]["text"])
        self.assertTrue(tg_bot._calc_is_pending(44))

    def test_other_command_clears_pending(self):
        calls = []
        tg_bot._calc_set_pending(45)
        with mock.patch.object(tg_bot, "tg_post", self._fake_post(calls)), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_track_command", lambda cid, cmd: None):
            tg_bot.handle({"message": {"chat": {"id": 45}, "text": "/help"}})
        self.assertFalse(tg_bot._calc_is_pending(45))
        self.assertIn("calc", _callbacks(calls[0][1]["reply_markup"]))

    def test_pending_expires(self):
        now = 1000.0
        tg_bot._calc_set_pending(46, now=now)
        self.assertTrue(tg_bot._calc_is_pending(46, now=now + 10))
        self.assertFalse(tg_bot._calc_is_pending(46, now=now + tg_bot._CALC_PENDING_TTL + 1))
        self.assertNotIn(46, tg_bot._CALC_PENDING)

    def test_other_callback_clears_calculator_wait(self):
        calls = []
        tg_bot._calc_set_pending(47)
        with mock.patch.object(tg_bot, "tg_post", self._fake_post(calls)), \
             mock.patch.object(tg_bot, "TG_ADMIN_IDS", set()), \
             mock.patch.object(tg_bot, "_rate_check_and_warn", lambda cid: True), \
             mock.patch.object(tg_bot, "_track_callback", lambda cid, data: None):
            tg_bot._handle_callback({
                "id": "cb-btn", "data": "back:main",
                "message": {"chat": {"id": 47}},
            })
        self.assertFalse(tg_bot._calc_is_pending(47))
        self.assertEqual([m for m, _ in calls], ["answerCallbackQuery", "sendMessage"])
        self.assertIn("calc", _callbacks(calls[1][1]["reply_markup"]))


if __name__ == "__main__":
    unittest.main()
