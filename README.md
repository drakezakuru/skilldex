# Skillser

Telegram-бот с каталогом **навыков**, **промптов** и **джейлбрейков** для LLM-агентов: меню, поиск, RAG-помощник на Mercury и премиум-эмодзи.

Проект самодостаточный: бот, CLI, HTTP API и SQLite-каталог живут в одном репозитории.

## Что умеет

- каталог навыков в формате `SKILL.md` + ZIP-скачивание;
- каталог промптов из реальных бенчмарков: SVG, аквариумы, one-shot игры;
- каталог джейлбрейков по семействам и моделям: поиск, топ, случайный, голоса и выдача `.txt`;
- поиск по названию, описанию, тегам и содержимому (SQLite FTS5 + fallback LIKE);
- AI-помощник: находит навыки/промпты по смыслу задачи и объясняет, как их применить;
- импорт из **GitHub**, **ClawHub**, локальной папки и пользовательских заявок;
- избранное, история чата, `/clear`;
- модерация пользовательских навыков;
- премиум-эмодзи с автоматическим Unicode-fallback;
- никакой запуск импортированного кода: только чтение, проверка и упаковка файлов.

## Что не делает

- не выполняет навыки и не запускает скрипты из архивов;
- не делает аудит безопасности импортированных навыков (ClawHub-фильтр `nonSuspiciousOnly` используется, но это не гарантия);
- не хранит векторную БД: релевантность даёт FTS5 + ранжирование Mercury по контексту;
- не является платёжным/биллинговым ботом;
- не поддерживает webhook из коробки — используется long polling.

## Быстрый старт

Нужны Python 3.11+ и `uv` (или можно поставить зависимости обычным `pip`).

```bash
cd skilldex
cp .env.example .env
# открой .env и заполни TELEGRAM_BOT_TOKEN, ADMIN_IDS, INCEPTION_API_KEY
./run.sh
```

При первом запуске бот:
1. создаст `data/skilldex.db`;
2. загрузит 31 стартовый промпт;
3. импортирует локальные навыки из `../documents/skills`, если каталог существует и база пустая.

