# EVR-0060: Marketing tracking (start payload / activation / referral / stats)

- Date: 2026-12-21
- Scope: tg_bot.py, tracking.py
- Goal: enable campaign attribution and funnel metrics for @bet_analyzer_anrhytm_bot.

## Changes
- Added `tracking.py` (SQLite, stdlib): users/events, start payload parsing (`camp_*`, `ref_<id>[_<camp>]`), activation, activity, 7d retention, metrics.
- `tg_bot.py`: init tracking DB (`data/tracking.sqlite3`); record /start payload; track command/callback activity; mark activation on meaningful commands/callbacks; added `/invite` (ref link) and admin `/mktstats`.

## Verification
- `python3 -m py_compile tg_bot.py tracking.py` -> PASS
- `./run_tests.sh` -> 352 passed, 7 skipped, 2 deselected, 1 warning.

## Notes / limits
- Activation is currently counted on first meaningful command/callback (not on /start/help alone).
- Existing premium/whitelist/payment logic unchanged.
- Tracking DB is local file (`data/tracking.sqlite3`), ignored by git.
