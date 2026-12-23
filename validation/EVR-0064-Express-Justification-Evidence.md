# EVR-0064: Express justification with leg evidence

- Date: 2026-12-23
- Scope: `tg_bot.py`, `tests/test_express_justification.py`, `tests/test_tg_chat.py`
- Goal: ensure the «Обосновать» callback shows per-leg evidence for saved express.

## Problem
- The `/express` path saved the last express without legs, so «Обосновать» fell back to the old text-only format.
- Legs from `_today_express_fallback()` and live-menu express paths lacked `home`, `away`, `kickoff_iso`, and therefore had no evidence.
- Deterministic fallback candidates also lacked `home`, `away`, `kickoff_iso`.

## Change
- Added `_enrich_leg_evidence()` to fill missing evidence/reason for an express leg.
- `_today_express_fallback_details()` now returns `(text, legs, total_odds)`; `_today_express_fallback()` remains a text-only wrapper.
- `cmd_express()` now saves the last express with legs and total odds for fallback, value, and deterministic fallback paths.
- Live-menu express legs are enriched with evidence before saving the last express.
- Removed the duplicate `_save_last_express()` call in the `/express` dispatch path.

## Verification
- `py_compile` for changed files -> PASS
- `pytest tests/test_tg_chat.py tests/test_express_tickets.py tests/test_express_justification.py -q`
  -> 81 passed, 2 deselected
