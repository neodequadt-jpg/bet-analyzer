"""Tests for marketing tracking (sqlite3 stdlib, offline)."""
from datetime import datetime, timedelta, timezone

import pytest

import tracking


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


@pytest.fixture()
def conn(tmp_path):
    c = tracking.connect(tmp_path / "tracking.sqlite3")
    tracking.init_db(c)
    yield c
    c.close()


class TestParseStartPayload:
    def test_empty_is_organic(self):
        assert tracking.parse_start_payload("") == {
            "source": "organic", "campaign": "organic", "referred_by": None,
        }
        assert tracking.parse_start_payload(None)["source"] == "organic"

    def test_campaign_payload_cleaned(self):
        assert tracking.parse_start_payload("own_post_20261221_live_ru") == {
            "source": "campaign",
            "campaign": "own_post_20261221_live_ru",
            "referred_by": None,
        }
        parsed = tracking.parse_start_payload("bad payload!@#")
        assert parsed["source"] == "campaign"
        assert parsed["campaign"] == "bad_payload___"

    def test_campaign_payload_truncated_to_64(self):
        parsed = tracking.parse_start_payload("x" * 100)
        assert len(parsed["campaign"]) == 64

    def test_referral_without_campaign(self):
        assert tracking.parse_start_payload("ref_12345") == {
            "source": "referral", "campaign": "referral", "referred_by": 12345,
        }

    def test_referral_with_campaign(self):
        assert tracking.parse_start_payload("ref_-42_spring") == {
            "source": "referral", "campaign": "spring", "referred_by": -42,
        }


class TestRecordStart:
    def test_new_user_inserted_with_event(self, conn):
        res = tracking.record_start(
            conn, 100, "camp1",
            user={"username": "u", "first_name": "F", "language_code": "ru"},
        )
        assert res["is_new"] is True
        assert res["is_activated"] is False
        row = conn.execute("SELECT * FROM users WHERE chat_id=100").fetchone()
        assert row["source"] == "campaign"
        assert row["campaign"] == "camp1"
        assert row["activated_at"] is None
        assert row["start_count"] == 1
        events = conn.execute("SELECT event_type, payload FROM events").fetchall()
        assert [(e["event_type"], e["payload"]) for e in events] == [("start", "camp1")]

    def test_repeat_start_preserves_first_attribution(self, conn):
        t1 = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
        t2 = t1 + timedelta(hours=1)
        tracking.record_start(conn, 100, "first_campaign", now=t1)
        tracking.record_activation(conn, 100, now=t1 + timedelta(seconds=10))
        res = tracking.record_start(
            conn, 100, "ref_200_other",
            user={"username": "new_name"}, now=t2,
        )
        assert res["is_new"] is False
        assert res["is_activated"] is True
        row = conn.execute("SELECT * FROM users WHERE chat_id=100").fetchone()
        assert row["source"] == "campaign"
        assert row["campaign"] == "first_campaign"
        assert row["username"] == "new_name"
        assert row["start_count"] == 2
        assert row["last_seen_at"] == _iso(t2)

    def test_referral_requires_existing_inviter(self, conn):
        res = tracking.record_start(conn, 101, "ref_999")
        assert res["referred_by"] is None
        row = conn.execute("SELECT source, campaign, referred_by FROM users WHERE chat_id=101").fetchone()
        assert row["source"] == "referral"
        assert row["campaign"] == "referral"
        assert row["referred_by"] is None

    def test_referral_self_and_existing_inviter(self, conn):
        tracking.record_start(conn, 200, "")
        res_self = tracking.record_start(conn, 200, "ref_200")
        assert res_self["referred_by"] is None

        res = tracking.record_start(conn, 201, "ref_200_promo")
        assert res["referred_by"] == 200
        row = conn.execute("SELECT referred_by, campaign FROM users WHERE chat_id=201").fetchone()
        assert row["referred_by"] == 200
        assert row["campaign"] == "promo"

    def test_user_dict_optional(self, conn):
        res = tracking.record_start(conn, 300, "", user=None)
        assert res["is_new"] is True
        row = conn.execute("SELECT username FROM users WHERE chat_id=300").fetchone()
        assert row["username"] is None


