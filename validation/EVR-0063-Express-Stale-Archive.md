# EVR-0063: Auto-archive stale unresolved express tickets

- Date: 2026-12-23
- Scope: `tg_bot.py` (`_resolve_express_tickets_once`), `tests/test_express_tickets.py`
- Goal: stop retrying permanently unresolved express tickets forever.

## Problem
Pending express tickets that could not be resolved stayed in
`data/express_tickets/` indefinitely and were rechecked every 10 minutes.
Tickets already notified via `notified_unresolved` also remained active,
wasting TheSportsDB lookups and leaving stale runtime data.

## Change
- Added `_archive_express_ticket()` moving a ticket into
  `data/express_tickets/archive/YYYYMMDD/`.
- In `_resolve_express_tickets_once()`, keep existing behavior: notify once
  after 4h past latest kickoff if unresolved.
- If the ticket is still unresolved 24h past latest kickoff and was already
  notified, write its state and move it out of the active directory.
- `archive/` is under the already ignored `data/express_tickets/` runtime tree.

## Verification
- `py_compile` for `tg_bot.py` and test file -> PASS
- `pytest tests/test_express_tickets.py tests/test_tg_chat.py tests/test_totals.py -q`
  -> 100 passed, 2 deselected
- Full unit suite: `365 passed, 7 skipped, 2 deselected` (130s)

## Risk / follow-up
- Tickets unresolved but never successfully notified are still retried, so
  delivery failures are not silently dropped.
- Restart bot on `#77` to load the new archive behavior.
