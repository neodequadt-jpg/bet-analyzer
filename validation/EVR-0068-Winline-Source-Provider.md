# EVR-0068: Add Winline as a pipeline source (provider + wiring)

- Date: 2026-12-23
- Scope: `bookmakers/winline_provider.py`, `tg_bot.py`, `tests/test_winline_provider.py`
- Goal: add Winline (winline.ru, RU-licensed bookmaker) as a real source
  in `build_pipeline()` so its odds can participate in consensus/value.

## Investigation
- winline.ru is an Angular SPA. Network capture (Playwright, headless
  chromium, `/stavki/sport/futbol`) showed no public REST odds-list XHR;
  observed JSON endpoints were config/promo/media (`api/static-data/*`,
  `api/xds/v2/event/<id>/9`, `api/cls/packs/web-full.json` icons only).
- `api/cls/event/<n>/<id>` returns PNG team images (not odds).
- Direct probes of guessed line endpoints (`/api/v1/line/list`,
  `/api/v3/events/prematch`) returned AdminLTE HTML / 500; no public
  line JSON endpoint was confirmed from this host.
- TheOddsAPI does not expose a `winline` bookmaker key (checked eu/uk/us).

## Change
- New `bookmakers/winline_provider.py`: best-effort HTTP fetcher with
  cache (`data/cache/winline/line.json`, TTL 120s), safe timeouts, and a
  generic normalizer (`_normalize_event` / `_parse_payload`) for Winline-
  like JSON payloads (handles `home/away` or nested team objects,
  `odds`/`mainOdds`/markets, 1x2 key aliases).
- `tg_bot.py` `build_pipeline()`: fetches Winline after Fanline and passes
  it to `merge(...)`; failures are isolated and logged as
  `[build_pipeline] winline: N events` / `FAILED`.
- Provider is fail-open: no impact when endpoint is unavailable.

## Limitation / next step
- Live Winline odds are not yet fetched because no public REST line
  endpoint was confirmed. Next step: confirm the real line endpoint
  (browser devtools on an authenticated/real session, or reverse the
  wss/rapids or mobile API) and add it to `CANDIDATE_URLS` / parser.
- Manual synthetic Winline rows in `data/manual/auto_*.json` remain a
  separate existing mechanism (not changed).

## Verification
- `py_compile` -> PASS
- `pytest tests/test_winline_provider.py -q` -> 8 passed
- Full suite -> `382 passed, 7 skipped, 2 deselected` (~128s)
