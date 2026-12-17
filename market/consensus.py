"""
Leave-one-out consensus.
Для каждого БК consensus считается без него.

Поддерживаемые рынки:
- 1X2 / 2-way (home/draw/away)
- тоталы over/under по линиям (ключи вида over_2.5 / under_2.5)
"""

from dataclasses import dataclass
from statistics import median, stdev

from bookmakers.parser import OddsEvent
from bookmakers.registry import get_bookmaker


@dataclass
class ConsensusOutcome:
    outcome: str
    consensus_prob: float
    consensus_odds: float
    confidence: float
    sources: int
    bookmaker_odds: dict
    line: float | None = None


def _implied_prob(odds: float) -> float:
    if odds is None or odds <= 1.0:
        return 0.0
    return 1.0 / odds


def _remove_margin(probs: list[float]) -> list[float]:
    total = sum(probs)
    if total <= 0:
        return probs
    return [p / total for p in probs]


def _aggregate_probs(bk_probs):
    if not bk_probs:
        return 0.0, 0.0, 0
    prob = median(bk_probs)
    sources = len(bk_probs)
    spread = stdev(bk_probs) if sources >= 2 else 0.0
    source_score = min(sources / 6.0, 1.0)
    spread_score = max(0.0, 1.0 - spread / 0.05)
    confidence = round(0.6 * source_score + 0.4 * spread_score, 2)
    return prob, confidence, sources


def _consensus_from_subset(subset, outcome):
    """
    Поддерживает:
    - 3-way рынок (football): home / draw / away
    - 2-way рынок (hockey, tennis): home / away
    """
    bk_probs = []
    for h, d, a in subset.values():
        if h is None or a is None:
            continue

        if d is None:
            # 2-way рынок
            if outcome == "draw":
                continue
            raw = [_implied_prob(h), _implied_prob(a)]
            normalized = _remove_margin(raw)
            idx = {"home": 0, "away": 1}[outcome]
        else:
            # 3-way рынок
            raw = [_implied_prob(h), _implied_prob(d), _implied_prob(a)]
            normalized = _remove_margin(raw)
            idx = {"home": 0, "draw": 1, "away": 2}[outcome]

        bk_probs.append(normalized[idx])

    return _aggregate_probs(bk_probs)


def _line_key(line: float) -> str:
    return f"{float(line):g}"


def _total_lines_by_bk(events):
    """Собрать тоталы по линиям: {line_key: {line, bookmakers: {bk: (over, under)}}}."""
    by_line = {}
    for ev in events:
        line = ev.total_line
        over = ev.odds_total_over
        under = ev.odds_total_under
        if line is None or over is None or under is None:
            continue
        if over <= 1.0 or under <= 1.0:
            continue
        try:
            line_f = float(line)
        except (TypeError, ValueError):
            continue
        if not (over > 1.0 and under > 1.0):
            continue
        key = _line_key(line_f)
        entry = by_line.setdefault(key, {"line": line_f, "bookmakers": {}})
        entry["bookmakers"][ev.bookmaker] = (over, under)
    return by_line


def _consensus_total_from_subset(bk_lines, outcome):
    """2-way devig для тотала: bk_lines = {bk: (over, under)}."""
    bk_probs = []
    idx = {"over": 0, "under": 1}.get(outcome)
    if idx is None:
        return 0.0, 0.0, 0

    for over, under in bk_lines.values():
        if over is None or under is None or over <= 1.0 or under <= 1.0:
            continue
        raw = [_implied_prob(over), _implied_prob(under)]
        if raw[0] <= 0 or raw[1] <= 0:
            continue
        normalized = _remove_margin(raw)
        bk_probs.append(normalized[idx])

    return _aggregate_probs(bk_probs)


