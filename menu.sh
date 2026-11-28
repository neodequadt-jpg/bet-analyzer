#!/bin/bash
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

APP_DIR="$HOME/BET-ANALYZER"
cd "$APP_DIR" || { echo -e "${RED}Папка $APP_DIR не найдена!${NC}"; exit 1; }

# Предзапрос sudo для избежания зависаний в меню
sudo -v 2>/dev/null

# Автозагрузка токенов
if [ ! -f "$HOME/.bet_env" ]; then
    echo -e "${RED}ВНИМАНИЕ: ~/.bet_env не найден!${NC}"
    sleep 2
fi

run_bot_bg() {
    ( set -a; source "$HOME/.bet_env"; set +a
      exec env -u all_proxy -u ALL_PROXY \
        http_proxy=http://127.0.0.1:18080 https_proxy=http://127.0.0.1:18080 \
        no_proxy="127.0.0.1,localhost,telegram-api-proxy.neodequadt.workers.dev" \
        .venv/bin/python -u tg_bot.py ) >> bot.log 2>&1 &
}

show_status() {
    echo -e "${BLUE}=== СТАТУС СИСТЕМЫ ===${NC}"
    if pgrep -f "tg_bot.py" > /dev/null; then
        echo -e "Бот: ${GREEN}РАБОТАЕТ (PID: $(pgrep -f tg_bot.py))${NC}"
    else
        echo -e "Бот: ${RED}ОСТАНОВЛЕН${NC}"
    fi

    if pgrep -f opera-proxy >/dev/null; then
        if ss -ltn 2>/dev/null | grep -q "127.0.0.1:18080"; then
            echo -e "opera-proxy: ${GREEN}АКТИВЕН (127.0.0.1:18080)${NC}"
        else
            echo -e "opera-proxy: ${YELLOW}ПРОЦЕСС ЕСТЬ, ПОРТ НЕ СЛУШАЕТ${NC}"
        fi
    else
        echo -e "opera-proxy: ${RED}ВЫКЛЮЧЕН${NC}"
    fi

    if systemctl --user is-active --quiet omniroute; then
        echo -e "OmniRoute:   ${GREEN}АКТИВЕН${NC}"
    else
        echo -e "OmniRoute:   ${RED}ВЫКЛЮЧЕН${NC}"
    fi
    echo "-----------------------"
}

