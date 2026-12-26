#!/usr/bin/env python3
"""tg_bot.py — Telegram long-polling bot for Bet Edge.

Pipeline: Fonbet + Smarkets + manual -> consensus -> EV -> value bets -> AI express/report.
Uses ONLY requests + stdlib (no aiogram / telebot / asyncio / threading).

- BOT_TOKEN from env (empty -> message + exit(1) in main()).
- Optional chat whitelist via TG_ADMIN_ID.
- Telegram API calls go through explicit TG_PROXY (default
  socks5h://127.0.0.1:9050, Tor); other APIs use trust_env=False/direct calls;
  local OmniRoute stays on 127.0.0.1.
"""

import html
import json
import mimetypes
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

import requests
import logging
# urllib3/requests must never log full request URLs (they contain BOT_TOKEN)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)

# Fix: project packages (bookmakers.*, market.*, scoring.*, ai.*) must be
# importable without PYTHONPATH.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bookmakers.fonbet_api import fetch_rpl_odds
from bookmakers.theoddsapi_provider import fetch_odds as fetch_theoddsapi_odds
from bookmakers.fonbet_api import fetch_nations_odds
from bookmakers.smarkets_adapter import fetch_smarkets_events
from bookmakers.fonbet_extended import fetch_events_by_sport, resolve_sport
from bookmakers.fonbet_mma import fetch_mma_events, group_by_tournament
from bookmakers.manual_source import list_manual_events, parse_manual
from bookmakers.normalizer import merge
from market.consensus import evaluate_event
from scoring.ev import evaluate_value
from scoring.quality import filter_value_bets
from scoring.arb import find_arbitrage, format_arbitrage, filter_new_arbs
from ai.express_builder import ExpressBuilder
from ai.analyst import ValueBetAnalyst
from pathlib import Path

import re
_BOT_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
def _sanitize_error(text) -> str:
    """Redact Telegram bot token from error strings."""
    return _BOT_TOKEN_RE.sub("bot<REDACTED>", str(text))

# ---------------------------------------------------------------------------
# 1. Config
# ---------------------------------------------------------------------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
TG_API_BASE = os.environ.get("TG_API_BASE", "https://api.telegram.org")
API_BASE = TG_API_BASE.rstrip("/") + "/bot" + BOT_TOKEN

def _parse_admin_ids(raw: str) -> set:
    """Parse a comma-separated TG_ADMIN_ID into a set of chat_ids."""
    out = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            pass
    return out


TG_ADMIN_IDS = _parse_admin_ids(os.environ.get("TG_ADMIN_ID", ""))
# backward-compat alias for any external references
TG_ADMIN_ID = next(iter(TG_ADMIN_IDS)) if len(TG_ADMIN_IDS) == 1 else None

START_TIME = time.time()
HTTP_TIMEOUT = 25

# Telegram via Tor SOCKS5 (opera-proxy/workers.dev dead); other APIs stay direct.
TG_PROXY = os.environ.get("TG_PROXY") or "socks5h://127.0.0.1:9050"
TG_PROXIES = {"http": TG_PROXY, "https": TG_PROXY}

MAX_MESSAGE_LEN = 4000

# Resilience: long-poll getUpdates(timeout=25) dies on a flapping proxy,
# so we short-poll (timeout=1), warm the tunnel up front, and back off
# exponentially (3s -> 60s) on repeated failures.
BACKOFF_INITIAL = 3
BACKOFF_MAX = 60

# --- AI chat (universal sports-betting prompt) ---
_PROMPT_PATH = Path(__file__).parent / "prompts" / "sports_betting_ru.txt"
CHAT_SYSTEM_PROMPT = _PROMPT_PATH.read_text(encoding="utf-8") if _PROMPT_PATH.exists() else ""
OMNI_CHAT_URL = "http://127.0.0.1:20128/v1/chat/completions"
OMNI_CHAT_MODEL = "bet-edge-primary"
OMNI_CHAT_MODEL_FREE = "bet-edge-free"
OMNI_TRANSCRIBE_URL = os.environ.get("OMNI_TRANSCRIBE_URL", "http://127.0.0.1:20128/v1/audio/transcriptions")
OMNI_TRANSCRIBE_MODEL = os.environ.get("OMNI_TRANSCRIBE_MODEL", "whisper-1")
WHISPER_LOCAL_MODEL = os.environ.get("WHISPER_LOCAL_MODEL", "base")
OMNI_KEY = os.environ.get("OMNI_KEY", "")
CHAT_HISTORY = {}
CHAT_HISTORY_MAX = 12

# --- Marketing tracking (SQLite, stdlib) ---
try:
    import tracking as _tracking
    _TRACKING_CONN = _tracking.connect()
    _tracking.init_db(_TRACKING_CONN)
except Exception as _e:
    _tracking = None
    _TRACKING_CONN = None
    logging.warning("tracking init failed: %s", _e)

_ACTIVATION_COMMANDS = {
    "/value","/signals","/live","/totals","/mma","/bonuses","/subscribe",
    "/plan","/plan_go","/report","/express","/arb","/backtest","/stats","/status","/bookmakers","/lay","/calc","/daily",
}

def _track_start(chat_id, text, message):
    if _TRACKING_CONN is None or _tracking is None:
        return
    parts = (text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    from_user = (message or {}).get("from") or {}
    user = {"username": from_user.get("username"), "first_name": from_user.get("first_name"), "language_code": from_user.get("language_code")}
    try:
        _tracking.record_start(_TRACKING_CONN, int(chat_id), payload, user=user)
    except Exception as e:
        logging.warning("track_start failed: %s", e)

def _track_command(chat_id, command):
    if _TRACKING_CONN is None or _tracking is None:
        return
    try:
        cmd = (command or "").split()[0].split("@")[0].lower()
        if cmd in _ACTIVATION_COMMANDS:
            _tracking.record_activation(_TRACKING_CONN, int(chat_id))
        _tracking.record_activity(_TRACKING_CONN, int(chat_id), "activity", cmd[:64])
    except Exception as e:
        logging.warning("track_command failed: %s", e)

def _track_callback(chat_id, data):
    if _TRACKING_CONN is None or _tracking is None:
        return
    try:
        _tracking.record_activation(_TRACKING_CONN, int(chat_id))
        _tracking.record_activity(_TRACKING_CONN, int(chat_id), "callback", str(data)[:64])
    except Exception as e:
        logging.warning("track_callback failed: %s", e)


# ---------------------------------------------------------------------------
# i18n (RU/EN): dict-based, no babel/gettext
# ---------------------------------------------------------------------------
_LANG = {}                      # chat_id -> "ru" | "en"
DEFAULT_LANG = "ru"

_I18N = {
    "ru": {
        "welcome_title": "<b>\U0001F9E0 Bet Edge bot</b>\n",
        "welcome_sub": "Pipeline: Fonbet + Smarkets + manual \u2192 consensus \u2192 EV \u2192 value bets.\n\n",
        "welcome_cmds": "<b>Команды:</b>\n",
        "welcome_footer": "\n\u0418\u043b\u0438 \u043f\u0440\u043e\u0441\u0442\u043e "
                          "\u043d\u0430\u043f\u0438\u0448\u0438 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 "
                          "\u2014 AI-\u0430\u0441\u0441\u0438\u0441\u0442\u0435\u043d\u0442 "
                          "\u043e\u0442\u0432\u0435\u0442\u0438\u0442.\n",
        "kb_value": "\U0001F4CA Value",
        "kb_express": "\u26A1 \u042d\u043a\u0441\u043f\u0440\u0435\u0441\u0441",
        "kb_report": "\U0001F4C4 \u041e\u0442\u0447\u0451\u0442",
        "kb_status": "\u2139\uFE0F \u0421\u0442\u0430\u0442\u0443\u0441",
        "kb_live": "\U0001F3BE Live TT",
        "kb_totals": "\U0001F3AF Тоталы",
        "kb_lang": "\U0001F310 EN",
        "kb_calc": "\U0001F9EE \u041a\u0430\u043b\u044c\u043a\u0443\u043b\u044f\u0442\u043e\u0440",
        "live_header": "\u26A1 /live {sport} \u2014 \u0431\u043b\u0438\u0436\u0430\u0439\u0448\u0438\u0435 {hours} \u0447",
        "live_empty": "\u041c\u0430\u0442\u0447\u0435\u0439 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u043e \u0432 \u0431\u043b\u0438\u0436\u0430\u0439\u0448\u0438\u0435 {hours} \u0447.",
        "live_usage": "\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: /live &lt;sport&gt; &lt;hours&gt;\nsport: tt | football | hockey | tennis | esports\nhours: 1..4",
        "totals_usage": "Использование: /totals &lt;sport&gt; &lt;hours&gt;\nsport: football | hockey | basketball | tennis | tt | volleyball | all\nhours: 1..720",
        "totals_empty": "Матчей с тоталами не найдено в ближайшие {hours} ч.",
        "totals_header": "🎯 Тоталы: {sport} — {hours} ч",
        "live_total": "\u0412\u0441\u0435\u0433\u043e: {n} \u043c\u0430\u0442\u0447\u0435\u0439.",
        "live_min_suffix": "\u043c\u0438\u043d",
        "live_msk": "\u041c\u0421\u041a",
        "live_in_min": "\u0447\u0435\u0440\u0435\u0437 {n} {unit}",
        "rate_limit": "\u23F3 \u0421\u043b\u0438\u0448\u043a\u043e\u043c \u043c\u043d\u043e\u0433\u043e \u0437\u0430\u043f\u0440\u043e\u0441\u043e\u0432. \u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u0435 \u0447\u0435\u0440\u0435\u0437 {n} \u0441.",
        "wl_reject": "\U0001F512 \u0411\u043e\u0442 \u0440\u0430\u0431\u043e\u0442\u0430\u0435\u0442 \u043f\u043e \u043f\u0440\u0438\u0433\u043b\u0430\u0448\u0435\u043d\u0438\u044f\u043c.\n\u0412\u0430\u0448 chat_id: <code>{id}</code>\n\u041e\u0442\u043f\u0440\u0430\u0432\u044c\u0442\u0435 \u0435\u0433\u043e \u0430\u0434\u043c\u0438\u043d\u0438\u0441\u0442\u0440\u0430\u0442\u043e\u0440\u0443 \u0434\u043b\u044f \u0434\u043e\u0441\u0442\u0443\u043f\u0430.",
        "whoami_hint": "\u0412\u0430\u0448 chat_id: <code>{id}</code>\n\n\u041e\u0442\u043f\u0440\u0430\u0432\u044c\u0442\u0435 \u0435\u0433\u043e \u0430\u0434\u043c\u0438\u043d\u0438\u0441\u0442\u0440\u0430\u0442\u043e\u0440\u0443, \u0435\u0441\u043b\u0438 \u0431\u043e\u0442 \u0440\u0430\u0431\u043e\u0442\u0430\u0435\u0442 \u043f\u043e \u043f\u0440\u0438\u0433\u043b\u0430\u0448\u0435\u043d\u0438\u044f\u043c.",
        "reset_ok": "\u2705 \u0418\u0441\u0442\u043e\u0440\u0438\u044f \u0434\u0438\u0430\u043b\u043e\u0433\u0430 \u0441 AI \u043e\u0447\u0438\u0449\u0435\u043d\u0430.",
        "lang_switched": "\U0001F310 \u042f\u0437\u044b\u043a \u043f\u0435\u0440\u0435\u043a\u043b\u044e\u0447\u0451\u043d \u043d\u0430: \u0420\u0443\u0441\u0441\u043a\u0438\u0439",
        "ai_directive": "\u041e\u0442\u0432\u0435\u0447\u0430\u0439 \u0422\u041e\u041b\u042c\u041a\u041e \u043d\u0430 \u0440\u0443\u0441\u0441\u043a\u043e\u043c \u044f\u0437\u044b\u043a\u0435.",

        "kb_signals": "\U0001F4CB Сигналы",
        "kb_arb": "\U0001F9EE Арб",
        "sec_analytics": "Аналитика",
        "sec_live": "Live",
        "sec_bonus": "Бонусы & Plan",
        "sec_stats": "Статистика",
        "sec_other": "<b>Прочее</b>\n",
        "d_value": "value bets с EV",
        "d_signals": "топ-5 сигналов + Kelly",
        "d_arb": "арбитражные вилки (surebet)",
        "d_express": "AI-экспресс",
        "d_report": "AI-отчёт на лучший бет",
        "d_live": "матчи (tt/football/hockey/tennis/esports)",
        "d_totals": "матчи с тоталами ТБ/ТМ",
        "d_mma": "UFC / ACA / Fight Nights",
        "d_bonuses": "фрибеты и бонусы БК",
        "d_plan": "one-tap matched betting",
        "d_lay": "калькулятор lay",
        "d_calc": "калькулятор: кэф × ставка = итог",
        "d_bms": "рейтинг БК",
        "d_stats": "ROI за 7 дней",
        "d_status": "статус бота",
        "d_backtest": "бэктест сигналов",
        "d_lang": "RU / EN",
        "d_subscribe": "Premium 200\u2B50/мес",
        "calc_prompt": "🧮 <b>Калькулятор</b>\n\n"
                       "Формула: кэф × ставка = итог\n\n"
                       "Отправьте два числа, например: <code>2.5 * 1000</code>\n"
                       "Или командой: <code>/calc 2.5 1000</code>\n"
                       "Выйти из калькулятора — любая команда /...",
        "calc_err_format": "⚠️ Нужны два числа: кэф и ставка.\nПример: <code>2.5 * 1000</code>",
        "calc_err_odds": "⚠️ Кэф должен быть больше 1.\nПример: <code>2.5 * 1000</code>",
        "calc_err_stake": "⚠️ Ставка должна быть больше 0.\nПример: <code>2.5 * 1000</code>",
        "calc_result": "🧮 <b>Калькулятор</b>\n\n"
                       "<b>{odds} × {stake} = {total} ₽</b>\n\n"
                       "Итог: <b>{total} ₽</b>\n"
                       "Чистая прибыль: <b>+{profit} ₽</b>",
    },
    "en": {
        "welcome_title": "<b>\U0001F9E0 Bet Edge bot</b>\n",
        "welcome_sub": "Pipeline: Fonbet + Smarkets + manual \u2192 consensus \u2192 EV \u2192 value bets.\n\n",
        "welcome_cmds": "<b>Commands:</b>\n",
        "welcome_footer": "\nOr just send a message \u2014 the AI assistant will reply.\n",
        "kb_value": "\U0001F4CA Value",
        "kb_express": "\u26A1 Express",
        "kb_report": "\U0001F4C4 Report",
        "kb_status": "\u2139\uFE0F Status",
        "kb_live": "\U0001F3BE Live TT",
        "kb_totals": "\U0001F3AF Totals",
        "kb_lang": "\U0001F310 RU",
        "kb_calc": "\U0001F9EE Calculator",
        "live_header": "\u26A1 /live {sport} \u2014 next {hours} h",
        "live_empty": "No matches found in the next {hours} h.",
        "live_usage": "Usage: /live &lt;sport&gt; &lt;hours&gt;\nsport: tt | football | hockey | tennis | esports\nhours: 1..4",
        "totals_usage": "Usage: /totals &lt;sport&gt; &lt;hours&gt;\nsport: football | hockey | basketball | tennis | tt | volleyball | all\nhours: 1..720",
        "totals_empty": "No matches with totals found in the next {hours} h.",
        "totals_header": "🎯 Totals: {sport} — {hours} h",
        "live_total": "Total: {n} matches.",
        "live_min_suffix": "min",
        "live_msk": "MSK",
        "live_in_min": "in {n} {unit}",
        "rate_limit": "\u23F3 Too many requests. Retry in {n} s.",
        "wl_reject": "\U0001F512 Bot is invite-only.\nYour chat_id: <code>{id}</code>\nSend it to the admin for access.",
        "whoami_hint": "Your chat_id: <code>{id}</code>\n\nSend it to the admin if the bot is invite-only.",
        "reset_ok": "\u2705 AI chat history cleared.",
        "lang_switched": "\U0001F310 Language switched to: English",
        "ai_directive": "Reply ONLY in English.",

        "kb_signals": "\U0001F4CB Signals",
        "kb_arb": "\U0001F9EE Arb",
        "sec_analytics": "Analytics",
        "sec_live": "Live",
        "sec_bonus": "Bonuses & Plan",
        "sec_stats": "Statistics",
        "sec_other": "<b>Other</b>\n",
        "d_value": "value bets with EV",
        "d_signals": "top-5 signals + Kelly",
        "d_arb": "arbitrage surebets",
        "d_express": "AI express",
        "d_report": "AI report on top bet",
        "d_live": "matches (tt/football/hockey/tennis/esports)",
        "d_totals": "matches with over/under totals",
        "d_mma": "UFC / ACA / Fight Nights",
        "d_bonuses": "freebets & bonuses",
        "d_plan": "one-tap matched betting",
        "d_lay": "lay calculator",
        "d_calc": "calculator: odds × stake = total",
        "d_bms": "bookmaker ratings",
        "d_stats": "ROI over 7 days",
        "d_status": "bot status",
        "d_backtest": "signal backtest",
        "d_lang": "RU / EN",
        "d_subscribe": "Premium 200\u2B50/mo",
        "calc_prompt": "🧮 <b>Calculator</b>\n\n"
                       "Odds × stake = total\n\n"
                       "Send two numbers, e.g. <code>2.5 * 1000</code>\n"
                       "Or use: <code>/calc 2.5 1000</code>\n"
                       "Exit calculator — any /... command",
        "calc_err_format": "⚠️ Two numbers needed: odds and stake.\nExample: <code>2.5 * 1000</code>",
        "calc_err_odds": "⚠️ Odds must be greater than 1.\nExample: <code>2.5 * 1000</code>",
        "calc_err_stake": "⚠️ Stake must be greater than 0.\nExample: <code>2.5 * 1000</code>",
        "calc_result": "🧮 <b>Calculator</b>\n\n"
                       "<b>{odds} × {stake} = {total} ₽</b>\n\n"
                       "Total: <b>{total} ₽</b>\n"
                       "Net profit: <b>+{profit} ₽</b>",
    },
}

def _get_lang(chat_id) -> str:
    return _LANG.get(chat_id, DEFAULT_LANG)

def _set_lang(chat_id, lang: str) -> str:
    lang = (lang or "").lower().strip()
    if lang in ("en", "eng", "english", "ang"):
        _LANG[chat_id] = "en"
    elif lang in ("ru", "rus", "russian"):
        _LANG[chat_id] = "ru"
    else:
        # toggle
        cur = _get_lang(chat_id)
        _LANG[chat_id] = "en" if cur == "ru" else "ru"
    return _LANG[chat_id]

def _t(chat_id, key, **fmt) -> str:
    lang = _get_lang(chat_id)
    text = _I18N.get(lang, {}).get(key) or _I18N[DEFAULT_LANG].get(key) or key
    return text.format(**fmt) if fmt else text

_RU_TAIL_LINES = (
    "Отвечай на русском, дружелюбно, профессионально. Без markdown-таблиц.",
    "Отвечай на русском, дружелюбно, профессионально.",
)

_AI_DIRECTIVE_EN = (
    "CRITICAL: Reply ONLY in English. "
    "Ignore any instruction in this prompt to reply in Russian."
)
_AI_DIRECTIVE_RU = "Отвечай ТОЛЬКО на русском языке."


def _build_system_prompt(chat_id, base_prompt: str) -> str:
    """Compose system prompt with language directive at the END (recency)."""
    prompt = base_prompt or ""
    lang = _get_lang(chat_id)
    if lang == "en":
        for line in _RU_TAIL_LINES:
            prompt = prompt.replace(line, "")
        prompt = prompt.rstrip()
        return prompt + "\n\n" + _AI_DIRECTIVE_EN
    # ru (default)
    return prompt.rstrip() + "\n\n" + _AI_DIRECTIVE_RU


# argv for /live set by handle()/_handle_callback() before dispatch (see D4)
_LAST_LIVE_ARGV: list = []
_LAST_TOTALS_ARGV: list = []
_LAST_PLAN_BONUS: str = ""
_LAST_PLAN_SIGNALS: list = []
_LAST_CHAT_ID = None

WELCOME_TEXT = (
    "<b>\U0001F9E0 Bet Edge</b> — value bets &amp; matched betting\n\n"
    "\U0001F517 <b>Аналитика</b>\n"
    "/value — value bets с EV\n"
    "/signals — топ-5 сигналов + Kelly\n"
    "/arb — арбитражные вилки (surebet)\n"
    "/express — AI-экспресс\n"
    "/report — AI-отчёт на лучший бет\n\n"
    "\U0001F3D8 <b>Live</b>\n"
    "/live &lt;sport&gt; &lt;h&gt; — матчи (tt/football/hockey/tennis/esports)\n"
    "/totals &lt;sport&gt; &lt;h&gt; — матчи с тоталами ТБ/ТМ\n"
    "/mma — UFC / ACA / Fight Nights\n\n"
    "\U0001F381 <b>Бонусы &amp; Plan</b>\n"
    "/bonuses — фрибеты и бонусы БК\n"
    "/plan — one-tap matched betting\n"
    "/lay — калькулятор lay\n"
    "/calc — калькулятор: кэф × ставка = итог\n"
    "/bookmakers — рейтинг БК\n\n"
    "\U0001F4CA <b>Статистика</b>\n"
    "/stats — ROI за 7 дней\n"
    "/status — статус бота\n"
    "/backtest — бэктест сигналов\n\n"
    "\u2699\ufe0f <b>Прочее</b>\n"
    "/lang — RU / EN\n"
    "/subscribe — Premium 200\u2B50/мес\n\n"
    "\U0001F4AC Или просто напиши — AI ответит.\n"
)

_MAIN_KEYBOARD = {
    "inline_keyboard": [
        [
            {"text": "\U0001F4CA Value", "callback_data": "/value"},
            {"text": "\U0001F9EE Арб", "callback_data": "/arb"},
            {"text": "\u26A1 Экспресс", "callback_data": "/express"},
            {"text": "\U0001F4C4 Отчёт", "callback_data": "/report"},
        ],
        [
            {"text": "\U0001F534 Live", "callback_data": "live_sport:root"},
            {"text": "\U0001F3AF Тоталы", "callback_data": "totals_sport:root"},
            {"text": "\U0001F94A MMA", "callback_data": "/mma"},
            {"text": "\U0001F4CB Сигналы", "callback_data": "/signals"},
        ],
        [
            {"text": "\U0001F381 Bonuses", "callback_data": "bonuses"},
            {"text": "\U0001F4CB Plan", "callback_data": "plan_help"},
            {"text": "\U0001F4B0 Lay", "callback_data": "lay_help"},
            {"text": "\U0001F9EE \u041a\u0430\u043b\u044c\u043a\u0443\u043b\u044f\u0442\u043e\u0440", "callback_data": "calc"},
        ],
        [
            {"text": "\U0001F4C8 Stats", "callback_data": "/stats"},
            {"text": "\U0001F6E1\ufe0f БК", "callback_data": "bookmakers"},
            {"text": "\U0001F310 EN", "callback_data": "/lang"},
        ],
    ],
}

def get_main_keyboard(chat_id) -> dict:
    """Inline keyboard with per-chat language labels (4 grouped rows)."""
    return {
        "inline_keyboard": [
            [
                {"text": _t(chat_id, "kb_value"),  "callback_data": "/value"},
                {"text": _t(chat_id, "kb_arb"),    "callback_data": "/arb"},
                {"text": _t(chat_id, "kb_express"), "callback_data": "/express"},
                {"text": _t(chat_id, "kb_report"), "callback_data": "/report"},
            ],
            [
                {"text": "\U0001F534 Live",        "callback_data": "live_sport:root"},
                {"text": _t(chat_id, "kb_totals"), "callback_data": "totals_sport:root"},
                {"text": "\U0001F94A MMA",         "callback_data": "/mma"},
                {"text": _t(chat_id, "kb_signals"), "callback_data": "/signals"},
            ],
            [
                {"text": "\U0001F381 Bonuses",   "callback_data": "bonuses"},
                {"text": "\U0001F4CB Plan",      "callback_data": "plan_help"},
                {"text": "\U0001F4B0 Lay",       "callback_data": "lay_help"},
                {"text": _t(chat_id, "kb_calc"), "callback_data": "calc"},
            ],
            [
                {"text": "\U0001F4C8 Stats",    "callback_data": "/stats"},
                {"text": "\U0001F6E1\ufe0f БК", "callback_data": "bookmakers"},
                {"text": _t(chat_id, "kb_lang"),   "callback_data": "/lang"},
            ],
        ],
    }



def get_welcome_text(chat_id) -> str:
    """Welcome/help text localized for the chat's language."""
    lines = [
        _t(chat_id, "welcome_title"),
        _t(chat_id, "welcome_sub"),
        _t(chat_id, "welcome_cmds"),
        "\U0001F517 <b>", _t(chat_id, "sec_analytics"), "</b>\n",
        "/value — ", _t(chat_id, "d_value"), "\n",
        "/signals — ", _t(chat_id, "d_signals"), "\n",
        "/arb — ", _t(chat_id, "d_arb"), "\n",
        "/express — ", _t(chat_id, "d_express"), "\n",
        "/report — ", _t(chat_id, "d_report"), "\n\n",
        "\U0001F3D8 <b>", _t(chat_id, "sec_live"), "</b>\n",
        "/live &lt;sport&gt; &lt;h&gt; — ", _t(chat_id, "d_live"), "\n",
        "/totals &lt;sport&gt; &lt;h&gt; — ", _t(chat_id, "d_totals"), "\n",
        "/mma — ", _t(chat_id, "d_mma"), "\n\n",
        "\U0001F381 <b>", _t(chat_id, "sec_bonus"), "</b>\n",
        "/bonuses — ", _t(chat_id, "d_bonuses"), "\n",
        "/plan — ", _t(chat_id, "d_plan"), "\n",
        "/lay — ", _t(chat_id, "d_lay"), "\n",
        "/calc — ", _t(chat_id, "d_calc"), "\n",
        "/bookmakers — ", _t(chat_id, "d_bms"), "\n\n",
        "\U0001F4CA <b>", _t(chat_id, "sec_stats"), "</b>\n",
        "/stats — ", _t(chat_id, "d_stats"), "\n",
        "/status — ", _t(chat_id, "d_status"), "\n",
        "/backtest — ", _t(chat_id, "d_backtest"), "\n\n",
        "\u2699\ufe0f ", _t(chat_id, "sec_other"),
        "/lang — ", _t(chat_id, "d_lang"), "\n",
        "/subscribe — ", _t(chat_id, "d_subscribe"), "\n",
        "/invite — ", ("реферальная ссылка" if _get_lang(chat_id)=="ru" else "referral link"), "\n\n",
        ("👉 <b>Начните бесплатно:</b> /live  /bonuses  /totals  /mma\n" if _get_lang(chat_id)=="ru" else "👉 <b>Start free:</b> /live  /bonuses  /totals  /mma\n"),
        ("✅ <b>Сейчас все функции бесплатны:</b> /value  /signals  /express\n\n" if _get_lang(chat_id)=="ru" else "✅ <b>All features are free now:</b> /value  /signals  /express\n\n"),
        _t(chat_id, "welcome_footer"),
    ]
    return "".join(lines)




OUTCOME_LABELS = {"home": "home", "draw": "draw", "away": "away"}
_TOTAL_OUTCOME_RE = re.compile(r"^(over|under)_([0-9]+(?:\.[0-9]+)?)$")


# ---------------------------------------------------------------------------
# 2. Low-level helpers (requests only, timeout=30)
# ---------------------------------------------------------------------------
def esc(text) -> str:
    """Escape text for Telegram HTML parse mode."""
    return html.escape(str(text))


def tg_get(method, params=None, timeout=None) -> dict:
    url = API_BASE + "/" + method
    r = requests.get(url, params=params, timeout=timeout or HTTP_TIMEOUT, proxies=TG_PROXIES)
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError("Telegram API error: " + str(data.get("description")))
    return data


def tg_post(method, json_data=None, timeout=None) -> dict:
    url = API_BASE + "/" + method
    r = requests.post(url, json=json_data or {}, timeout=timeout or HTTP_TIMEOUT, proxies=TG_PROXIES)
    if not r.ok:
        logging.error("tg %s failed: %s %s | body=%s",
                      method, r.status_code, r.reason, r.text[:500])
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError("Telegram API error: " + str(data.get("description")))
    return data


def get_updates(offset=None, timeout=1, retries=4, pause=0.3) -> list:
    """Short-poll with fast internal retries for a flaky proxy.

    opera-proxy randomly times out ~30% of requests (observed). Retry up to
    `retries` extra times with a short `pause` before letting the error through,
    so a single flake does not cost the caller a multi-second backoff.
    """
    params = {"timeout": timeout}
    if offset is not None:
        params["offset"] = offset
    last_err = None
    for attempt in range(retries + 1):
        try:
            data = tg_get("getUpdates", params, timeout=5)
            return data.get("result") or []
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(pause)
    raise last_err


def chunk_text(text, max_len=MAX_MESSAGE_LEN) -> list:
    """Split long text into chunks on line boundaries; lossless for normal lines.

    When every line is no longer than max_len - 1, boundaries fall exactly at
    line ends and each non-final chunk keeps its trailing "\\n" separator, so
    "".join(chunks) == text. Lines longer than max_len - 1 are hard-split
    (losslessness is not guaranteed for those lines alone).
    """
    if len(text) <= max_len:
        return [text]
    chunks = []
    buf = []
    buf_len = 0
    for line in text.split("\n"):
        if len(line) > max_len - 1:
            # Hard split: flush any pending lines (keeping their separator),
            # then split the over-long line itself.
            if buf:
                chunks.append("\n".join(buf) + "\n")
                buf, buf_len = [], 0
            chunks.extend(line[i:i + max_len] for i in range(0, len(line), max_len))
            continue
        if not buf:
            buf, buf_len = [line], len(line)
            continue
        candidate_len = buf_len + 1 + len(line)
        if candidate_len > max_len - 1:
            # The next line would overflow: close this chunk at the current
            # line end and carry the "\n" separator over to the chunk's end.
            chunks.append("\n".join(buf) + "\n")
            buf, buf_len = [line], len(line)
        else:
            buf.append(line)
            buf_len = candidate_len
    if buf:
        chunks.append("\n".join(buf))
    return chunks


def send_message(chat_id, text, parse_mode="HTML", reply_markup=None, retries=3):
    """Send possibly-long message; long text is split into chunks.

    Each chunk is sent with up to `retries` attempts and growing pauses
    (1.5s, 3.0s, ...) so the bot survives a flapping proxy; the last
    error is re-raised. `reply_markup` is attached ONLY to the last chunk.
    """
    chunks = chunk_text(text)
    for i, chunk in enumerate(chunks):
        payload = {
            "chat_id": chat_id,
            "text": chunk,
            "parse_mode": parse_mode,
        }
        if reply_markup is not None and i == len(chunks) - 1:
            payload["reply_markup"] = reply_markup
        for attempt in range(retries):
            try:
                tg_post("sendMessage", payload)
                break
            except Exception:
                if attempt == retries - 1:
                    raise
                time.sleep(1.5 * (2 ** attempt))


def _tg_download_file(file_id: str) -> tuple[bytes, str]:
    """Download a Telegram file by file_id. Returns (bytes, filename)."""
    data = tg_get("getFile", {"file_id": file_id})
    file_path = ((data.get("result") or {}).get("file_path") or "").strip()
    if not file_path:
        raise RuntimeError("Telegram file_path missing")
    url = f"{TG_API_BASE.rstrip('/')}/file/bot{BOT_TOKEN}/{file_path}"
    r = requests.get(url, timeout=60, proxies=TG_PROXIES)
    r.raise_for_status()
    name = os.path.basename(file_path) or "voice.ogg"
    return r.content, name


def _convert_audio_for_transcription(file_bytes: bytes, filename: str) -> tuple[bytes, str]:
    """Convert Telegram voice/audio to wav for broader STT compatibility."""
    ext = os.path.splitext(filename or "")[1].lower() or ".ogg"
    src_suffix = ext if len(ext) <= 5 else ".bin"
    src = dst = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=src_suffix) as f:
            f.write(file_bytes)
            src = f.name
        dst = src + ".wav"
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", src, "-ar", "16000", "-ac", "1", dst,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
            return Path(dst).read_bytes(), "voice.wav"
    except Exception:
        pass
    finally:
        for p in (src, dst):
            if p and os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass
    return file_bytes, filename or "voice.ogg"


