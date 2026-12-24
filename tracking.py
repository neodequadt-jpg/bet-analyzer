"""Minimal marketing tracking for Bet Edge (SQLite, stdlib only)."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "tracking.sqlite3"
REFERRAL_RE = re.compile(r"^ref_(\-?\d+)(?:_(.{1,40}))?$")
PAYLOAD_CLEAN_RE = re.compile(r"[^A-Za-z0-9_\-]")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    chat_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    language_code TEXT,
    source TEXT NOT NULL DEFAULT organic,
    campaign TEXT NOT NULL DEFAULT organic,
    referred_by INTEGER,
    created_at TEXT NOT NULL,
    activated_at TEXT,
    last_seen_at TEXT NOT NULL,
    start_count INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_chat_time ON events(chat_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_type_time ON events(event_type, created_at);
"""


def _now_iso(now=None):
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def connect(path: Path = DB_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def parse_start_payload(payload: str | None):
    raw = (payload or "").strip()
    if not raw:
        return {"source": "organic", "campaign": "organic", "referred_by": None}
    clean = PAYLOAD_CLEAN_RE.sub("_", raw)[:64]
    m = REFERRAL_RE.match(clean)
    if m:
        ref = int(m.group(1))
        return {"source": "referral", "campaign": m.group(2) or "referral", "referred_by": ref}
    return {"source": "campaign", "campaign": clean, "referred_by": None}


def record_start(conn, chat_id: int, payload: str | None, user: dict | None = None, now=None):
    ts = _now_iso(now)
    user = user or {}
    parsed = parse_start_payload(payload)
    ref = parsed["referred_by"]
    if ref == chat_id:
        ref = None
    if ref is not None:
        row = conn.execute("SELECT 1 FROM users WHERE chat_id=?", (ref,)).fetchone()
        if row is None:
            ref = None
    existing = conn.execute("SELECT activated_at FROM users WHERE chat_id=?", (chat_id,)).fetchone()
    if existing is None:
        conn.execute(
            """INSERT INTO users(chat_id,username,first_name,language_code,source,campaign,referred_by,created_at,activated_at,last_seen_at,start_count)
               VALUES(?,?,?,?,?,?,?,?,NULL,?,1)""",
            (chat_id, user.get("username"), user.get("first_name"), user.get("language_code"),
             parsed["source"], parsed["campaign"], ref, ts, ts),
        )
        is_new = True
        is_activated = False
    else:
        conn.execute(
            """UPDATE users SET username=COALESCE(?,username), first_name=COALESCE(?,first_name),
               language_code=COALESCE(?,language_code), last_seen_at=?, start_count=start_count+1 WHERE chat_id=?""",
            (user.get("username"), user.get("first_name"), user.get("language_code"), ts, chat_id),
        )
        is_new = False
        is_activated = existing["activated_at"] is not None
    conn.execute("INSERT INTO events(chat_id,event_type,payload,created_at) VALUES(?,\"start\",?,?)", (chat_id, (payload or "").strip() or None, ts))
    conn.commit()
    return {"is_new": is_new, "is_activated": is_activated, **parsed, "referred_by": ref}


def record_activation(conn, chat_id: int, now=None):
    ts = _now_iso(now)
    cur = conn.execute("UPDATE users SET activated_at=?, last_seen_at=? WHERE chat_id=? AND activated_at IS NULL", (ts, ts, chat_id))
    if cur.rowcount == 0:
        conn.commit()
        return False
    conn.execute("INSERT INTO events(chat_id,event_type,payload,created_at) VALUES(?,\"activation\",NULL,?)", (chat_id, ts))
    conn.commit()
    return True


def record_activity(conn, chat_id: int, event_type="activity", payload=None, now=None):
    ts = _now_iso(now)
    cur = conn.execute("UPDATE users SET last_seen_at=? WHERE chat_id=?", (ts, chat_id))
    if cur.rowcount == 0:
        conn.commit()
        return False
    conn.execute("INSERT INTO events(chat_id,event_type,payload,created_at) VALUES(?,?,?,?)", (chat_id, event_type, payload, ts))
    conn.commit()
    return True


def compute_metrics(conn, retention_days=7, ad_spend_usd=None):
    users = conn.execute("SELECT chat_id, source, campaign, referred_by, activated_at FROM users").fetchall()
    events = conn.execute("SELECT chat_id, created_at FROM events").fetchall()
    from collections import defaultdict
    times = defaultdict(list)
    for e in events:
        try:
            dt = datetime.fromisoformat(e["created_at"])
        except Exception:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        times[e["chat_id"]].append(dt)
    activated = [u for u in users if u["activated_at"]]
    retained = set()
    for u in activated:
        try:
            a = datetime.fromisoformat(u["activated_at"])
        except Exception:
            continue
        if a.tzinfo is None:
            a = a.replace(tzinfo=timezone.utc)
        end = a + __import__("datetime").timedelta(days=retention_days)
        for t in times.get(u["chat_id"], []):
            if a < t <= end:
                retained.add(u["chat_id"])
                break
    total = len(users)
    act_n = len(activated)
    ret_n = len(retained)
    ref_users = [u for u in users if u["referred_by"] is not None]
    ref_act = [u for u in ref_users if u["activated_at"]]
    def rate(n, d):
        return None if d == 0 else n / d
    return {
        "unique_starts": total,
        "activated_users": act_n,
        "activation_rate": rate(act_n, total),
        "retained_7d": ret_n,
        "retention_7d_rate": rate(ret_n, act_n),
        "referral_starts": len(ref_users),
        "referral_activated_users": len(ref_act),
        "referral_conversion_rate": rate(len(ref_act), len(ref_users)),
        "ad_spend_usd": ad_spend_usd,
        "cost_per_activated_usd": (ad_spend_usd / act_n) if (ad_spend_usd is not None and act_n > 0) else None,
    }