def build_consensus(events):
    raw_by_bk = {ev.bookmaker: (ev.odds_home, ev.odds_draw, ev.odds_away) for ev in events}
    result = {}
    for outcome in ("home", "draw", "away"):
        prob, conf, src = _consensus_from_subset(raw_by_bk, outcome)
        if src == 0:
            continue
        odds_map = {
            ev.bookmaker: getattr(ev, f"odds_{outcome}")
            for ev in events if getattr(ev, f"odds_{outcome}")
        }
        result[outcome] = ConsensusOutcome(
            outcome=outcome,
            consensus_prob=round(prob, 4),
            consensus_odds=round(1 / prob, 2) if prob else 0.0,
            confidence=conf,
            sources=src,
            bookmaker_odds=odds_map,
        )

    for line_key, info in sorted(
        _total_lines_by_bk(events).items(), key=lambda kv: kv[1]["line"]
    ):
        bk_lines = info["bookmakers"]
        for outcome_name, idx in (("over", 0), ("under", 1)):
            prob, conf, src = _consensus_total_from_subset(bk_lines, outcome_name)
            if src == 0:
                continue
            key = f"{outcome_name}_{line_key}"
            result[key] = ConsensusOutcome(
                outcome=key,
                consensus_prob=round(prob, 4),
                consensus_odds=round(1 / prob, 2) if prob else 0.0,
                confidence=conf,
                sources=src,
                bookmaker_odds={
                    bk: pair[idx] for bk, pair in bk_lines.items()
                },
                line=info["line"],
            )
    return result


def consensus_per_bookmaker(events):
    raw_by_bk = {ev.bookmaker: (ev.odds_home, ev.odds_draw, ev.odds_away) for ev in events}
    total_lines = _total_lines_by_bk(events)
    result = {}
    for bk_name in raw_by_bk:
        subset = {k: v for k, v in raw_by_bk.items() if k != bk_name}
        bk_result = {}
        if subset:
            for outcome in ("home", "draw", "away"):
                prob, conf, src = _consensus_from_subset(subset, outcome)
                if src == 0:
                    continue
                bk_result[outcome] = ConsensusOutcome(
                    outcome=outcome,
                    consensus_prob=round(prob, 4),
                    consensus_odds=round(1 / prob, 2) if prob else 0.0,
                    confidence=conf,
                    sources=src,
                    bookmaker_odds={
                        k: raw_by_bk[k][{"home": 0, "draw": 1, "away": 2}[outcome]]
                        for k in subset
                    },
                )

        for line_key, info in sorted(
            total_lines.items(), key=lambda kv: kv[1]["line"]
        ):
            sub_lines = {
                k: pair for k, pair in info["bookmakers"].items() if k != bk_name
            }
            if not sub_lines:
                continue
            for outcome_name, idx in (("over", 0), ("under", 1)):
                prob, conf, src = _consensus_total_from_subset(sub_lines, outcome_name)
                if src == 0:
                    continue
                key = f"{outcome_name}_{line_key}"
                bk_result[key] = ConsensusOutcome(
                    outcome=key,
                    consensus_prob=round(prob, 4),
                    consensus_odds=round(1 / prob, 2) if prob else 0.0,
                    confidence=conf,
                    sources=src,
                    bookmaker_odds={
                        k: pair[idx] for k, pair in sub_lines.items()
                    },
                    line=info["line"],
                )
        if bk_result:
            result[bk_name] = bk_result
    return result


def evaluate_event(events):
    if not events:
        return {"status": "no_data"}

    market_consensus = build_consensus(events)
    per_bk = consensus_per_bookmaker(events)

    best_odds = {}
    for outcome in market_consensus:
        odds_map = market_consensus[outcome].bookmaker_odds
        if not odds_map:
            continue
        # Исключаем биржи (Smarkets, ~0 margin): используются только
        # для калибровки consensus. Value-ставку пользователь должен
        # мочь реально поставить в легальном РФ БК (ЦУПИС).
        legal_map = {
            bk: o for bk, o in odds_map.items()
            if not getattr(get_bookmaker(bk), "is_exchange", False)
        }
        if not legal_map:
            continue
        best_bk = max(legal_map, key=legal_map.get)
        bk_info = get_bookmaker(best_bk)
        best_odds[outcome] = {
            "bookmaker": best_bk,
            "odds": legal_map[best_bk],
            "trust_score": bk_info.trust_score if bk_info else 0.5,
            "cupis": bk_info.cupis if bk_info else None,
        }

    return {
        "status": "ok",
        "event": {
            "sport": events[0].sport,
            "league": events[0].league,
            "home": events[0].home,
            "away": events[0].away,
            "kickoff": events[0].kickoff_iso,
        },
        "consensus": {k: v.__dict__ for k, v in market_consensus.items()},
        "consensus_per_bk": {
            bk: {out: c.__dict__ for out, c in outcomes.items()}
            for bk, outcomes in per_bk.items()
        },
        "best_odds": best_odds,
    }