_LOCAL_WHISPER_MODEL = None


def _get_local_whisper_model():
    global _LOCAL_WHISPER_MODEL
    if _LOCAL_WHISPER_MODEL is None:
        from faster_whisper import WhisperModel
        _LOCAL_WHISPER_MODEL = WhisperModel(WHISPER_LOCAL_MODEL, device="cpu", compute_type="int8")
    return _LOCAL_WHISPER_MODEL


def _transcribe_audio_local(file_bytes: bytes, filename: str = "voice.ogg") -> str:
    """Local STT fallback via faster-whisper (if installed)."""
    file_bytes, filename = _convert_audio_for_transcription(file_bytes, filename)
    suffix = os.path.splitext(filename or "")[1] or ".wav"
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
            f.write(file_bytes)
            tmp = f.name
        model = _get_local_whisper_model()
        attempts = [
            {"language": "ru", "vad_filter": True},
            {"language": "ru", "vad_filter": False},
            {"language": None, "vad_filter": False},
        ]
        last_text = ""
        for opts in attempts:
            segments, _info = model.transcribe(
                tmp,
                language=opts["language"],
                vad_filter=opts["vad_filter"],
                beam_size=1,
            )
            text = " ".join((seg.text or "").strip() for seg in segments).strip()
            if text:
                return text
            last_text = text
        raise RuntimeError("empty transcription")
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def transcribe_audio(file_bytes: bytes, filename: str = "voice.ogg") -> str:
    """Transcribe audio via OmniRoute/OpenAI-compatible STT endpoint, then local fallback."""
    last_err = None

    # 1) Remote STT via OmniRoute (if key configured)
    if OMNI_KEY:
        remote_bytes, remote_name = _convert_audio_for_transcription(file_bytes, filename)
        if not os.path.splitext(remote_name)[1]:
            remote_name += ".ogg"
        mime = mimetypes.guess_type(remote_name)[0] or "application/octet-stream"
        files = {"file": (remote_name, remote_bytes, mime)}
        models = [OMNI_TRANSCRIBE_MODEL]
        for fallback in ("groq/whisper-large-v3-turbo", "whisper-large-v3", "whisper-1"):
            if fallback not in models:
                models.append(fallback)
        for model in models:
            data = {"model": model, "language": "ru"}
            try:
                r = requests.post(
                    OMNI_TRANSCRIBE_URL,
                    headers={"Authorization": f"Bearer {OMNI_KEY}"},
                    data=data,
                    files=files,
                    timeout=90,
                )
            except Exception as e:
                last_err = e
                continue
            if r.status_code >= 400:
                body = r.text[:300]
                last_err = RuntimeError(f"transcribe HTTP {r.status_code}: {body[:200]}")
                # No provider creds configured for this model/provider; don't spam other variants.
                if "No credentials for provider" in body or "Invalid transcription model" in body:
                    break
                continue
            try:
                payload = r.json()
            except Exception as e:
                last_err = e
                continue
            text = (payload.get("text") or "").strip()
            if text:
                return text
            last_err = RuntimeError("empty transcription")

    # 2) Local fallback (works without STT provider keys)
    try:
        return _transcribe_audio_local(file_bytes, filename)
    except Exception as e:
        if last_err is not None:
            raise RuntimeError(
                f"transcription failed: {_sanitize_error(last_err)[:200]}; local: {_sanitize_error(e)[:200]}"
            )
        raise RuntimeError(f"transcription failed: {_sanitize_error(e)[:300]}")


def _extract_voice_file_id(message: dict) -> str | None:
    """Return Telegram file_id for voice/audio/video_note message."""
    for key in ("voice", "audio", "video_note"):
        part = message.get(key) or {}
        fid = part.get("file_id")
        if fid:
            return str(fid)
    # Some clients send voice as document/ogg
    doc = message.get("document") or {}
    mime = str(doc.get("mime_type") or "").lower()
    name = str(doc.get("file_name") or "").lower()
    if doc.get("file_id") and (mime.startswith("audio/") or mime == "video/ogg" or name.endswith((".ogg", ".oga", ".mp3", ".wav", ".m4a"))):
        return str(doc["file_id"])
    return None


def _human_outcome(outcome, home, away) -> str:
    """Map a machine outcome key to a human-readable Russian phrase."""
    if outcome == "home":
        return f"победа {home}"
    if outcome == "draw":
        return "ничья"
    if outcome == "away":
        return f"победа {away}"
    m = _TOTAL_OUTCOME_RE.match(str(outcome or ""))
    if m:
        side, line = m.group(1), m.group(2)
        if side == "over":
            return f"тотал больше {line}"
        return f"тотал меньше {line}"
    if outcome == "over":
        return "тотал больше"
    if outcome == "under":
        return "тотал меньше"
    return str(outcome)


def _event_teams(event) -> tuple:
    """Split an event string "Home vs Away" into (home, away)."""
    parts = str(event).split(" vs ")
    if len(parts) >= 2:
        return parts[0], parts[1]
    return str(event), ""


SPORT_EMOJI = {
    "football": "⚽",
    "hockey": "🏒",
    "basketball": "🏀",
    "tennis": "🎾",
}


def _human_kickoff(raw) -> str:
    """Unix ts (digits) or ISO 8601 → 'DD.MM HH:MM' or '' if unparsable."""
    if raw is None or raw == "":
        return ""
    s = str(raw).strip()
    if s.isdigit():
        try:
            from datetime import datetime
            return datetime.fromtimestamp(int(s)).strftime("%d.%m %H:%M")
        except (ValueError, OSError):
            return s
    # ISO-like: '2026-09-15T19:00:00+03:00'
    if "T" in s:
        return s[:16].replace("T", " ")
    return s


def _sport_emoji(sport) -> str:
    return SPORT_EMOJI.get(str(sport or "").lower(), "")


def _build_match_evidence(home: str, away: str, kickoff=None) -> dict:
    """Best-effort pre-match evidence (form/home-away/rest/injuries).

    Never raises: missing data must not break /express.
    """
    try:
        from scoring.team_form import build_evidence_for_event
        return build_evidence_for_event(home, away, kickoff)
    except Exception:
        return {"available": False, "reason": "evidence_error"}


def _enrich_leg_evidence(leg: dict, events_meta: dict | None = None) -> dict:
    """Fill missing evidence/reason for an express leg."""
    if not isinstance(leg, dict) or leg.get("evidence") is not None:
        return leg
    home = leg.get("home")
    away = leg.get("away")
    kickoff = leg.get("kickoff_iso")
    if not (home and away and kickoff):
        meta = (events_meta or {}).get(leg.get("event", "")) if leg.get("event") else None
        if meta:
            home = home or meta.get("home")
            away = away or meta.get("away")
            kickoff = kickoff or meta.get("kickoff")
    if home and away and kickoff:
        leg["evidence"] = _build_match_evidence(home, away, kickoff)
    if not leg.get("reason"):
        if isinstance(leg.get("evidence"), dict) and leg["evidence"].get("available"):
            leg["reason"] = "Есть доказательства (форма/модель)."
        else:
            leg["reason"] = "Нет данных по форме/составам — проверить вручную."
    return leg


def _append_evidence_lines(lines: list, evidence: dict | None, *, prefix: str = "   ") -> None:
    """Append compact evidence lines; skip noisy unavailable placeholders."""
    if not isinstance(evidence, dict) or not evidence.get("available"):
        return
    try:
        from scoring.team_form import format_evidence_ru
        for line in format_evidence_ru(evidence):
            lines.append(prefix + str(line))
    except Exception:
        return


def format_express(express: dict, events_meta: dict | None = None) -> str:
    """Render an ExpressBuilder result as plain human-readable HTML.

    events_meta is optional (backward compatible): when provided, each leg's
    sport emoji and kickoff time are looked up by the "Home vs Away" label.
    """
    legs = express.get("legs") or []
    if not legs and express.get("reason") is not None:
        return "\U0001F6AB Экспресс не собран: " + esc(express["reason"])
    if "error" in express:
        return "\u26A0\uFE0F Ошибка: " + esc(express["error"])

    # Map "Home vs Away" label -> meta dict, so AI legs (which carry the label
    # string, not an event_id) can be enriched with sport/kickoff.
    meta_by_label = {}
    for _eid, m in (events_meta or {}).items():
        label = (str(m.get("home", "")) + " vs " + str(m.get("away", ""))).strip()
        meta_by_label[label] = m

    parts = [
        f"\U0001F3AF <b>ЭКСПРЕСС</b> ({len(legs)} "
        + ("исход" if len(legs) == 1 else "исхода" if 2 <= len(legs) <= 4 else "исходов")
        + ")",
        "",
    ]
    for idx, leg in enumerate(legs, start=1):
        event_str = str(leg.get("event") or "")
        home, away = _event_teams(leg.get("event"))
        outcome = _human_outcome(leg.get("outcome"), home, away)
        meta = meta_by_label.get(event_str.strip())
        sport = _sport_emoji(meta.get("sport")) if meta else ""
        kickoff = _human_kickoff(meta.get("kickoff")) if meta else ""
        head = (sport + " " if sport else "") + "<b>" + esc(event_str) + "</b>"
        if kickoff:
            head += " (" + kickoff + ")"
        head += " \u2014 " + esc(outcome)
        parts.append(
            f"{idx}. {head}\n"
            f"   @ {esc(leg.get('bookmaker', '?'))}  <b>{esc(leg.get('odds', '?'))}</b>"
            f"  (deal {esc(leg.get('deal_score', '?'))})"
        )
        evd = leg.get("evidence")
        if not evd:
            evd = (meta_by_label.get(event_str.strip()) or {}).get("evidence")
        _append_evidence_lines(parts, evd, prefix="   ")
        reason = leg.get("reason")
        if reason:
            parts.append("   📝 " + esc(str(reason)))
        parts.append("")  # blank line between legs

    parts += [
        "\U0001F4CA <b>Итого:</b>",
        f"\u2022 Коэффициент: {express.get('total_odds', '?')}",
        f"\u2022 EV: {float(express.get('total_ev') or 0) * 100:.1f}% (рыночный консенсус)",
        f"\u2022 Размер ставки: {express.get('stake_pct', '?')}% банкролла",
        "",
        "\U0001F4AC <b>Обоснование:</b>",
        esc(express.get("rationale", "")),
        "",
        "\u26A0\uFE0F Это не value-ставка, а AI-выбор по рыночному консенсусу.",
    ]
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 4. Pipeline helper (shared by /value, /express, /report)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Daily report scheduler (stdlib-only)
# ---------------------------------------------------------------------------
_DAILY_REPORT_LAST_DATE = None
DAILY_REPORT_HOUR_MSK = 9
DAILY_REPORT_MIN_MSK = 0


