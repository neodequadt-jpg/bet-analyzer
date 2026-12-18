# EVR-0030: resolve_all() verification + bonus auto-sync

## Object
Verify resolve_all() works end-to-end and bonus_tracker.sync_from_monitor() populates registry from metaratings.

## Environment
- BET-ANALYZER, 2026-10-15
- Python 3.11, 304 tests passing

## Expected
1. resolve_all() resolves all 90 signals with 0 pending/skipped
2. sync_from_monitor() adds new bonuses from metaratings without overwriting existing

## Observed
1. resolve_all() → checked=90, resolved=90, won=18, lost=72, pending=0, skipped=0
   - ROI: +68.1% (flat), +55.5% (Kelly-weighted)
   - Nations League A: 18W/43L WR=30% ROI=+148%
   - Nations League C: 0W/28L WR=0% ROI=-100%
2. sync_from_monitor() → added=10, skipped_existing=16, skipped_no_map=7
   - Registry grew from 2 → 12 active bonuses
   - Total bonus value: 167,600₽
3. 4 new tests in test_bonus_sync.py — all pass
4. Full suite: 304 passed, 7 skipped, 2 deselected

## Result
PASS
