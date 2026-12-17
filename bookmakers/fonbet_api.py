"""
Fonbet API client.
Публичный JSON API легального ЦУПИС-БК Fonbet.
Endpoint: https://line-lb54-w.bk6bba-resources.com/ma/events/listBase
"""
import gzip
import json
import urllib.request
from pathlib import Path
from typing import Optional

from bookmakers.parser import OddsEvent

FONBET_BASE = "https://line-lb54-w.bk6bba-resources.com"
LIST_BASE_URL = f"{FONBET_BASE}/ma/events/listBase?lang=ru&scopeMarket=1600"
CACHE_PATH = Path("data/cache/fonbet/listBase.json")

# Sport ID РПЛ у Fonbet
SPORT_ID_RPL = 11935

# Кодировка факторов Fonbet (стандартная)
F_HOME = 921   # П1
F_DRAW = 922   # X
F_AWAY = 923   # П2
F_TOTAL_OVER_25 = 930   # ТБ (фактор общий для всех линий, линия в pt/p)
F_TOTAL_UNDER_25 = 931  # ТМ (фактор общий для всех линий, линия в pt/p)
F_HANDICAP1_P1 = 927    # Ф1 (+1)
F_HANDICAP2_M1 = 928    # Ф2 (-1)

BOOKMAKER_NAME = "Фонбет"


def extract_total_market(raw_factors, preferred_line: float = 2.5):
    """Выбрать тотал over/under из списка факторов Fonbet.

    Факторы f=930/931 содержат линию в pt (например "2.5") и p (250).
    Возвращает (over, under, line) или (None, None, None), если пары нет.
    """
    groups = {}
    for f in raw_factors or []:
        if not isinstance(f, dict):
            continue
        fid = f.get("f")
        if fid not in (F_TOTAL_OVER_25, F_TOTAL_UNDER_25):
            continue
        v = f.get("v")
        try:
            price = float(v)
        except (TypeError, ValueError):
            continue
        if price <= 1.0:
            continue

        line = None
        pt = f.get("pt")
        if pt not in (None, ""):
            try:
                line = float(str(pt).replace(",", "."))
            except (TypeError, ValueError):
                line = None
        if line is None:
            p = f.get("p")
            if p is not None:
                try:
                    line = float(p) / 100.0
                except (TypeError, ValueError):
                    line = None
        if line is None:
            continue

        entry = groups.setdefault(line, {"line": line, "over": None, "under": None})
        if fid == F_TOTAL_OVER_25:
            entry["over"] = price
        else:
            entry["under"] = price

    complete = [g for g in groups.values() if g["over"] and g["under"]]
    if not complete:
        return None, None, None

    target = preferred_line if preferred_line is not None else 2.5
    chosen = min(complete, key=lambda g: (abs(g["line"] - target), g["line"]))
    return chosen["over"], chosen["under"], chosen["line"]


def fetch_list_base(force: bool = False) -> dict:
    """Скачивает listBase (кэширует в data/cache/fonbet/listBase.json)."""
    if not force and CACHE_PATH.exists():
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))

    req = urllib.request.Request(
        LIST_BASE_URL,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
        },
    )
    # Отключаем system proxy (127.0.0.1:8118 мёртв)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=30) as r:
        body = r.read()
        if body[:1] == b"\x1f":  # gzip magic
            body = gzip.decompress(body)
    data = json.loads(body)
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def _top_events_by_sport(data: dict, sport_id: int) -> list[dict]:
    """Возвращает top-level матчи (level=1, kind=1) для указанного sportId."""
    return [
        e for e in data.get("events", [])
        if e.get("level") == 1
        and e.get("kind") == 1
        and e.get("sportId") == sport_id
    ]


def _cf_map(data: dict) -> dict[int, dict]:
    return {c["e"]: c for c in data.get("customFactors", []) if "e" in c}


def parse_rpl_events(data: dict) -> list[OddsEvent]:
    """Парсит РПЛ матчи + 1X2 odds в OddsEvent[]."""
    events = _top_events_by_sport(data, SPORT_ID_RPL)
    cf_map = _cf_map(data)

    out: list[OddsEvent] = []
    for ev in events:
        cf = cf_map.get(ev["id"])
        if not cf:
            continue
        raw_factors = cf.get("factors", [])
        factors = {f["f"]: f["v"] for f in raw_factors}

        odds_home = factors.get(F_HOME)
        odds_draw = factors.get(F_DRAW)
        odds_away = factors.get(F_AWAY)
        if not (odds_home and odds_draw and odds_away):
            continue

        total_over, total_under, total_line = extract_total_market(raw_factors, 2.5)
        out.append(OddsEvent(
            event_id=f"fonbet_{ev['id']}",
            sport="football",
            league="RPL",
            home=str(ev.get("team1", "")).strip(),
            away=str(ev.get("team2", "")).strip(),
            kickoff_iso=str(ev.get("startTime", "")),
            bookmaker=BOOKMAKER_NAME,
            odds_home=float(odds_home),
            odds_draw=float(odds_draw),
            odds_away=float(odds_away),
            odds_total_over=total_over,
            odds_total_under=total_under,
            total_line=total_line,
        ))
    return out