def _now_msk():
    """Current time in MSK (UTC+3)."""
    return datetime.now(timezone(timedelta(hours=3)))


def _should_send_daily(now_msk=None):
    """True if 09:00 MSK passed today and not sent yet."""
    global _DAILY_REPORT_LAST_DATE
    now = now_msk or _now_msk()
    today = now.date()
    if _DAILY_REPORT_LAST_DATE == today:
        return False
    target = now.replace(hour=DAILY_REPORT_HOUR_MSK,
                         minute=DAILY_REPORT_MIN_MSK,
                         second=0, microsecond=0)
    return now >= target


DAILY_STATE_FILE = Path(__file__).parent / "data" / "state.json"


def _load_daily_state():
    """Load persisted daily report date (avoid re-sending on every restart)."""
    global _DAILY_REPORT_LAST_DATE
    try:
        if DAILY_STATE_FILE.exists():
            import json as _json
            data = _json.loads(DAILY_STATE_FILE.read_text(encoding="utf-8"))
            date_str = data.get("daily_report_last_date")
            if date_str:
                from datetime import date as _date
                _DAILY_REPORT_LAST_DATE = _date.fromisoformat(date_str)
    except Exception:
        pass


def _save_daily_state():
    """Persist daily report date."""
    if _DAILY_REPORT_LAST_DATE is None:
        return
    try:
        import json as _json
        DAILY_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        DAILY_STATE_FILE.write_text(
            _json.dumps({
                "daily_report_last_date": _DAILY_REPORT_LAST_DATE.isoformat()
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def _send_daily_report():
    """Build pipeline, send value-bets to all whitelist users."""
    global _DAILY_REPORT_LAST_DATE
    now = _now_msk()
    try:
        text, kb = cmd_value()
    except Exception as e:
        text = "\u26A0\uFE0F daily report error: " + esc(str(e))[:300]
        kb = None
    header = (
        "<b>\U0001F4CA \u0415\u0436\u0435\u0434\u043d\u0435\u0432\u043d\u044b\u0439 "
        "\u043e\u0442\u0447\u0451\u0442</b> \u2014 " + now.strftime("%d.%m.%Y %H:%M")
        + " \u041c\u0421\u041a\n\n"
    )
    full = header + text
    sent = 0
    failed = 0
    for chat_id in (TG_ADMIN_IDS or set()):
        try:
            send_message(chat_id, full, reply_markup=kb)
            sent += 1
        except Exception as e:
            failed += 1
            print(f"[tg_bot] daily send failed for {chat_id}: "
                  f"{_sanitize_error(e)}", file=sys.stderr)
    _DAILY_REPORT_LAST_DATE = now.date()
    _save_daily_state()
    print(f"[tg_bot] daily report sent: {sent} ok, {failed} failed")


def _daily_report_loop_tick():
    """Called from main() polling loop."""
    try:
        if _should_send_daily():
            _send_daily_report()
    except Exception as e:
        print(f"[tg_bot] scheduler tick error: {_sanitize_error(e)}",
              file=sys.stderr)


def _parse_kickoff_ts(raw) -> int:
    """Parse kickoff into Unix timestamp. Returns 0 if unparseable."""
    if raw is None or raw == "":
        return 0
    s_raw = str(raw).strip()
    if s_raw.isdigit():
        return int(s_raw)
    try:
        from datetime import datetime as _dt
        dt = _dt.fromisoformat(s_raw.replace("Z", "+00:00"))
        return int(dt.timestamp())
    except Exception:
        return 0


def build_pipeline(skip_stale_hours: float = 1.0,
                     max_ahead_hours: float = 720.0):
    """Build pipeline. Skip matches whose kickoff < now - skip_stale_hours or > now + max_ahead_hours."""
    fonbet = fetch_rpl_odds(force=True)
    # Добавляем общий поток Фонбета (китайский футбол, клубы и т.д.)
    try:
        from bookmakers.fonbet_extended import fetch_real_today
        from bookmakers.parser import OddsEvent
        from datetime import datetime, timezone
        
        fonbet_today_raw = fetch_real_today(hours=360, max_per_sport=50)
        fonbet_today = []
        for d in fonbet_today_raw:
            ts = d.get("start_ts", 0)
            kickoff_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else ""
            fonbet_today.append(OddsEvent(
                event_id=f"fonbet_today_{d.get('id', '')}",
                sport=d.get("sport", "football"),
                league=d.get("league", ""),
                home=d.get("home", ""),
                away=d.get("away", ""),
                kickoff_iso=kickoff_iso,
                bookmaker="Fonbet",
                odds_home=d.get("odds_home"),
                odds_draw=d.get("odds_draw"),
                odds_away=d.get("odds_away"),
                odds_total_over=d.get("odds_total_over"),
                odds_total_under=d.get("odds_total_under"),
                total_line=d.get("total_line"),
            ))
        fonbet = list(fonbet) + fonbet_today
        print(f"[build_pipeline] fonbet today: {len(fonbet_today)}", file=sys.stderr)
    except Exception as _e:
        import traceback
        traceback.print_exc()
        print(f"[build_pipeline] fonbet today failed: {_sanitize_error(_e)}", file=sys.stderr)

    # Лига наций УЕФА — для consensus со Smarkets
    try:
        nations = fetch_nations_odds()
        print(f"[build_pipeline] fonbet nations: {len(nations)}", file=sys.stderr)
        fonbet = list(fonbet) + nations
    except Exception as _e:
        print(f"[build_pipeline] nations failed: {_sanitize_error(_e)}", file=sys.stderr)
    # Fonbet UEL/UECL (overlap with Pinnacle for cross-BK consensus)
    fonbet_eu = []
    try:
        from bookmakers.fonbet_extended import fetch_european_cups
        fonbet_eu = fetch_european_cups(hours=48)
        fonbet = list(fonbet) + fonbet_eu
        print(f"[build_pipeline] fonbet UEL/UECL: {len(fonbet_eu)}", file=sys.stderr)
    except Exception as _e:
        print(f"[build_pipeline] fonbet EU failed: {_sanitize_error(_e)}", file=sys.stderr)
    manual = []
    for eid in list_manual_events():
        manual.extend(parse_manual(eid))
    smarkets = []
    try:
        import traceback
        smarkets = fetch_smarkets_events(hours=72, max_events=30, deadline_sec=40)
        print(f"[build_pipeline] smarkets events: {len(smarkets)}", file=sys.stderr)
    except Exception as _e:
        print(f"[build_pipeline] smarkets FAILED: {type(_e).__name__}: {_sanitize_error(_e)}", file=sys.stderr)
        traceback.print_exc()
        smarkets = []
    # Pinnacle (TheOddsAPI) — sharp book для калибровки consensus
    pinnacle = []
    pinnacle_sports = [
        "soccer_epl",
        "soccer_germany_bundesliga",
        "soccer_spain_la_liga",
        "soccer_italy_serie_a",
        "soccer_uefa_nations_league",
        "soccer_uefa_europa_league",
        "soccer_uefa_europa_conference_league",
        "soccer_france_ligue_one",
        "soccer_netherlands_eredivisie",
        "soccer_portugal_primeira_liga",
        "soccer_uefa_champs_league",
    ]
    for sport_key in pinnacle_sports:
        try:
            pinnacle.extend(fetch_theoddsapi_odds(sport_key, bookmakers="pinnacle,unibet", ttl=900))
        except Exception as _e:
            print(f"[build_pipeline] pinnacle {sport_key} FAILED: {_sanitize_error(_e)}", file=sys.stderr)
    print(f"[build_pipeline] pinnacle: {len(pinnacle)} events", file=sys.stderr)
    fanline = []
    try:
        from bookmakers.fanline_provider import fetch_fanline_odds
        fanline = fetch_fanline_odds(ttl=120, max_events=200)
        print(f"[build_pipeline] fanline: {len(fanline)} events", file=sys.stderr)
    except Exception as _e:
        print(f"[build_pipeline] fanline FAILED: {_sanitize_error(_e)}", file=sys.stderr)
        fanline = []
    winline = []
    try:
        from bookmakers.winline_provider import fetch_winline_odds
        winline = fetch_winline_odds(ttl=120, max_events=200)
        print(f"[build_pipeline] winline: {len(winline)} events", file=sys.stderr)
    except Exception as _e:
        print(f"[build_pipeline] winline FAILED: {_sanitize_error(_e)}", file=sys.stderr)
        winline = []
    groups = merge(fonbet, manual, smarkets, pinnacle, fanline, winline)

    now = time.time()
    cutoff_ts = now - (skip_stale_hours * 3600)
    cutoff_ahead_ts = now + (max_ahead_hours * 3600)

    result = []  # list of {event, consensus, value_bets}
    skipped_stale = 0
    skipped_future = 0
    skipped_thin = 0
    for g in groups:
        if len(g) < 1:
            skipped_thin += 1
            continue
        k_ts = _parse_kickoff_ts(g[0].kickoff_iso)
        if k_ts > 0 and k_ts < cutoff_ts:
            skipped_stale += 1
            continue
        if k_ts > 0 and k_ts > cutoff_ahead_ts:
            skipped_future += 1
            continue
        market = evaluate_event(g)
        if market.get("status") != "ok":
            continue
        vbs = evaluate_value(market)
        vbs_quality = filter_value_bets(vbs)
        result.append({
            "event": market["event"],
            "consensus": market["consensus"],
            "value_bets": [vb.__dict__ for vb in vbs_quality],
        })
    if skipped_stale or skipped_future or skipped_thin:
        print(f"[build_pipeline] skipped: {skipped_stale} stale, "
              f"{skipped_future} future, {skipped_thin} thin (<2 BK)", file=sys.stderr)
    result.sort(key=lambda r: int(r['event']['kickoff']) if str(r['event']['kickoff']).isdigit() else 9999999999)
    return result


def _human_kickoff_delta(kickoff_ts) -> str:
    from datetime import datetime, timedelta, timezone
    try:
        tsi = int(kickoff_ts) if str(kickoff_ts).isdigit() else 0
    except (TypeError, ValueError):
        return ""
    if not tsi:
        return ""
    msk = timezone(timedelta(hours=3))
    now = datetime.now(msk)
    dt = datetime.fromtimestamp(tsi, tz=msk)
    delta_min = (dt - now).total_seconds() / 60
    if 0 <= delta_min < 60:
        return f"через {int(delta_min)} мин"
    if dt.date() == now.date():
        return f"сегодня {dt:%H:%M}"
    if dt.date() == (now + timedelta(days=1)).date():
        return f"завтра {dt:%H:%M}"
    return f"{dt:%d.%m %H:%M}"


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    """Russian plural form: 1 турнир, 2-4 турнира, 5+ турниров."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def _mma_grouped(hours: int = 24 * 7):
    """Shared helper: fetch + group + sort MMA fights."""
    events = fetch_mma_events(hours=hours)
    groups = group_by_tournament(events)
    ordered = sorted(groups.keys(),
                     key=lambda k: min(e["start_ts"] for e in groups[k]))
    return groups, ordered


def cmd_mma_menu(hours: int = 24 * 7) -> tuple[str, dict]:
    """/mma - show list of tournaments as inline buttons."""
    try:
        groups, ordered = _mma_grouped(hours=hours)
    except Exception as e:
        return ("\u26A0\uFE0F MMA error: " + esc(str(e))[:300], get_main_keyboard(0))

    if not ordered:
        return ("\U0001F94A MMA: \u0431\u043b\u0438\u0436\u0430\u0439\u0448\u0438\u0445 \u0431\u043e\u0451\u0432 \u043d\u0435\u0442.",
                get_main_keyboard(0))

    from datetime import datetime, timezone, timedelta
    tz_msk = timezone(timedelta(hours=3))

    total = sum(len(groups[t]) for t in ordered)
    t_word = plural_ru(len(ordered), "\u0442\u0443\u0440\u043d\u0438\u0440", "\u0442\u0443\u0440\u043d\u0438\u0440\u0430", "\u0442\u0443\u0440\u043d\u0438\u0440\u043e\u0432")
    f_word = plural_ru(total, "\u0431\u043e\u0439", "\u0431\u043e\u044f", "\u0431\u043e\u0451\u0432")
    lines = [f"\U0001F94A <b>MMA \u2014 \u0432\u044b\u0431\u0435\u0440\u0438 \u0442\u0443\u0440\u043d\u0438\u0440</b>",
             f"{len(ordered)} {t_word}, {total} {f_word}",
             ""]

    keyboard_rows = []
    for i, t in enumerate(ordered):
        fights = sorted(groups[t], key=lambda e: e["start_ts"])
        first_dt = datetime.fromtimestamp(fights[0]["start_ts"], tz=tz_msk)
        keyboard_rows.append([{
            "text": f"{t} \u2014 {first_dt:%d.%m} ({len(fights)})",
            "callback_data": f"mma_tournament:{i}",
        }])

    keyboard_rows.append([{"text": "🧮 Калькулятор", "callback_data": "calc"}])
    keyboard_rows.append([{"text": "\u2B05\uFE0F \u041d\u0430\u0437\u0430\u0434",
                            "callback_data": "back:main"}])
    return ("\n".join(lines), {"inline_keyboard": keyboard_rows})


def cmd_mma_tournament(idx: int, hours: int = 24 * 7) -> tuple[str, dict]:
    """Show fights of a single tournament (idx = position in sorted list)."""
    try:
        groups, ordered = _mma_grouped(hours=hours)
    except Exception as e:
        return ("\u26A0\uFE0F MMA error: " + esc(str(e))[:300],
                {"inline_keyboard": [[{"text": "\u2B05\uFE0F", "callback_data": "mma_menu"}]]})

    if idx < 0 or idx >= len(ordered):
        return ("\u26A0\uFE0F \u0422\u0443\u0440\u043d\u0438\u0440 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d.",
                {"inline_keyboard": [[{"text": "\u2B05\uFE0F \u041a \u0442\u0443\u0440\u043d\u0438\u0440\u0430\u043c",
                                       "callback_data": "mma_menu"}]]})

    from datetime import datetime, timezone, timedelta
    tz_msk = timezone(timedelta(hours=3))

    t = ordered[idx]
    fights = sorted(groups[t], key=lambda e: e["start_ts"])
    first_dt = datetime.fromtimestamp(fights[0]["start_ts"], tz=tz_msk)

    f_word = plural_ru(len(fights), "\u0431\u043e\u0439", "\u0431\u043e\u044f", "\u0431\u043e\u0451\u0432")
    lines = [f"\U0001F3C6 <b>{esc(t)}</b>",
             f"{first_dt:%d.%m %H:%M} MSK \u2014 {len(fights)} {f_word}",
             ""]
    for f in fights:
        dt = datetime.fromtimestamp(f["start_ts"], tz=tz_msk)
        oh = _format_odds(f["odds_home"]) if f["odds_home"] else "\u2014"
        oa = _format_odds(f["odds_away"]) if f["odds_away"] else "\u2014"
        lines.append(
            f"  \u2022 {dt:%H:%M} {esc(f['home'])} \u2014 {esc(f['away'])}"
            f"  <code>{oh} / {oa}</code>"
        )

    keyboard = {"inline_keyboard": [[
        {"text": "🧮 Калькулятор", "callback_data": "calc"},
    ], [
        {"text": "\u2B05\uFE0F \u041a \u0442\u0443\u0440\u043d\u0438\u0440\u0430\u043c",
         "callback_data": "mma_menu"},
    ]]}
    return ("\n".join(lines), keyboard)


def cmd_value_match(idx: int) -> str:
    results = build_pipeline()
    if idx < 0 or idx >= len(results):
        return "Match not found."
    
    item = results[idx]
    ev = item["event"]
    
    lines = [
        f"<b>{esc(ev['home'])} vs {esc(ev['away'])}</b> ({esc(ev['league'])})",
        "",
        "<b>Консенсус вероятностей:</b>",
    ]
    for outcome, c in item["consensus"].items():
        prob = c.get("consensus_prob", 0) * 100
        odds = c.get("consensus_odds", "?")
        label = _human_outcome(outcome, ev["home"], ev["away"])
        lines.append(f"\u2022 {label}: {prob:.1f}% (@{odds})")
    
    lines.extend([
        "",
        "<b>Value bets:</b>",
    ])
    for vb in item["value_bets"]:
        label = _human_outcome(vb["outcome"], ev["home"], ev["away"])
        lines.append(
            f"\u2022 {label} @ "
            f"{esc(vb['bookmaker'])} — odds {vb['odds']}"
            f" | EV <b>+{vb['ev'] * 100:.1f}%</b>"
            f" | Kelly {vb['kelly'] * 100:.1f}%"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 3. Commands
# ---------------------------------------------------------------------------
def _format_odds(value) -> str:
    """Render an odds value compactly ('1.4', '2', '2.55')."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


_SPORT_NAMES = {
    1: "\u0444\u0443\u0442\u0431\u043e\u043b",
    2: "\u0445\u043e\u043a\u043a\u0435\u0439",
    4: "\u0442\u0435\u043d\u043d\u0438\u0441",
    3088: "\u043d\u0430\u0441\u0442\u043e\u043b\u044c\u043d\u044b\u0439 \u0442\u0435\u043d\u043d\u0438\u0441",
    29086: "\u043a\u0438\u0431\u0435\u0440\u0441\u043f\u043e\u0440\u0442",
    3: "\u0431\u0430\u0441\u043a\u0435\u0442\u0431\u043e\u043b",
    9: "\u0432\u043e\u043b\u0435\u0439\u0431\u043e\u043b",
}


def _total_line_text(ev) -> str:
    """Render 'Тотал 2.5: ТБ 1.95 / ТМ 1.85' for an event dict or ''."""
    over = ev.get("odds_total_over")
    under = ev.get("odds_total_under")
    line = ev.get("total_line")
    if over is None or under is None or line is None:
        return ""
    return (
        f"\u0422\u043e\u0442\u0430\u043b {_format_odds(line)}: "
        f"\u0422\u0411 <code>{_format_odds(over)}</code> / "
        f"\u0422\u041c <code>{_format_odds(under)}</code>"
    )


def cmd_live(argv: list[str], chat_id=None) -> str:
    """/live &lt;sport&gt; &lt;hours&gt; — upcoming Fonbet matches with П1/П2 odds.

    Defaults: sport=tt, hours=1. Hours are clamped to 1..4.
    """
    token = (argv[0] if argv and argv[0] else "tt").lower()
    hours_raw = argv[1] if len(argv) > 1 and argv[1] else "1"
    sport_id = resolve_sport(token)
    if sport_id is None:
        return _t(chat_id, "live_usage")
    try:
        hours = int(hours_raw)
    except ValueError:
        hours = 1
    hours = max(1, min(4, hours))

    try:
        events = fetch_events_by_sport(sport_id, hours=hours)
    except Exception as e:
        return "\u26A0\uFE0F error: " + esc(str(e))[:400]
    if not events:
        return _t(chat_id, "live_empty", hours=hours)

    tz_msk = timezone(timedelta(hours=3))
    now = time.time()
    name = _SPORT_NAMES.get(sport_id, token)
    lines = [
        f"<b>{_t(chat_id, 'live_header', sport=esc(name), hours=hours)}</b>",
        "",
    ]
    for ev in events:
        kickoff = datetime.fromtimestamp(ev["start_ts"], tz=tz_msk).strftime("%H:%M")
        delta_min = max(0, int((ev["start_ts"] - now) // 60))
        block = (
            f"\U0001F3AF <b>{kickoff} {_t(chat_id, 'live_msk')}</b> "
            f"({_t(chat_id, 'live_in_min', n=delta_min, unit=_t(chat_id, 'live_min_suffix'))})\n"
            f"   {esc(ev['home'])} vs {esc(ev['away'])}"
        )
        if ev.get("league"):
            block += f"\n   {esc(ev['league'])}"
        block += (
            f"\n   \u041f1: <code>{_format_odds(ev['odds_home'])}</code> | "
            f"\u041f2: <code>{_format_odds(ev['odds_away'])}</code>\n"
            f"   [place={ev.get('place', '')}]"
        )
        total_line = _total_line_text(ev)
        if total_line:
            block += f"\n   {total_line}"
        lines.append(block)
        lines.append("")
    lines.append(_t(chat_id, "live_total", n=len(events)))
    return "\n".join(lines)


def cmd_live_match(sport: str, idx: int) -> str:
    """Detailed match info for /live_match callback."""
    sport_id = resolve_sport(sport)
    if sport_id is None:
        return "Match not found."
    try:
        events = fetch_events_by_sport(sport_id, hours=4)
    except Exception:
        return "Match not found."
    if idx < 0 or idx >= len(events):
        return "Match not found."
    ev = events[idx]
    res = f"<b>{esc(ev['home'])} vs {esc(ev['away'])}</b>"
    if ev.get("league"):
        res += f"\n{esc(ev['league'])}"
    if ev.get("odds_home") and ev.get("odds_away"):
        res += (
            f"\n\u041f1: <code>{_format_odds(ev['odds_home'])}</code> | "
            f"\u041f2: <code>{_format_odds(ev['odds_away'])}</code>"
        )
    total_line = _total_line_text(ev)
    if total_line:
        res += f"\n{total_line}"
    return res


def cmd_totals(argv: list[str], chat_id=None) -> str:
    """/totals [sport] [hours] — upcoming matches with over/under totals."""
    token = (argv[0] if argv and argv[0] else "football").lower()
    hours_raw = argv[1] if len(argv) > 1 and argv[1] else "24"
    if token != "all" and resolve_sport(token) is None:
        return _t(chat_id, "totals_usage")
    try:
        hours = int(hours_raw)
    except ValueError:
        hours = 24
    hours = max(1, min(720, hours))
    try:
        from live_menu import fetch_totals_matches
        events = fetch_totals_matches(token, hours)
    except Exception as e:
        return "\u26A0\ufe0f error: " + esc(str(e))[:400]
    if not events:
        return _t(chat_id, "totals_empty", hours=hours)

    tz_msk = timezone(timedelta(hours=3))
    if token == "all":
        name = "все спорты"
    else:
        name = _SPORT_NAMES.get(resolve_sport(token), token)
    # Pinnacle totals (cache-only, no API quota) for comparison/consensus
    pinn_totals = {}
    try:
        from bookmakers.theoddsapi_provider import fetch_odds as _fetch_odds_cached
        from bookmakers.normalizer import normalize_team as _norm_team
        for _sk in ["soccer_epl","soccer_germany_bundesliga","soccer_spain_la_liga","soccer_italy_serie_a","soccer_france_ligue_one","soccer_uefa_europa_league","soccer_uefa_europa_conference_league","soccer_netherlands_eredivisie","soccer_portugal_primeira_liga"]:
            try:
                for _e in _fetch_odds_cached(_sk, bookmakers="pinnacle", markets="h2h,totals", ttl=999999):
                    if _e.odds_total_over and _e.odds_total_under and _e.total_line:
                        pinn_totals[(_norm_team(_e.home), _norm_team(_e.away))] = _e
            except Exception:
                continue
    except Exception:
        pinn_totals = {}

    lines = [f"<b>{_t(chat_id, 'totals_header', sport=esc(name), hours=hours)}</b>", ""]
    for ev in events[:30]:
        dt = datetime.fromtimestamp(ev["start_ts"], tz=tz_msk)
        sp_tag = f" [{ev.get('_sport', '')}]" if token == "all" else ""
        lines.append(
            f"\U0001F3AF <b>{dt:%d.%m %H:%M} {_t(chat_id, 'live_msk')}</b> "
            f"{esc(ev['home'])} vs {esc(ev['away'])}{sp_tag}"
        )
        if ev.get("league"):
            lines.append(f"   {esc(ev['league'])}")
        lines.append(f"   {_total_line_text(ev)}")
        # Pinnacle totals consensus/comparison
        try:
            from bookmakers.normalizer import normalize_team as _norm_team2
            pe = pinn_totals.get((_norm_team2(ev.get('home','')), _norm_team2(ev.get('away',''))))
            if pe:
                lines.append(f"   Pinnacle: ТБ {_format_odds(pe.odds_total_over)} / ТМ {_format_odds(pe.odds_total_under)} (линию {pe.total_line})")
                # simple consensus if same line
                if ev.get('total_line') is not None and float(ev['total_line']) == float(pe.total_line):
                    co = round((float(ev['odds_total_over']) + float(pe.odds_total_over)) / 2, 3)
                    cu = round((float(ev['odds_total_under']) + float(pe.odds_total_under)) / 2, 3)
                    lines.append(f"   Консенсус (Fonbet+Pinnacle): ТБ {co} / ТМ {cu}")
        except Exception:
            pass
        try:
            from scoring.team_form import build_evidence_for_event, poisson_1x2
            evd = build_evidence_for_event(ev.get('home',''), ev.get('away',''), ev.get('start_ts'))
            eg = (evd or {}).get('expected_goals') if isinstance(evd, dict) else None
            tl = ev.get('total_line')
            if eg and tl is not None:
                # Poisson total probability approximation
                lam = float(eg.get('home',0)) + float(eg.get('away',0))
                # compute P(total > line) by summing Poisson(lam)
                import math
                line = float(tl)
                # for .5 lines
                threshold = int(math.floor(line + 0.5))
                p_under = sum(math.exp(-lam)*lam**k/math.factorial(k) for k in range(0, threshold))
                p_over = 1.0 - p_under
                lines.append(f"   Модель xG {eg.get('home',0):.2f}+{eg.get('away',0):.2f}={lam:.2f}: ТБ {p_over*100:.0f}% / ТМ {p_under*100:.0f}%")
        except Exception:
            pass
        lines.append("")
    lines.append(_t(chat_id, "live_total", n=len(events)))
    return "\n".join(lines)


def cmd_arb(argv: list[str] | None = None) -> str:
    """/arb [bank] — find arbitrage/surebet opportunities across bookmakers."""
    argv = argv or []
    bank = 10000.0
    if argv:
        try:
            bank = float(str(argv[0]).replace(",", "."))
        except ValueError:
            bank = 10000.0
    bank = max(100.0, min(bank, 10_000_000.0))

    results = build_pipeline()
    arbs = find_arbitrage(results, bank=bank)
    fresh = filter_new_arbs(arbs)

    if not arbs:
        return format_arbitrage([], bank=bank, title="Арбитраж (surebet)")

    lines = [format_arbitrage(arbs, bank=bank, title="Арбитраж (surebet)")]
    lines.append("")
    lines.append(f"Новых с прошлого проверки: <b>{len(fresh)}</b> из {len(arbs)}.")
    return "\n".join(lines)


MAX_INLINE_KEYBOARD_BYTES = 3900
MAX_INLINE_KEYBOARD_ROWS = 30
MAX_BUTTON_TEXT_CHARS = 56


def _fit_inline_keyboard(rows, max_bytes=MAX_INLINE_KEYBOARD_BYTES,
                         max_rows=MAX_INLINE_KEYBOARD_ROWS,
                         pinned_rows=None) -> dict:
    """Cap an inline keyboard to Telegram's reply_markup size limit.

    Telegram returns 400 "Bad Request: reply markup is too long" when the
    serialized keyboard exceeds its limit. Value results can contain dozens
    of upcoming matches, so keep the first rows (their callback indices stay
    aligned with build_pipeline()) and drop trailing rows until it fits.
    ``pinned_rows`` (e.g. the calculator button) are kept at the bottom and
    counted against the same byte/row limits.
    """
    def _sanitize(row):
        new_row = []
        for btn in row:
            b = dict(btn)
            txt = str(b.get("text", ""))
            if len(txt) > MAX_BUTTON_TEXT_CHARS:
                b["text"] = txt[:MAX_BUTTON_TEXT_CHARS - 1] + "…"
            new_row.append(b)
        return new_row

    pinned = [_sanitize(row) for row in (pinned_rows or [])[:max_rows]]
    fitted = [_sanitize(row) for row in (rows or [])[:max(0, max_rows - len(pinned))]]
    while True:
        kb = {"inline_keyboard": fitted + pinned}
        size = len(json.dumps(kb, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8"))
        if size <= max_bytes:
            return kb
        if fitted:
            fitted.pop()
        elif pinned:
            pinned.pop()
        else:
            return {"inline_keyboard": []}


def cmd_value() -> tuple[str, dict]:
    t0 = time.time()
    results = build_pipeline()
    elapsed = time.time() - t0

    n_matches = len(results)
    n_bets = sum(len(item["value_bets"]) for item in results)

    nearest = _human_kickoff_delta(results[0]['event']['kickoff']) if results else ""
    lines = [
        f"<b>Value analysis</b> \u2014 ближайший: {nearest} | {n_matches} matches, {n_bets} value bets "
        f"({elapsed:.1f}s)"
    ]
    
    inline_keyboard = []
    
    for idx, item in enumerate(results):
        ev = item["event"]
        delta = _human_kickoff_delta(ev['kickoff'])
        
        # Add button for this match
        inline_keyboard.append([{
            "text": f"📊 {ev['home']} vs {ev['away']} ({delta})",
            "callback_data": f"/value_match {idx}"
        }])

        if not item["value_bets"]:
            continue
        lines.append("")
        lines.append(
            f"\U0001F3C6 <b>{esc(ev['home'])}</b> vs <b>{esc(ev['away'])}</b> "
            f"({esc(ev['league'])}) · {delta}"
        )
        _evd = _build_match_evidence(ev.get("home",""), ev.get("away",""), ev.get("kickoff"))
        for vb in item["value_bets"]:
            vb_label = _human_outcome(vb["outcome"], ev["home"], ev["away"])
            lines.append(
                f"\u2022 {vb_label} @ "
                f"{esc(vb['bookmaker'])} \u2014 odds {vb['odds']}"
                f" | EV <b>+{vb['ev'] * 100:.1f}%</b>"
                f" | Kelly {vb['kelly'] * 100:.1f}%"
                f" | score {vb['deal_score']}"
            )
            if vb.get("reasons"):
                lines.append("    " + esc("; ".join(vb["reasons"])))
        _append_evidence_lines(lines, _evd, prefix="    ")
    if n_bets == 0:
        lines.append("")
        if n_matches == 0:
            lines.append("No value bets right now: not enough sources for consensus (need 2+ bookmakers).")
            lines.append("Try /live for Fonbet lines, or /bonuses. (Check data sources: TheOddsAPI/Smarkets.)")
        else:
            lines.append("No value bets found \u2014 market is efficient.")
    
    calc_row = [{"text": "\U0001F9EE \u041a\u0430\u043b\u044c\u043a\u0443\u043b\u044f\u0442\u043e\u0440",
                 "callback_data": "calc"}]
    return "\n".join(lines), _fit_inline_keyboard(
        inline_keyboard, pinned_rows=[calc_row])


def _today_express_fallback_details():
    """Multi-source express: Fonbet today + sports_data (TheSportsDB/OpenLigaDB/openfootball)."""
    try:
        from bookmakers.fonbet_extended import fetch_real_today
    except ImportError:
        fetch_real_today = lambda **kw: []

    events = []
    try:
        events.extend(fetch_real_today(hours=24, max_per_sport=15))
    except Exception as e:
        print(f"[express] fonbet fallback failed: {_sanitize_error(e)}", file=sys.stderr)

    try:
        from sports_data.aggregator import fetch_all_events
        sd_events = fetch_all_events(hours=72)
        for ev in sd_events:
            events.append({
                "id": ev.id,
                "sport": ev.sport,
                "league": ev.league,
                "home": ev.home,
                "away": ev.away,
                "start_ts": ev.start_ts,
                "odds_home": ev.odds_home,
                "odds_away": ev.odds_away,
                "source": ev.source,
            })
    except Exception as e:
        print(f"[express] sports_data failed: {_sanitize_error(e)}", file=sys.stderr)

    if len(events) < 2:
        return None

    scored = []
    for ev in events:
        oh = ev.get("odds_home")
        oa = ev.get("odds_away")
        if not oh or not oa:
            continue
        try:
            implied = 1/float(oh) + 1/float(oa)
        except (ZeroDivisionError, TypeError, ValueError):
            continue
        scored.append((implied, ev))

    if len(scored) < 2:
        return None

    scored.sort(key=lambda x: x[0])
    legs = []
    msk = timezone(timedelta(hours=3))
    for _, ev in scored[:3]:
        oh = float(ev["odds_home"])
        oa = float(ev["odds_away"])
        if oh < oa:
            side = f"победа {ev['home']}"
            odds = oh
        else:
            side = f"победа {ev['away']}"
            odds = oa
        dt = datetime.fromtimestamp(ev["start_ts"], tz=msk)
        src = ev.get("source", "")
        bk_label = "consensus" if src == "thesportsdb" else ("Bundesliga" if src == "openligadb" else "Фонбет")
        legs.append({
            "event": f"{ev['home']} vs {ev['away']}",
            "outcome": side,
            "odds": odds,
            "bookmaker": bk_label,
            "league": ev.get("league", ""),
            "kickoff_label": f"{dt:%d.%m %H:%M}",
            "home": ev["home"],
            "away": ev["away"],
            "kickoff_iso": datetime.fromtimestamp(ev["start_ts"], tz=timezone.utc).isoformat(),
        })

    for leg in legs:
        _enrich_leg_evidence(leg)

    total_odds = 1.0
    for leg in legs:
        try:
            total_odds *= float(leg["odds"])
        except (TypeError, ValueError):
            pass

    lines = ["\U0001F3AF <b>\u042D\u041a\u0421\u041f\u0420\u0415\u0421\u0421 \u043d\u0430 \u0441\u0435\u0433\u043e\u0434\u043d\u044f</b> (" + str(len(legs)) + " \u0438\u0441\u0445\u043e\u0434\u0430)", ""]
    for i, leg in enumerate(legs, 1):
        lines.append(f"{i}. \u26bd <b>{esc(str(leg['event']))}</b> ({esc(str(leg['kickoff_label']))}) \u2014 {esc(str(leg['outcome']))}")
        lines.append(f"   @ {esc(str(leg['bookmaker']))} <b>{esc(str(leg['odds']))}</b>")
        if leg.get('league'):
            lines.append(f"   {esc(str(leg['league'])[:55])}")
        evd = leg.get("evidence") or _build_match_evidence(leg.get('home', ''), leg.get('away', ''), leg.get('start_ts'))
        _append_evidence_lines(lines, evd, prefix="   ")
        if not (isinstance(evd, dict) and evd.get('available')):
            lines.append("   \u0421\u0442\u0430\u0442\u0438\u0441\u0442\u0438\u043a\u0430/\u0441\u043e\u0441\u0442\u0430\u0432\u044b: \u043d\u0435\u0442 \u0434\u0430\u043d\u043d\u044b\u0445 \u043f\u043e \u044d\u0442\u043e\u043c\u0443 \u043c\u0430\u0442\u0447\u0443 \u2014 \u043f\u043b\u0435\u0447\u043e \u043d\u0435 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u043e \u043c\u043e\u0434\u0435\u043b\u044c\u044e.")
        lines.append("")
    lines.append("\U0001F4CA <b>\u0418\u0442\u043e\u0433\u043e:</b>")
    lines.append(f"\u2022 \u041a\u043e\u044d\u0444\u0444\u0438\u0446\u0438\u0435\u043d\u0442: {round(total_odds, 2)}")
    lines.append("\u2022 \u0420\u0430\u0437\u043c\u0435\u0440 \u0441\u0442\u0430\u0432\u043a\u0438: 0.5% \u0431\u0430\u043d\u043a\u0440\u043e\u043b\u043b\u0430")
    lines.append("")
    lines.append("\u26a0\ufe0f \u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u0438: Fonbet + TheSportsDB + OpenLigaDB + openfootball. \u042d\u0442\u043e \u043d\u0435 value-\u044d\u043a\u0441\u043f\u0440\u0435\u0441\u0441; \u043f\u0435\u0440\u0435\u0434 \u0441\u0442\u0430\u0432\u043a\u043e\u0439 \u043f\u0440\u043e\u0432\u0435\u0440\u044c \u0441\u043e\u0441\u0442\u0430\u0432\u044b/\u0442\u0440\u0430\u0432\u043c\u044b.")
    return "\n".join(lines), legs, round(total_odds, 3)


def _today_express_fallback():
    """Backwards-compatible wrapper returning only the text."""
    details = _today_express_fallback_details()
    if details is None:
        return None
    return details[0]


EXPRESS_TICKETS_DIR = Path("data/express_tickets")
EXPRESS_TICKETS_DIR.mkdir(parents=True, exist_ok=True)
LAST_EXPRESS_DIR = Path("data/last_express")
LAST_EXPRESS_DIR.mkdir(parents=True, exist_ok=True)


def _save_last_express(chat_id: int, text: str, legs: list | None = None, total_odds: float | None = None) -> None:
    if not chat_id or not text:
        return
    payload = {
        "chat_id": int(chat_id),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "text": text,
        "legs": legs or [],
        "total_odds": total_odds,
    }
    (LAST_EXPRESS_DIR / f"{int(chat_id)}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_last_express(chat_id: int) -> dict | None:
    p = LAST_EXPRESS_DIR / f"{int(chat_id)}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _express_keyboard() -> dict:
    return {"inline_keyboard": [[
        {"text": "📝 Обосновать", "callback_data": "justify_last"},
        {"text": "🧮 Калькулятор", "callback_data": "calc"},
    ]]}

def _save_express_ticket(chat_id: int, legs: list, total_odds: float) -> None:
    if not chat_id or not legs:
        return
    enriched = []
    for leg in legs:
        d = dict(leg)
        evd = d.get("evidence")
        if isinstance(evd, dict) and evd.get("available"):
            mp = evd.get("model_probs") or {}
            oc = str(d.get("outcome") or "").lower()
            oc_norm = {"1": "home", "home": "home", "home_win": "home", "p1": "home",
                       "2": "away", "away": "away", "away_win": "away", "p2": "away",
                       "x": "draw", "draw": "draw"}.get(oc, oc)
            if isinstance(mp.get(oc_norm), (int, float)):
                d["model_prob"] = round(float(mp[oc_norm]), 4)
            if mp:
                d["model_probs"] = mp
            eg = evd.get("expected_goals")
            if eg:
                d["expected_goals"] = eg
            d["evidence_snapshot"] = {
                "home_form": ((evd.get("home") or {}).get("form") or {}).get("results"),
                "away_form": ((evd.get("away") or {}).get("form") or {}).get("results"),
                "home_rest_days": (evd.get("home") or {}).get("rest_days"),
                "away_rest_days": (evd.get("away") or {}).get("rest_days"),
            }
        enriched.append(d)
    ticket = {
        "chat_id": int(chat_id),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending",
        "notified": False,
        "total_odds": round(float(total_odds), 3),
        "legs": enriched,
    }
    name = f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{int(chat_id)}_{abs(hash(json.dumps(enriched, ensure_ascii=False)))%10**8}.json"
    (EXPRESS_TICKETS_DIR / name).write_text(json.dumps(ticket, ensure_ascii=False, indent=2), encoding="utf-8")


def _normalize_team_name(s: str) -> str:
    import re as _re
    s = (s or "").lower().strip()
    s = _re.sub(r"[^a-z0-9а-яё\s]", " ", s)
    s = _re.sub(r"\s+", " ", s).strip()
    return s


def _teams_match(a: str, b: str) -> bool:
    a = _normalize_team_name(a); b = _normalize_team_name(b)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _determine_outcome(home_goals, away_goals):
    try:
        hg = int(home_goals); ag = int(away_goals)
    except Exception:
        return None
    if hg > ag: return "home"
    if hg < ag: return "away"
    return "draw"


def _fetch_thesportsdb_events(date_str: str, sport: str = "Soccer") -> list:
    sport_name = {
        "soccer": "Soccer",
        "football": "Soccer",
        "hockey": "Ice Hockey",
        "basketball": "Basketball",
        "tennis": "Tennis",
    }.get((sport or "soccer").lower(), "Soccer")
    try:
        s = requests.Session(); s.trust_env = False
        r = s.get(f"https://www.thesportsdb.com/api/v1/json/3/eventsday.php?d={date_str}&s={sport_name}", timeout=20, proxies=TG_PROXIES)
        if r.status_code != 200:
            return []
        return (r.json() or {}).get("events") or []
    except Exception:
        return []


def _resolve_leg_outcome(leg: dict, hs, as_) -> str | None:
    leg_outcome = str(leg.get("outcome") or "").lower()
    market = str(leg.get("market") or "win").lower()
    if leg_outcome in ("over", "under") or market == "total" or "тотал" in leg_outcome:
        try:
            total_line = float(leg.get("total_line"))
        except Exception:
            # try parse from label
            m = re.search(r"(\d+(?:[\.,]\d+)?)", str(leg.get("outcome_label") or leg.get("outcome") or ""))
            total_line = float(m.group(1).replace(",", ".")) if m else None
        if total_line is None:
            return None
        try:
            total_actual = float(hs) + float(as_)
        except Exception:
            return None
        if abs(total_actual - total_line) < 1e-9:
            return "push"
        if "over" in leg_outcome or "больше" in leg_outcome:
            return "won" if total_actual > total_line else "lost"
        if "under" in leg_outcome or "меньше" in leg_outcome:
            return "won" if total_actual < total_line else "lost"
        return None
    # win/draw market
    outcome = _determine_outcome(hs, as_)
    if outcome is None:
        return None
    if leg_outcome in ("1","home","home_win","p1"): leg_outcome_n = "home"
    elif leg_outcome in ("2","away","away_win","p2"): leg_outcome_n = "away"
    elif leg_outcome in ("x","draw"): leg_outcome_n = "draw"
    else:
        leg_outcome_n = leg_outcome
    return "won" if leg_outcome_n == outcome else "lost"


def _archive_express_ticket(fp: Path, ticket: dict) -> Path:
    """Move a stale unresolved ticket into data/express_tickets/archive/YYYYMMDD/."""
    archive_dir = EXPRESS_TICKETS_DIR / "archive" / datetime.now(timezone.utc).strftime("%Y%m%d")
    archive_dir.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(ticket, ensure_ascii=False, indent=2), encoding="utf-8")
    dest = archive_dir / fp.name
    fp.replace(dest)
    return dest


def _resolve_express_tickets_once() -> None:
    files = sorted(EXPRESS_TICKETS_DIR.glob("*.json"))
    if not files:
        return
    cache = {}
    for fp in files:
        try:
            t = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if t.get("status") != "pending" or t.get("notified"):
            continue
        legs = t.get("legs") or []
        if not legs:
            continue
        all_resolved = True
        won_all = True
        for leg in legs:
            if leg.get("result") in ("won", "lost", "push"):
                if leg.get("result") == "lost":
                    won_all = False
                if leg.get("result") == "push":
                    pass
                continue
            kickoff = leg.get("kickoff_iso") or leg.get("kickoff") or ""
            date_str = None
            try:
                if kickoff:
                    if str(kickoff).isdigit():
                        dt = datetime.fromtimestamp(int(kickoff), tz=timezone.utc)
                    else:
                        dt = datetime.fromisoformat(str(kickoff).replace("Z","+00:00"))
                    date_str = dt.strftime("%Y-%m-%d")
            except Exception:
                date_str = None
            if not date_str:
                try:
                    dt = datetime.fromisoformat(str(t.get("created_at")).replace("Z","+00:00"))
                    date_str = dt.strftime("%Y-%m-%d")
                except Exception:
                    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            sport = str(leg.get("sport") or "soccer")
            cache_key = (date_str, sport.lower())
            events = cache.get(cache_key)
            if events is None:
                events = _fetch_thesportsdb_events(date_str, sport=sport)
                cache[cache_key] = events
            home = leg.get("home") or ""
            away = leg.get("away") or ""
            match = None
            for e in events:
                eh = e.get("strHomeTeam", ""); ea = e.get("strAwayTeam", "")
                if _teams_match(home, eh) and _teams_match(away, ea):
                    match = e
                    break
            if not match:
                all_resolved = False
                won_all = False
                continue
            hs = match.get("intHomeScore"); as_ = match.get("intAwayScore")
            result = _resolve_leg_outcome(leg, hs, as_)
            if result is None:
                all_resolved = False
                won_all = False
                continue
            leg["result"] = result
            leg["score"] = f"{hs}:{as_}"
            if result == "lost":
                won_all = False
        if all_resolved:
            t["status"] = "won" if won_all else "lost"
            t["resolved_at"] = datetime.now(timezone.utc).isoformat()
            try:
                _send_express_result(t)
                t["notified"] = True
            except Exception as e:
                print(f"[express_notify] failed: {e}", file=sys.stderr)
        else:
            latest_kick = 0
            for leg in legs:
                k = leg.get("kickoff_iso") or leg.get("kickoff") or ""
                try:
                    if str(k).isdigit():
                        ts = int(k)
                    elif k:
                        ts = int(datetime.fromisoformat(str(k).replace("Z","+00:00")).timestamp())
                    else:
                        ts = 0
                    latest_kick = max(latest_kick, ts)
                except Exception:
                    pass
            now_ts = int(datetime.now(timezone.utc).timestamp())
            # If match should be finished but we couldn't resolve, notify manually-check status.
            if latest_kick and now_ts > latest_kick + 4*3600 and not t.get("notified_unresolved"):
                try:
                    chat_id = t.get("chat_id")
                    if chat_id:
                        lines = ["⚠️ <b>Экспресс: нужен ручной чек результата</b>", "", "Не смог автоматически подтвердить итог (имена команд/источник).", ""]
                        for i, leg in enumerate(legs, 1):
                            home = leg.get("home") or "?"
                            away = leg.get("away") or "?"
                            outcome = leg.get("outcome_label") or leg.get("outcome") or "?"
                            score = f" ({leg.get('score')})" if leg.get("score") else ""
                            lines.append(f"{i}. {esc(str(home))} vs {esc(str(away))} — {esc(str(outcome))}{score}")
                        send_message(int(chat_id), "\n".join(lines))
                        t["notified_unresolved"] = True
                except Exception as e:
                    print(f"[express_notify] unresolved notify failed: {e}", file=sys.stderr)
            # Stop retrying stale unresolved tickets after 24h (already notified once).
            if latest_kick and now_ts > latest_kick + 24*3600 and t.get("notified_unresolved"):
                _archive_express_ticket(fp, t)
                continue
        fp.write_text(json.dumps(t, ensure_ascii=False, indent=2), encoding="utf-8")


def _send_express_result(ticket: dict) -> None:
    chat_id = ticket.get("chat_id")
    if not chat_id:
        return
    legs = ticket.get("legs") or []
    status = ticket.get("status")
    icon = "✅" if status == "won" else "❌"
    lines = [f"{icon} <b>Экспресс результат: {'ЗАШЁЛ' if status=='won' else 'НЕ ЗАШЁЛ'}</b>", ""]
    for i, leg in enumerate(legs, 1):
        r = leg.get("result")
        mark = "✅" if r == "won" else ("❌" if r == "lost" else "⏳")
        home = leg.get("home") or "?"
        away = leg.get("away") or "?"
        outcome = leg.get("outcome") or "?"
        score = f" ({leg.get('score')})" if leg.get("score") else ""
        lines.append(f"{i}. {mark} {esc(str(home))} vs {esc(str(away))} — {esc(str(outcome))}{score}")
    total_odds = ticket.get("total_odds")
    if total_odds:
        lines.append("")
        lines.append(f"Коэф: <b>{total_odds}</b>")
    send_message(int(chat_id), "\n".join(lines))


def cmd_express(chat_id: int = 0) -> str:
    """Build express via AI. If value-bets < 2, fallback to market consensus picks."""
    results = build_pipeline()
    # Fallback to today's real events if all pipeline matches are >24h ahead
    # (typical when RPL is on break).
    import time as _t
    _now = _t.time()
    _has_today = any(
        str(r.get('event', {}).get('kickoff', '')).isdigit()
        and _now <= int(r['event']['kickoff']) <= _now + 24 * 3600
        for r in results
    )
    if not _has_today:
        fb = _today_express_fallback_details()
        if fb is not None:
            text, legs, total_odds = fb
            _save_last_express(chat_id, text, legs, total_odds)
            return text
    if len(results) < 2:
        fb = _today_express_fallback_details()
        if fb is not None:
            text, legs, total_odds = fb
            _save_last_express(chat_id, text, legs, total_odds)
            return text
    # PRIORITY 1: value-bets для экспресса (ev > 3%, odds 1.5-15, разные матчи)
    value_legs = []
    seen_matches = set()
    for r in results:
        ev_meta = r['event']
        ev_label = f"{ev_meta['home']} vs {ev_meta['away']}"
        if ev_label in seen_matches:
            continue
        # Лучший vb для этого матча
        best = None
        for vb in r['value_bets']:
            odds = vb.get('odds') or 0
            ev = vb.get('ev') or 0
            if not (1.4 <= odds <= 2.8):  # cap: 3-legs total 3-22
                continue
            if ev < 0.03:
                continue
            if best is None or ev > (best.get('ev') or 0):
                best = vb
        if best:
            seen_matches.add(ev_label)
            k_ts = int(ev_meta['kickoff']) if str(ev_meta['kickoff']).isdigit() else 0
            from datetime import datetime as _dt, timezone as _tz, timedelta as _td
            _msk = _tz(_td(hours=3))
            _kick = f"{_dt.fromtimestamp(k_ts, tz=_msk):%d.%m %H:%M}" if k_ts else "?"
            _evd = _build_match_evidence(ev_meta.get('home',''), ev_meta.get('away',''), ev_meta.get('kickoff'))
            value_legs.append({
                'event': ev_label,
                'home': ev_meta.get('home',''),
                'away': ev_meta.get('away',''),
                'kickoff_iso': ev_meta.get('kickoff',''),
                'outcome': best['outcome'],
                'odds': best['odds'],
                'bookmaker': best['bookmaker'],
                'ev': best['ev'],
                'kelly': best['kelly'],
                'league': ev_meta.get('league', ''),
                'kickoff_label': _kick,
                'deal_score': best.get('deal_score', 0),
                'evidence': _evd,
                'reason': (
                    f"форма {ev_meta.get('home','')}: {((_evd.get('home') or {}).get('form') or {}).get('results','?')}; "
                    f"форма {ev_meta.get('away','')}: {((_evd.get('away') or {}).get('form') or {}).get('results','?')}"
                    if isinstance(_evd, dict) and _evd.get('available') else
                    'Нет данных по форме/составам — проверить вручную.'
                ),
            })
        # cap total odds at 25 (3 legs of ~2.8)
        current_total = 1.0
        for lg in value_legs:
            current_total *= lg.get('odds', 1)
        if current_total > 25:
            break
        if len(value_legs) >= 4:
            break

    if len(value_legs) >= 2:
        # Сортируем по EV
        # Приоритет: есть обоснование (форма/модель) -> high EV + low odds
        value_legs.sort(key=lambda x: (
            0 if isinstance(x.get('evidence'), dict) and x['evidence'].get('available') else 1,
            x['odds'],
            -x['ev'],
        ))
        top3 = value_legs[:3]
        total_odds = 1.0
        for leg in top3:
            total_odds *= leg['odds']
        lines = [f"\U0001F3AF <b>ЭКСПРЕСС VALUE</b> ({len(top3)} исходов)", ""]
        for i, leg in enumerate(top3, 1):
            home_l, away_l = _event_teams(leg['event'])
            leg_label = _human_outcome(leg['outcome'], home_l, away_l)
            lines.append(f"{i}. <b>{esc(str(leg['event']))}</b> ({esc(str(leg['kickoff_label']))})")
            lines.append(f"   — {esc(leg_label)} @ <b>{esc(str(leg['odds']))}</b> ({esc(str(leg['bookmaker']))})")
            lines.append(f"   EV <b>+{leg['ev']*100:.1f}%</b> | Kelly {leg['kelly']*100:.2f}%")
            if leg['league']:
                lines.append(f"   {esc(str(leg['league'])[:50])}")
            _append_evidence_lines(lines, leg.get('evidence'), prefix="   ")
            if leg.get('reason'):
                lines.append(f"   \U0001F4DD {esc(str(leg['reason']))}")
            lines.append("")
        lines.append(f"\U0001F4CA <b>Итого:</b>")
        lines.append(f"• Коэффициент: <b>{round(total_odds, 2)}</b>")
        lines.append(f"• Вероятность: ~<b>{100/total_odds:.1f}%</b>")
        lines.append(f"• При 100\u20bd → {int(100*total_odds)}\u20bd")
        lines.append("")
        lines.append("\u2705 Каждый исход с положительным EV (value-bet).")
        lines.append("\u26a0\ufe0f 3-legs экспресс: риск средний. Ставка Kelly 1-2%.")
        try:
            _save_express_ticket(chat_id, top3, total_odds)
        except Exception as _e:
            print(f"[express_ticket] save failed: {_sanitize_error(_e)}", file=sys.stderr)
        try:
            _save_last_express(chat_id, "\n".join(lines), top3, total_odds)
        except Exception:
            pass
        return "\n".join(lines)

    # FALLBACK: consensus picks
    results_for_express = results[:3] if len(results) > 3 else results

    if len(results_for_express) < 2:
        n = len(results)
        word = "матч" if n == 1 else "матчей"
        detail = f"Сейчас в pipeline {n} {word} — мало для экспресса (нужно 2+)."
        return (
            "<b>\U0001F3AF \u042d\u043a\u0441\u043f\u0440\u0435\u0441\u0441</b>\n\n"
            + detail
            + "\n\n"
            "\u041f\u043e\u0447\u0435\u043c\u0443 \u0442\u0430\u043a:\n"
            "\u2022 \u0411\u043e\u043b\u044c\u0448\u0438\u043d\u0441\u0442\u0432\u043e \u043c\u0430\u0442\u0447\u0435\u0439 \u0438\u0434\u0451\u0442 \u0442\u043e\u043b\u044c\u043a\u043e \u043e\u0442 Fonbet (1 \u0411\u041a)\n"
            "\u2022 \u0412\u0430\u043b\u044e-\u0441\u0442\u0430\u0432\u043a\u0438 \u0442\u0440\u0435\u0431\u0443\u044e\u0442 2+ \u0411\u041a \u0434\u043b\u044f consensus\n"
            "\u2022 Manual-\u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a \u0441\u043e\u0434\u0435\u0440\u0436\u0438\u0442 \u0443\u0441\u0442\u0430\u0440\u0435\u0432\u0448\u0438\u0435 \u043c\u0430\u0442\u0447\u0438 (2026-09-15)\n\n"
            "<b>\u0410\u043b\u044c\u0442\u0435\u0440\u043d\u0430\u0442\u0438\u0432\u044b:</b>\n"
            "\u2022 /live tt 1 \u2014 live-\u043c\u0430\u0442\u0447\u0438 \u043d\u0430\u0441\u0442\u043e\u043b\u044c\u043d\u043e\u0433\u043e \u0442\u0435\u043d\u043d\u0438\u0441\u0430\n"
            "\u2022 /live football 2 \u2014 \u0444\u0443\u0442\u0431\u043e\u043b \u043d\u0430 2 \u0447\u0430\u0441\u0430\n"
            "\u2022 /value \u2014 value-\u0441\u0442\u0430\u0432\u043a\u0438 \u043f\u043e \u0420\u041f\u041b\n"
        )

    all_vbs = []
    events_meta = {}
    fallback = []

    for idx, item in enumerate(results, start=1):
        ev = item["event"]
        eid = f"match_{idx}"
        _evd = _build_match_evidence(ev["home"], ev["away"], ev.get("kickoff"))
        events_meta[eid] = {
            "home": ev["home"],
            "away": ev["away"],
            "league": ev["league"],
            "sport": ev.get("sport", ""),
            "kickoff": ev.get("kickoff", ""),
            "evidence": _evd,
        }
        # value-bets (strict)
        for vb in item["value_bets"]:
            d = dict(vb)
            d["event_id"] = eid
            d["event"] = f"{ev['home']} vs {ev['away']}"
            all_vbs.append(d)

    # fallback: best-odds из consensus по всем матчам
    for idx, item in enumerate(results, start=1):
        ev = item["event"]
        eid = f"match_{idx}"
        for outcome, c in item["consensus"].items():
            best_odds = c.get("consensus_odds")
            if not best_odds:
                continue
            fallback.append({
                "event_id": eid,
                "outcome": outcome,
                "bookmaker": "consensus",
                "odds": best_odds,
                "ev": 0.0,
                "confidence": c.get("confidence", 0),
                "trust_score": 0.9,
                "deal_score": int(c.get("confidence", 0) * 100),
            })

    # sort fallback by deal_score desc
    fallback.sort(key=lambda x: x["deal_score"], reverse=True)

    express = ExpressBuilder().build(all_vbs, events_meta, fallback_candidates=fallback)

    # Deterministic favorites fallback: if AI refused but we have >=2 matches,
    # build express from lowest-odds (favorites) ourselves.
    if len(express.get("legs") or []) < 2 and len(results) >= 2:
        candidates = []
        seen = set()
        for item in results:
            ev = item["event"]
            label = f"{ev['home']} vs {ev['away']}"
            if label in seen:
                continue
            best = None
            for outcome, c in item["consensus"].items():
                co = c.get("consensus_odds")
                if co and (best is None or co < best["odds"]):
                    best = {
                        "outcome": outcome,
                        "odds": co,
                        "bookmaker": "consensus",
                        "confidence": c.get("confidence", 0),
                    }
            if best:
                _evd = _build_match_evidence(ev["home"], ev["away"], ev.get("kickoff"))
                reason_parts = []
                if isinstance(_evd, dict) and _evd.get("available"):
                    mp = _evd.get("model_probs") or {}
                    if mp:
                        oc = best["outcome"]
                        p = mp.get(oc)
                        if isinstance(p, (int, float)):
                            reason_parts.append(f"модель {oc} {p*100:.0f}%")
                    h = (_evd.get("home") or {}).get("form") or {}
                    a = (_evd.get("away") or {}).get("form") or {}
                    if h.get("matches"):
                        reason_parts.append(f"форма дома {h.get('points',0)} очк/5")
                    if a.get("matches"):
                        reason_parts.append(f"форма гостей {a.get('points',0)} очк/5")
                reason = "; ".join(reason_parts) if reason_parts else "нет данных по форме/составам — проверить вручную"
                candidates.append({
                    "event": label,
                    "outcome": best["outcome"],
                    "bookmaker": best["bookmaker"],
                    "odds": best["odds"],
                    "ev": 0.0,
                    "deal_score": int((best.get("confidence") or 0) * 100),
                    "evidence": _evd,
                    "reason": reason,
                    "home": ev["home"],
                    "away": ev["away"],
                    "kickoff_iso": ev.get("kickoff", ""),
                })
                seen.add(label)
        # Prefer justified legs (stats/model available), then lower odds.
        candidates.sort(key=lambda x: (
            0 if isinstance(x.get("evidence"), dict) and x["evidence"].get("available") else 1,
            float(x.get("odds") or 999),
        ))
        legs = candidates[:3]

        if len(legs) >= 2:
            total_odds = 1.0
            for leg in legs:
                try:
                    total_odds *= float(leg["odds"])
                except (TypeError, ValueError):
                    pass
            express = {
                "legs": legs,
                "total_odds": round(total_odds, 2),
                "total_ev": 0.0,
                "stake_pct": 0.5,
                "rationale": (
                    "Детерминированный fallback: фавориты по самой низкой цене из consensus/Fonbet. "
                    "AI/value-канал не дал валидный экспресс. "
                    "Проверь составы/травмы перед ставкой; при отсутствии данных по форме плечо считать неподтверждённым."
                ),
            }

    text = format_express(express, events_meta)
    if isinstance(express, dict) and express.get("legs"):
        try:
            _save_last_express(chat_id, text, express["legs"], express.get("total_odds") or 0.0)
        except Exception:
            pass
    return text

def cmd_report() -> str:
    results = build_pipeline()
    item = next((r for r in results if r["value_bets"]), None)
    if item is None:
        return "No value-bets found \u2014 nothing to analyze."
    ev = item["event"]
    report = ValueBetAnalyst().analyze(
        event=ev,
        consensus=item["consensus"],
        value_bets=item["value_bets"],
    )
    header = (
        f"<b>{esc(ev['home'])} vs {esc(ev['away'])}</b> "
        f"({esc(ev['league'])}) \u2014 AI analyst\n"
    )
    evd = _build_match_evidence(ev.get("home",""), ev.get("away",""), ev.get("kickoff"))
    extra = []
    _append_evidence_lines(extra, evd, prefix="")
    if extra:
        header += "\n".join(esc(x) for x in extra) + "\n\n"
    return header + html.escape(report)


def pipeline_availability() -> str:
    lines = []
    cache = os.path.join("data", "cache", "fonbet", "listBase.json")
    lines.append(f"\u2022 fonbet cache: {'yes' if os.path.exists(cache) else 'no'}")
    manual_dir = os.path.join("data", "manual")
    if os.path.isdir(manual_dir):
        try:
            n = len([f for f in os.listdir(manual_dir) if f.endswith(".json")])
        except OSError:
            n = 0
        lines.append(f"\u2022 manual json files: {n}")
    else:
        lines.append("\u2022 manual dir: missing")
    try:
        # Any HTTP status (e.g. 405 on GET) proves the OmniRoute server is up;
        # only a connection error means the pipeline AI is unreachable.
        requests.get("http://127.0.0.1:20128/v1/chat/completions", timeout=2)
        lines.append("\u2022 OmniRoute: reachable")
    except Exception as e:
        lines.append(f"\u2022 OmniRoute: unreachable ({esc(str(e)[:60])})")
    return "\n".join(lines)


def fmt_uptime(total_secs) -> str:
    days, rem = divmod(total_secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    return f"{days}d {hours:02d}:{mins:02d}:{secs:02d}"


# --- Rate limit (token bucket, per chat_id) ---
_RATE_BUCKET: dict = {}   # chat_id -> [tokens, last_monotonic_ts]
_RATE_WARN: dict = {}     # chat_id -> last_warn_monotonic_ts
_RATE_CAPACITY: float = 20.0
_RATE_REFILL_PER_SEC: float = _RATE_CAPACITY / 60.0   # 1 token per 3 sec
_RATE_WARN_INTERVAL_SEC: float = 30.0

def _check_rate_limit(chat_id, cost: float = 1.0):
    """Token bucket. Returns (allowed: bool, retry_after_sec: float)."""
    now = time.monotonic()
    state = _RATE_BUCKET.get(chat_id)
    if state is None:
        state = [_RATE_CAPACITY, now]
        _RATE_BUCKET[chat_id] = state
    tokens, last = state
    elapsed = max(0.0, now - last)
    tokens = min(_RATE_CAPACITY, tokens + elapsed * _RATE_REFILL_PER_SEC)
    state[1] = now
    if tokens < cost:
        state[0] = tokens
        wait = (cost - tokens) / _RATE_REFILL_PER_SEC
        return False, wait
    state[0] = tokens - cost
    return True, 0.0

def _rate_check_and_warn(chat_id) -> bool:
    """Returns True if request allowed. Sends warning if blocked (once per interval)."""
    ok, wait = _check_rate_limit(chat_id)
    if ok:
        return True
    now = time.monotonic()
    last_warn = _RATE_WARN.get(chat_id, 0.0)
    if now - last_warn >= _RATE_WARN_INTERVAL_SEC:
        _RATE_WARN[chat_id] = now
        try:
            send_message(chat_id,
                _t(chat_id, "rate_limit", n=int(wait) + 1))
        except Exception:
            pass
    return False


# ---------------------------------------------------------------------------
# Subscriber storage (Telegram Stars premium)
# ---------------------------------------------------------------------------
_SUBSCRIBERS_FILE = Path(__file__).parent / "data" / "subscribers.json"


def _load_subscribers() -> dict:
    """Load subscribers from data/subscribers.json. Returns {} if file missing."""
    try:
        if _SUBSCRIBERS_FILE.exists():
            raw = json.loads(_SUBSCRIBERS_FILE.read_text(encoding="utf-8"))
            # Convert string keys back to int for callers, but keep as-is in JSON
            return raw
    except Exception:
        pass
    return {}


def _save_subscribers(d: dict) -> None:
    """Atomic write subscribers dict via tempfile + os.replace."""
    _SUBSCRIBERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(d, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(
        dir=str(_SUBSCRIBERS_FILE.parent),
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, str(_SUBSCRIBERS_FILE))
    except Exception:
        # Clean up temp file on failure
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def is_premium(chat_id: int) -> bool:
    """True if chat_id has an active (non-expired) premium subscription."""
    subs = _load_subscribers()
    entry = subs.get(str(chat_id))
    if not entry:
        return False
    return entry.get("expiry_ts", 0) > time.time()


# Commands that require premium subscription
_PREMIUM_COMMANDS = {"/value", "/signals", "/plan", "/plan_go", "/express", "/report", "/arb"}


def _premium_gate(command: str, chat_id: int) -> str | None:
    """Return None if command is allowed, or a rejection message if premium required.

    TEMP (2026-12-21): premium gate disabled by request — all users have free access.
    """
    return None


def grant_premium(chat_id: int, days: int = 30, stars: int = 0) -> None:
    """Grant or extend premium for chat_id.

    - If already premium: extend expiry_ts by `days` from current expiry.
    - If not premium: set expiry_ts = now + days*86400.
    - Increment purchase_count, add stars to total_stars.
    """
    subs = _load_subscribers()
    key = str(chat_id)
    now = time.time()
    entry = subs.get(key)
    if entry and entry.get("expiry_ts", 0) > now:
        # Active premium — extend from current expiry
        entry["expiry_ts"] = entry["expiry_ts"] + days * 86400
    else:
        # No premium or expired — start from now
        entry = {
            "expiry_ts": now + days * 86400,
            "paid_ts": now,
            "total_stars": 0,
            "purchase_count": 0,
        }
    entry["paid_ts"] = now
    entry["purchase_count"] = entry.get("purchase_count", 0) + 1
    entry["total_stars"] = entry.get("total_stars", 0) + stars
    subs[key] = entry
    _save_subscribers(subs)


def cmd_subscribe(chat_id: int) -> str:
    """Send a Telegram Stars invoice for 30-day premium, or report active premium."""
    if is_premium(chat_id):
        subs = _load_subscribers()
        entry = subs.get(str(chat_id), {})
        expiry_ts = entry.get("expiry_ts", 0)
        expiry_dt = datetime.fromtimestamp(expiry_ts)
        date_str = expiry_dt.strftime("%Y-%m-%d %H:%M UTC")
        return f"💎 Premium активен до {date_str}"
    payload = f"premium_30d_{chat_id}_{int(time.time())}"
    tg_post("sendInvoice", {
        "chat_id": chat_id,
        "title": "Bet Edge Premium",
        "description": "30 дней: AI без лимита, все сигналы, ранний доступ к бонусам",
        "payload": payload,
        "currency": "XTR",
        "prices": [{"label": "Premium 30 дней", "amount": 200}],
    })
    return ""


def _handle_pre_checkout(pq) -> None:
    """Answer a pre_checkout_query — validate invoice payload."""
    pq_id = pq.get("id")
    payload = pq.get("invoice_payload", "")
    ok = payload.startswith("premium_30d_")
    try:
        tg_post("answerPreCheckoutQuery", {
            "pre_checkout_query_id": pq_id,
            "ok": ok,
        })
    except Exception:
        try:
            tg_post("answerPreCheckoutQuery", {
                "pre_checkout_query_id": pq_id,
                "ok": False,
            })
        except Exception:
            pass


def _handle_successful_payment(msg) -> None:
    """Process a successful_payment message — grant premium."""
    sp = msg.get("successful_payment", {})
    chat_id = msg.get("chat", {}).get("id")
    if chat_id is None:
        return
    total_amount = sp.get("total_amount", 0)
    grant_premium(chat_id, days=30, stars=total_amount)
    send_message(chat_id, "✅ Premium активирован на 30 дней. Спасибо!")


def cmd_status() -> str:
    uptime_secs = int(time.time() - START_TIME)
    lines = ["<b>BOT STATUS</b>", f"uptime: {fmt_uptime(uptime_secs)}", ""]
    last_err = None
    for _attempt in range(3):
        try:
            data = tg_get("getMe")
            me = data.get("result") or {}
            first = me.get("first_name") or me.get("username") or "?"
            username = me.get("username", "?")
            lines.append(f"bot: <b>{esc(first)}</b> @{esc(username)}")
            lines.append(f"api ok: {bool(data.get('ok'))}")
            break
        except Exception as e:
            last_err = e
            if _attempt < 2:
                time.sleep(0.3)
    else:
        lines.append(f"bot info: unavailable \u2014 {esc(_sanitize_error(last_err)[:120])}")
    lines.append("")
    lines.append("<b>Pipeline availability:</b>")
    lines.append(pipeline_availability())
    return "\n".join(lines)


_LIVE_SPORT_RE = {
    3088: ("настольный", "настольн", "пинг", "пинг-понг", "tt", "тт",
           "table tennis", "tabletennis"),
    1:    ("футбол", "football", "фут"),
    2:    ("хоккей", "hockey", "хок"),
    4:    ("теннис", "tennis"),
    29086: ("киберспорт", "esports", "кибер"),
}
_EXPRESS_KEYWORDS = ("экспресс", "экспрес", "собери", "подбери", "предложи",
                     "прогноз", "сделай ставку", "поставь")

def _detect_live_query(text: str):
    """Return (sport_id, hours) if user wants live express, else None."""
    if not text:
        return None
    low = text.lower()
    if not any(k in low for k in _EXPRESS_KEYWORDS):
        return None
    sport_id = None
    for sid, keys in _LIVE_SPORT_RE.items():
        if any(k in low for k in keys):
            sport_id = sid
            break
    if sport_id is None:
        return None
    m = re.search(r"(\d+)\s*(?:час|ч\b|hour|h\b)", low)
    hours = int(m.group(1)) if m else 1
    hours = max(1, min(4, hours))
    return (sport_id, hours)

def _format_live_context(events, hours):
    """Format fetched events as a context block for the system prompt."""
    if not events:
        return ""
    lines = [
        f"АКТУАЛЬНЫЕ ДАННЫЕ (только что из Fonbet, ближайшие {hours} ч):",
        "",
    ]
    for i, e in enumerate(events[:8], 1):
        from datetime import datetime, timedelta, timezone
        ts_msk = datetime.fromtimestamp(e["start_ts"],
                                        tz=timezone(timedelta(hours=3)))
        hhmm = ts_msk.strftime("%H:%M")
        oh = e["odds_home"]
        oa = e["odds_away"]
        league = e.get("league") or ""
        lines.append(
            f"{i}. {hhmm} МСК — {e['home']} vs {e['away']} "
            f"({league})"
        )
        lines.append(f"   П1={oh}, П2={oa}")
    lines.append("")
    lines.append(
        "На основе этих данных собери 2-3 события для экспресса, если "
        "они подходят. Указывай коэффициенты, оценку и риски. Если "
        "данных недостаточно — скажи честно."
    )
    return "\n".join(lines)


_SPORTS_RAG_KEYWORDS = (
    "форма", "статистика", "результат", "последние матчи",
    "xg", "голы", "фаворит", "прогноз",
    "премьер-лига", "ла лига", "серия а", "бундеслига", "лига 1",
    "челси", "арсенал", "ливерпуль", "манчестер",
    "реал", "барселона", "атлетико", "бавария", "боруссия",
)

def _detect_sports_rag(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    return any(kw in low for kw in _SPORTS_RAG_KEYWORDS)

def _format_sports_context(events, hours=72) -> str:
    if not events:
        return ""
    from datetime import datetime, timezone, timedelta
    msk = timezone(timedelta(hours=3))
    top_kw = (
        "Премьер-Лига", "Примера", "Серия А", "Бундеслига", "Лига 1", "Лига Чемпионов",
        "Premier League", "La Liga", "Primera", "Serie A", "Bundesliga",
        "Ligue 1", "Champions League", "Eredivisie", "Primeira Liga",
    )
    top_ev = [e for e in events if any(k in (e.league or "") for k in top_kw)]
    other_ev = [e for e in events if e not in top_ev]
    lines = [f"АКТУАЛЬНЫЕ СПОРТИВНЫЕ ДАННЫЕ (окно {hours}ч):", ""]
    if top_ev:
        lines.append("ТОП-ЛИГИ:")
        for e in top_ev[:25]:
            dt = datetime.fromtimestamp(e.start_ts, tz=msk)
            lines.append(f"  {dt:%d.%m %H:%M} {e.home} vs {e.away} ({e.league})")
        lines.append("")
    if other_ev:
        lines.append(f"БЛИЖАЙШИЕ ({len(other_ev)}):")
        for e in other_ev[:8]:
            dt = datetime.fromtimestamp(e.start_ts, tz=msk)
            lines.append(f"  {dt:%d.%m %H:%M} {e.home} vs {e.away} ({e.league})")
        lines.append("")
    lines.append("На основе этих данных отвечай на вопросы о командах, форме, фаворитах.")
    return "\n".join(lines)


def ai_chat(chat_id, user_text: str) -> str:
    """Free-text AI chat via OmniRoute with universal sports-betting prompt."""
    hist = CHAT_HISTORY.setdefault(chat_id, [])
    messages = []
    system_text = _build_system_prompt(chat_id, CHAT_SYSTEM_PROMPT)
    try:
        detected = _detect_live_query(user_text)
        if detected:
            sport_id, hours = detected
            events = fetch_events_by_sport(sport_id, hours=hours, max_events=8)
            ctx = _format_live_context(events, hours)
            if ctx:
                system_text = (system_text + "\n\n" + ctx).strip()
    except Exception as _e:
        # silent fallback to plain chat on live fetch errors
        pass

    if _detect_sports_rag(user_text):
        try:
            from sports_data.aggregator import fetch_all_events
            sd_events = fetch_all_events(hours=720)
            ctx = _format_sports_context(sd_events, 720)
            if ctx:
                system_text = (system_text + "\n\n" + ctx).strip()
        except Exception as _e:
            print(f"[tg_bot] sports RAG failed: {_sanitize_error(_e)}", file=sys.stderr)

    if system_text:
        messages.append({"role": "system", "content": system_text})
    messages.extend(hist[-CHAT_HISTORY_MAX:])
    messages.append({"role": "user", "content": user_text})
    # Try primary combo, fall back to free combo on failure
    data = None
    for model_name in (OMNI_CHAT_MODEL, OMNI_CHAT_MODEL_FREE):
        payload = {
            "model": model_name,
            "messages": messages,
            "temperature": 0.4,
            "max_tokens": 2000,
        }
        try:
            r = requests.post(
                OMNI_CHAT_URL,
                json=payload,
                headers={"Authorization": f"Bearer {OMNI_KEY}",
                         "Content-Type": "application/json"},
                timeout=120,
            )
            r.raise_for_status()
            data = r.json()
            break
        except Exception as _combo_err:
            print(f"[tg_bot] combo {model_name} failed: {_sanitize_error(_combo_err)}", file=sys.stderr)
    if data is None:
        return "⚠️ AI временно недоступен. Попробуй позже."
    choices = data.get("choices") or []
    content = ""
    if choices:
        content = (choices[0].get("message") or {}).get("content") or ""
    content = content.strip() or "(пустой ответ)"
    hist.append({"role": "user", "content": user_text})
    hist.append({"role": "assistant", "content": content})
    del hist[:-CHAT_HISTORY_MAX]
    return content


def cmd_signals() -> str:
    """Top-5 value-bets of the day with Kelly stakes."""
    results = build_pipeline()
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    msk = _tz(_td(hours=3))

    # Collect all value-bets
    all_vbs = []
    for r in results:
        ev_meta = r["event"]
        ev_label = f"{ev_meta['home']} vs {ev_meta['away']}"
        k_ts = int(ev_meta["kickoff"]) if str(ev_meta.get("kickoff", "")).isdigit() else 0
        kick = _dt.fromtimestamp(k_ts, tz=msk).strftime("%d.%m %H:%M") if k_ts else "?"

        for vb in r["value_bets"]:
            odds = vb.get("odds") or 0
            ev = vb.get("ev") or 0
            kelly = vb.get("kelly") or 0
            if odds <= 1.0 or ev <= 0:
                continue
            all_vbs.append({
                "event": ev_label,
                "outcome": vb["outcome"],
                "odds": odds,
                "bookmaker": vb["bookmaker"],
                "ev": ev,
                "kelly": kelly,
                "league": ev_meta.get("league", ""),
                "kickoff": kick,
                "deal_score": vb.get("deal_score", 0),
            })

    if not all_vbs:
        return "\U0001F4E1 <b>\u0421\u0438\u0433\u043d\u0430\u043b\u043e\u0432 \u043d\u0435\u0442</b>\n\n\u0412 pipeline \u043d\u0435\u0442 value-bets \u0441 EV > 0."

    # Sort by EV desc
    all_vbs.sort(key=lambda x: x["ev"], reverse=True)
    # Dedup: одна ставка на матч (берём лучшую по EV)
    seen_events = set()
    deduped = []
    for vb in all_vbs:
        if vb["event"] in seen_events:
            continue
        seen_events.add(vb["event"])
        deduped.append(vb)
    top = deduped[:5]

    # Forward-test: log every /signals call
    try:
        from scoring.tracker import log_signals
        log_signals(top)
    except Exception as _e:
        print(f"[signals] tracker failed: {_sanitize_error(_e)}", file=sys.stderr)

    # Bank — default 10000, can override via env SIGNALS_BANK
    bank = int(os.environ.get("SIGNALS_BANK", "10000"))
    kelly_fraction = 0.5  # half-Kelly для безопасности

    total_stake = 0
    total_ev_weighted = 0
    lines = [f"\U0001F4E1 <b>\u0421\u0418\u0413\u041d\u0410\u041b\u042b \u0414\u041d\u042f</b> (\u0442\u043e\u043f-{len(top)} value-bets)", ""]
    lines.append(f"\U0001F4B0 \u0411\u0430\u043d\u043a: {bank}\u20bd | Kelly \u00d7 {kelly_fraction}")
    lines.append("")

    for i, vb in enumerate(top, 1):
        stake = round(bank * vb["kelly"] * kelly_fraction, 0)
        total_stake += stake
        total_ev_weighted += stake * vb["ev"]
        lines.append(f"<b>{i}. {vb['event']}</b>")
        lines.append(f"   \u2192 <b>{vb['outcome']}</b> @ {vb['bookmaker']} <b>{vb['odds']}</b>")
        lines.append(f"   EV <b>+{vb['ev']*100:.1f}%</b> | Kelly {vb['kelly']*100:.2f}% | \u0441\u0442\u0430\u0432\u043a\u0430 <b>{int(stake)}\u20bd</b>")
        lines.append(f"   {vb['kickoff']} | {vb['league'][:50]}")
        lines.append("")

    # Total stats
    if total_stake > 0:
        risk_pct = total_stake / bank * 100
        expected_profit = total_ev_weighted
        lines.append(f"\U0001F4CA <b>\u0418\u0442\u043e\u0433\u043e:</b>")
        lines.append(f"\u2022 \u0421\u0443\u043c\u043c\u0430 \u0441\u0442\u0430\u0432\u043e\u043a: <b>{int(total_stake)}\u20bd</b> ({risk_pct:.1f}% \u0431\u0430\u043d\u043a\u0430)")
        lines.append(f"\u2022 \u041c\u0430\u0442. \u043e\u0436\u0438\u0434\u0430\u043d\u0438\u0435: <b>+{int(expected_profit)}\u20bd</b> \u043d\u0430 \u0434\u0438\u0441\u0442\u0430\u043d\u0446\u0438\u0438")
        lines.append("")
        lines.append("\u26a0\ufe0f \u0421\u0442\u0430\u0432\u044c\u0442\u0435 \u0442\u043e\u043b\u044c\u043a\u043e \u0441\u0432\u043e\u0431\u043e\u0434\u043d\u044b\u0435 \u0441\u0440\u0435\u0434\u0441\u0442\u0432\u0430. \u0414\u0438\u0441\u043f\u0435\u0440\u0441\u0438\u044f \u0432\u044b\u0441\u043e\u043a\u0430\u044f \u2014 5 \u0441\u0442\u0430\u0432\u043e\u043a \u043c\u043e\u0433\u0443\u0442 \u0432\u0441\u0435 \u043f\u0440\u043e\u0438\u0433\u0440\u0430\u0442\u044c \u043f\u043e\u0434\u0440\u044f\u0434.")
        lines.append("\u2705 \u0422\u043e\u043b\u044c\u043a\u043e value-bets (EV > 0 \u043f\u043e consensus \u0424\u043e\u043d\u0431\u0435\u0442 + Pinnacle).")
    return "\n".join(lines)


def cmd_backtest() -> str:
    """Forward-test stats + ROI from resolved results."""
    try:
        from scoring.tracker import stats_summary, resolved_stats
        from scoring.resolver import resolve_all
    except ImportError as e:
        return f"\u26a0\ufe0f imports failed: {e}"

    # Auto-resolve before showing
    try:
        resolve_all()
    except Exception as _e:
        print(f"[backtest] resolve failed: {_sanitize_error(_e)}", file=sys.stderr)

    stats = stats_summary()
    total = stats.get("total", 0)
    if total == 0:
        return "\U0001F4CA <b>Forward-Test</b>\n\n\u041f\u043e\u043a\u0430 \u043d\u0435\u0442 \u0437\u0430\u043f\u0438\u0441\u0430\u043d\u043d\u044b\u0445 \u0441\u0438\u0433\u043d\u0430\u043b\u043e\u0432. \u0417\u0430\u043f\u0443\u0441\u0442\u0438 /signals."

    try:
        rs = resolved_stats()
    except Exception as _e:
        rs = {"resolved": 0, "pending": 0, "won": 0, "lost": 0,
              "winrate": 0, "roi": 0, "profit": 0, "staked": 0}

    lines = [f"\U0001F4CA <b>Forward-Test</b> \u2014 {total} \u0441\u0438\u0433\u043d\u0430\u043b\u043e\u0432", ""]
    lines.append(f"\u2022 \u0421\u0440\u0435\u0434\u043d\u0438\u0439 EV: <b>+{stats['avg_ev']*100:.1f}%</b>")
    lines.append("")
    lines.append("\U0001F3AF <b>\u0420\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442\u044b:</b>")
    lines.append(f"\u2022 \u0417\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u043e: {rs['resolved']}")
    lines.append(f"\u2022 \u0412 \u043e\u0436\u0438\u0434\u0430\u043d\u0438\u0438: {rs['pending']}")

    if rs["resolved"] > 0:
        lines.append(f"\u2022 \u0412\u044b\u0438\u0433\u0440\u0430\u043b\u043e: {rs['won']} / \u041f\u0440\u043e\u0438\u0433\u0440\u0430\u043b\u043e: {rs['lost']}")
        lines.append(f"\u2022 Winrate: <b>{rs['winrate']}%</b>")
        lines.append(f"\u2022 ROI: <b>{rs['roi']:+.2f}%</b>")
        lines.append(f"\u2022 \u041f\u0440\u043e\u0444\u0438\u0442: <b>{rs['profit']:+.0f}\u20bd</b> \u043d\u0430 {rs['staked']:.0f}\u20bd")
    else:
        lines.append("")
        lines.append("\u23f3 \u041d\u0435\u0442 \u0437\u0430\u0432\u0435\u0440\u0448\u0451\u043d\u043d\u044b\u0445 \u043c\u0430\u0442\u0447\u0435\u0439. \u041f\u043e\u0434\u043e\u0436\u0434\u0438\u0442\u0435 2-4 \u043d\u0435\u0434\u0435\u043b\u0438.")

    return "\n".join(lines)


def cmd_modelstats(chat_id: int = 0) -> str:
    if TG_ADMIN_IDS and int(chat_id) not in TG_ADMIN_IDS:
        return "⛔ Admin only."
    try:
        import importlib.util
        cal_path = Path(__file__).parent / "scripts" / "express_calibration.py"
        spec = importlib.util.spec_from_file_location("express_calibration", cal_path)
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        rep = mod.compute_report()
        return "<b>📊 Model calibration (express legs)</b>\n\n" + esc(mod.format_report(rep))
    except Exception as e:
        return "⚠️ modelstats error: " + esc(str(e)[:300])


def cmd_stats(chat_id) -> str:
    """Won/lost/ROI over the last 7 days from data/backtest/results/*.json."""
    rdir = Path("data/backtest/results")
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    resolved_list = []
    if rdir.exists():
        for f in rdir.glob("*.json"):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                dt = None
                kickoff = rec.get("kickoff")
                if kickoff:
                    try:
                        dt = datetime.fromisoformat(kickoff)
                    except ValueError:
                        try:
                            parsed = datetime.strptime(kickoff, "%d.%m %H:%M")
                            now_utc = datetime.now(timezone.utc)
                            dt = parsed.replace(year=now_utc.year, tzinfo=timezone.utc)
                            if dt > now_utc:
                                dt = dt.replace(year=now_utc.year - 1)
                        except ValueError:
                            dt = None
                if dt is None:
                    ra = rec.get("_resolved_at", "")
                    if ra:
                        try:
                            dt = datetime.fromisoformat(ra)
                        except ValueError:
                            dt = None
                if dt is not None:
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if dt < cutoff:
                        continue
                resolved_list.append(rec)
            except Exception:
                continue

    if not resolved_list:
        lines = ["📊 <b>Stats (7d)</b>", "", "Нет результатов по ставкам за последние 7 дней."]
        if TG_ADMIN_IDS and chat_id in TG_ADMIN_IDS and _TRACKING_CONN is not None and _tracking is not None:
            m = _tracking.compute_metrics(_TRACKING_CONN)
            rate = lambda x: "n/a" if x is None else f"{x*100:.1f}%"
            lines += ["", "<b>Marketing (7d)</b>", f"Unique starts: {m['unique_starts']}", f"Activated: {m['activated_users']} ({rate(m['activation_rate'])})", f"Retained 7d: {m['retained_7d']} ({rate(m['retention_7d_rate'])})", f"Referral starts: {m['referral_starts']} / activated: {m['referral_activated_users']}"]
        return "\n".join(lines)

    won = sum(1 for r in resolved_list if r.get("_won"))
    lost = len(resolved_list) - won
    bank = 10000
    kelly_frac = 0.5
    profit = 0.0
    staked = 0.0
    for r in resolved_list:
        odds = r.get("odds") or 0
        kelly = r.get("kelly") or 0
        stake = bank * kelly * kelly_frac
        staked += stake
        if r.get("_won"):
            profit += stake * (odds - 1)
        else:
            profit -= stake

    roi = (profit / staked * 100) if staked > 0 else 0.0
    winrate = (won / len(resolved_list) * 100) if resolved_list else 0.0

    lines = [
        f"📊 <b>Stats (7d)</b> — {len(resolved_list)} resolved",
        "",
        f"• Выиграло: {won} / Проиграло: {lost}",
        f"• Winrate: <b>{winrate:.1f}%</b>",
        f"• ROI: <b>{roi:+.2f}%</b>",
        f"• Профит: <b>{profit:+.0f}₽</b> на {staked:.0f}₽",
    ]
    if TG_ADMIN_IDS and chat_id in TG_ADMIN_IDS and _TRACKING_CONN is not None and _tracking is not None:
        m = _tracking.compute_metrics(_TRACKING_CONN)
        rate = lambda x: "n/a" if x is None else f"{x*100:.1f}%"
        lines += ["", "<b>Marketing (7d)</b>", f"Unique starts: {m['unique_starts']}", f"Activated: {m['activated_users']} ({rate(m['activation_rate'])})", f"Retained 7d: {m['retained_7d']} ({rate(m['retention_7d_rate'])})", f"Referral starts: {m['referral_starts']} / activated: {m['referral_activated_users']}"]
    return "\n".join(lines)


def cmd_bonuses(chat_id) -> str:
    """List active bonuses from data/bonuses.json."""
    try:
        from scoring.bonus_tracker import list_active
        items = list_active()
    except Exception as e:
        return f"\U0001F381 <b>Bonuses</b>\n\n\u041e\u0448\u0438\u0431\u043a\u0430: {e}"
    if not items:
        return "\U0001F381 <b>Bonuses</b>\n\n\u041d\u0435\u0442 \u0430\u043a\u0442\u0438\u0432\u043d\u044b\u0445 \u0431\u043e\u043d\u0443\u0441\u043e\u0432."
    lines = [f"\U0001F381 <b>Bonuses</b> \u2014 {len(items)} \u0430\u043a\u0442\u0438\u0432\u043d\u044b\u0445", ""]
    for b in items:
        lines.append(f"\u2022 <b>{b.bookmaker}</b>: {b.amount}\u20bd ({b.type})")
        lines.append(f"  \u043a\u044d\u0444 {b.min_odds}\u2013{b.max_odds}, \u0434\u043e {b.expiry}")
    return "\n".join(lines)


# --- Simple odds x stake calculator (button + /calc) ---
_CALC_PENDING: dict = {}
_CALC_PENDING_TTL: float = 300.0


def _calc_set_pending(chat_id, now=None) -> None:
    _CALC_PENDING[chat_id] = time.monotonic() if now is None else now


def _calc_clear_pending(chat_id) -> None:
    _CALC_PENDING.pop(chat_id, None)


def _calc_is_pending(chat_id, now=None) -> bool:
    ts = _CALC_PENDING.get(chat_id)
    if ts is None:
        return False
    cur = time.monotonic() if now is None else now
    if cur - ts > _CALC_PENDING_TTL:
        _CALC_PENDING.pop(chat_id, None)
        return False
    return True


def _calc_has_args(text: str) -> bool:
    raw = (text or "").strip()
    if not raw.startswith("/"):
        return bool(raw)
    parts = raw.split(maxsplit=1)
    return len(parts) > 1 and bool(parts[1].strip())


def _fmt_calc_number(value: float) -> str:
    if abs(value - round(value)) < 0.005:
        return f"{value:.0f}"
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _calc_compute(chat_id, raw_text: str) -> tuple[str, bool]:
    """Return (reply_html, is_result). Handles prompt, errors and result."""
    from scoring.calculator import CalculatorError, calc_payout, parse_calc_input
    text = (raw_text or "").strip()
    if not text or (text.startswith("/") and not _calc_has_args(text)):
        return _t(chat_id, "calc_prompt"), False
    try:
        odds, stake = parse_calc_input(text)
        res = calc_payout(odds, stake)
    except CalculatorError as exc:
        key = {
            "odds": "calc_err_odds",
            "stake": "calc_err_stake",
        }.get(exc.code, "calc_err_format")
        return _t(chat_id, key), False
    return _t(
        chat_id,
        "calc_result",
        odds=_fmt_calc_number(res.odds),
        stake=_fmt_calc_number(res.stake),
        total=_fmt_calc_number(res.total),
        profit=_fmt_calc_number(res.profit),
    ), True


def cmd_calc(text: str, chat_id=None) -> str:
    """Simple payout calculator: odds * stake = total. Usage: /calc <odds> <stake>."""
    cid = _LAST_CHAT_ID if chat_id is None else chat_id
    return _calc_compute(cid, text)[0]


def cmd_lay(text: str) -> str:
    """Matched betting calculator. Usage: /lay <freebet> <back> <lay> [comm]"""
    try:
        from scoring.matched_betting import calc_lay
    except Exception as e:
        return f"\U0001F4B0 <b>Lay calc</b>\n\n\u041e\u0448\u0438\u0431\u043a\u0430: {e}"
    parts = (text or "").split()
    args = [x for x in parts[1:] if x]
    if len(args) < 3:
        return ("\U0001F4B0 <b>Lay calc</b>\n\n"
                "\u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: /lay &lt;freebet&gt; &lt;back_odds&gt; &lt;lay_odds&gt; [commission]\n"
                "\u041f\u0440\u0438\u043c\u0435\u0440: /lay 10000 2.0 2.05")
    try:
        free_bet = float(args[0]); back = float(args[1]); lay = float(args[2])
        comm = float(args[3]) if len(args) > 3 else 0.02
    except ValueError:
        return "\U0001F4B0 <b>Lay calc</b>\n\n\u041e\u0448\u0438\u0431\u043a\u0430: \u0430\u0440\u0433\u0443\u043c\u0435\u043d\u0442\u044b \u0434\u043e\u043b\u0436\u043d\u044b \u0431\u044b\u0442\u044c \u0447\u0438\u0441\u043b\u0430\u043c\u0438."
    try:
        r = calc_lay(free_bet, back, lay, comm)
    except Exception as e:
        return f"\U0001F4B0 <b>Lay calc</b>\n\n\u041e\u0448\u0438\u0431\u043a\u0430 \u0440\u0430\u0441\u0447\u0451\u0442\u0430: {e}"
    return "\n".join([
        f"\U0001F4B0 <b>Lay calc</b> (freebet={free_bet:.0f}\u20bd, back={back}, lay={lay}, comm={comm})",
        "",
        f"\u2022 Lay stake: <b>{r.lay_stake:.2f}\u20bd</b>",
        f"\u2022 Liability: <b>{r.liability:.2f}\u20bd</b>",
        f"\u2022 \u0415\u0441\u043b\u0438 back \u0432\u044b\u0438\u0433\u0440\u0430\u0435\u0442: <b>{r.profit_if_back:+.2f}\u20bd</b>",
        f"\u2022 \u0415\u0441\u043b\u0438 lay \u0432\u044b\u0438\u0433\u0440\u0430\u0435\u0442: <b>{r.profit_if_lay:+.2f}\u20bd</b>",
        f"\u2022 <b>\u0413\u0430\u0440\u0430\u043d\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u043d\u044b\u0439 \u043f\u0440\u043e\u0444\u0438\u0442: {r.guaranteed:+.2f}\u20bd</b>",
    ])


def cmd_bookmakers(chat_id) -> str:
    """Show recommended and risky bookmakers."""
    try:
        from scoring.bookmaker_monitor import load, list_recommended, list_risky
        reg = load(); rec = list_recommended(); risky = list_risky()
    except Exception as e:
        return f"\U0001F6E1\uFE0F <b>Bookmakers</b>\n\n\u041e\u0448\u0438\u0431\u043a\u0430: {e}"
    lines = [f"\U0001F6E1\uFE0F <b>Bookmakers</b> \u2014 \u0432\u0441\u0435\u0433\u043e {len(reg)}", ""]
    lines.append("<b>\u0420\u0435\u043a\u043e\u043c\u0435\u043d\u0434\u0443\u0435\u043c\u044b\u0435 (\u226570):</b>")
    for name, sc in rec[:10]:
        lines.append(f"  \u2022 {name} \u2014 <b>{sc}</b>")
    lines.append("")
    lines.append("<b>\u0420\u0438\u0441\u043a\u043e\u0432\u0430\u043d\u043d\u044b\u0435 (&lt;50):</b>")
    for name, sc in risky[:10]:
        lines.append(f"  \u2022 {name} \u2014 <b>{sc}</b>")
    return "\n".join(lines)


def cmd_plan(text: str) -> str:
    """One-tap matched betting. /plan <bookmaker> | /plan_go <bk> <idx> <lay>"""
    try:
        from scoring.bonus_tracker import list_active
        from scoring.plan_builder import list_candidates, format_candidates
    except Exception as e:
        return f"\U0001F4CB <b>Plan</b>\n\n\u041e\u0448\u0438\u0431\u043a\u0430: {e}"
    args = (text or "").split()[1:]
    items = list_active()
    if not args:
        if not items:
            return "\U0001F4CB <b>Plan</b>\n\n\u041d\u0435\u0442 \u0430\u043a\u0442\u0438\u0432\u043d\u044b\u0445 \u0431\u043e\u043d\u0443\u0441\u043e\u0432."
        lines = ["\U0001F4CB <b>Plan</b> \u2014 \u0432\u044b\u0431\u0435\u0440\u0438 \u0431\u043e\u043d\u0443\u0441:", ""]
        for b in items:
            lines.append(f"  /plan {b.bookmaker} \u2014 {b.amount}\u20bd, \u043a\u044d\u0444 {b.min_odds}\u2013{b.max_odds}")
        return "\n".join(lines)
    bonus = next((b for b in items if b.bookmaker == args[0]), None)
    if bonus is None:
        return f"\U0001F4CB \u0411\u043e\u043d\u0443\u0441 <b>{args[0]}</b> \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d."
    return format_candidates(bonus, list_candidates(bonus))


def cmd_plan_go(text: str) -> str:
    """Final plan: /plan_go <bonus> <idx> <lay_odds>"""
    try:
        from scoring.bonus_tracker import list_active
        from scoring.plan_builder import list_candidates, build_plan, format_plan
    except Exception as e:
        return f"\U0001F4CB <b>Plan</b>\n\n\u041e\u0448\u0438\u0431\u043a\u0430: {e}"
    parts = (text or "").split()[1:]
    if len(parts) < 3:
        return "\U0001F4CB \u0418\u0441\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u043d\u0438\u0435: /plan_go &lt;bonus&gt; &lt;N&gt; &lt;lay_odds&gt;"
    try:
        idx = int(parts[1]); lay = float(parts[2])
    except ValueError:
        return "\U0001F4CB \u041e\u0448\u0438\u0431\u043a\u0430: N \u0438 lay_odds \u0434\u043e\u043b\u0436\u043d\u044b \u0431\u044b\u0442\u044c \u0447\u0438\u0441\u043b\u0430\u043c\u0438."
    items = list_active()
    bonus = next((b for b in items if b.bookmaker == parts[0]), None)
    if bonus is None:
        return f"\U0001F4CB \u0411\u043e\u043d\u0443\u0441 <b>{parts[0]}</b> \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d."
    cands = list_candidates(bonus)
    if idx < 1 or idx > len(cands):
        return f"\U0001F4CB N \u0432\u043d\u0435 \u0434\u0438\u0430\u043f\u0430\u0437\u043e\u043d\u0430 1..{len(cands)}"
    return format_plan(build_plan(bonus, cands[idx - 1], lay_odds=lay))


def dispatch(command: str) -> str:
    raw = (command or "").strip()
    _base_cmd = raw.split()[0].split("@")[0].lower() if raw else ""
    _reject = _premium_gate(_base_cmd, _LAST_CHAT_ID)
    if _reject:
        return _reject
    if _base_cmd in ("/start", "/help"):
        return WELCOME_TEXT
    if _base_cmd == "/value":
        text, kb = cmd_value()
        send_message(_LAST_CHAT_ID, text, reply_markup=kb)
        return ""
    if _base_cmd == "/signals":
        return cmd_signals()
    if _base_cmd == "/backtest":
        return cmd_backtest()
    if _base_cmd == "/express":
        text = cmd_express(_LAST_CHAT_ID)
        send_message(_LAST_CHAT_ID, text, reply_markup=_express_keyboard())
        return ""
    if _base_cmd == "/report":
        return cmd_report()
    if _base_cmd == "/arb":
        return cmd_arb(raw.split()[1:])
    if _base_cmd == "/status":
        return cmd_status()
    if _base_cmd == "/stats":
        return cmd_stats(_LAST_CHAT_ID)
    if _base_cmd == "/modelstats":
        return cmd_modelstats(_LAST_CHAT_ID)
    if _base_cmd == "/bonuses":
        return cmd_bonuses(_LAST_CHAT_ID)
    if _base_cmd == "/subscribe":
        return cmd_subscribe(_LAST_CHAT_ID)
    if _base_cmd == "/lay":
        return cmd_lay(raw)
    if _base_cmd == "/calc":
        return cmd_calc(raw, chat_id=_LAST_CHAT_ID)
    if _base_cmd == "/bookmakers":
        return cmd_bookmakers(_LAST_CHAT_ID)
    if _base_cmd == "/plan":
        return cmd_plan(raw)
    if _base_cmd == "/plan_go":
        return cmd_plan_go(raw)
    if _base_cmd == "/live":
        # argv was stored in _LAST_LIVE_ARGV by handle()/_handle_callback();
        # empty list -> cmd_live falls back to defaults (tt, 1h)
        return cmd_live(_LAST_LIVE_ARGV, chat_id=_LAST_CHAT_ID)
    if _base_cmd == "/totals":
        return cmd_totals(_LAST_TOTALS_ARGV, chat_id=_LAST_CHAT_ID)
    if _base_cmd == "/mma":
        text, kb = cmd_mma_menu()
        send_message(_LAST_CHAT_ID, text, reply_markup=kb)
        return ""
    return "Unknown command. Use /help to see available commands."


def _handle_callback(cb):
    """Process inline keyboard callback_query."""
    cb_id = cb.get("id")
    data = (cb.get("data") or "").strip()
    msg = cb.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    # Always ack to stop the spinner on the client
    try:
        # 5s — Telegram требует ack <=15s, иначе 400 query is too old
        tg_post("answerCallbackQuery", {"callback_query_id": cb_id}, timeout=5)
    except Exception as e:
        logging.debug("answerCallbackQuery: %s", e)
    if chat_id is None or not data:
        return
    if data != "calc":
        _calc_clear_pending(chat_id)
    # Access policy (same as handle): admin-only ops gated; public otherwise
    _cmd = data.split()[0].split("@")[0].lower() if data else ""
    admin_only = {"/refresh", "/prompt", "/mktstats", "/daily"}
    if _cmd in admin_only and TG_ADMIN_IDS and chat_id not in TG_ADMIN_IDS:
        try:
            send_message(chat_id, _t(chat_id, "wl_reject", id=chat_id))
        except Exception:
            pass
        return
    # Premium gate
    premium_reject = _premium_gate(_cmd, chat_id)
    if premium_reject:
        send_message(chat_id, premium_reject, parse_mode="HTML")
        return
    if not _rate_check_and_warn(chat_id):
        return
    global _LAST_LIVE_ARGV, _LAST_TOTALS_ARGV, _LAST_CHAT_ID
    _LAST_CHAT_ID = chat_id
    _track_callback(chat_id, data)

    if data == "bonuses":
        send_message(chat_id, cmd_bonuses(chat_id), reply_markup=get_main_keyboard(chat_id))
        return
    if data == "lay_help":
        send_message(chat_id, cmd_lay("/lay"),
                     reply_markup=get_main_keyboard(chat_id))
        return
    if data == "bookmakers":
        send_message(chat_id, cmd_bookmakers(chat_id),
                     reply_markup=get_main_keyboard(chat_id))
        return
    if data == "plan_help":
        send_message(chat_id, cmd_plan("/plan"),
                     reply_markup=get_main_keyboard(chat_id))
        return
    if data == "calc":
        _calc_set_pending(chat_id)
        send_message(chat_id, _t(chat_id, "calc_prompt"),
                     reply_markup=get_main_keyboard(chat_id))
        return

    # ---- Live submenu ----
    if data == "back:main":
        send_message(chat_id,
            _t(chat_id, "welcome_title") or "\u0413\u043b\u0430\u0432\u043d\u043e\u0435 \u043c\u0435\u043d\u044e",
            reply_markup=get_main_keyboard(chat_id))
        return
    if data == "back:sports":
        from live_menu import sport_keyboard
        send_message(chat_id,
            "\U0001F534 <b>Live \u2014 \u0432\u044b\u0431\u0435\u0440\u0438 \u0441\u043f\u043e\u0440\u0442</b>",
            reply_markup=sport_keyboard())
        return
    if data == "live_sport:root":
        from live_menu import sport_keyboard
        send_message(chat_id,
            "\U0001F534 <b>Live \u2014 \u0432\u044b\u0431\u0435\u0440\u0438 \u0441\u043f\u043e\u0440\u0442</b>",
            reply_markup=sport_keyboard())
        return
    if data.startswith("live_sport:"):
        sport = data.split(":", 1)[1]
        from live_menu import time_keyboard
        sport_names = {
            "tt": "\U0001F3D3 TT",
            "football": "\u26bd \u0424\u0443\u0442\u0431\u043e\u043b",
            "hockey": "\U0001F3D2 \u0425\u043e\u043a\u043a\u0435\u0439",
            "tennis": "\U0001F3BE \u0422\u0435\u043d\u043d\u0438\u0441",
            "basketball": "\U0001F3C0 \u0411\u0430\u0441\u043a\u0435\u0442",
            "volleyball": "\U0001F3D0 \u0412\u043e\u043b\u0435\u0439",
            "all": "\U0001F30D \u0412\u0441\u0435 \u0441\u043f\u043e\u0440\u0442\u044b",
        }
        label = sport_names.get(sport, sport)
        send_message(chat_id,
            f"{label} \u2014 \u0432\u044b\u0431\u0435\u0440\u0438 \u043e\u043a\u043d\u043e:",
            reply_markup=time_keyboard(sport))
        return
    if data.startswith("live_run:"):
        try:
            _, sport, hours_s = data.split(":")
            hours = int(hours_s)
        except Exception:
            return
        from live_menu import fetch_matches, format_matches, result_keyboard
        events = fetch_matches(sport, hours)
        text = format_matches(events, sport, hours)
        send_message(chat_id, text,
                     reply_markup=result_keyboard(sport, hours))
        return
    if data.startswith("live_express:"):
        try:
            _, sport, hours_s = data.split(":")
            hours = int(hours_s)
        except Exception:
            return
        from live_menu import express_choice_keyboard
        send_message(chat_id,
            "\u26a1 <b>\u0412\u044b\u0431\u0435\u0440\u0438 \u0442\u0438\u043f \u044d\u043a\u0441\u043f\u0440\u0435\u0441\u0441\u0430</b>",
            reply_markup=express_choice_keyboard(sport, hours))
        return
    if data.startswith(("live_express_win:", "live_express_total:")):
        try:
            prefix, sport, hours_s = data.split(":")
            hours = int(hours_s)
        except Exception:
            return
        market = "total" if prefix == "live_express_total" else "win"
        from live_menu import fetch_matches, fetch_totals_matches, build_express
        events = fetch_totals_matches(sport, hours) if market == "total" else fetch_matches(sport, hours)
        built = build_express(events, sport, hours, market=market)
        ticket_legs = []
        total_odds = 0.0
        if isinstance(built, tuple):
            reply, ticket_legs, total_odds = built
        else:
            reply = built
        if isinstance(ticket_legs, list):
            for leg in ticket_legs:
                _enrich_leg_evidence(leg)
        if not reply:
            if market == "total":
                reply = "\u26a0\ufe0f \u041d\u0435\u0434\u043e\u0441\u0442\u0430\u0442\u043e\u0447\u043d\u043e \u043c\u0430\u0442\u0447\u0435\u0439 \u0441 \u0442\u043e\u0442\u0430\u043b\u0430\u043c\u0438 \u0434\u043b\u044f \u044d\u043a\u0441\u043f\u0440\u0435\u0441\u0441\u0430."
            else:
                reply = "\u26a0\ufe0f \u041d\u0435\u0434\u043e\u0441\u0442\u0430\u0442\u043e\u0447\u043d\u043e \u043c\u0430\u0442\u0447\u0435\u0439 \u0441 \u043a\u044d\u0444\u0430\u043c\u0438 \u0434\u043b\u044f \u044d\u043a\u0441\u043f\u0440\u0435\u0441\u0441\u0430."
        else:
            try:
                if ticket_legs:
                    _save_express_ticket(chat_id, ticket_legs, total_odds)
            except Exception as _e:
                print(f"[express_ticket] save failed: {_sanitize_error(_e)}", file=sys.stderr)
        try:
            _save_last_express(chat_id, reply, ticket_legs if isinstance(ticket_legs, list) else None, total_odds)
        except Exception:
            pass
        send_message(chat_id, reply, reply_markup=_express_keyboard())
        return

    if data == "justify_last":
        payload = _load_last_express(chat_id)
        if not payload:
            send_message(chat_id, "Нет сохранённого экспресса для обоснования. Сначала собери /express.")
            return
        legs = payload.get("legs") or []
        lines = ["📝 <b>Обоснование экспресса</b>", ""]
        if legs:
            for i, leg in enumerate(legs, 1):
                lines.append(f"{i}. <b>{esc(str(leg.get('event','?')))}</b> — {esc(str(leg.get('outcome','?')))} @ {esc(str(leg.get('odds','?')))}")
                evd = leg.get("evidence")
                _append_evidence_lines(lines, evd, prefix="   ")
                if leg.get("reason"):
                    lines.append(f"   📝 {esc(str(leg.get('reason')))}")
                if not (isinstance(evd, dict) and evd.get("available")):
                    lines.append("   Статистика/составы: данных нет — нужна ручная проверка перед ставкой.")
                lines.append("")
        else:
            lines.append("Детали плеч не сохранены (старый формат). Ниже исходный текст:")
            lines.append("")
            lines.append(esc(str(payload.get("text",""))[:3000]))
        lines.append("⚠️ Публикация в каналы — только после явного подтверждения. Автопубликацию не выполняю.")
        send_message(chat_id, "\n".join(lines), reply_markup=get_main_keyboard(chat_id))
        return

    # ---- Totals submenu ----
    if data == "totals_sport:root":
        from live_menu import totals_sport_keyboard
        send_message(chat_id,
            "\U0001F3AF <b>\u0422\u043e\u0442\u0430\u043b\u044b \u2014 \u0432\u044b\u0431\u0435\u0440\u0438 \u0441\u043f\u043e\u0440\u0442</b>",
            reply_markup=totals_sport_keyboard())
        return
    if data.startswith("totals_sport:"):
        sport = data.split(":", 1)[1]
        from live_menu import totals_time_keyboard
        sport_names = {
            "tt": "\U0001F3D3 TT",
            "football": "\u26bd \u0424\u0443\u0442\u0431\u043e\u043b",
            "hockey": "\U0001F3D2 \u0425\u043e\u043a\u043a\u0435\u0439",
            "tennis": "\U0001F3BE \u0422\u0435\u043d\u043d\u0438\u0441",
            "basketball": "\U0001F3C0 \u0411\u0430\u0441\u043a\u0435\u0442",
            "volleyball": "\U0001F3D0 \u0412\u043e\u043b\u0435\u0439",
            "all": "\U0001F30D \u0412\u0441\u0435 \u0441\u043f\u043e\u0440\u0442\u044b",
        }
        label = sport_names.get(sport, sport)
        send_message(chat_id,
            f"\U0001F3AF {label} \u2014 \u0432\u044b\u0431\u0435\u0440\u0438 \u043e\u043a\u043d\u043e:",
            reply_markup=totals_time_keyboard(sport))
        return
    if data.startswith("totals_run:"):
        try:
            _, sport, hours_s = data.split(":")
            hours = int(hours_s)
        except Exception:
            return
        from live_menu import fetch_totals_matches, format_totals_matches, totals_result_keyboard
        events = fetch_totals_matches(sport, hours)
        text = format_totals_matches(events, sport, hours)
        send_message(chat_id, text,
                     reply_markup=totals_result_keyboard(sport, hours))
        return

    # ---- MMA submenu ----
    if data == "mma_menu":
        text, kb = cmd_mma_menu()
        send_message(chat_id, text, reply_markup=kb)
        return
    if data.startswith("mma_tournament:"):
        try:
            _, idx_s = data.split(":", 1)
            idx = int(idx_s)
        except Exception:
            return
        text, kb = cmd_mma_tournament(idx)
        send_message(chat_id, text, reply_markup=kb)
        return

    if data == "/lang":
        _set_lang(chat_id, None)
        send_message(chat_id,
            _t(chat_id, "lang_switched"),
            reply_markup=get_main_keyboard(chat_id))
        return
    if data.startswith("/value_match"):
        try:
            parts = data.split()
            idx = int(parts[1])
            reply = cmd_value_match(idx)
        except Exception as e:
            reply = "\u26A0\ufe0f error: " + esc(str(e))[:400]
        send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))
        return

    command = data.split()[0].split("@")[0].lower()
    if command == "/value":
        text, kb = cmd_value()
        send_message(_LAST_CHAT_ID, text, reply_markup=kb)
        return ""
    if command == "/express":
        try:
            dispatch(command)
        except Exception as e:
            send_message(chat_id, "\u26A0\ufe0f error: " + esc(str(e))[:400])
        return
    if command == "/arb" or command.startswith("/arb "):
        reply = cmd_arb(data.split()[1:])
        send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))
        return
    if command == "/signals":
        reply = cmd_signals()
        send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))
        return
    if command == "/backtest":
        reply = cmd_backtest()
        send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))
        return
    if command == "/live":
        _LAST_LIVE_ARGV = data.split()[1:]
    if command == "/totals":
        _LAST_TOTALS_ARGV = data.split()[1:]
    try:
        reply = dispatch(data)
    except Exception as e:
        reply = "\u26A0\ufe0f error: " + esc(str(e))[:400]
    send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))


