"""Live submenu: sport -> time -> matches + totals + express."""
import html
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""))


def _fmt_num(value) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def _total_line(e):
    """Return ready-to-render totals line or None if totals are missing."""
    over = e.get("odds_total_over")
    under = e.get("odds_total_under")
    line = e.get("total_line")
    if over is None or under is None or line is None:
        return None
    return (f"\u0422\u043e\u0442\u0430\u043b {_fmt_num(line)}: "
            f"\u0422\u0411 <code>{_fmt_num(over)}</code> | "
            f"\u0422\u041c <code>{_fmt_num(under)}</code>")


def _has_totals(e) -> bool:
    return _total_line(e) is not None

SPORTS_LIST = ["tt", "football", "hockey", "tennis", "basketball", "volleyball"]
SPORT_ALIASES = {
    "tt": "tt", "football": "football", "hockey": "hockey",
    "tennis": "tennis", "basketball": "basketball",
    "volleyball": "volleyball", "all": "all",
}


def _calc_row():
    return [{"text": "\U0001F9EE \u041a\u0430\u043b\u044c\u043a\u0443\u043b\u044f\u0442\u043e\u0440",
             "callback_data": "calc"}]


def sport_keyboard():
    return {"inline_keyboard": [
        [{"text": "\U0001F3D3 TT", "callback_data": "live_sport:tt"},
         {"text": "\u26bd \u0424\u0443\u0442\u0431\u043e\u043b",
          "callback_data": "live_sport:football"}],
        [{"text": "\U0001F3D2 \u0425\u043e\u043a\u043a\u0435\u0439",
          "callback_data": "live_sport:hockey"},
         {"text": "\U0001F3BE \u0422\u0435\u043d\u043d\u0438\u0441",
          "callback_data": "live_sport:tennis"}],
        [{"text": "\U0001F3C0 \u0411\u0430\u0441\u043a\u0435\u0442",
          "callback_data": "live_sport:basketball"},
         {"text": "\U0001F3D0 \u0412\u043e\u043b\u0435\u0439",
          "callback_data": "live_sport:volleyball"}],
        [{"text": "\U0001F30D \u0412\u0441\u0435 \u0441\u043f\u043e\u0440\u0442\u044b",
          "callback_data": "live_sport:all"}],
        _calc_row(),
        [{"text": "\u2b05\ufe0f \u041d\u0430\u0437\u0430\u0434",
          "callback_data": "back:main"}],
    ]}


def totals_sport_keyboard():
    return {"inline_keyboard": [
        [{"text": "\U0001F3D3 TT", "callback_data": "totals_sport:tt"},
         {"text": "\u26bd \u0424\u0443\u0442\u0431\u043e\u043b",
          "callback_data": "totals_sport:football"}],
        [{"text": "\U0001F3D2 \u0425\u043e\u043a\u043a\u0435\u0439",
          "callback_data": "totals_sport:hockey"},
         {"text": "\U0001F3BE \u0422\u0435\u043d\u043d\u0438\u0441",
          "callback_data": "totals_sport:tennis"}],
        [{"text": "\U0001F3C0 \u0411\u0430\u0441\u043a\u0435\u0442",
          "callback_data": "totals_sport:basketball"},
         {"text": "\U0001F3D0 \u0412\u043e\u043b\u0435\u0439",
          "callback_data": "totals_sport:volleyball"}],
        [{"text": "\U0001F30D \u0412\u0441\u0435 \u0441\u043f\u043e\u0440\u0442\u044b",
          "callback_data": "totals_sport:all"}],
        _calc_row(),
        [{"text": "\u2b05\ufe0f \u041d\u0430\u0437\u0430\u0434",
          "callback_data": "back:main"}],
    ]}


def totals_time_keyboard(sport):
    return {"inline_keyboard": [
        [{"text": "\u26a1 1 \u0447\u0430\u0441", "callback_data": f"totals_run:{sport}:1"},
         {"text": "\U0001F4C5 24 \u0447\u0430\u0441\u0430", "callback_data": f"totals_run:{sport}:24"}],
        [{"text": "\U0001F4C6 72 \u0447\u0430\u0441\u0430", "callback_data": f"totals_run:{sport}:72"},
         {"text": "\U0001F5D3 7 \u0434\u043d\u0435\u0439", "callback_data": f"totals_run:{sport}:168"}],
        [{"text": "\U0001F4C5 30 \u0434\u043d\u0435\u0439", "callback_data": f"totals_run:{sport}:720"}],
        _calc_row(),
        [{"text": "\u2b05\ufe0f \u041d\u0430\u0437\u0430\u0434", "callback_data": "totals_sport:root"}],
    ]}


