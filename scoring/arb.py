"""
Arbitrage (surebet) detection.

Finds markets where best available odds across bookmakers guarantee profit:
    sum(1 / best_odds_i) < 1
"""
from __future__ import annotations

import html
import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from typing import Any

from bookmakers.registry import get_bookmaker


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))

DEFAULT_BANK = 10000.0
MIN_ARB_EDGE = 0.002  # 0.2% after rounding/noise
SEEN_TTL_SEC = 30 * 60
SEEN_PATH = os.path.join("data", "cache", "arbs_seen.json")


@dataclass
class ArbLeg:
    outcome: str
    bookmaker: str
    odds: float
    stake: float
    payout: float


@dataclass
class Arbitrage:
    event: dict
    market: str
    line: float | None
    edge: float
    roi_pct: float
    total_inverse: float
    legs: list[ArbLeg]
    bank: float
    key: str

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


def _is_exchange(bookmaker_name: str) -> bool:
    cfg = get_bookmaker(bookmaker_name)
    if cfg is None:
        return False
    return bool(cfg.get("is_exchange"))


def _market_label(market: str, line: float | None) -> str:
    if market == "1x2":
        return "1X2"
    if market == "2way":
        return "П1/П2"
    if market == "total" and line is not None:
        return f"Тотал {line:g}"
    if market == "total":
        return "Тотал"
    return market


def _outcome_label(outcome: str) -> str:
    if outcome == "home":
        return "П1"
    if outcome == "draw":
        return "X"
    if outcome == "away":
        return "П2"
    if outcome.startswith("over_"):
        return f"ТБ {outcome.split('_', 1)[1]}"
    if outcome.startswith("under_"):
        return f"ТМ {outcome.split('_', 1)[1]}"
    return outcome


def _seen_path(path: str | None = None) -> str:
    return path or SEEN_PATH