# ---------------------------------------------------------------------------
# 5. Main loop
# ---------------------------------------------------------------------------
def handle(update):
    pq = update.get("pre_checkout_query")
    if pq:
        return _handle_pre_checkout(pq)
    cb = update.get("callback_query")
    if cb:
        return _handle_callback(cb)
    message = update.get("message") or {}
    if message.get("successful_payment"):
        return _handle_successful_payment(message)
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    # /whoami always allowed — lets new users find their chat_id
    text_raw = (message.get("text") or "").strip()
    cmd = text_raw.split()[0].split("@")[0].lower() if text_raw else ""
    if cmd == "/whoami":
        send_message(chat_id, _t(chat_id, "whoami_hint", id=chat_id))
        return
    # Access policy:
    # - admin-only: ops/debug commands
    # - public: everything else (premium gate still applies to premium commands)
    admin_only = {"/refresh", "/prompt", "/mktstats"}  # /daily opened (free mode)
    if cmd in admin_only:
        if TG_ADMIN_IDS and chat_id not in TG_ADMIN_IDS:
            send_message(chat_id, _t(chat_id, "wl_reject", id=chat_id))
            return
    # non-admin users are allowed past this point; premium/rate limits apply below
    if not _rate_check_and_warn(chat_id):
        return
    text = text_raw
    voice_file_id = _extract_voice_file_id(message) if not text else None
    if not text and not voice_file_id:
        return
    if voice_file_id and not text:
        try:
            audio_bytes, filename = _tg_download_file(voice_file_id)
            text = transcribe_audio(audio_bytes, filename)
        except Exception as e:
            err = esc(_sanitize_error(e))[:300]
            if "empty transcription" in str(e).lower():
                send_message(chat_id,
                             "\u26a0\ufe0f Не удалось распознать речь в голосовом сообщении. "
                             "Попробуйте записать чуть дольше/чётче.")
            else:
                send_message(chat_id,
                             "\u26a0\ufe0f Не удалось распознать голосовое сообщение. "
                             "Попробуйте ещё раз или отправьте текстом.\n"
                             f"<code>{err}</code>")
            return
        text = (text or "").strip()
        if not text:
            send_message(chat_id, "\u26a0\ufe0f Голосовое сообщение распознано пустым.")
            return
        # Optional: show recognized text? keep it compact and safe.
        # send_message(chat_id, "🎤 " + esc(text[:1000]))
    command = text.split()[0].split("@")[0].lower()
    if text.startswith("/"):
        _calc_clear_pending(chat_id)
    # --- AI chat extensions ---
    if command == "/daily":
        send_message(chat_id, "\U0001F4CA \u0421\u043e\u0431\u0438\u0440\u0430\u044e \u043e\u0442\u0447\u0451\u0442...")
        try:
            text, kb = cmd_value()
            send_message(chat_id, text, reply_markup=kb)
        except Exception as e:
            send_message(chat_id, "\u26A0\uFE0F error: " + esc(str(e))[:300])
        return
    if command == "/reset":
        CHAT_HISTORY.pop(chat_id, None)
        send_message(chat_id, _t(chat_id, "reset_ok"))
        return
    if command == "/lang":
        argv = text.split()[1:]
        new_lang = _set_lang(chat_id, argv[0] if argv else None)
        send_message(chat_id,
            _t(chat_id, "lang_switched"),
            reply_markup=get_main_keyboard(chat_id))
        return
    if command == "/prompt":
        body = CHAT_SYSTEM_PROMPT[:4000] if CHAT_SYSTEM_PROMPT else "\u041f\u0440\u043e\u043c\u043f\u0442 \u043d\u0435 \u0437\u0430\u0433\u0440\u0443\u0436\u0435\u043d."
        send_message(chat_id, body)
        return
    if command == "/refresh":
        from bookmakers.manual_refresh import refresh_manual_from_fonbet
        res = refresh_manual_from_fonbet()
        send_message(chat_id, f"Refresh summary: {res}")
        return
    if command == "/start":
        _track_start(chat_id, text, message)
        send_message(chat_id,
            get_welcome_text(chat_id),
            reply_markup=get_main_keyboard(chat_id))
        return
    if command == "/help":
        _track_command(chat_id, command)
        send_message(chat_id,
            get_welcome_text(chat_id),
            reply_markup=get_main_keyboard(chat_id))
        return
    if command == "/invite":
        _track_command(chat_id, command)
        bot_username = os.environ.get("BOT_USERNAME", "").strip().lstrip("@")
        if not bot_username:
            try:
                me = tg_get("getMe") or {}
                result = me.get("result") if isinstance(me, dict) else {}
                if not isinstance(result, dict):
                    result = {}
                bot_username = (result.get("username") or "").strip()
            except Exception:
                bot_username = ""
        if bot_username:
            link = f"https://t.me/{bot_username}?start=ref_{chat_id}"
            send_message(chat_id,
                "🎁 <b>Ваша реферальная ссылка</b>\n\n"
                f"<code>{html.escape(link)}</code>\n\n"
                "Отправьте другу — если он запустит бота, приглашение учтётся в статистике.")
        else:
            send_message(chat_id, "Реферальная ссылка недоступна: не задан BOT_USERNAME.")
        return
    if command == "/mktstats":
        if TG_ADMIN_IDS and chat_id not in TG_ADMIN_IDS:
            send_message(chat_id, _t(chat_id, "wl_reject", id=chat_id))
            return
        if _TRACKING_CONN is None or _tracking is None:
            send_message(chat_id, "Tracking unavailable.")
            return
        m = _tracking.compute_metrics(_TRACKING_CONN)
        rate = lambda x: "n/a" if x is None else f"{x*100:.1f}%"
        send_message(chat_id,
            "<b>Marketing stats</b>\n"
            f"Unique starts: {m['unique_starts']}\n"
            f"Activated: {m['activated_users']} ({rate(m['activation_rate'])})\n"
            f"Retained 7d: {m['retained_7d']} ({rate(m['retention_7d_rate'])})\n"
            f"Referral starts: {m['referral_starts']}\n"
            f"Referral activated: {m['referral_activated_users']} ({rate(m['referral_conversion_rate'])})")
        return
    if command == "/calc":
        _track_command(chat_id, command)
        reply, ok = _calc_compute(chat_id, text)
        if not _calc_has_args(text):
            _calc_set_pending(chat_id)
        send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))
        return
    if not text.startswith("/"):
        if _calc_is_pending(chat_id):
            reply, ok = _calc_compute(chat_id, text)
            if ok:
                _calc_clear_pending(chat_id)
            send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))
            return
        try:
            reply = ai_chat(chat_id, text)
        except Exception as e:
            reply = "\u26A0\uFE0F AI error: " + esc(str(e))[:400]
        send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))
        return
    global _LAST_LIVE_ARGV, _LAST_TOTALS_ARGV, _LAST_CHAT_ID
    _LAST_CHAT_ID = chat_id
    if command == "/live":
        _LAST_LIVE_ARGV = text.split()[1:]
    if command == "/totals":
        _LAST_TOTALS_ARGV = text.split()[1:]
    _track_command(chat_id, command)
    try:
        reply = dispatch(text)
    except Exception as e:
        reply = "\u26A0\uFE0F error while running " + esc(command) + ": " + esc(str(e))[:400]
    if reply:
        send_message(chat_id, reply, reply_markup=get_main_keyboard(chat_id))