def totals_result_keyboard(sport, hours):
    return {"inline_keyboard": [
        [{"text": "\u26a1 \u042d\u043a\u0441\u043f\u0440\u0435\u0441\u0441 \u043d\u0430 \u0442\u043e\u0442\u0430\u043b",
          "callback_data": f"live_express_total:{sport}:{hours}"}],
        [{"text": "\u23f1 \u0414\u0440\u0443\u0433\u043e\u0435 \u043e\u043a\u043d\u043e",
          "callback_data": f"totals_sport:{sport}"}],
        _calc_row(),
        [{"text": "\u2b05\ufe0f \u041a \u0441\u043f\u043e\u0440\u0442\u0430\u043c",
          "callback_data": "totals_sport:root"}],
    ]}


def time_keyboard(sport):
    return {"inline_keyboard": [
        [{"text": "\u26a1 1 \u0447\u0430\u0441", "callback_data": f"live_run:{sport}:1"},
         {"text": "\U0001F4C5 24 \u0447\u0430\u0441\u0430", "callback_data": f"live_run:{sport}:24"}],
        [{"text": "\U0001F4C6 72 \u0447\u0430\u0441\u0430", "callback_data": f"live_run:{sport}:72"},
         {"text": "\U0001F5D3 7 \u0434\u043d\u0435\u0439", "callback_data": f"live_run:{sport}:168"}],
        [{"text": "\U0001F4C5 30 \u0434\u043d\u0435\u0439", "callback_data": f"live_run:{sport}:720"}],
        _calc_row(),
        [{"text": "\u2b05\ufe0f \u041d\u0430\u0437\u0430\u0434", "callback_data": "back:sports"}],
    ]}


def result_keyboard(sport, hours):
    return {"inline_keyboard": [
        [{"text": "\u26a1 \u0421\u043e\u0431\u0440\u0430\u0442\u044c \u044d\u043a\u0441\u043f\u0440\u0435\u0441\u0441",
          "callback_data": f"live_express:{sport}:{hours}"}],
        _calc_row(),
        [{"text": "\u2b05\ufe0f \u041a \u0432\u0440\u0435\u043c\u0435\u043d\u0438",
          "callback_data": f"live_sport:{sport}"}],
    ]}


def express_choice_keyboard(sport, hours):
    return {"inline_keyboard": [
        [{"text": "\U0001F3C6 \u041d\u0430 \u043f\u043e\u0431\u0435\u0434\u0443",
          "callback_data": f"live_express_win:{sport}:{hours}"},
         {"text": "\U0001F3AF \u041d\u0430 \u0442\u043e\u0442\u0430\u043b",
          "callback_data": f"live_express_total:{sport}:{hours}"}],
        _calc_row(),
        [{"text": "\u2b05\ufe0f \u041a \u043c\u0430\u0442\u0447\u0430\u043c",
          "callback_data": f"live_run:{sport}:{hours}"}],
    ]}


def fetch_matches(sport, hours):
    """Return list of dicts with home/away/league/start_ts/odds_home/odds_away."""
    if sport == "all":
        return _fetch_multi(hours)
    try:
        from bookmakers.fonbet_extended import fetch_events_by_sport, resolve_sport
        sid = resolve_sport(sport)
        if sid is None:
            return []
        # more events for larger windows
        max_ev = 500 if hours >= 168 else max(20, hours * 3)
        return fetch_events_by_sport(sid, hours=hours, max_events=max_ev)
    except Exception as e:
        print(f"[live_menu] fetch {sport} failed: {e}")
        return []


def _fetch_multi(hours):
    """3 per sport across 6 sports, deduped."""
    out = []
    for sp in SPORTS_LIST:
        try:
            evs = fetch_matches(sp, hours)
            for e in evs[:3]:
                d = dict(e)
                d["_sport"] = sp
                out.append(d)
        except Exception:
            continue
    return out


