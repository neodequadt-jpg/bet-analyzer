"""Winline (winline.ru) odds provider.

Winline is a Russian-licensed bookmaker (ЦУПИС). This provider fetches
public line data and converts it to OddsEvent format for the consensus
pipeline.

Implementation note: winline.ru is an Angular SPA; odds are delivered
primarily via internal endpoints/websocket. This provider tries known
public JSON endpoints and falls back gracefully when unavailable.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import requests

from bookmakers.parser import OddsEvent

logger = logging.getLogger(__name__)

MSK = timezone(timedelta(hours=3))
CACHE_DIR = Path("data/cache/winline")
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_FILE = CACHE_DIR / "line.json"
DEFAULT_TTL = 120
DEFAULT_TIMEOUT = 8

# Candidate public endpoints (best-effort; Winline SPA may change these).
CANDIDATE_URLS = [
    "https://winline.ru/api/v1/line/list",
    "https://winline.ru/api/v3/events/prematch",
]


def _get_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ru-RU,ru;q=0.9",
        "Referer": "https://winline.ru/stavki/sport/futbol",
        "Origin": "https://winline.ru",
    })
    return s


def _read_cache(ttl: int) -> Optional[list]:
    if not CACHE_FILE.exists():
        return None
    age = time.time() - CACHE_FILE.stat().st_mtime
    if age > ttl:
        return None
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_cache(data: list) -> None:
    try:
        CACHE_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.debug("winline cache write failed: %s", e)


def _parse_iso(ts) -> str:
    if ts is None:
        return ""
    if isinstance(ts, (int, float)):
        try:
            return datetime.fromtimestamp(int(ts), tz=MSK).isoformat()
        except Exception:
            return str(ts)
    s = str(ts).strip()
    if s.isdigit():
        try:
            return datetime.fromtimestamp(int(s), tz=MSK).isoformat()
        except Exception:
            return s
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(MSK).isoformat()
    except Exception:
        return s


def _as_float(v) -> Optional[float]:
    try:
        if v is None:
            return None
        f = float(v)
        return f if f > 1.0 else None
    except (TypeError, ValueError):
        return None


def _extract_1x2(odds_map: dict) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Extract 1X2 odds from a dict with flexible key names."""
    def pick(*keys):
        for k in keys:
            if k in odds_map:
                val = _as_float(odds_map[k])
                if val is not None:
                    return val
        return None
    home = pick("home", "1", "P1", "p1", "odds_home", "win1")
    draw = pick("draw", "X", "x", "odds_draw")
    away = pick("away", "2", "P2", "p2", "odds_away", "win2")
    return home, draw, away


def _normalize_event(raw: dict) -> Optional[OddsEvent]:
    """Best-effort normalization from a generic Winline-like event dict."""
    if not isinstance(raw, dict):
        return None
    home = raw.get("home") or raw.get("team1") or raw.get("homeTeam") or raw.get("competitor1")
    away = raw.get("away") or raw.get("team2") or raw.get("awayTeam") or raw.get("competitor2")
    if isinstance(home, dict):
        home = home.get("name") or home.get("title")
    if isinstance(away, dict):
        away = away.get("name") or away.get("title")
    if not home or not away:
        return None

    league = raw.get("league") or raw.get("tournament") or raw.get("competition") or raw.get("championship") or ""
    if isinstance(league, dict):
        league = league.get("name") or league.get("title") or ""
    sport = str(raw.get("sport") or raw.get("sportName") or "football").lower()
    if sport not in {"football", "soccer", "футбол"}:
        # keep football only for consensus pipeline
        return None
    sport = "football"

    kickoff = _parse_iso(raw.get("kickoff") or raw.get("kickoff_iso") or raw.get("startTime")
                         or raw.get("start_ts") or raw.get("time") or raw.get("date"))

    odds_src = raw.get("odds") or raw.get("markets") or raw.get("mainOdds") or raw
    if isinstance(odds_src, list):
        # try to find 1x2 market
        found = None
        for m in odds_src:
            if isinstance(m, dict):
                name = str(m.get("name") or m.get("type") or "").lower()
                if name in {"1x2", "match winner", "победитель", "исход", "h2h"} or "1x2" in name:
                    found = m.get("outcomes") or m.get("odds") or m
                    break
        odds_src = found or (odds_src[0] if odds_src else {})
    if isinstance(odds_src, dict) and "odds" in odds_src and isinstance(odds_src["odds"], dict):
        odds_src = odds_src["odds"]

    home_odds, draw_odds, away_odds = _extract_1x2(odds_src if isinstance(odds_src, dict) else {})
    if not all([home_odds, draw_odds, away_odds]):
        return None

    event_id = str(raw.get("id") or raw.get("event_id") or raw.get("eventId")
                   or f"winline:{home}:{away}:{kickoff}")
    return OddsEvent(
        event_id=event_id,
        sport=sport,
        league=str(league),
        home=str(home),
        away=str(away),
        kickoff_iso=kickoff,
        bookmaker="Winline",
        odds_home=float(home_odds),
        odds_draw=float(draw_odds),
        odds_away=float(away_odds),
        odds_total_over=_as_float((odds_src or {}).get("over") if isinstance(odds_src, dict) else None),
        odds_total_under=_as_float((odds_src or {}).get("under") if isinstance(odds_src, dict) else None),
        total_line=_as_float((odds_src or {}).get("line") if isinstance(odds_src, dict) else None),
    )


