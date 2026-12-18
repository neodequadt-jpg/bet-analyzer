---
description: Проверить состояние Telegram-бота BetEdge
agent: build
---
!pgrep -af '[t]g_bot\.py' || echo "BOT: not running"
!tail -20 ~/BET-ANALYZER/data/tg_bot.log
!grep -iE 'getUpdates failed|Read timed out|409|401|Traceback' ~/BET-ANALYZER/data/tg_bot.log | tail -10
!python3 -m py_compile ~/BET-ANALYZER/tg_bot.py && echo "py_compile ok"
Кратко резюмируй: жив ли процесс, ошибки поллинга, синтаксис, что делать дальше.
