# EVR-0032: Premium subscription gating

## Object
Gate premium commands (/value, /signals, /plan, /plan_go, /express, /report) behind paid subscription.

## Expected
1. Free commands always accessible: /start, /help, /bonuses, /stats, /live, /backtest, /subscribe
2. Premium commands blocked for free users with upgrade prompt
3. Premium commands allowed for users with active subscription
4. Expired subscriptions treated as free

## Observed
1. `_premium_gate(command, chat_id)` — returns None if allowed, rejection HTML if blocked
2. `_PREMIUM_COMMANDS = {"/value", "/signals", "/plan", "/plan_go", "/express", "/report"}`
3. Gate applied in both `handle()` and `_handle_callback()`
4. Existing `is_premium()` and `grant_premium()` reused — no new subscription logic needed
5. Payment flow already implemented: Telegram Stars invoice via `cmd_subscribe()`
6. 5 tests in test_premium_gate.py — all pass
7. Full suite: 319 passed

## Free vs Premium split
- Free: /bonuses (список), /stats (ROI), /live (live odds), /backtest (history), /subscribe
- Premium: /value (full pipeline), /signals (Kelly stakes), /plan (matched betting), /express, /report

## Result
PASS
