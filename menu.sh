#!/bin/bash
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
APP_DIR="$SCRIPT_DIR"
cd "$APP_DIR" || { echo -e "${RED}Папка $APP_DIR не найдена!${NC}"; exit 1; }

if [ ! -f "$HOME/.bet_env" ]; then
    echo -e "${RED}ВНИМАНИЕ: ~/.bet_env не найден!${NC}"
    sleep 2
fi

tor_running() {
    ss -ltn 2>/dev/null | grep -q "127.0.0.1:9050"
}

run_bot_bg() {
    pkill -f '[t]g_bot\.py' 2>/dev/null
    sleep 1
    ( set -a; source "$HOME/.bet_env"; set +a
      unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
      export no_proxy="127.0.0.1,localhost" NO_PROXY="127.0.0.1,localhost"
      export TG_PROXY="${TG_PROXY:-socks5h://127.0.0.1:9050}"
      nohup .venv/bin/python -u tg_bot.py > data/tg_bot.log 2>&1 & )
    sleep 3
}

show_status() {
    echo -e "${BLUE}=== СТАТУС СИСТЕМЫ ===${NC}"
    if pgrep -f "[t]g_bot\.py" > /dev/null; then
        echo -e "Бот: ${GREEN}РАБОТАЕТ (PID: $(pgrep -f "[t]g_bot\.py"))${NC}"
    else
        echo -e "Бот: ${RED}ОСТАНОВЛЕН${NC}"
    fi

    if tor_running; then
        echo -e "Tor:         ${GREEN}АКТИВЕН (127.0.0.1:9050)${NC}"
    else
        echo -e "Tor:         ${RED}ВЫКЛЮЧЕН / НЕ СЛУШАЕТ${NC}"
    fi

    if ss -ltn 2>/dev/null | grep -q "127.0.0.1:20128"; then
        echo -e "OmniRoute:   ${GREEN}АКТИВЕН (127.0.0.1:20128)${NC}"
    else
        echo -e "OmniRoute:   ${RED}ВЫКЛЮЧЕН / НЕ СЛУШАЕТ${NC}"
    fi
    echo "-----------------------"
}

while true; do
    clear
    echo -e "${GREEN}=== ПАНЕЛЬ УПРАВЛЕНИЯ BET-ANALYZER (v2.2) ===${NC}"
    show_status
    echo "1. 🚀 Запустить (Telegram через Tor)"
    echo "2. 🌐 Запустить (Telegram через Tor + OmniRoute)"
    echo "3. 🚫 Запустить только бота (без проверки OmniRoute, Telegram через Tor)"
    echo "4. 🛑 Остановить бота"
    echo "5. 📋 Показать логи бота (tail -f)"
    echo "6. 🧪 Запустить тесты (pytest)"
    echo "7. 🔄 Обновить код из Git (git pull)"
    echo "8. 🔧 Перезапустить OmniRoute"
    echo "9. 💣 АВАРИЙНАЯ ОСТАНОВКА (всё)"
    echo "10. 💳 Управление подписками"
    echo "0. ❌ Выход"
    read -p "Выберите действие: " choice

    case $choice in
        1|2)
            if ! tor_running; then
                echo -e "${RED}Tor не слушает 127.0.0.1:9050 — Telegram не будет работать.${NC}"
                echo -e "${YELLOW}Запустите Tor (например: sudo systemctl start tor) и повторите.${NC}"
                read -p "Нажмите Enter..."
                continue
            fi
            if [ "$choice" == "2" ]; then
                if ! systemctl --user is-active --quiet omniroute; then
                    systemctl --user start omniroute
                    sleep 10
                fi
            fi
            echo -e "${YELLOW}Запуск...${NC}"
            run_bot_bg
            echo -e "${GREEN}Готово.${NC}"
            read -p "Нажмите Enter..."
            ;;
        3)
            echo -e "${YELLOW}Запуск только бота (Telegram через Tor)...${NC}"
            if ! tor_running; then
                echo -e "${RED}Tor не слушает 127.0.0.1:9050 — Telegram не будет работать.${NC}"
                read -p "Нажмите Enter..."
                continue
            fi
            run_bot_bg
            echo -e "${GREEN}Готово.${NC}"
            read -p "Нажмите Enter..."
            ;;
        4)
            pkill -f '[t]g_bot\.py' 2>/dev/null
            echo -e "${GREEN}Бот остановлен.${NC}"; sleep 2
            ;;
        5)
            echo -e "${BLUE}Выход из логов по Ctrl+C${NC}"
            sleep 1
            tail -n 30 -f data/tg_bot.log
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
            read -p "Нажмите Enter..."
            ;;
        9)
            echo -e "${RED}АВАРИЙНАЯ ОСТАНОВКА...${NC}"
            pkill -f '[t]g_bot\.py' 2>/dev/null
            systemctl --user stop omniroute 2>/dev/null
            echo -e "${GREEN}Процессы остановлены.${NC}"; sleep 2
            ;;
        10)
            ( set -a; source "$HOME/.bet_env"; set +a
              .venv/bin/python manage_subs.py )
            ;;

        0)
            echo -e "${GREEN}Выход.${NC}"; exit 0
            ;;
        *)
            echo -e "${RED}Неверный ввод.${NC}"; sleep 1
            ;;
    esac
done
