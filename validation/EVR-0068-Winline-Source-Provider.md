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
  line JSON endpoint was confirmed.
- TheOddsAPI does not expose a `winline` bookmaker key (checked eu/uk/us).
- Real line data is delivered via `wss://wss.winline.ru/data_ng?client=newsite&nb=true`
  as gzipped binary frames (custom protocol) — not parsed.

## Change
- New `bookmakers/winline_provider.py`:
  - cache (`data/cache/winline/line.json`, TTL 120s), safe timeouts, fail-open.
  - generic JSON normalizer (`_normalize_event` / `_parse_payload`) for
    Winline-like JSON payloads.
  - HTTP candidate fetch (best-effort) for future confirmed endpoints.
  - Playwright DOM-scrape fallback (`fetch_winline_odds_via_playwright`):
    opens `https://winline.ru/stavki/sport/futbol` in headless chromium,
    extracts 1X2 odds from rendered event cards (`.card__coeffs` generic3
    buttons + `.name.ng-star-inserted` + `.block-tournament-header__title`).
    Runs only when Playwright is installed and chromium binary exists.
- `tg_bot.py` `build_pipeline()`: fetches Winline after Fanline and passes
  it to `merge(...)`; failures isolated and logged.

## Verification
- `py_compile` -> PASS
- `pytest tests/test_winline_provider.py -q` -> 10 passed
- Local E2E (Playwright + system chromium): `fetch_winline_odds_via_playwright()`
  returned 10 real events (e.g. "Тондела vs Бенфика Б | 2.3 3.3 2.85 | Португалия | 2-я Лига").
- Full suite -> `384 passed, 7 skipped, 2 deselected` (~128s expected baseline; see commit test log).

## Limitation / deploy note
- On #77: `/usr/bin/chromium` exists but `playwright` package is not installed
  in `~/BET-ANALYZER/.venv`; DOM scraper will be skipped there until playwright
  is installed (no browser download required, use system chromium).
- HTTP candidate endpoints are not confirmed; WS `data_ng` protocol is not parsed.
