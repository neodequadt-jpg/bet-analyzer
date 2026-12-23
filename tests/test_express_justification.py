"""Tests for express justification evidence."""

import unittest
from unittest import mock

import tg_bot


class TestEnrichLegEvidence(unittest.TestCase):
    def test_enrich_leg_evidence_fills_evidence_and_reason(self):
        leg = {
            "event": "A vs B",
            "outcome": "победа A",
            "odds": 1.5,
            "home": "A",
            "away": "B",
            "kickoff_iso": "2026-12-23T20:00:00+00:00",
        }
        with mock.patch.object(
            tg_bot,
            "_build_match_evidence",
            return_value={"available": True, "home": {}, "away": {}, "model_probs": None},
        ):
            tg_bot._enrich_leg_evidence(leg)
        self.assertTrue(leg["evidence"]["available"])
        self.assertIn("доказательства", leg["reason"])

    def test_enrich_leg_evidence_preserves_existing_evidence(self):
        leg = {
            "event": "A vs B",
            "evidence": {"available": False},
            "reason": "existing",
        }
        out = tg_bot._enrich_leg_evidence(leg)
        self.assertIs(out, leg)
        self.assertEqual(leg["evidence"], {"available": False})
        self.assertEqual(leg["reason"], "existing")


class TestTodayExpressFallbackDetails(unittest.TestCase):
    def test_wrapper_returns_text_only(self):
        with mock.patch.object(
            tg_bot,
            "_today_express_fallback_details",
            return_value=("TEXT", [], 2.5),
        ):
            out = tg_bot._today_express_fallback()
        self.assertEqual(out, "TEXT")

    def test_details_returns_tuple(self):
        with mock.patch.object(
            tg_bot,
            "_today_express_fallback_details",
            return_value=("TEXT", [{}], 2.5),
        ) as m:
            details = tg_bot._today_express_fallback_details()
        self.assertEqual(details[0], "TEXT")
        self.assertEqual(details[1], [{}])
        self.assertEqual(details[2], 2.5)
        m.assert_called_once()


class TestCmdExpressSavesFallbackLegs(unittest.TestCase):
    def test_fallback_saves_last_express_with_legs(self):
        leg = {
            "event": "A vs B",
            "outcome": "победа A",
            "odds": 1.5,
            "home": "A",
            "away": "B",
            "kickoff_iso": "2026-12-23T20:00:00+00:00",
        }
        with mock.patch.object(tg_bot, "build_pipeline", return_value=[]), \
             mock.patch.object(
                 tg_bot,
                 "_today_express_fallback_details",
                 return_value=("TEXT", [leg], 2.5),
             ), \
             mock.patch.object(tg_bot, "_save_last_express") as save_last:
            text = tg_bot.cmd_express(chat_id=123)
        self.assertEqual(text, "TEXT")
        save_last.assert_called_once()
        args = save_last.call_args[0]
        self.assertEqual(args[0], 123)
        self.assertEqual(args[1], "TEXT")
        self.assertEqual(args[2], [leg])
        self.assertEqual(args[3], 2.5)


if __name__ == "__main__":
    unittest.main()
