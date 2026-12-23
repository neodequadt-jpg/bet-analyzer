#!/usr/bin/env bash
set -euo pipefail
unset LD_PRELOAD
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY="127.0.0.1,localhost,::1"
export no_proxy="$NO_PROXY"
set -a
source /home/jail/.bet_env
if [ -f /home/jail/BET-ANALYZER/.env.bot ]; then source /home/jail/BET-ANALYZER/.env.bot; fi
set +a
export TG_PROXY="${TG_PROXY:-socks5h://127.0.0.1:9050}"
export PYTHONUNBUFFERED=1
cd /home/jail/BET-ANALYZER
exec /home/jail/BET-ANALYZER/.venv/bin/python /home/jail/BET-ANALYZER/tg_bot.py
