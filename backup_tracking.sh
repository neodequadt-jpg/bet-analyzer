#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
ts=$(date -u +%Y%m%dT%H%M%SZ)
cp data/tracking.sqlite3 "data/backups/tracking_${ts}.sqlite3"
# keep last 30 backups
ls -1t data/backups/tracking_*.sqlite3 2>/dev/null | tail -n +31 | xargs -r rm -f
echo "backup_ok data/backups/tracking_${ts}.sqlite3"