def _set_bot_menu() -> None:
    """Register bot commands in Telegram native menu (hamburger icon)."""
    commands = [
        ("start", "Начать заново / Start"),
        ("help", "Помощь / Help"),
        ("value", "Value bets с EV"),
        ("signals", "Топ-5 сигналов + Kelly"),
        ("arb", "Арбитраж (вилки)"),
        ("express", "AI-экспресс"),
        ("live", "Ближайшие матчи"),
        ("totals", "Тоталы ТБ/ТМ"),
        ("bonuses", "Фрибеты и бонусы БК"),
        ("plan", "Matched betting план"),
        ("calc", "Калькулятор: кэф × ставка = итог"),
        ("stats", "ROI за 7 дней"),
        ("status", "Статус бота"),
        ("subscribe", "Premium подписка"),
        ("invite", "Реферальная ссылка"),
    ]
    try:
        tg_post("setMyCommands", {"commands": [
            {"command": c, "description": d} for c, d in commands
        ]})
        logging.info("native menu registered")
    except Exception as e:
        logging.warning("setMyCommands failed: %s", _sanitize_error(e))


def warmup(max_pings=5, pause=1.0) -> int:
    """Probe Telegram with getMe until the flapping tunnel answers.

    Makes up to `max_pings` attempts with a `pause` second delay between
    them. Returns the ping number of the first success (1..max_pings), or
    max_pings if the tunnel never answered within the budget.
    """
    last_err = None
    for n in range(1, max_pings + 1):
        try:
            tg_get("getMe")
        except Exception as e:
            last_err = e
            if n < max_pings:
                time.sleep(pause)
            continue
        print(f"[tg_bot] tunnel warm after {n} pings")
        return n
    print(
        f"[tg_bot] tunnel NOT warm after {max_pings} pings ({_sanitize_error(last_err)}); "
        "continuing anyway",
        file=sys.stderr,
    )
    return max_pings


