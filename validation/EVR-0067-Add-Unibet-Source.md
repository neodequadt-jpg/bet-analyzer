# EVR-0067: Add unibet as second TheOddsAPI bookmaker; drop invalid EFL key

- Date: 2026-12-23
- Scope: `tg_bot.py` (`build_pipeline`), `bookmakers/theoddsapi_provider.py`
- Goal: expand TheOddsAPI source coverage; remove the invalid EFL key and
  add a second bookmaker (unibet) for overlapping matches.

## Problem
- `soccer_efl_championship` is not a valid TheOddsAPI sport key (HTTP 404).
- TheOddsAPI exposes unibet alongside pinnacle; requesting only pinnacle
  leaves overlapping matches with a single source.
- Provider cache was keyed by `sport_key` only, so data fetched for a
  different `bookmakers` set would be wrongly reused.

## Change
- Pinnacle sport list: removed `soccer_efl_championship` (invalid key).
- Pinnacle loop now requests `bookmakers="pinnacle,unibet"` for every sport.
- `theoddsapi_provider._cache_path/_read_cache/_write_cache` accept a
  `bookmakers` argument; cache files are per bookmaker set
  (e.g. `soccer_epl_pinnacle_unibet_odds.json`), so unibat data is cached
  separately from pinnacle-only data.
- UCL (`soccer_uefa_champs_league`) is a valid sport key (18 events) and is
  kept.

## Verification
- Remote probe: all sport keys OK except `soccer_efl_championship` (404);
  unibet available alongside pinnacle for `soccer_epl`.
- `py_compile tg_bot.py bookmakers/theoddsapi_provider.py` -> PASS
- Full unit suite -> `371 passed, 7 skipped, 2 deselected`