def fetch_totals_matches(sport, hours):
    """Matches that have both over/under totals and a line."""
    if sport == "all":
        out = []
        for sp in SPORTS_LIST:
            try:
                evs = [e for e in fetch_matches(sp, hours) if _has_totals(e)]
            except Exception:
                continue
            for e in evs[:3]:
                d = dict(e)
                d["_sport"] = sp
                out.append(d)
        return out
    return [e for e in fetch_matches(sport, hours) if _has_totals(e)]


def format_matches(events, sport, hours):
    now = datetime.now(MSK)
    end = now + timedelta(hours=hours)
    label = "все спорты" if sport == "all" else sport
    header = (f"\U0001F534 <b>/live {label} \u2014 {hours} \u0447</b>\n"
              f"{now:%d.%m %H:%M} \u2192 {end:%d.%m %H:%M} \u041c\u0421\u041a\n\n")
    if not events:
        return header + "\u041c\u0430\u0442\u0447\u0435\u0439 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u043e."
    lines = [header]
    for i, e in enumerate(events, 1):
        ts = e.get("start_ts", 0)
        dt = datetime.fromtimestamp(ts, tz=MSK) if ts else None
        time_str = f"{dt:%H:%M}" if dt else "\u2014"
        oh = e.get("odds_home") or "\u2014"
        oa = e.get("odds_away") or "\u2014"
        sp_tag = f" [{e.get('_sport','')}]" if sport == "all" else ""
        lines.append(f"{i}. <b>{time_str}</b> {_esc(e.get('home',''))} vs {_esc(e.get('away',''))}{sp_tag}")
        if e.get("league"):
            lines.append(f"   {_esc(e['league'][:50])}")
        lines.append(f"   \u041f1: <code>{oh}</code> | \u041f2: <code>{oa}</code>")
        total_line = _total_line(e)
        if total_line:
            lines.append(f"   {total_line}")
    lines.append(f"\n\u0412\u0441\u0435\u0433\u043e: {min(len(events),15)}")
    return "\n".join(lines)


def format_totals_matches(events, sport, hours):
    now = datetime.now(MSK)
    end = now + timedelta(hours=hours)
    label = "все спорты" if sport == "all" else sport
    header = (f"\U0001F3AF <b>\u0422\u043e\u0442\u0430\u043b\u044b \u2014 {label} \u2014 {hours} \u0447</b>\n"
              f"{now:%d.%m %H:%M} \u2192 {end:%d.%m %H:%M} \u041c\u0421\u041a\n\n")
    if not events:
        return header + "\u041c\u0430\u0442\u0447\u0435\u0439 \u0441 \u0442\u043e\u0442\u0430\u043b\u0430\u043c\u0438 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u043e."
    lines = [header]
    shown = 0
    for i, e in enumerate(events[:50], 1):
        total_line = _total_line(e)
        if not total_line:
            continue
        shown += 1
        ts = e.get("start_ts", 0)
        dt = datetime.fromtimestamp(ts, tz=MSK) if ts else None
        time_str = dt.strftime("%d.%m %H:%M") if dt else "\u2014"
        sp_tag = f" [{e.get('_sport','')}]" if sport == "all" else ""
        lines.append(f"{i}. <b>{time_str}</b> {_esc(e.get('home',''))} vs {_esc(e.get('away',''))}{sp_tag}")
        if e.get("league"):
            lines.append(f"   {_esc(e['league'][:50])}")
        lines.append(f"   {total_line}")
    footer = f"\n\u0412\u0441\u0435\u0433\u043e: {len(events)}"
    if len(events) > 50:
        footer += f" (\u043f\u043e\u043a\u0430\u0437\u0430\u043d\u043e {shown})"
    lines.append(footer)
    return "\n".join(lines)


