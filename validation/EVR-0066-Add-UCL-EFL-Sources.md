# EVR-0066: Add UCL and EFL Championship sources

- Date: 2026-12-23
- Scope: `tg_bot.py` (`build_pipeline`)
- Goal: include two more Pinnacle (TheOddsAPI) source sports in the pipeline.

## Problem
The Pinnacle source set covered EPL, Bundesliga, La Liga, Serie A, Nations League, UEL, UECL, Ligue 1, Eredivisie, and Primeira Liga, but not UCL or EFL Championship, even though both sports exist in `SPORT_MAP`.

## Change
- Request `soccer_uefa_champs_league` (UCL) and `soccer_efl_championship` (EFL Championship).
- Append their events to the Pinnacle source list.
- Fetch all Pinnacle sports in one loop with per-source error isolation, so one failed sport no longer discards all others.

## Verification
- `py_compile tg_bot.py` -> PASS
- Full unit suite -> `371 passed, 7 skipped, 2 deselected`