def fetch_rpl_odds(force: bool = False) -> list[OddsEvent]:
    """High-level: скачать + распарсить РПЛ."""
    data = fetch_list_base(force=force)
    return parse_rpl_events(data)


if __name__ == "__main__":
    events = fetch_rpl_odds(force=False)
    print(f"РПЛ events: {len(events)}")
    for e in events[:5]:
        print(f"  {e.home:22} vs {e.away:22} | "
              f"1={e.odds_home} X={e.odds_draw} 2={e.odds_away}")


# ---------------------------------------------------------------------------
# UEFA Champions + Conference League (добавлено 25.09.2026)
# Для consensus с Smarkets (биржа)
# ---------------------------------------------------------------------------
SPORT_ID_CHAMPIONS = 113724
SPORT_ID_CONFERENCE = 113730
UEFA_SPORT_IDS = (SPORT_ID_CHAMPIONS, SPORT_ID_CONFERENCE)
UEFA_LEAGUES = {
    SPORT_ID_CHAMPIONS: "UEFA Champions League",
    SPORT_ID_CONFERENCE: "UEFA Conference League",
}


def parse_uefa_events(data: dict) -> list[OddsEvent]:
    """Парсит матчи UEFA Champions + Conference League."""
    cf_map = _cf_map(data)
    out: list[OddsEvent] = []

    for sport_id in UEFA_SPORT_IDS:
        events = _top_events_by_sport(data, sport_id)
        league_name = UEFA_LEAGUES.get(sport_id, "UEFA")

        for ev in events:
            cf = cf_map.get(ev["id"])
            if not cf:
                continue
            raw_factors = cf.get("factors", [])
            factors = {f["f"]: f["v"] for f in raw_factors}
            odds_home = factors.get(F_HOME)
            odds_draw = factors.get(F_DRAW)
            odds_away = factors.get(F_AWAY)
            if not (odds_home and odds_draw and odds_away):
                continue

            total_over, total_under, total_line = extract_total_market(raw_factors, 2.5)
            out.append(OddsEvent(
                event_id=f"fonbet_{ev['id']}",
                sport="football",
                league=league_name,
                home=str(ev.get("team1", "")).strip(),
                away=str(ev.get("team2", "")).strip(),
                kickoff_iso=str(ev.get("startTime", "")),
                bookmaker=BOOKMAKER_NAME,
                odds_home=float(odds_home),
                odds_draw=float(odds_draw),
                odds_away=float(odds_away),
                odds_total_over=total_over,
                odds_total_under=total_under,
                total_line=total_line,
            ))
    return out


def fetch_uefa_odds(force: bool = False) -> list[OddsEvent]:
    """High-level: UEFA Champions + Conference League."""
    data = fetch_list_base(force=force)
    return parse_uefa_events(data)


# ---------------------------------------------------------------------------
# Лига наций УЕФА (для consensus с Smarkets)
# ---------------------------------------------------------------------------
SPORT_IDS_NATIONS = (46065, 46066, 46067, 46068)
NATIONS_DIVISIONS = {
    46065: "UEFA Nations League A",
    46066: "UEFA Nations League B",
    46067: "UEFA Nations League C",
    46068: "UEFA Nations League D",
}

# Дивизионы Лиги наций с нулевой/отрицательной ROI — исключаются по умолчанию
NATIONS_EXCLUDE_TIERS = ["C", "D"]


def parse_nations_events(data: dict) -> list[OddsEvent]:
    """Парсит матчи Лиги наций УЕФА (дивизионы A/B/C/D)."""
    cf_map = _cf_map(data)
    out: list[OddsEvent] = []

    for sport_id in SPORT_IDS_NATIONS:
        # Skip excluded tiers (League C/D — 0/28 win rate)
        division = NATIONS_DIVISIONS.get(sport_id, "")
        tier = division.rsplit(" ", 1)[-1] if division else ""
        if tier in NATIONS_EXCLUDE_TIERS:
            continue
        events = _top_events_by_sport(data, sport_id)
        league_name = division or "UEFA Nations League"
        for ev in events:
            cf = cf_map.get(ev["id"])
            if not cf:
                continue
            raw_factors = cf.get("factors", [])
            factors = {f["f"]: f["v"] for f in raw_factors}
            oh = factors.get(F_HOME)
            od = factors.get(F_DRAW)
            oa = factors.get(F_AWAY)
            if not (oh and od and oa):
                continue
            total_over, total_under, total_line = extract_total_market(raw_factors, 2.5)
            out.append(OddsEvent(
                event_id=f"fonbet_{ev['id']}",
                sport="football",
                league=league_name,
                home=str(ev.get("team1", "")).strip(),
                away=str(ev.get("team2", "")).strip(),
                kickoff_iso=str(ev.get("startTime", "")),
                bookmaker=BOOKMAKER_NAME,
                odds_home=float(oh),
                odds_draw=float(od),
                odds_away=float(oa),
                odds_total_over=total_over,
                odds_total_under=total_under,
                total_line=total_line,
            ))
    return out


def fetch_nations_odds(force: bool = False) -> list[OddsEvent]:
    """High-level: Лига наций УЕФА."""
    data = fetch_list_base(force=force)
    return parse_nations_events(data)
