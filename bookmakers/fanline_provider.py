"""FanLineWire public snapshot provider (no API key)."""
from __future__ import annotations

import time
from typing import List, Optional

import requests

from bookmakers.parser import OddsEvent

SNAPSHOT_URL = "https://fanlinewire.com/odds.json"
CACHE_PATH = "data/cache/fanline/odds.json"


def _american_to_decimal(v) -> Optional[float]:
    try:
        a = float(v)
    except Exception:
        return None
    if a == 0:
        return None
    if a > 0:
        return round(a / 100.0 + 1.0, 4)
    return round(100.0 / abs(a) + 1.0, 4)


def _cache_load(ttl: int = 120):
    try:
        import json
        from pathlib import Path
        p = Path(CACHE_PATH)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if time.time() - float(data.get("_ts", 0)) < ttl:
                return data.get("payload")
    except Exception:
        pass
    return None


def _cache_save(payload) -> None:
    try:
        import json
        from pathlib import Path
        p = Path(CACHE_PATH)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"_ts": time.time(), "payload": payload}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _sport_name(s: str) -> str:
    s = (s or "").strip().lower()
    if "soccer" in s or "football" in s:
        return "football"
    if "basketball" in s:
        return "basketball"
    if "hockey" in s:
        return "hockey"
    if "tennis" in s:
        return "tennis"
    if "mma" in s or "ufc" in s:
        return "mma"
    if "baseball" in s:
        return "baseball"
    if "american football" in s:
        return "american_football"
    return s or "other"


def fetch_fanline_odds(ttl: int = 120, max_events: int = 200) -> List[OddsEvent]:
    payload = _cache_load(ttl=ttl)
    if payload is None:
        try:
            r = requests.get(SNAPSHOT_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            payload = r.json()
            _cache_save(payload)
        except Exception:
            return []
    fixtures = (payload or {}).get("fixtures") or []
    groups = {}
    for f in fixtures:
        if not isinstance(f, dict):
            continue
        status = str(f.get("status") or "").upper()
        if status not in ("OPEN", "LIVE", "IN_PLAY"):
            continue
        sport = _sport_name(f.get("sport"))
        fixture = str(f.get("fixture") or "").strip()
        if not fixture:
            continue
        key = (sport, fixture)
        g = groups.setdefault(key, {"markets": [], "updated_at": f.get("updated_at")})
        g["markets"].append(f)

    out = []
    for (sport, fixture), g in groups.items():
        if len(out) >= max_events:
            break
        home = away = ""
        if " @ " in fixture:
            a, h = fixture.split(" @ ", 1)
            home, away = h.strip(), a.strip()
        elif " v " in fixture.lower():
            idx = fixture.lower().find(" v ")
            home, away = fixture[:idx].strip(), fixture[idx+3:].strip()
        elif " vs " in fixture.lower():
            idx = fixture.lower().find(" vs ")
            home, away = fixture[:idx].strip(), fixture[idx+4:].strip()
        else:
            parts = [p.strip() for p in fixture.split(" - ", 1)]
            if len(parts) == 2:
                home, away = parts
            else:
                continue
        odds_over = odds_under = None
        for m in g["markets"]:
            market = str(m.get("market") or "").strip().lower()
            prices = m.get("prices") or []
            dec = []
            for p in prices:
                if isinstance(p, dict):
                    d = _american_to_decimal(p.get("american"))
                    if d is not None:
                        dec.append(d)
            if market in ("total points", "total points inc overtime", "total goals", "totals") and len(dec) >= 2:
                odds_over, odds_under = dec[0], dec[1]
        if odds_over is None and odds_under is None:
            continue
        kickoff_iso = str(g.get("updated_at") or "")
        out.append(OddsEvent(
            event_id=f"fanline_{abs(hash((sport, fixture))) % 10**10}",
            sport=sport,
            league="FanDuel",
            home=home,
            away=away,
            kickoff_iso=kickoff_iso,
            bookmaker="FanDuel",
            odds_home=None,
            odds_draw=None,
            odds_away=None,
            odds_total_over=odds_over,
            odds_total_under=odds_under,
            total_line=None,
        ))
    return out
