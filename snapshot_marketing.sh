#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
out="data/metrics_snapshots/${ts}.txt"
{
  echo "timestamp_utc=$ts"
  echo "==totals=="
  sqlite3 data/tracking.sqlite3 "select count(*) as starts, sum(case when activated_at is not null then 1 else 0 end) as activated, sum(case when referred_by is not null then 1 else 0 end) as referred from users;"
  echo "==by_campaign=="
  sqlite3 data/tracking.sqlite3 "select source,campaign,count(*) starts,sum(case when activated_at is not null then 1 else 0 end) activated from users group by source,campaign order by starts desc;"
} > "$out"
cp "$out" data/metrics_snapshots/latest.txt
echo "$out"