def build_express(events, sport, hours, market="win"):
    """Build 3-leg express.

    market="win" picks the favourite (lower odds) in П1/П2.
    market="total" picks the favourite side (lower odds) in ТБ/ТМ.
    """
    is_total = str(market or "win").lower() in ("total", "totals")
    scored = []
    for e in events:
        if is_total:
            oh = e.get("odds_total_over")
            oa = e.get("odds_total_under")
            line = e.get("total_line")
            if oh is None or oa is None or line is None:
                continue
            try:
                oh = float(oh)
                oa = float(oa)
                line = float(line)
                implied = 1/oh + 1/oa
            except (ZeroDivisionError, TypeError, ValueError):
                continue
            if oh < oa:
                side = f"\u0442\u043e\u0442\u0430\u043b \u0431\u043e\u043b\u044c\u0448\u0435 {_fmt_num(line)}"
                odds = oh
            else:
                side = f"\u0442\u043e\u0442\u0430\u043b \u043c\u0435\u043d\u044c\u0448\u0435 {_fmt_num(line)}"
                odds = oa
        else:
            oh = e.get("odds_home")
            oa = e.get("odds_away")
            if not oh or not oa:
                continue
            try:
                oh = float(oh)
                oa = float(oa)
                implied = 1/oh + 1/oa
            except (ZeroDivisionError, TypeError, ValueError):
                continue
            if oh < oa:
                side = f"\u043f\u043e\u0431\u0435\u0434\u0430 {e['home']}"
                odds = oh
            else:
                side = f"\u043f\u043e\u0431\u0435\u0434\u0430 {e['away']}"
                odds = oa
        scored.append((implied, e, side, odds))
    if len(scored) < 2:
        return None
    scored.sort(key=lambda x: x[0])

    # Multi-sport: 1 per sport
    if sport == "all":
        seen = set()
        filtered = []
        for item in scored:
            e = item[1]
            sp = e.get("_sport", "?")
            if sp in seen:
                continue
            seen.add(sp)
            filtered.append(item)
            if len(filtered) >= 3:
                break
        scored = filtered

    legs = []
    for _, e, side, odds in scored[:3]:
        ts = e.get("start_ts", 0)
        dt = datetime.fromtimestamp(ts, tz=MSK) if ts else None
        time_str = f"{dt:%d.%m %H:%M}" if dt else "?"
        legs.append({
            "event": f"{e['home']} vs {e['away']}",
            "outcome": side,
            "odds": odds,
            "league": e.get("league", ""),
            "kickoff": time_str,
        })
    total = 1.0
    for leg in legs:
        total *= leg["odds"]
    label = "мульти-спорт" if sport == "all" else sport
    title = "ЭКСПРЕСС НА ТОТАЛ" if is_total else "ЭКСПРЕСС"
    lines = [f"\U0001F3AF <b>{title} ({label}, {hours} \u0447)</b>\n"]
    for i, leg in enumerate(legs, 1):
        lines.append(f"{i}. <b>{leg['event']}</b> ({leg['kickoff']})")
        lines.append(f"   \u2014 {leg['outcome']}")
        lines.append(f"   @ <b>{leg['odds']}</b>")
        if leg["league"]:
            lines.append(f"   {leg['league'][:50]}")
        lines.append("")
    lines.append(f"\U0001F4CA \u0418\u0442\u043e\u0433\u043e: <b>{round(total, 2)}</b>")
    lines.append("\u26a0\ufe0f \u041d\u0435 value-\u0441\u0442\u0430\u0432\u043a\u0430, \u0430 \u0432\u044b\u0431\u043e\u0440 \u043f\u043e \u0440\u044b\u043d\u043e\u0447\u043d\u043e\u043c\u0443 \u043a\u043e\u043d\u0441\u0435\u043d\u0441\u0443\u0441\u0443.")
    ticket_legs = []
    for _, e, side, odds in scored[:3]:
        ts = e.get("start_ts", 0)
        kickoff_iso = datetime.fromtimestamp(ts, tz=MSK).isoformat() if ts else ""
        outcome_code = side
        # normalize outcome for resolver
        if side.startswith("победа "):
            winner = side[len("победа "):].strip()
            if winner == e.get("home", ""):
                outcome_code = "home"
            elif winner == e.get("away", ""):
                outcome_code = "away"
            else:
                outcome_code = side
        elif "больше" in side.lower():
            outcome_code = "over"
        elif "меньше" in side.lower():
            outcome_code = "under"
        ticket_legs.append({
            "event": f"{e['home']} vs {e['away']}",
            "home": e.get("home", ""),
            "away": e.get("away", ""),
            "outcome": outcome_code,
            "outcome_label": side,
            "odds": round(float(odds), 3),
            "league": e.get("league", ""),
            "kickoff_iso": kickoff_iso,
            "sport": e.get("_sport") or sport,
            "market": "total" if is_total else "win",
            "total_line": e.get("total_line"),
        })
    return "\n".join(lines), ticket_legs, round(total, 3)