def _parse_payload(data) -> list[OddsEvent]:
    """Parse a Winline JSON payload into OddsEvent list."""
    events_raw = []
    if isinstance(data, list):
        events_raw = data
    elif isinstance(data, dict):
        for key in ("events", "items", "data", "matches", "line", "lines"):
            v = data.get(key)
            if isinstance(v, list):
                events_raw = v
                break
        if not events_raw:
            # maybe nested {data:{events:[]}}
            for v in data.values():
                if isinstance(v, dict):
                    for key in ("events", "items", "matches"):
                        vv = v.get(key)
                        if isinstance(vv, list):
                            events_raw = vv
                            break
                if events_raw:
                    break
    out = []
    for raw in events_raw:
        try:
            ev = _normalize_event(raw)
            if ev:
                out.append(ev)
        except Exception as e:
            logger.debug("winline skip event: %s", e)
    return out


def _parse_dom_text_cards(cards: list[dict]) -> list[OddsEvent]:
    """Parse DOM-extracted card dicts into OddsEvent list."""
    out = []
    for c in cards:
        try:
            names = c.get("names") or []
            if len(names) < 2:
                continue
            home, away = str(names[0]).strip(), str(names[1]).strip()
            if not home or not away or home == away:
                continue
            odds = c.get("odds") or []
            nums = []
            for v in odds:
                f = _as_float(v)
                if f is not None:
                    nums.append(f)
            if len(nums) < 3:
                continue
            # generic3 is usually [1, X, 2]
            home_odds, draw_odds, away_odds = nums[0], nums[1], nums[2]
            kickoff = _parse_iso(c.get("time") or "")
            league = str(c.get("league") or "")
            event_id = str(c.get("id") or f"winline:{home}:{away}:{kickoff}")
            out.append(OddsEvent(
                event_id=event_id,
                sport="football",
                league=league,
                home=home,
                away=away,
                kickoff_iso=kickoff,
                bookmaker="Winline",
                odds_home=home_odds,
                odds_draw=draw_odds,
                odds_away=away_odds,
                odds_total_over=_as_float(c.get("totalOver")),
                odds_total_under=_as_float(c.get("totalUnder")),
                total_line=_as_float(c.get("totalLine")),
            ))
        except Exception:
            continue
    return out


