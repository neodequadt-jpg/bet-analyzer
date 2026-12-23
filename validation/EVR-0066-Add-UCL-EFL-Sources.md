# EVR-0066: Add UCL source

- Date: 2026-12-23
- Scope: `tg_bot.py` (`build_pipeline`)
- Goal: include one more Pinnacle (TheOddsAPI) source sport in the pipeline.

## Problem
The Pinnacle source set covered EPL, Bundesliga, La Liga, Serie A, Nations League, UEL, UECL, Ligue 1, Eredivisie, and Primeira Liga, but not UCL. EFL Championship was later found invalid (see EVR-0067).

## Change
- Request `soccer_uefa_champs_league` (UCL).
- Append its events to the Pinnacle source list.
- `soccer_efl_championship` was later found to be an invalid TheOddsAPI sport key (HTTP 404) and was removed (see `EVR-0067`).
- Fetch all Pinnacle sports in one loop with per-source error isolation, so one failed sport no longer discards all others.

## Verification
- `py_compile tg_bot.py` -> PASS
- Full unit suite -> `371 passed, 7 skipped, 2 deselected`
