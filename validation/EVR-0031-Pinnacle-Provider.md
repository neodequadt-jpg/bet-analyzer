# EVR-0031: TheOddsAPI Pinnacle provider

## Object
Add Pinnacle as sharp book calibration source via TheOddsAPI free tier.

## Environment
- BET-ANALYZER, 2026-10-15
- TheOddsAPI v4, free tier 500 req/month

## Expected
1. Provider fetches Pinnacle h2h odds for RPL/KHL
2. Converts to OddsEvent format compatible with consensus
3. Pipeline includes Pinnacle alongside Fonbet + Smarkets
4. No API key → EnvironmentError, not silent fail

## Observed
1. `bookmakers/theoddsapi_provider.py` — fetch_odds(), fetch_pinnacle_rpl(), fetch_pinnacle_khl()
   - Cache: 300s TTL in data/cache/theoddsapi/
   - Error handling: HTTP errors, missing key, invalid prices
   - Quota tracking: logs x-requests-remaining header
2. Pinnacle added to registry.py: trust_score=0.97, margin=1.5%
3. tg_bot.py build_pipeline() now fetches Pinnacle RPL + KHL
4. 9 tests in test_theoddsapi_provider.py — all pass
5. Full suite: 313 passed (+9 from baseline 304)

## Note
Requires ODDS_API_KEY env var. Free registration at https://the-odds-api.com.
Without key, pipeline degrades gracefully (pinnacle=[], same as smarkets failure).

## Result
PASS
