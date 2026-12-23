# EVR-0065: More Pinnacle sources in pipeline

- Date: 2026-12-23
- Scope: `tg_bot.py` (`build_pipeline`)
- Goal: increase the number of Pinnacle (TheOddsAPI) source events used for consensus/value bets.

## Problem
The pipeline only used Pinnacle for EPL, Bundesliga, La Liga, Serie A, Nations League, UEL, UECL, and Ligue 1. Cached Pinnacle data for Eredivisie and Primeira Liga existed but was not requested, so the effective source count was too low.

## Change
- Request `soccer_netherlands_eredivisie` and `soccer_portugal_primeira_liga` in addition to the existing Pinnacle sports.
- Increase the Smarkets fetch window from 24h to 72h and cap from 10 to 30 events (deadline 40s).

## Verification
- `py_compile tg_bot.py` -> PASS
- Targeted tests (`test_tg_chat.py`, `test_express_tickets.py`, `test_express_justification.py`) -> 82 passed, 2 deselected
- Full suite baseline remains `371 passed, 7 skipped, 2 deselected`
