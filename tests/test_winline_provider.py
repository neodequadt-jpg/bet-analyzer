import json
from unittest import mock

from bookmakers.winline_provider import _normalize_event, _parse_payload, fetch_winline_odds, _parse_dom_text_cards


class TestNormalizeEvent:
    def test_basic_1x2(self):
        raw = {
            "id": 123,
            "home": "Спартак",
            "away": "Зенит",
            "league": "РПЛ",
            "sport": "football",
            "kickoff_iso": "2026-12-23T15:00:00+03:00",
            "odds": {"home": 2.1, "draw": 3.4, "away": 3.2},
        }
        ev = _normalize_event(raw)
        assert ev is not None
        assert ev.bookmaker == "Winline"
        assert ev.home == "Спартак"
        assert ev.away == "Зенит"
        assert ev.odds_home == 2.1
        assert ev.odds_draw == 3.4
        assert ev.odds_away == 3.2

    def test_nested_team_names(self):
        raw = {
            "id": "abc",
            "homeTeam": {"name": "A"},
            "awayTeam": {"name": "B"},
            "tournament": {"name": "Cup"},
            "sport": "soccer",
            "start_ts": 1800000000,
            "mainOdds": {"P1": 1.8, "X": 3.5, "P2": 4.2},
        }
        ev = _normalize_event(raw)
        assert ev is not None
        assert ev.home == "A"
        assert ev.away == "B"
        assert ev.league == "Cup"

    def test_reject_non_football(self):
        raw = {"home": "A", "away": "B", "sport": "tennis", "odds": {"home": 1.5, "draw": 3.0, "away": 2.5}}
        assert _normalize_event(raw) is None

    def test_reject_missing_odds(self):
        raw = {"home": "A", "away": "B", "sport": "football", "odds": {"home": 1.5}}
        assert _normalize_event(raw) is None


class TestParsePayload:
    def test_list_payload(self):
        data = [
            {"home": "A", "away": "B", "sport": "football", "odds": {"home": 1.9, "draw": 3.2, "away": 4.1}},
            {"home": "C", "away": "D", "sport": "football", "odds": {"home": 2.0, "draw": 3.1, "away": 3.8}},
        ]
        events = _parse_payload(data)
        assert len(events) == 2

    def test_dict_with_events_key(self):
        data = {"events": [{"home": "A", "away": "B", "sport": "football", "odds": {"home": 1.9, "draw": 3.2, "away": 4.1}}]}
        events = _parse_payload(data)
        assert len(events) == 1


class TestFetchWinlineOdds:
    def test_uses_cache(self, tmp_path):
        cache = tmp_path / "line.json"
        payload = [{"home": "A", "away": "B", "sport": "football", "kickoff_iso": "2026-12-23T15:00:00+03:00",
                    "odds": {"home": 1.9, "draw": 3.2, "away": 4.1}}]
        cache.write_text(json.dumps(payload), encoding="utf-8")
        with mock.patch("bookmakers.winline_provider.CACHE_FILE", cache):
            events = fetch_winline_odds(ttl=9999)
        assert len(events) == 1
        assert events[0].bookmaker == "Winline"

    def test_non_json_response_falls_back(self, tmp_path):
        cache = tmp_path / "line.json"
        fake_resp = mock.Mock()
        fake_resp.status_code = 200
        fake_resp.headers = {"content-type": "text/html"}
        fake_resp.text = "<html></html>"
        fake_session = mock.Mock()
        fake_session.get.return_value = fake_resp
        with mock.patch("bookmakers.winline_provider.CACHE_FILE", cache), \
             mock.patch("bookmakers.winline_provider._get_session", return_value=fake_session), \
             mock.patch("bookmakers.winline_provider.CANDIDATE_URLS", ["https://example.test/line"]), \
             mock.patch("bookmakers.winline_provider.fetch_winline_odds_via_playwright", return_value=[]):
            events = fetch_winline_odds(ttl=0)
        assert events == []


class TestParseDomTextCards:
    def test_parses_cards(self):
        cards = [
            {"names": ["A", "B"], "odds": ["2.35", "3.35", "2.75"], "league": "L1", "time": "1Т 2'"},
            {"names": ["C", "D"], "odds": ["1.5", "4.0", "6.0"], "league": "L2", "time": ""},
        ]
        events = _parse_dom_text_cards(cards)
        assert len(events) == 2
        assert events[0].bookmaker == "Winline"
        assert events[0].home == "A"
        assert events[0].odds_away == 2.75
        assert events[1].odds_home == 1.5

    def test_parses_cards_with_totals(self):
        cards = [
            {"names": ["A", "B"], "odds": ["2.0", "3.2", "3.8"], "league": "L", "totalOver": "1.85", "totalUnder": "1.95", "totalLine": "2.5"},
        ]
        events = _parse_dom_text_cards(cards)
        assert len(events) == 1
        assert events[0].odds_total_over == 1.85
        assert events[0].odds_total_under == 1.95
        assert events[0].total_line == 2.5

    def test_skips_bad_cards(self):
        cards = [
            {"names": ["A"], "odds": ["2.0", "3.0", "4.0"]},
            {"names": ["A", "B"], "odds": ["2.0", "3.0"]},
            {"names": ["A", "B"], "odds": ["1.0", "3.0", "4.0"]},  # odds <= 1 filtered
        ]
        assert _parse_dom_text_cards(cards) == []
