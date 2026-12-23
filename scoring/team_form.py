"""Team form, home/away splits, rest days and a simple Poisson baseline.

Data source: local footbolno.ru CSV cache (RPL league_id=235).
No network calls are made here; the module only reads cached CSV files.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from providers.footbolno import _normalize_name

DEFAULT_CSV_DIR = Path(__file__).resolve().parent.parent / "data" / "footbolno"
DEFAULT_CSV_PATH = DEFAULT_CSV_DIR / "league-235.csv"
# Prefer RPL by default when scanning local footbolno caches.
PREFERRED_LEAGUE_IDS = (235, 5)
RPL_LEAGUE_ID = 235
DEFAULT_HALF_LIFE_DAYS = 180.0
SHRINK_MATCHES = 4.0
FORM_N = 5

_CACHE: dict[tuple[str, int], tuple[list["MatchRecord"], dict[str, list["MatchRecord"]]]] = {}


@dataclass(frozen=True)
class MatchRecord:
    date: datetime
    home_id: str
    away_id: str
    home: str
    away: str
    home_goals: int
    away_goals: int
    season: str = ""


def _parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
    else:
        s = str(value).strip()
        if not s:
            return None
        try:
            if s.lstrip("-").isdigit():
                dt = datetime.fromtimestamp(int(s), tz=timezone.utc)
            else:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except (ValueError, OSError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _read_csv(path: Path) -> list[MatchRecord]:
    matches: list[MatchRecord] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if (row.get("status") or "").strip().lower() != "finished":
                continue
            try:
                hg = int(row.get("home_goals") or "")
                ag = int(row.get("away_goals") or "")
            except (TypeError, ValueError):
                continue
            dt = _parse_dt(row.get("date_utc"))
            hid = (row.get("home_id") or "").strip()
            aid = (row.get("away_id") or "").strip()
            if dt is None or not hid or not aid:
                continue
            matches.append(MatchRecord(
                date=dt,
                home_id=hid,
                away_id=aid,
                home=(row.get("home") or "").strip(),
                away=(row.get("away") or "").strip(),
                home_goals=hg,
                away_goals=ag,
                season=(row.get("season") or "").strip(),
            ))
    matches.sort(key=lambda m: m.date)
    return matches


def _index_matches(matches: Sequence[MatchRecord]) -> dict[str, list[MatchRecord]]:
    by_team: dict[str, list[MatchRecord]] = {}
    for m in matches:
        by_team.setdefault(m.home_id, []).append(m)
        by_team.setdefault(m.away_id, []).append(m)
    return by_team


def load_matches(csv_path: Path | str | None = None) -> list[MatchRecord]:
    path = Path(csv_path) if csv_path is not None else DEFAULT_CSV_PATH
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return []
    key = (str(path), mtime)
    cached = _CACHE.get(key)
    if cached is None:
        matches = _read_csv(path)
        cached = (matches, _index_matches(matches))
        _CACHE[key] = cached
    return cached[0]


def _get_matches_and_index(csv_path: Path | str | None = None):
    path = Path(csv_path) if csv_path is not None else DEFAULT_CSV_PATH
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return [], {}
    key = (str(path), mtime)
    cached = _CACHE.get(key)
    if cached is None:
        matches = _read_csv(path)
        cached = (matches, _index_matches(matches))
        _CACHE[key] = cached
    return cached


def _build_name_index(matches: Sequence[MatchRecord]) -> dict:
    exact: dict[str, str] = {}
    ci: dict[str, str] = {}
    norm: dict[str, set[str]] = {}
    for m in matches:
        for tid, name in ((m.home_id, m.home), (m.away_id, m.away)):
            if not tid or not name:
                continue
            exact[name] = tid
            ci[name.lower()] = tid
            norm.setdefault(_normalize_name(name), set()).add(tid)
    return {"exact": exact, "ci": ci, "norm": norm}


def _resolve_from_index(name: str, index: dict) -> str | None:
    if not name:
        return None
    if name in index["exact"]:
        return index["exact"][name]
    low = name.lower()
    if low in index["ci"]:
        return index["ci"][low]
    n = _normalize_name(name)
    hit_set = index["norm"].get(n)
    if hit_set and len(hit_set) == 1:
        return next(iter(hit_set))
    parts = n.split()
    while len(parts) > 1:
        parts = parts[:-1]
        hit_set = index["norm"].get(" ".join(parts))
        if hit_set and len(hit_set) == 1:
            return next(iter(hit_set))
    return None


def resolve_team_id(name: str, matches: Sequence[MatchRecord]) -> str | None:
    return _resolve_from_index(name, _build_name_index(matches))


def poisson_1x2(home_goals: float, away_goals: float, max_goals: int = 8) -> tuple[float, float, float]:
    """Return (P(home win), P(draw), P(away win)) for independent Poisson goals."""
    lh = max(0.05, min(6.0, float(home_goals)))
    la = max(0.05, min(6.0, float(away_goals)))
    ph = [math.exp(-lh) * (lh ** k) / math.factorial(k) for k in range(max_goals + 1)]
    pa = [math.exp(-la) * (la ** k) / math.factorial(k) for k in range(max_goals + 1)]
    hw = draw = aw = 0.0
    for i, pi in enumerate(ph):
        for j, pj in enumerate(pa):
            p = pi * pj
            if i > j:
                hw += p
            elif i == j:
                draw += p
            else:
                aw += p
    total = hw + draw + aw
    if total <= 0:
        return (0.0, 0.0, 0.0)
    return (hw / total, draw / total, aw / total)


def _team_match_view(m: MatchRecord, team_id: str) -> tuple[bool, int, int]:
    is_home = m.home_id == team_id
    if is_home:
        return True, m.home_goals, m.away_goals
    return False, m.away_goals, m.home_goals


def recent_form(
    matches: Sequence[MatchRecord],
    team_id: str,
    before: datetime,
    *,
    venue: str | None = None,
    n: int = FORM_N,
) -> dict:
    """Last n finished matches before `before` (optionally home/away only)."""
    out = []
    for m in reversed(matches):
        if m.date >= before:
            continue
        if team_id not in (m.home_id, m.away_id):
            continue
        is_home, gf, ga = _team_match_view(m, team_id)
        if venue == "home" and not is_home:
            continue
        if venue == "away" and is_home:
            continue
        if gf > ga:
            res = "W"
        elif gf == ga:
            res = "D"
        else:
            res = "L"
        out.append((res, gf, ga, m.date))
        if len(out) >= n:
            break
    out.reverse()
    return {
        "results": "".join(r[0] for r in out),
        "matches": len(out),
        "wins": sum(1 for r in out if r[0] == "W"),
        "draws": sum(1 for r in out if r[0] == "D"),
        "losses": sum(1 for r in out if r[0] == "L"),
        "points": sum(3 if r[0] == "W" else 1 if r[0] == "D" else 0 for r in out),
        "goals_for": sum(r[1] for r in out),
        "goals_against": sum(r[2] for r in out),
    }


def rest_days(matches: Sequence[MatchRecord], team_id: str, before: datetime) -> int | None:
    for m in reversed(matches):
        if m.date < before and team_id in (m.home_id, m.away_id):
            return max(0, int((before - m.date).total_seconds() // 86400))
    return None


def _weighted_venue_stats(
    team_matches: Sequence[MatchRecord],
    team_id: str,
    before: datetime,
    venue: str,
    half_life_days: float,
) -> tuple[float, float, float] | None:
    """Weighted avg goals for/against in a venue, plus effective sample weight."""
    wsum = gf = ga = 0.0
    seen = 0
    for m in reversed(team_matches):
        if m.date >= before:
            continue
        is_home, f, a = _team_match_view(m, team_id)
        if (venue == "home") != is_home:
            continue
        days = max(0.0, (before - m.date).total_seconds() / 86400.0)
        w = 0.5 ** (days / half_life_days)
        wsum += w
        gf += w * f
        ga += w * a
        seen += 1
        if seen >= 60:
            break
    if wsum <= 0:
        return None
    return gf / wsum, ga / wsum, wsum


def _league_weighted_avgs(
    matches: Sequence[MatchRecord],
    before: datetime,
    half_life_days: float,
) -> tuple[float, float]:
    lw_h = lw_a = goal_h = goal_a = 0.0
    seen = 0
    for m in reversed(matches):
        if m.date >= before:
            continue
        days = max(0.0, (before - m.date).total_seconds() / 86400.0)
        w = 0.5 ** (days / half_life_days)
        lw_h += w
        lw_a += w
        goal_h += w * m.home_goals
        goal_a += w * m.away_goals
        seen += 1
        if seen >= 500:
            break
    avg_h = goal_h / lw_h if lw_h else 1.4
    avg_a = goal_a / lw_a if lw_a else 1.1
    return avg_h, avg_a


def model_probs(
    matches: Sequence[MatchRecord],
    by_team: dict[str, list[MatchRecord]],
    home_id: str,
    away_id: str,
    before: datetime,
    *,
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
) -> dict | None:
    """Weighted home/away Poisson baseline. Returns None if history is insufficient."""
    h_stats = _weighted_venue_stats(by_team.get(home_id, []), home_id, before, "home", half_life_days)
    a_stats = _weighted_venue_stats(by_team.get(away_id, []), away_id, before, "away", half_life_days)
    if not h_stats or not a_stats:
        return None
    avg_h, avg_a = _league_weighted_avgs(matches, before, half_life_days)
    if avg_h <= 0 or avg_a <= 0:
        return None
    h_gf, h_ga, h_w = h_stats
    a_gf, a_ga, a_w = a_stats
    sh_h = h_w / (h_w + SHRINK_MATCHES)
    sh_a = a_w / (a_w + SHRINK_MATCHES)
    home_att = (h_gf / avg_h) * sh_h + (1.0 - sh_h)
    home_def = (h_ga / avg_a) * sh_h + (1.0 - sh_h)
    away_att = (a_gf / avg_a) * sh_a + (1.0 - sh_a)
    away_def = (a_ga / avg_h) * sh_a + (1.0 - sh_a)
    lh = max(0.05, min(6.0, avg_h * home_att * away_def))
    la = max(0.05, min(6.0, avg_a * away_att * home_def))
    p_home, p_draw, p_away = poisson_1x2(lh, la)
    return {
        "home": round(p_home, 4),
        "draw": round(p_draw, 4),
        "away": round(p_away, 4),
        "expected_goals": {"home": round(lh, 2), "away": round(la, 2)},
        "samples": {"home": round(h_w, 2), "away": round(a_w, 2)},
    }


def build_evidence(
    matches: Sequence[MatchRecord],
    home: str,
    away: str,
    kickoff,
    *,
    injuries: dict | None = None,
    form_n: int = FORM_N,
) -> dict:
    """Build a compact pre-match evidence dict for one fixture."""
    dt = _parse_dt(kickoff)
    if dt is None:
        return {"available": False, "reason": "invalid_kickoff"}
    index = _build_name_index(matches)
    home_id = _resolve_from_index(home, index)
    away_id = _resolve_from_index(away, index)
    if not home_id or not away_id:
        return {"available": False, "reason": "team_not_found", "home": home, "away": away}
    by_team: dict[str, list[MatchRecord]] = {}
    for m in matches:
        if m.date >= dt:
            continue
        by_team.setdefault(m.home_id, []).append(m)
        by_team.setdefault(m.away_id, []).append(m)
    home_form = recent_form(matches, home_id, dt, venue=None, n=form_n)
    home_split = recent_form(matches, home_id, dt, venue="home", n=form_n)
    away_form = recent_form(matches, away_id, dt, venue=None, n=form_n)
    away_split = recent_form(matches, away_id, dt, venue="away", n=form_n)
    out = {
        "available": True,
        "home": {
            "team": home,
            "form": home_form,
            "split": home_split,
            "split_label": "home",
            "rest_days": rest_days(matches, home_id, dt),
        },
        "away": {
            "team": away,
            "form": away_form,
            "split": away_split,
            "split_label": "away",
            "rest_days": rest_days(matches, away_id, dt),
        },
        "model_probs": None,
        "expected_goals": None,
    }
    mp = model_probs(matches, by_team, home_id, away_id, dt)
    if mp:
        out["model_probs"] = {k: mp[k] for k in ("home", "draw", "away")}
        out["expected_goals"] = mp["expected_goals"]
    if injuries:
        out["injuries"] = injuries
    return out


def _discover_csv_paths() -> list[Path]:
    """Local footbolno caches, preferred leagues first."""
    if not DEFAULT_CSV_DIR.is_dir():
        return []
    found = {int(p.stem.split("-", 1)[1]): p
             for p in DEFAULT_CSV_DIR.glob("league-*.csv")
             if p.stem.split("-", 1)[-1].isdigit()}
    ordered = [found[i] for i in PREFERRED_LEAGUE_IDS if i in found]
    ordered.extend(p for i, p in sorted(found.items()) if i not in PREFERRED_LEAGUE_IDS)
    return ordered


def build_evidence_for_event(
    home: str,
    away: str,
    kickoff,
    *,
    injuries: dict | None = None,
    csv_path: Path | str | None = None,
) -> dict:
    """Best-effort wrapper: never raises, reads local cached CSV(s).

    When csv_path is omitted, scans local league caches (RPL first) and returns
    the first league where both teams resolve. Otherwise falls back to
    team_not_found/no_match_data instead of guessing.
    """
    try:
        if injuries is None:
            try:
                from bookmakers.flashscore_injuries import lookup_injuries_for_event
                injuries = lookup_injuries_for_event(home, away)
            except Exception:  # noqa: BLE001 - injuries are optional evidence
                injuries = None
        paths = [Path(csv_path)] if csv_path is not None else _discover_csv_paths()
        if not paths:
            return {"available": False, "reason": "no_match_data"}
        last_reason = "no_match_data"
        for path in paths:
            matches = load_matches(path)
            if not matches:
                continue
            ev = build_evidence(matches, home, away, kickoff, injuries=injuries)
            if ev.get("available"):
                return ev
            last_reason = ev.get("reason") or last_reason
        return {"available": False, "reason": last_reason, "home": home, "away": away}
    except Exception as exc:  # noqa: BLE001 - evidence must never break /express
        return {"available": False, "reason": f"error:{type(exc).__name__}"}


def _form_text_ru(form: dict) -> str:
    if not form or not form.get("matches"):
        return "нет данных"
    res_map = {"W": "В", "D": "Н", "L": "П"}
    seq = "".join(res_map.get(c, c) for c in form.get("results", ""))
    return (
        f"{seq} ({form['points']} очк, "
        f"{form['goals_for']}:{form['goals_against']})"
    )


def format_evidence_ru(ev: dict | None) -> list[str]:
    """Human-readable lines for a Telegram card or AI prompt."""
    if not ev or not ev.get("available"):
        return ["Статистика формы: нет данных по командам."]
    lines = []
    h = ev.get("home") or {}
    a = ev.get("away") or {}
    h_rest = h.get("rest_days")
    a_rest = a.get("rest_days")
    h_rest_s = f"{h_rest} дн." if h_rest is not None else "н/д"
    a_rest_s = f"{a_rest} дн." if a_rest is not None else "н/д"
    lines.append(
        f"Форма {h.get('team', '?')}: {_form_text_ru(h.get('form') or {})}; "
        f"дома: {_form_text_ru(h.get('split') or {})}; отдых: {h_rest_s}"
    )
    lines.append(
        f"Форма {a.get('team', '?')}: {_form_text_ru(a.get('form') or {})}; "
        f"в гостях: {_form_text_ru(a.get('split') or {})}; отдых: {a_rest_s}"
    )
    mp = ev.get("model_probs")
    eg = ev.get("expected_goals")
    if mp:
        model_line = (
            f"Модель: П1 {mp['home']*100:.0f}% / X {mp['draw']*100:.0f}% / "
            f"П2 {mp['away']*100:.0f}%"
        )
        if eg:
            model_line += f" (xG {eg['home']:.2f}:{eg['away']:.2f})"
        lines.append(model_line)
    injuries = ev.get("injuries")
    if isinstance(injuries, dict):
        home_inj = injuries.get("home") or []
        away_inj = injuries.get("away") or []
        if home_inj or away_inj:
            def _names(items):
                return ", ".join(
                    f"{p.get('name', '?')} ({p.get('reason', '?')})"
                    for p in items if isinstance(p, dict)
                ) or "нет"
            lines.append(f"Пропуски: дома — {_names(home_inj)}; гости — {_names(away_inj)}")
        else:
            lines.append("Пропуски/составы: данных пока нет (составы обычно за ~24ч до матча).")
    return lines