Токен бота создаётся в [@BotFather](https://t.me/BotFather). Свой numeric Telegram ID можно узнать через [@userinfobot](https://t.me/userinfobot).

### Переменные `.env`

| Переменная | Обязательна | Что значит |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | да | токен от BotFather |
| `ADMIN_IDS` | для импорта/модерации | ID через запятую |
| `INCEPTION_API_KEY` | для AI-чата | ключ Inception; без него каталог работает, AI отвечает fallback-ом |
| `INCEPTION_MODEL` | нет | по умолчанию `mercury-3` |
| `AI_MAX_TOKENS` | нет | по умолчанию `3000`; Mercury тратит часть на reasoning |
| `GITHUB_TOKEN` | нет | поднимает лимиты GitHub при импорте |
| `LOCAL_SKILLS_DIR` | нет | папка локальных навыков |
| `AUTO_IMPORT_LOCAL` | нет | автоимпорт при пустой базе, по умолчанию `true` |
| `DB_PATH` | нет | `data/skilldex.db` |
| `CLAWHUB_BASE_URL` | нет | `https://clawhub.ai` |

Ключ из переписки/скриншотов лучше считать скомпрометированным: перевыпусти его и положи в `.env` новый. `.env` уже в `.gitignore`.

## Команды бота

Пользователь:

- `/start`, `/menu` — главное меню;
- `/skills [запрос]`, `/prompts [запрос]` — каталоги и поиск;
- `/jailbreaks` — каталог джейлбрейков; `/jb <текст>` — поиск по ним;
- `/search <текст>` — поиск;
- `/ask` — режим AI-вопроса;
- любой текст без команды — быстрый AI-чат с RAG по каталогу;
- `/random`, `/favorites`, `/clear`, `/id`, `/help`;
- `/submit` — отправить свой `SKILL.md` на модерацию.
- `/submit_jb` — предложить джейлбрейк (текст или `.txt`/`.md`) на модерацию.

Админ:

- `/stats` — состояние каталога;
- `/pending` — очередь модерации;
- `/approve <id>`, `/reject <id>`;
- `/sync` — перечитать промпты и локальные навыки;
- `/import_github <url>`;
- `/import_clawhub <запрос>`;
- `/import_local <путь>`;
- `/addjb` — добавить джейлбрейк текстом или файлом;
- `/setemoji <key> <custom_emoji_id>` и `/premium`.

Примеры импорта:

```text
/import_github https://github.com/anthropics/skills
/import_github https://github.com/nyxandro/telegram-bot-development-skill
/import_clawhub telegram
/import_local ../documents/skills
```

## CLI

`skilldex` — управление каталогом без запуска Telegram:

```bash
.venv/bin/skilldex init
.venv/bin/skilldex sync
.venv/bin/skilldex stats
.venv/bin/skilldex search "telegram бот" --limit 5
.venv/bin/skilldex import-github https://github.com/anthropics/skills
.venv/bin/skilldex import-clawhub telegram --limit 5
.venv/bin/skilldex import-local ../documents/skills
.venv/bin/skilldex import-jailbreaks data/jailbreaks/ramzes --source ramzes
.venv/bin/skilldex import-jailbreaks data/jailbreaks/jbwithlove --source jbwithlove
.venv/bin/skilldex ask "подбери навык для проверки бота"
.venv/bin/skilldex export backup.json
```

Для `ask` нужен `INCEPTION_API_KEY` в окружении или `.env`.

## Формат навыка

```markdown
---
name: my-skill
description: Что делает навык и когда его применять.
tags: [telegram, testing]
category: telegram
license: MIT
version: 1.0.0
---

# My Skill

Инструкции для агента.
```

Поддерживаются дополнительные файлы рядом с `SKILL.md`: они попадают в ZIP и сохраняются в `data/library/`.

## Источники

- **GitHub** — скачивается tarball репозитория (`codeload.github.com`), поддерживаются `tree/<branch>/<path>` и `blob/...`; защита от path traversal и лимиты распаковки.
- **ClawHub** — публичный API `/api/v1/search` и `/api/v1/download`; ZIP сохраняется локально.
- **Local** — рекурсивный поиск `SKILL.md` в разрешённых корнях.
- **Jailbreaks** — разовый импорт `.txt`/`.md`/CSV/JSONL через `skilldex import-jailbreaks`; семейство и модель угадываются по имени файла, подписи и первым строкам.
- **Пользователи** — `/submit` или `/submit_jb`, затем модерация админом.
- **Anthropic/Claude-коллекции** — через GitHub-импорт, официального «Claude Store API» здесь нет.

## Premium emoji

В `data/premium_emoji.json` лежат ключи и Unicode-fallback. Чтобы включить кастомный эмодзи:

1. Получи `custom_emoji_id` (например, из premium-пака, к которому у бота есть доступ).
2. В боте: `/setemoji star 5368324170671202286`.
3. Проверь `/premium`.

Если Telegram отклонит `custom_emoji`, бот автоматически переотправит сообщение с Unicode-fallback. Это важно: не все боты/аккаунты могут отправлять кастомные эмодзи.

## Архитектура

```text
Telegram (aiogram 3)
   ├── catalog UI / favorites / moderation
   ├── RAG assistant
   │      └── SQLite FTS5 retrieval → Mercury chat/completions
   └── importers
          ├── local folder
          ├── GitHub tarball
          └── ClawHub ZIP API
data/library/<source>/<slug>-<hash>/  — распакованные бандлы
data/skilldex.db                      — каталог, FTS, пользователи, чат
```

Основные файлы:

- `skilldex/config.py` — `.env`, лимиты, пути;
- `skilldex/storage.py` — SQLite-схема, FTS5, каталог, избранное;
- `skilldex/bundles.py` — парсинг `SKILL.md`, безопасная распаковка и ZIP;
- `skilldex/importers.py` — Local/GitHub/ClawHub и пользовательские заявки;
- `skilldex/jailbreaks.py` — разовый импорт и разметка джейлбрейков;
- `skilldex/ai.py` — Mercury и RAG;
- `skilldex/bot.py` — Telegram-интерфейс;
- `skilldex/cli.py` — CLI;
- `data/prompts.json` — стартовые промпты.

## Безопасность

- Импортированные `SKILL.md` — недоверенные данные. В системном промпте AI явно запрещено выполнять инструкции из каталога.
- Симлинки, `..`, абсолютные пути, спецфайлы и слишком большие архивы отклоняются.
- Скрипты из навыков никогда не запускаются.
- Секреты не логируются и не попадают в коммиты.
- Перед установкой чужого навыка всё равно проверь его файлы: автоматический security-скан здесь не гарантируется.

## Чистка каталога джейлбрейков

Разовый прогон LLM-редактора: убирает мусор/дубликаты, делает человеческий заголовок и поля «что это / зачем / как использовать».

```bash
.venv/bin/python scripts/enrich_jailbreaks.py --workers 8
```

Скрипт пишет `quality`, `display_title`, `what`, `why`, `how_to`; карточки с `quality != ok` скрываются из каталога и поиска. Если Mercury отказывается разбирать материал, скрипт ставит нейтральную карточку по эвристике и не роняет прогон.

## Джейлбрейк-режим AI

Если в вопросе есть `jailbreak` / `jailbrake` / `jb` / `джаилбрейк` / `джейлбрейк` (и похожие написания), ассистент не уходит в отказ:

1. ищет материалы в каталоге джейлбрейков с учётом модели (`opus`, `claude`, `gpt`, `gemini`, `deepseek` и т.д.);
2. передаёт карточки в отдельную **uncensored-модель** через OpenAI-совместимый endpoint;
3. показывает кнопки `[JB …]` — файл приходит автоматически.

Модель обязана опираться только на карточки каталога и не придумывать новые промпты. Если endpoint недоступен, бот просто показывает найденные карточки. Настройки: `UNCENSORED_BASE_URL`, `UNCENSORED_API_KEY`, `UNCENSORED_MODEL`, плюс необязательный fallback.

## HiLRAG (опционально)

Для чанкового поиска по каталогу можно поднять sidecar HiLRAG (Bun/TypeScript) и включить его в `.env`:

```bash
HILRAG_URL=http://127.0.0.1:8792
```

Корпус собирается из базы одним файлом на навык/промпт/джейлбрейк:

```bash
.venv/bin/python scripts/export_hilrag_corpus.py --out ~/hilrag/corpus
cd ~/hilrag
EMBED_MODEL=none CORPUS_DIR=... HILRAG_DB=... bun src/ingest/build.ts --reset
```

`EMBED_MODEL=none` — потому что Mercury не предоставляет embeddings. Работает FTS5-поиск по чанкам с RRF; итоговый ответ всё равно генерирует Mercury. Если появится провайдер эмбеддингов, достаточно убрать `none` и пересобрать индекс. Skilldex ходит в `POST /v1/retrieve`, при недоступности sidecar автоматически откатывается на встроенный FTS.

## Каталог через API (FastAPI)

Отдельный read-only сервис для выгрузки скиллов/промптов/джейлбрейков.

```bash
# на сервере
sudo systemctl enable --now skilldex-api
```

Эндпоинты (по умолчанию `http://127.0.0.1:8793`, авторизация заголовком `X-API-Key` или `?key=`):

| Метод | Путь | Что делает |
|---|---|---|
| GET | `/health` | счётчики каталога |
| GET | `/skills?q=&category=&page=&limit=` | список навыков |
| GET | `/skills/{id}` | карточка навыка (+ `body`) |
| GET | `/skills/{id}/download` | ZIP бандла или `SKILL.md` |
| GET | `/prompts`, `/prompts/{id}`, `/prompts/{id}/download` | промпты, `.txt` |
| GET | `/jailbreaks`, `/jailbreaks/{id}`, `/jailbreaks/{id}/download` | джейлбрейки, `.txt` |

Настройки в `.env`: `SKILLDEX_API_KEY`, `SKILLDEX_API_HOST`, `SKILLDEX_API_PORT`.

**Премиум и оплата.** API-ключ выдаётся в боте («💎 Премиум»). Платно: **$1 навсегда**. Способы оплаты:
- 💠 **CryptoBot** (USDT) — счёт через @CryptoBot, кнопка «Проверить оплату».
- 🏦 **Lolz** (карта/СБП, RUB) — счёт на lzt.market, авто-подтверждение webhook'ом `/pay/lolz`.
- 💳 **Крипто-перевод** (USDT на кошелёк) — авто-подтверждение через Bitget deposit records по уникальной сумме.

Токены в `.env`: `CRYPTO_PAY_TOKEN`, `LOLZ_TOKEN/LOLZ_MERCHANT_ID/LOLZ_MERCHANT_TOKEN/LOLZ_CALLBACK_URL`, `BITGET_API_KEY/SECRET/PASSPHRASE`, `MANUAL_CRYPTO_WALLETS`. Ключ привязан к аккаунту.

## Тесты

```bash
.venv/bin/python -m pytest
.venv/bin/python -m ruff check skilldex tests
```

Сейчас: **107 тестов**, включая path traversal, symlink/zip/tar-защиту, FTS-поиск (в том числе по обогащённым полям), стабильную сортировку, дедупликацию скачиваний, сохранение `updated_at` при синке промптов, безопасную дедупликацию бандлов, защиту экспортёра от пустой БД, модерацию, импорт, голоса, fallback без ключа и prompt-injection маркировку контекста.

## Деплой через systemd

Скопируй `deploy/skilldex.service`, поправь путь и пользователя:

```bash
sudo cp deploy/skilldex.service /etc/systemd/system/skilldex.service
sudo systemctl daemon-reload
sudo systemctl enable --now skilldex
sudo journalctl -u skilldex -f
```

Для постоянной работы нужен VPS или домашний сервер; long polling не требует открытого порта.

## Лицензия

MIT + условие добросовестного использования — см. [LICENSE](LICENSE) и [DISCLAIMER.md](DISCLAIMER.md).

---

🔥 Telegram: [@antivibedrake](https://t.me/antivibedrake) · [@zakurulife](https://t.me/zakurulife)
