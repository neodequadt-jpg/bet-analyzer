# EVR-0057: OmniRoute Key Leak & Environment Recovery

## Object
Security audit following a `400 Bad Request` error on `/value` and a broken environment.

## Environment
- Date: 2026-11-29
- User: jail
- Repos: ~/BET-ANALYZER, ~/NEE
- Services: bet-edge-bot.service, omniroute.service, opera-proxy

## Expected
- Bot responds to Telegram commands.
- OmniRoute authenticates with a valid `OMNI_KEY`.
- No plaintext secrets in `~/.dsh-orch/history/`.

## Observed
1. **Leak Vector**: `~/.dsh-orch/history/20261110-085604/response.txt` contained a full env dump (`declare -x`), exposing `OMNI_KEY`, `ODDS_API_KEY`, `TG_API_HASH`, `BOT_TOKEN`.
2. **Root Cause**: Broken line `export # BYPASS-TEST TG_API_BASE=...` in `~/.bet_env` caused `export` without arguments to dump the entire environment during `source`.
3. **Corruption**: `~/.omniroute/storage.sqlite` had a corrupted `api_keys` entry (`key_len=0`).
4. **Sync Issue**: `~/.bet_env` was overwritten on 2026-11-22, losing all keys except `BOT_TOKEN`. `~/.bet_env.bak` restored old keys.
5. **Timeout**: `answerCallbackQuery` blocked for 25s (`HTTP_TIMEOUT`), triggering Telegram's `400 query is too old`. Also, `telegram-api-proxy` was routed through a dead `opera-proxy`.

## Fixes Applied
- Rotated `OMNI_KEY` in OmniRoute DB (new hash `f31fc8d6...`).
- Verified old leaked key (`sk-84454d30f...`) returns `401` (revoked/dead).
- Restored `~/.bet_env` with valid `BOT_TOKEN`, `ODDS_API_KEY`, `OMNI_KEY`.
- Updated `menu.sh` (checks port 18080, subshell env, systemd for OmniRoute, subscriptions via `manage_subs.py`).
- Patched `tg_bot.py` (`answerCallbackQuery` timeout=5s, `logging.debug`).
- Excluded `telegram-api-proxy` from `no_proxy` to bypass dead local proxy.
- Fixed `tests/test_tg_chat.py` mocks to accept `timeout` kwarg.
- `shred -u -n 3` on the leaked `response.txt`.

## Result
**PASS**
- Leaked key is dead (`401`).
- New key works (`200`).
- `.bet_env` is secure (`chmod 600`).
- `response.txt` shredded.
- Bot responds to `/value` without timeouts.
- Baseline: 319 passed, 7 skipped, 2 deselected.
