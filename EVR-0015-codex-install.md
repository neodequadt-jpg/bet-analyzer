# EVR-0015: Codex CLI Install

## Task
Распаковать и собрать codex из загрузок в ~/

## Reality Check
- `~/Загрузки/` — нет codex архива
- `~/.codex/` — существовала конфигурация от версии 0.96.0, но бинарника не было
- `~/TELEGRAM/yo-bet/Codex.dmg` — macOS образ, не подходит для Linux
- Пакет `@openai/codex` на npm: версия 0.162.1

## Actions
1. `npm view @openai/codex version` → 0.162.1 (2026-10-09)
2. Установлен JS wrapper: `@openai/codex@0.162.1`
3. Установлен platform binary: `@openai/codex@0.162.1-linux-x64`
4. Оба пакета скопированы в `/home/jail/BET-ANALYZER/.codex-cli/node_modules/`
5. Создан wrapper script: `/home/jail/BET-ANALYZER/codex`

## Result
```
$ ./codex --version
codex-cli 0.162.1
```

## Installed Structure
```
BET-ANALYZER/
├── codex                          # wrapper script (bash)
└── .codex-cli/
    └── node_modules/
        ├── @openai/
        │   ├── codex/             # JS wrapper (bin/codex.js)
        │   └── codex-linux-x64/   # native binary + vendor
        │       └── vendor/x86_64-unknown-linux-musl/bin/
        │           ├── codex              # ELF 64-bit static-pie (281M)
        │           └── codex-code-mode-host
        └── .bin/
            └── codex -> ../@openai/codex/bin/codex.js
```

## Native Binary
- Path: `.codex-cli/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex`
- Type: ELF 64-bit LSB pie executable, x86-64, static-pie linked
- Size: 281M

## Usage
```bash
# From workspace root:
./codex --version
./codex

# Or directly:
node .codex-cli/node_modules/@openai/codex/bin/codex.js

# Native binary directly:
.codex-cli/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex
```

## Note
- WARNING "proceeding, even though we could not create PATH aliases" — ожидаемо (home read-only), не влияет на работу
- Предыдущая установка `~/.codex/` (v0.96.0) не затронута
