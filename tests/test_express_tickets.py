"""Unit tests for express ticket resolution/archival (no network)."""

import json
from datetime import datetime, timedelta, timezone

import tg_bot


def _make_ticket(tmp_path, name, kickoff, **extra):
    ticket = {
        "chat_id": 123,
        "created_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(),
        "status": "pending",
        "notified": False,
        "total_odds": 2.5,
        "legs": [{
            "sport": "football",
            "home": "Team A",
            "away": "Team B",
            "outcome": "1",
            "kickoff_iso": kickoff.isoformat(),
        }],
    }
    ticket.update(extra)
    p = tmp_path / name
    p.write_text(json.dumps(ticket, ensure_ascii=False), encoding="utf-8")
    return p


def _setup(monkeypatch, tmp_path, sent):
    monkeypatch.setattr(tg_bot, "EXPRESS_TICKETS_DIR", tmp_path)
    monkeypatch.setattr(tg_bot, "_fetch_thesportsdb_events", lambda *a, **k: [])
    monkeypatch.setattr(
        tg_bot, "send_message",
        lambda chat_id, text, **kw: sent.append((chat_id, text, kw)),
    )


def test_stale_notified_ticket_is_archived(monkeypatch, tmp_path):
    sent = []
    _setup(monkeypatch, tmp_path, sent)
    now = datetime.now(timezone.utc)
    p = _make_ticket(
        tmp_path, "stale.json", now - timedelta(hours=48),
        notified_unresolved=True,
    )
    tg_bot._resolve_express_tickets_once()
    assert not p.exists()
    archived = list((tmp_path / "archive").glob("*/*.json"))
    assert len(archived) == 1
    data = json.loads(archived[0].read_text(encoding="utf-8"))
    assert data["notified_unresolved"] is True
    assert sent == []


def test_recent_notified_ticket_is_kept(monkeypatch, tmp_path):
    sent = []
    _setup(monkeypatch, tmp_path, sent)
    now = datetime.now(timezone.utc)
    p = _make_ticket(
        tmp_path, "recent.json", now - timedelta(hours=8),
        notified_unresolved=True,
    )
    tg_bot._resolve_express_tickets_once()
    assert p.exists()
    assert not (tmp_path / "archive").exists()
    assert sent == []


def test_stale_unnotified_ticket_notifies_then_archives(monkeypatch, tmp_path):
    sent = []
    _setup(monkeypatch, tmp_path, sent)
    now = datetime.now(timezone.utc)
    p = _make_ticket(tmp_path, "needs_check.json", now - timedelta(hours=30))
    tg_bot._resolve_express_tickets_once()
    assert not p.exists()
    assert len(sent) == 1
    archived = list((tmp_path / "archive").glob("*/*.json"))
    assert len(archived) == 1
    data = json.loads(archived[0].read_text(encoding="utf-8"))
    assert data["notified_unresolved"] is True


def test_unnotified_past_4h_notifies_but_keeps_ticket(monkeypatch, tmp_path):
    sent = []
    _setup(monkeypatch, tmp_path, sent)
    now = datetime.now(timezone.utc)
    p = _make_ticket(tmp_path, "manual_check.json", now - timedelta(hours=6))
    tg_bot._resolve_express_tickets_once()
    assert p.exists()
    assert len(sent) == 1
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["notified_unresolved"] is True
    assert not (tmp_path / "archive").exists()
