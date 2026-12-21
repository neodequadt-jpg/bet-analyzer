# EVR-0061: Public freemium access policy (marketing funnel unblock)

- Date: 2026-12-21
- Scope: tg_bot.py (handle access gate)
- Goal: allow new users to reach free value (activation) while keeping premium/admin controls.

## Change
- Replaced whitelist-default-deny for non-admins with explicit admin-only gate.
- Admin-only: /refresh, /prompt, /mktstats, /daily.
- Public: all other commands (including /bonuses,/live,/totals,/mma,/stats,/backtest,/status,/bookmakers,/lay,/lang,/reset,/start,/help,/subscribe,/invite,/whoami).
- Premium gate remains enforced for /value,/signals,/plan,/plan_go,/express,/report,/arb.

## Rationale
- Previous whitelist blocked non-admins from free-value commands, preventing activation/retention for marketing traffic.

## Verification
- `python3 -m py_compile tg_bot.py` -> PASS
- `./run_tests.sh` -> 352 passed, 7 skipped, 2 deselected, 1 warning (125s)

## Risk / follow-up
- /status and /bookmakers become public (low risk).
- Consider adding explicit CTA in welcome text for free commands.
- Restart bot to apply.
