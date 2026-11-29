#!/bin/bash
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

APP_DIR="$HOME/BET-ANALYZER"
cd "$APP_DIR" || { echo -e "${RED}Папка $APP_DIR не найдена!${NC}"; exit 1; }

if [ ! -f "$HOME/.bet_env" ]; then
    echo -e "${RED}ВНИМАНИЕ: ~/.bet_env не найден!${NC}"
    sleep 2
fi

run_bot_bg() {
    pkill -f '[t]g_bot\.py' 2>/dev/null
    sleep 1
    ( set -a; source "$HOME/.bet_env"; set +a
      exec env -u all_proxy -u ALL_PROXY \
        http_proxy=http://127.0.0.1:18080 https_proxy=http://127.0.0.1:18080 \
        no_proxy="127.0.0.1,localhost,telegram-api-proxy.neodequadt.workers.dev" \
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

    if ss -ltn 2>/dev/null | grep -q "127.0.0.1:18080"; then
        echo -e "opera-proxy: ${GREEN}АКТИВЕН (127.0.0.1:18080)${NC}"
    else
        echo -e "opera-proxy: ${RED}ВЫКЛЮЧЕН / НЕ СЛУШАЕТ${NC}"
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
    echo -e "${GREEN}=== ПАНЕЛЬ УПРАВЛЕНИЯ BET-ANALYZER (v2.1) ===${NC}"
    show_status
    echo "1. 🚀 Запустить (через opera-proxy)"
    echo "2. 🌐 Запустить (через opera-proxy + OmniRoute)"
    echo "3. 🚫 Запустить напрямую (без прокси)"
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
        1|2|3)
            echo -e "${YELLOW}Запуск...${NC}"
            if [ "$choice" == "1" ] || [ "$choice" == "2" ]; then
                if ! ss -ltn 2>/dev/null | grep -q "127.0.0.1:18080"; then
                    pkill -f opera-proxy 2>/dev/null
                    sleep 2
                    nohup /snap/opera-proxy/342/opera-proxy > ~/logs/opera-proxy.log 2>&1 &
                    sleep 8
                fi
            fi
            if [ "$choice" == "2" ]; then
                if ! systemctl --user is-active --quiet omniroute; then
                    systemctl --user start omniroute
                    sleep 15
                fi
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
            pkill -f opera-proxy 2>/dev/null
            echo -e "${GREEN}Процессы остановлены.${NC}"; sleep 2
            ;;
        10)
            .venv/bin/python manage_subs.py
            ;;

        0)
            echo -e "${GREEN}Выход.${NC}"; exit 0
            ;;
        *)
            echo -e "${RED}Неверный ввод.${NC}"; sleep 1
            ;;
    esac
done
