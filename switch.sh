#!/bin/bash
set -u

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m'

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
APP_DIR="$SCRIPT_DIR"

cd "$APP_DIR" || { echo -e "${RED}Папка $APP_DIR не найдена!${NC}"; exit 1; }
if [ -f "$HOME/.bet_env" ]; then
    set -a; source "$HOME/.bet_env"; set +a
fi
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
export no_proxy="127.0.0.1,localhost" NO_PROXY="127.0.0.1,localhost"
export TG_PROXY="${TG_PROXY:-socks5h://127.0.0.1:9050}"

tor_running() {
    ss -ltn 2>/dev/null | grep -q "127.0.0.1:9050"
}

start_bot() {
    if [ -f "bot.sh" ]; then
        ./bot.sh > bot.log 2>&1 &
    else
        .venv/bin/python -u tg_bot.py > bot.log 2>&1 &
    fi
    echo $! > bot.pid
    echo -e "${GREEN}Бот запущен. PID: $(cat bot.pid)${NC}"
}

echo -e "${GREEN}=== Панель управления BET-ANALYZER ===${NC}"
echo "1. Локальный запуск (Telegram через Tor)"
echo "2. Запуск с проверкой OmniRoute (Telegram через Tor)"
echo "3. Проверить статус бота"
echo "4. Остановить бота"
echo "5. Выход"
read -p "Выберите действие [1-5]: " choice

case $choice in
    1)
        if ! tor_running; then
            echo -e "${RED}Tor не слушает 127.0.0.1:9050 — Telegram не будет работать.${NC}"
            echo -e "${YELLOW}Запустите Tor (например: sudo systemctl start tor) и повторите.${NC}"
            exit 1
        fi
        start_bot
        ;;
    2)
        if ! tor_running; then
            echo -e "${RED}Tor не слушает 127.0.0.1:9050 — Telegram не будет работать.${NC}"
            echo -e "${YELLOW}Запустите Tor (например: sudo systemctl start tor) и повторите.${NC}"
            exit 1
        fi
        if ! systemctl --user is-active --quiet omniroute; then
            systemctl --user start omniroute
            sleep 10
        fi
        start_bot
        ;;
    3)
        if [ -f "bot.pid" ] && ps -p "$(cat bot.pid)" > /dev/null; then
            echo -e "${GREEN}Бот работает. PID: $(cat bot.pid)${NC}"
        else
            echo -e "${RED}Бот не запущен.${NC}"
        fi
        if tor_running; then
            echo -e "${GREEN}Tor активен (127.0.0.1:9050).${NC}"
        else
            echo -e "${RED}Tor не слушает 127.0.0.1:9050.${NC}"
        fi
        ;;
    4)
        echo -e "${YELLOW}Остановка...${NC}"
        if [ -f "bot.pid" ]; then
            kill "$(cat bot.pid)" 2>/dev/null || true
        fi
        pkill -f '[t]g_bot\.py' 2>/dev/null || true
        rm -f bot.pid
        echo -e "${GREEN}Бот остановлен.${NC}"
        ;;
    5)
        exit 0
        ;;
    *)
        echo -e "${RED}Неверный ввод.${NC}"
        ;;
esac
