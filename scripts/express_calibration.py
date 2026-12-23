#!/usr/bin/env python3
"""Calibration report for express tickets with model probabilities.

Reads data/express_tickets/*.json. Uses only resolved legs that have:
- model_prob (our pre-match probability for picked outcome)
- result in {won,lost}  (push ignored)

Metrics:
- n, wins, losses
- hit rate
- Brier score (lower is better; 0.25 = coin-flip for 2-way)
- log loss
- avg model_prob, avg implied prob (1/odds)
- ROI (flat 1u stake on each leg, using odds)

No network. No secrets.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

TICKETS_DIR = Path(__file__).resolve().parent.parent / "data" / "express_tickets"


def _iter_legs(tickets_dir: Path):
    for p in sorted(tickets_dir.glob("*.json")):
        try:
            t = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for leg in t.get("legs") or []:
            yield t, leg, p.name


def compute_report(tickets_dir: Path = TICKETS_DIR) -> dict:
    rows = []
    for t, leg, fname in _iter_legs(tickets_dir):
        prob = leg.get("model_prob")
        result = leg.get("result")
        odds = leg.get("odds")
        if not isinstance(prob, (int, float)):
            continue
        if result not in ("won", "lost"):
            continue
        try:
            odds_f = float(odds) if odds is not None else None
        except Exception:
            odds_f = None
        y = 1.0 if result == "won" else 0.0
        p = max(1e-6, min(1 - 1e-6, float(prob)))
        rows.append({
            "file": fname,
            "event": leg.get("event"),
            "outcome": leg.get("outcome"),
            "prob": p,
            "y": y,
            "odds": odds_f,
            "brier": (p - y) ** 2,
            "logloss": -(y * math.log(p) + (1 - y) * math.log(1 - p)),
            "profit": (odds_f - 1.0) if (y == 1.0 and odds_f) else (-1.0 if y == 0.0 else 0.0),
        })
    n = len(rows)
    if n == 0:
        return {"n": 0, "message": "No resolved legs with model_prob yet."}
    wins = sum(1 for r in rows if r["y"] == 1.0)
    losses = n - wins
    brier = sum(r["brier"] for r in rows) / n
    logloss = sum(r["logloss"] for r in rows) / n
    avg_p = sum(r["prob"] for r in rows) / n
    odds_rows = [r for r in rows if r["odds"] and r["odds"] > 1]
    avg_implied = sum((1.0 / r["odds"]) for r in odds_rows) / len(odds_rows) if odds_rows else None
    roi = sum(r["profit"] for r in rows) / n
    return {
        "n": n,
        "wins": wins,
        "losses": losses,
        "hit_rate": wins / n,
        "brier": brier,
        "logloss": logloss,
        "avg_model_prob": avg_p,
        "avg_implied_prob": avg_implied,
        "roi_flat_1u": roi,
        "rows": rows,
    }


def format_report(report: dict) -> str:
    if report.get("n", 0) == 0:
        return report.get("message", "No data")
    r = report
    lines = [
        f"Resolved legs with model_prob: {r['n']} (W {r['wins']} / L {r['losses']})",
        f"Hit rate: {r['hit_rate']*100:.1f}%",
        f"Brier: {r['brier']:.4f} (lower better)",
        f"Logloss: {r['logloss']:.4f}",
        f"Avg model prob: {r['avg_model_prob']*100:.1f}%",
    ]
    if r.get("avg_implied_prob") is not None:
        lines.append(f"Avg implied prob (1/odds): {r['avg_implied_prob']*100:.1f}%")
    lines.append(f"ROI flat 1u/leg: {r['roi_flat_1u']*100:+.1f}%")
    return "\n".join(lines)


if __name__ == "__main__":
    rep = compute_report()
    print(format_report(rep))
