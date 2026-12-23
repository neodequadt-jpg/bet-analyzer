# EVR-0062: Start bot daemon env precedence

- Date: 2026-12-23
- Scope: `start_bot_daemon.sh`
- Goal: load production env consistently and keep the canonical whitelist/API keys.

## Problem
`start_bot_daemon.sh` sourced `~/.bet_env` first and then `.env.bot`, so stale
values in `.env.bot` overrode production:
- `TG_ADMIN_ID` shrank from 8 whitelisted chats to 3;
- `FOOTBALL_DATA_KEY` and `OMNI_KEY` came from the older `.env.bot`.

## Change
Source `.env.bot` first as optional fallback, then source `~/.bet_env` so the
canonical production values win. `TG_PROXY` (present only in `.env.bot`) is
preserved, and the Tor default remains `socks5h://127.0.0.1:9050`.

## Verification
- `bash -n start_bot_daemon.sh` -> PASS
- Restarted bot on `#77`; process env shows 8 whitelisted chat IDs, all
  required keys set, `TG_PROXY=socks5h://127.0.0.1:9050`.
- Telegram `getMe` through Tor -> `ok=True`.
- Exactly one `tg_bot.py` process running.