class TestActivationAndActivity:
    def test_activation_idempotent(self, conn):
        tracking.record_start(conn, 1, "")
        t1 = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
        t2 = t1 + timedelta(minutes=5)
        assert tracking.record_activation(conn, 1, now=t1) is True
        assert tracking.record_activation(conn, 1, now=t2) is False
        row = conn.execute("SELECT activated_at, last_seen_at FROM users WHERE chat_id=1").fetchone()
        assert row["activated_at"] == _iso(t1)
        assert row["last_seen_at"] == _iso(t1)
        n = conn.execute("SELECT COUNT(*) FROM events WHERE event_type='activation'").fetchone()[0]
        assert n == 1

    def test_activation_unknown_user(self, conn):
        assert tracking.record_activation(conn, 999) is False

    def test_activity_known_and_unknown(self, conn):
        tracking.record_start(conn, 1, "")
        t = datetime(2026, 12, 21, 11, 0, tzinfo=timezone.utc)
        assert tracking.record_activity(conn, 1, "callback", "bonuses", now=t) is True
        assert tracking.record_activity(conn, 2, "callback", "x", now=t) is False
        row = conn.execute("SELECT last_seen_at FROM users WHERE chat_id=1").fetchone()
        assert row["last_seen_at"] == _iso(t)
        ev = conn.execute("SELECT event_type, payload FROM events WHERE chat_id=1 AND event_type='callback'").fetchone()
        assert ev["payload"] == "bonuses"


class TestComputeMetrics:
    def test_empty_db_rates_are_none(self, conn):
        m = tracking.compute_metrics(conn)
        assert m["unique_starts"] == 0
        assert m["activation_rate"] is None
        assert m["retention_7d_rate"] is None
        assert m["referral_conversion_rate"] is None
        assert m["cost_per_activated_usd"] is None

    def test_honest_retention_window(self, conn):
        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        # User 1: activated; same-instant event ignored, day-3 activity counted.
        tracking.record_start(conn, 1, "", now=t0)
        tracking.record_activation(conn, 1, now=t0 + timedelta(minutes=1))
        tracking.record_activity(conn, 1, "activity", "/value", now=t0 + timedelta(days=3))
        # User 2: activated; only post-window activity (>7d) must NOT count.
        tracking.record_start(conn, 2, "", now=t0)
        tracking.record_activation(conn, 2, now=t0 + timedelta(minutes=1))
        tracking.record_activity(conn, 2, "activity", "/value", now=t0 + timedelta(days=8))
        # User 3: never activated.
        tracking.record_start(conn, 3, "", now=t0)

        m = tracking.compute_metrics(conn)
        assert m["unique_starts"] == 3
        assert m["activated_users"] == 2
        assert m["activation_rate"] == pytest.approx(2 / 3)
        assert m["retained_7d"] == 1
        assert m["retention_7d_rate"] == pytest.approx(0.5)

    def test_retention_boundary_inclusive_end(self, conn):
        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        tracking.record_start(conn, 1, "", now=t0)
        tracking.record_activation(conn, 1, now=t0)
        tracking.record_activity(conn, 1, "activity", "/x", now=t0 + timedelta(days=7))
        assert tracking.compute_metrics(conn, retention_days=7)["retained_7d"] == 1

    def test_referrals_and_ad_spend(self, conn):
        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        tracking.record_start(conn, 10, "", now=t0)
        tracking.record_activation(conn, 10, now=t0)
        tracking.record_start(conn, 11, "ref_10", now=t0)
        tracking.record_activation(conn, 11, now=t0)
        tracking.record_start(conn, 12, "ref_10", now=t0)

        m = tracking.compute_metrics(conn, ad_spend_usd=10.0)
        assert m["referral_starts"] == 2
        assert m["referral_activated_users"] == 1
        assert m["referral_conversion_rate"] == pytest.approx(0.5)
        assert m["ad_spend_usd"] == 10.0
        assert m["cost_per_activated_usd"] == pytest.approx(10.0 / 2)

    def test_invalid_event_timestamp_ignored(self, conn):
        tracking.record_start(conn, 1, "")
        conn.execute("INSERT INTO events(chat_id,event_type,payload,created_at) VALUES(1,'activity',NULL,'not-a-date')")
        conn.commit()
        m = tracking.compute_metrics(conn)
        assert m["unique_starts"] == 1
        assert m["retained_7d"] == 0

    def test_naive_activated_at_treated_as_utc(self, conn):
        t0 = datetime(2026, 12, 1, 10, 0)
        tracking.record_start(conn, 1, "", now=t0)
        tracking.record_activation(conn, 1, now=t0)
        tracking.record_activity(conn, 1, "activity", "/x", now=t0 + timedelta(days=1))
        assert tracking.compute_metrics(conn)["retained_7d"] == 1