def _load_seen(path: str | None = None) -> dict[str, float]:
    path = _seen_path(path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k): float(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def _save_seen(seen: dict[str, float], path: str | None = None) -> None:
    path = _seen_path(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(seen, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def cleanup_seen(seen: dict[str, float], now: float | None = None, ttl: int = SEEN_TTL_SEC) -> dict[str, float]:
    now = time.time() if now is None else now
    return {k: ts for k, ts in seen.items() if now - float(ts) <= ttl}


def mark_seen(keys: list[str], path: str | None = None, now: float | None = None, ttl: int = SEEN_TTL_SEC) -> dict[str, float]:
    path = _seen_path(path)
    now = time.time() if now is None else now
    seen = cleanup_seen(_load_seen(path), now=now, ttl=ttl)
    for key in keys:
        seen[key] = now
    _save_seen(seen, path)
    return seen


def filter_new_arbs(arbs: list[Arbitrage], path: str | None = None, now: float | None = None, ttl: int = SEEN_TTL_SEC) -> list[Arbitrage]:
    path = _seen_path(path)
    now = time.time() if now is None else now
    seen = cleanup_seen(_load_seen(path), now=now, ttl=ttl)
    fresh = [a for a in arbs if a.key not in seen]
    if fresh:
        for a in fresh:
            seen[a.key] = now
        _save_seen(seen, path)
    else:
        # still persist cleanup
        if os.path.exists(path):
            _save_seen(seen, path)
    return fresh


def _best_odds_by_outcome(consensus: dict[str, Any], outcomes: list[str], include_exchanges: bool = False) -> dict[str, tuple[str, float]]:
    best: dict[str, tuple[str, float]] = {}
    for outcome in outcomes:
        info = consensus.get(outcome) or {}
        for bk, odds in (info.get("bookmaker_odds") or {}).items():
            if not include_exchanges and _is_exchange(bk):
                continue
            try:
                odds_f = float(odds)
            except (TypeError, ValueError):
                continue
            if odds_f <= 1.0:
                continue
            cur = best.get(outcome)
            if cur is None or odds_f > cur[1]:
                best[outcome] = (bk, odds_f)
    return best


def _arb_for_market(event: dict, market: str, line: float | None, consensus: dict[str, Any], outcomes: list[str],
                    bank: float = DEFAULT_BANK, min_edge: float = MIN_ARB_EDGE,
                    include_exchanges: bool = False) -> Arbitrage | None:
    best = _best_odds_by_outcome(consensus, outcomes, include_exchanges=include_exchanges)
    if len(best) != len(outcomes):
        return None

    inv_sum = sum(1.0 / best[o][1] for o in outcomes)
    if inv_sum <= 0 or inv_sum >= (1.0 - min_edge):
        return None

    edge = 1.0 - inv_sum
    legs: list[ArbLeg] = []
    for outcome in outcomes:
        bk, odds = best[outcome]
        stake = bank * (1.0 / odds) / inv_sum
        payout = stake * odds
        legs.append(ArbLeg(outcome=outcome, bookmaker=bk, odds=round(odds, 4), stake=round(stake, 2), payout=round(payout, 2)))

    key = "|".join([
        str(event.get("home", "")),
        str(event.get("away", "")),
        str(event.get("kickoff", "")),
        market,
        "" if line is None else str(line),
        *[f"{l.outcome}:{l.bookmaker}:{l.odds}" for l in legs],
    ])
    return Arbitrage(
        event={
            "home": event.get("home"),
            "away": event.get("away"),
            "league": event.get("league"),
            "sport": event.get("sport"),
            "kickoff": event.get("kickoff"),
        },
        market=market,
        line=line,
        edge=round(edge, 6),
        roi_pct=round(edge * 100, 4),
        total_inverse=round(inv_sum, 6),
        legs=legs,
        bank=bank,
        key=key,
    )


def find_arbitrage(markets: list[dict], bank: float = DEFAULT_BANK, min_edge: float = MIN_ARB_EDGE,
                   include_exchanges: bool = False) -> list[Arbitrage]:
    """Find arbitrage opportunities from evaluate_event() results."""
    arbs: list[Arbitrage] = []
    for item in markets or []:
        if item.get("status") != "ok":
            continue
        consensus = item.get("consensus") or {}
        event = item.get("event") or {}

        # 1X2 / 2-way
        main = [oc for oc in ("home", "draw", "away") if oc in consensus]
        if len(main) == 3:
            arb = _arb_for_market(event, "1x2", None, consensus, main, bank, min_edge, include_exchanges)
            if arb:
                arbs.append(arb)
        elif main == ["home", "away"]:
            arb = _arb_for_market(event, "2way", None, consensus, main, bank, min_edge, include_exchanges)
            if arb:
                arbs.append(arb)

        # totals by line
        lines: dict[str, float | None] = {}
        for outcome, info in consensus.items():
            if outcome.startswith("over_"):
                line_key = outcome.split("_", 1)[1]
                line = (info or {}).get("line")
                lines.setdefault(line_key, line)
        for line_key, line in lines.items():
            outcomes = [f"over_{line_key}", f"under_{line_key}"]
            if all(o in consensus for o in outcomes):
                line_val = line
                if line_val is None:
                    try:
                        line_val = float(line_key)
                    except Exception:
                        line_val = None
                arb = _arb_for_market(event, "total", line_val, consensus, outcomes, bank, min_edge, include_exchanges)
                if arb:
                    arbs.append(arb)

    arbs.sort(key=lambda a: a.edge, reverse=True)
    return arbs


def format_arbitrage(arbs: list[Arbitrage], bank: float = DEFAULT_BANK, title: str = "Арбитраж") -> str:
    if not arbs:
        return (
            f"🧮 <b>{_esc(title)}</b>\n\n"
            "Сейчас арбитражных вилок не найдено.\n"
            "Это нормально: чистые арбы редки и быстро исчезают."
        )
    lines = [f"🧮 <b>{_esc(title)}</b>", f"Банк для расчёта: <b>{bank:g}</b>", ""]
    for i, arb in enumerate(arbs[:10], 1):
        ev = arb.event
        lines.append(f"<b>{i}. {_esc(ev.get('home'))} vs {_esc(ev.get('away'))}</b>")
        meta = " · ".join(x for x in [ev.get('league'), _market_label(arb.market, arb.line)] if x)
        if meta:
            lines.append(f"   {meta}")
        lines.append(f"   Edge: <b>+{arb.roi_pct:.2f}%</b> | Σ(1/k)={arb.total_inverse:.4f}")
        for leg in arb.legs:
            lines.append(
                f"   • {_esc(_outcome_label(leg.outcome))} @ <b>{leg.odds:g}</b> ({_esc(leg.bookmaker)}) — ставка {leg.stake:g}, выплата {leg.payout:g}"
            )
        lines.append("")
    if len(arbs) > 10:
        lines.append(f"… и ещё {len(arbs) - 10}")
    lines.append("⚠️ Проверь лимиты/комиссию/правила БК перед ставкой. Арбы живут недолго.")
    return "\n".join(lines).strip()
