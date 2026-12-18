# EVR-0033 — Telegram transport via Tor SOCKS5

## Коммит
- `9ca34ae` — fix: switch Telegram bot to Tor and use bet-edge AI combo.

## Что изменено
- `tg_bot.py`: `TG_PROXY`/`TG_PROXIES` (default `socks5h://127.0.0.1:9050`);
  `tg_get`/`tg_post` передают `proxies=TG_PROXIES`; `get_updates` — short-poll `timeout=1`,
  внутренний `tg_get(..., timeout=5)`, `retries=4`.
- `menu.sh`/`switch.sh`: статус Tor (`127.0.0.1:9050`) и OmniRoute (`127.0.0.1:20128`);
  `run_bot_bg` чистит env-прокси и выставляет `TG_PROXY`; убраны `127.0.0.1:18080` и `workers.dev`.
- AI-клиенты: дефолт на `bet-edge-primary` combo (`OMNI_MODEL`), нормализация ExpressBuilder.
- `~/.bet_env` (вне git): `TG_API_BASE` → `https://api.telegram.org`.

## Зачем
- `api.telegram.org` напрямую — timeout 000.
- `workers.dev`: `getMe` 200, но `getUpdates` висит.
- opera-proxy `172.17.0.1:18080` не форвардит.
- Tor `127.0.0.1:9050`: `getMe` 200 (~1.1с), `getUpdates(timeout=1)` 200 (~2с).

## Проверка
- `ss -ltn | grep ':9050'`; `curl -x socks5h://127.0.0.1:9050 https://api.telegram.org/` → 302.
- Запуск: `TG_API_BASE=https://api.telegram.org`, `TG_PROXY=socks5h://127.0.0.1:9050`,
  `no_proxy=127.0.0.1,localhost`.
- `/check-bot`: `tunnel warm after 1 pings`, ошибок `getUpdates/409/401/Traceback` нет.
- `python3 -m py_compile tg_bot.py` — ok.

## Риски
- Зависимость от Tor; fallback на workers.dev нерабочий.
- `bot.sh` сбрасывает прокси — не использовать.
- Smarkets не прогрет — отдельная задача.

## Follow-ups
- P0: ротация утёкшего ключа OmniRoute.
