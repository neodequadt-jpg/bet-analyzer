#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "==marketing metrics=="
sqlite3 data/tracking.sqlite3 "select source,campaign,count(*) starts,sum(case when activated_at is not null then 1 else 0 end) activated, sum(case when referred_by is not null then 1 else 0 end) referred from users group by source,campaign order by starts desc;"
echo "==totals=="
sqlite3 data/tracking.sqlite3 "select count(*) starts, sum(case when activated_at is not null then 1 else 0 end) activated, sum(case when referred_by is not null then 1 else 0 end) referred from users;"