def fetch_winline_odds_via_playwright(max_events: int = 200, timeout_ms: int = 30000) -> list[OddsEvent]:
    """Best-effort DOM scrape via Playwright + system chromium.

    Used only when playwright is installed and a chromium binary is available.
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return []

    executable = None
    for candidate in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome"):
        if Path(candidate).exists():
            executable = candidate
            break
    if not executable:
        return []

    cards = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=executable, headless=True)
            context = browser.new_context(
                locale="ru-RU",
                viewport={"width": 1400, "height": 900},
                user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            )
            page = context.new_page()
            try:
                page.goto("https://winline.ru/stavki/sport/futbol", wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception:
                pass
            page.wait_for_timeout(8000)
            try:
                page.mouse.wheel(0, 1200)
                page.wait_for_timeout(1500)
            except Exception:
                pass
            cards = page.evaluate(r"""() => {
                function txt(el){ return (el.innerText||'').trim().replace(/\s+/g,' '); }
                function cls(el){ return (el.className||'').toString(); }
                const blocks = Array.from(document.querySelectorAll('.card__coeffs')).filter(b => {
                    const parent = b.parentElement;
                    const pc = parent ? cls(parent) : '';
                    if (pc.includes('body--second') || pc.includes('second')) return false;
                    return true;
                });
                const results = [];
                const seen = new Set();
                for (const block of blocks) {
                    const generic = Array.from(block.querySelectorAll('[class*="generic3"]'))
                        .map(e => txt(e)).filter(t => t && t !== '-');
                    if (generic.length < 3) continue;
                    let card = block;
                    for (let i=0; i<12 && card.parentElement; i++) {
                        card = card.parentElement;
                        const c = cls(card);
                        if (/\bcard\b/.test(c) && !c.includes('card__')) break;
                    }
                    let names = Array.from(card.querySelectorAll('.name.ng-star-inserted, .body-left__names .name, [class*="competitor-name"]'))
                        .map(e => txt(e))
                        .filter(t => t && t.length >= 2 && t.length <= 60 && !/^[0-9.:+\-]+$/.test(t));
                    names = names.filter((v,i,a)=>a.indexOf(v)===i).slice(0,2);
                    if (names.length < 2) continue;
                    const key = names[0] + '|' + names[1];
                    if (seen.has(key)) continue;
                    seen.add(key);
                    let league = '';
                    let tRoot = card;
                    for (let i=0; i<10 && tRoot.parentElement; i++) {
                        tRoot = tRoot.parentElement;
                        const title = tRoot.querySelector('.block-tournament-header__title');
                        if (title) { league = txt(title); break; }
                    }
                    let time = '';
                    const timeEl = card.querySelector('[class*="time"], [class*="date"], .card__time');
                    if (timeEl) time = txt(timeEl);
                    // totals (optional)
                    let totalOver = '', totalUnder = '', totalLine = '';
                    const totalBtns = Array.from(block.querySelectorAll('[class*="total2"]'))
                        .map(e => txt(e)).filter(t => t && t !== '-');
                    const mids = Array.from(block.querySelectorAll('[class*="coefficient-middle"]'))
                        .map(e => txt(e));
                    // find middle that looks like a plain total line (e.g. "2.5")
                    for (const m of mids) {
                        const mm = m.match(/([0-9]+(?:\.[0-9]+)?)/);
                        if (mm && totalBtns.length >= 2) {
                            // heuristic: total line usually between 0.5 and 10.5
                            const v = parseFloat(mm[1]);
                            if (v >= 0.5 && v <= 10.5) { totalLine = mm[1]; break; }
                        }
                    }
                    if (totalBtns.length >= 2 && totalLine) {
                        totalOver = totalBtns[0];
                        totalUnder = totalBtns[1];
                    }
                    results.push({names, odds: generic.slice(0,3), time, league, totalOver, totalUnder, totalLine});
                }
                return results;
            }""")
            context.close()
            browser.close()
    except Exception as e:
        logger.warning("Winline playwright fetch failed: %s", e)
        print(f"[winline] playwright fetch failed: {e}", flush=True)
        return []

    return _parse_dom_text_cards(cards)[:max_events]


def fetch_winline_odds(ttl: int = DEFAULT_TTL, max_events: int = 200) -> list[OddsEvent]:
    """Fetch football odds from Winline (best-effort, cached)."""
    cached = _read_cache(ttl)
    if cached is not None:
        return _parse_payload(cached)[:max_events]

    session = _get_session()
    last_err = None
    for url in CANDIDATE_URLS:
        try:
            r = session.get(url, timeout=DEFAULT_TIMEOUT)
            ct = (r.headers.get("content-type") or "").lower()
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code} {url}"
                continue
            if "json" not in ct:
                last_err = f"non-json {ct} {url}"
                continue
            data = r.json()
            events = _parse_payload(data)
            _write_cache(data if isinstance(data, list) else data.get("events", data) if isinstance(data, dict) else [])
            if events:
                logger.info("Winline: %d events from %s", len(events), url)
                return events[:max_events]
            # valid JSON but no parseable events; keep trying other endpoints
            last_err = f"no-events {url}"
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            continue

    # Fallback: Playwright DOM scrape (real rendered odds) when available.
    pw_events = fetch_winline_odds_via_playwright(max_events=max_events)
    if pw_events:
        _write_cache([{
            "id": e.event_id, "sport": e.sport, "league": e.league,
            "home": e.home, "away": e.away, "kickoff_iso": e.kickoff_iso,
            "odds": {"home": e.odds_home, "draw": e.odds_draw, "away": e.odds_away,
                     "over": e.odds_total_over, "under": e.odds_total_under, "line": e.total_line},
        } for e in pw_events])
        logger.info("Winline: %d events via playwright", len(pw_events))
        return pw_events

    if last_err:
        logger.warning("Winline fetch failed: %s", last_err)
        print(f"[winline] fetch failed: {last_err}", flush=True)
    return []
