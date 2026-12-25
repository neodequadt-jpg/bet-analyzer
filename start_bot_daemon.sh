#!/usr/bin/env bash
set -euo pipefail
unset LD_PRELOAD
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY="127.0.0.1,localhost,::1"
export no_proxy="$NO_PROXY"
set -a
# Fallback env first; canonical ~/.bet_env must win on conflicts
# (TG_ADMIN_ID whitelist, API keys). TG_PROXY from .env.bot is preserved.
if [ -f /home/jail/BET-ANALYZER/.env.bot ]; then source /home/jail/BET-ANALYZER/.env.bot; fi
source /home/jail/.bet_env
set +a
export TG_PROXY="${TG_PROXY:-socks5h://127.0.0.1:9050}"
export PYTHONUNBUFFERED=1
cd /home/jail/BET-ANALYZER
echo $$ > /home/jail/BET-ANALYZER/bot.pid
exec /home/jail/BET-ANALYZER/.venv/bin/python /home/jail/BET-ANALYZER/tg_bot.py