while true; do
    clear
    echo -e "${GREEN}=== ПАНЕЛЬ УПРАВЛЕНИЯ BET-ANALYZER (v2.0) ===${NC}"
    show_status
    echo "1. 🚀 Запустить через opera-proxy"
    echo "2. 🌐 Запустить через opera-proxy + OmniRoute"
    echo "3. 🚫 Запустить напрямую (без прокси)"
    echo "4. 🛑 Остановить бота"
    echo "5. 📋 Показать логи (tail -f)"
    echo "6. 🧪 Запустить тесты (pytest)"
    echo "7. 🔄 Обновить код из Git (git pull)"
    echo "8. 🔧 Перезапустить OmniRoute"
    echo "9. 💣 АВАРИЙНАЯ ОСТАНОВКА (бот, opera-proxy, OmniRoute)"
    echo "10. 💳 Управление подписками"
    echo "0. ❌ Выход"
    read -p "Выберите действие: " choice

    case $choice in
        1)
            pkill -f '[t]g_bot\.py' 2>/dev/null
            echo -e "${YELLOW}Запуск через opera-proxy...${NC}"
            if ! ss -ltn 2>/dev/null | grep -q "127.0.0.1:18080"; then
                pkill -f opera-proxy 2>/dev/null
                sleep 2
                nohup /snap/opera-proxy/342/opera-proxy > ~/logs/opera-proxy.log 2>&1 &
                sleep 8
            fi
            run_bot_bg
            sleep 8
            pgrep -af '[t]g_bot\.py' && echo -e "${GREEN}Запущено.${NC}"
            ;;
        2)
            pkill -f '[t]g_bot\.py' 2>/dev/null
            echo -e "${YELLOW}Запуск через opera-proxy + OmniRoute...${NC}"
            if ! ss -ltn 2>/dev/null | grep -q "127.0.0.1:18080"; then
                pkill -f opera-proxy 2>/dev/null
                sleep 2
                nohup /snap/opera-proxy/342/opera-proxy > ~/logs/opera-proxy.log 2>&1 &
                sleep 8
            fi
            if ! systemctl --user is-active --quiet omniroute; then
                systemctl --user start omniroute
                sleep 20
            fi
            run_bot_bg
            sleep 8
            pgrep -af '[t]g_bot\.py' && echo -e "${GREEN}Запущено.${NC}"
            ;;
        3)
            pkill -f '[t]g_bot\.py' 2>/dev/null
            run_bot_bg
            sleep 8
            echo -e "${GREEN}Запущено напрямую.${NC}"
            ;;
        4)
            pkill -f tg_bot.py 2>/dev/null; rm -f bot.pid
            echo -e "${GREEN}Бот остановлен.${NC}"; sleep 2
            ;;
        5)
            echo -e "${BLUE}Выход из логов по Ctrl+C${NC}"
            sleep 1
            tail -n 30 -f bot.log
            ;;
        6)
            echo -e "${YELLOW}Запуск тестов...${NC}"
            source .venv/bin/activate
            ./run_tests.sh || pytest -v
            read -p "Нажмите Enter для возврата..."
            ;;
        7)
            echo -e "${YELLOW}Обновление кода...${NC}"
            git pull
            read -p "Нажмите Enter для возврата..."
            ;;
        8)
            echo -e "${YELLOW}Перезапуск OmniRoute...${NC}"
            systemctl --user restart omniroute
            sleep 15
            systemctl --user is-active --quiet omniroute && \
                echo -e "${GREEN}OmniRoute перезапущен.${NC}" || \
                echo -e "${RED}OmniRoute не поднялся.${NC}"
            ;;
        9)
            echo -e "${RED}АВАРИЙНАЯ ОСТАНОВКА...${NC}"
            pkill -f '[t]g_bot\.py' 2>/dev/null
            systemctl --user stop omniroute 2>/dev/null
            pkill -f opera-proxy 2>/dev/null
            rm -f bot.pid
            echo -e "${GREEN}Процессы остановлены.${NC}"; sleep 2
            ;;
        10)
            while true; do
                clear
                echo -e "${BLUE}=== УПРАВЛЕНИЕ ПОДПИСКАМИ ===${NC}"
                .venv/bin/python - <<'PYSUB'
import json, time
from pathlib import Path
f = Path("data/subscribers.json")
d = json.loads(f.read_text()) if f.exists() else {}
if not d:
    print("(пусто)")
else:
    print(f"{'chat_id':>15} | {'expires':<20} | status")
    print("-" * 55)
    now = time.time()
    for cid, rec in d.items():
        exp = rec.get('expiry_ts', 0)
        st = "ACTIVE" if exp > now else "EXPIRED"
        print(f"{cid:>15} | {time.strftime('%Y-%m-%d %H:%M', time.localtime(exp)):<20} | {st}")
PYSUB
                echo
                echo "  a) выдать / продлить"
                echo "  r) отозвать"
                echo "  0) назад"
                read -p "> " subchoice
                case $subchoice in
                    a)
                        read -p "chat_id: " cid
                        read -p "дней (по умолчанию 30): " days
                        days=${days:-30}
                        .venv/bin/python -c "import tg_bot; tg_bot.grant_premium($cid, days=$days); print('ok')"
                        ;;
                    r)
                        read -p "chat_id: " cid
                        .venv/bin/python - "$cid" <<'PYREV'
import json, sys
from pathlib import Path
f = Path("data/subscribers.json")
d = json.loads(f.read_text()) if f.exists() else {}
cid = sys.argv[1]
if cid in d:
    del d[cid]
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2))
    tmp.replace(f)
    print("revoked:", cid)
else:
    print("not found:", cid)
PYREV
                        ;;
                    0) break ;;
                esac
                read -p "ENTER..." _
            done
            ;;
        0)
            echo -e "${GREEN}Выход.${NC}"; exit 0
            ;;
        *)
            echo -e "${RED}Неверный ввод.${NC}"; sleep 1
            ;;
    esac
done