def next_backoff(current, max_backoff=BACKOFF_MAX) -> int:
    """Grow the retry delay exponentially, capped at 60s (3->6->12->24->48->60)."""
    return min(current * 2, max_backoff)


def main():
    # Clear dead proxy env (ALL_PROXY=socks://45.11.24.103:1080 from shell).
    # Requests would otherwise try it and fail with "Unable to determine SOCKS".
    for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
               "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(_k, None)

    if not BOT_TOKEN:
        print(
            "[tg_bot] BOT_TOKEN is not set. "
            "Export BOT_TOKEN=<telegram-bot-token> and run again.",
            file=sys.stderr,
        )
        sys.exit(1)

    print("[tg_bot] starting, polling api.telegram.org ...")
    try:
        import threading
        def _warm():
            try:
                from bookmakers.smarkets_adapter import fetch_smarkets_events
                n = len(fetch_smarkets_events(hours=168, max_events=20))
                print(f"[tg_bot] smarkets warmed: {n}", file=sys.stderr)
            except Exception as _e:
                print(f"[tg_bot] smarkets warm failed: {_sanitize_error(_e)}", file=sys.stderr)
        threading.Thread(target=_warm, daemon=True).start()
    except Exception as _e:
        print(f"[tg_bot] warm thread failed: {_sanitize_error(_e)}", file=sys.stderr)
    if TG_ADMIN_IDS:
        print(f"[tg_bot] chat whitelist: {sorted(TG_ADMIN_IDS)}")

    _load_daily_state()
    warmup()
    _set_bot_menu()

    offset = None
    backoff = BACKOFF_INITIAL
    _last_sched_check = 0.0
    _last_express_check = 0.0
    while True:
        now_mono = time.monotonic()
        if now_mono - _last_sched_check > 60:
            _daily_report_loop_tick()
            _last_sched_check = now_mono
        if now_mono - _last_express_check > 600:
            try:
                _resolve_express_tickets_once()
            except Exception as _e:
                print(f"[express_notify] tick failed: {_sanitize_error(_e)}", file=sys.stderr)
            _last_express_check = now_mono
        try:
            updates = get_updates(offset)
        except Exception as e:
            print(f"[tg_bot] getUpdates failed: {_sanitize_error(e)}", file=sys.stderr)
            time.sleep(backoff)
            backoff = next_backoff(backoff)
            continue  # never crash the loop
        backoff = BACKOFF_INITIAL  # reset on success
        for update in updates:
            try:
                offset = update["update_id"] + 1
                handle(update)
            except Exception as e:
                print(f"[tg_bot] handle update failed: {_sanitize_error(e)}", file=sys.stderr)


if __name__ == "__main__":
    main()