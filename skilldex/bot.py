"""Aiogram Telegram interface for Skillser."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import html
import io
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any, ClassVar

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from . import ai
from .bundles import (
    BundleError,
    category_label,
    zip_bundle,
)
from .config import Config, ConfigError
from .crypto_pay import BitgetClient, parse_label, tolerance
from .crypto_pay import wallets as _wallets
from .emoji import EmojiRegistry
from .importers import (
    ImportFailure,
    ImportStats,
    discard_submission,
    import_clawhub,
    import_github,
    import_local,
    promote_submission,
    submit_skill,
    sync_seed_prompts,
)
from .jailbreaks import (
    derive_title,
    infer_family,
    infer_model,
    store_jailbreak,
    submit_jailbreak,
    watch_matches,
    watch_tokens,
)
from .payments import CryptoBot, LolzClient
from .storage import Database

logger = logging.getLogger(__name__)

PAGE_SIZE = 5
JB_WATCH_POLL_SECONDS = 90
MAX_MESSAGE = 3900
AI_USER_COOLDOWN = 3.0
AI_DAILY_LIMIT = 100
AI_MAX_CONCURRENCY = 3


def esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def format_ai(value: str) -> str:
    """Escape model output and convert the small Markdown subset it uses."""
    text = esc(value)
    text = re.sub(r"\*\*([^*\n]+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(
        r"(?<!\*)\*(?!\*)([^*\n]+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", text
    )
    text = re.sub(r"`([^`\n]+?)`", r"<code>\1</code>", text)
    return text


def short(value: Any, limit: int = 60) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def item_label(item: dict[str, Any], prompt: bool = False) -> str:
    base = str(item.get("title") if prompt else item.get("name") or "")
    author = str(item.get("author") or "")
    if author and author not in {"local", "SkillDex", "Skillser"}:
        base = f"{base} · {author}"
    return short(base, 44)


def safe_http_url(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if value.startswith(("https://", "http://")) and len(value) < 500:
        return value
    return None


def _utf16_units(text: str) -> int:
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def split_raw(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Split by Telegram's UTF-16 code units, not Python characters."""
    text = text.strip()
    if _utf16_units(text) <= limit:
        return [text] if text else []
    parts: list[str] = []
    remaining = text
    while remaining:
        if _utf16_units(remaining) <= limit:
            parts.append(remaining)
            break
        units = 0
        cut = 0
        for index, char in enumerate(remaining, start=1):
            width = 2 if ord(char) > 0xFFFF else 1
            if units + width > limit:
                break
            units += width
            cut = index
        floor = max(1, cut // 2)
        newline = remaining.rfind("\n", 0, cut)
        if newline >= floor:
            cut = newline
        else:
            space = remaining.rfind(" ", 0, cut)
            if space >= floor:
                cut = space
        cut = max(1, cut)
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return parts


def cb_token(value: str) -> str:
    """Short stable token for Telegram's 64-byte callback-data limit."""
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:10]


class Flow(StatesGroup):
    search = State()
    ask = State()
    submit = State()
    submit_jb = State()
    jb_search = State()
    addjb = State()
    watch_jb = State()
    import_github_url = State()
    import_clawhub_query = State()
    import_local_path = State()


class SkillDexBot:
    BUTTON_PREFIXES: ClassVar[tuple[tuple[str, str], ...]] = (
        ("◀️", "back"),
        ("⬅️", "back"),
        ("←", "back"),
        ("➡️", "forward"),
        ("▶️", "forward"),
        ("→", "forward"),
        ("▶", "forward"),
        ("🧩", "skills"),
        ("💡", "prompts"),
        ("🔓", "jailbreak"),
        ("🔒", "lock"),
        ("⭐", "star"),
        ("☆", "star"),
        ("🔎", "search"),
        ("💬", "chat"),
        ("🎲", "random"),
        ("🗂", "folder"),
        ("📥", "download"),
        ("📦", "download"),
        ("🛂", "moderation"),
        ("👎", "dislike"),
        ("👍", "like"),
        ("✅", "check"),
        ("❌", "cross"),
        ("🔗", "link"),
        ("📄", "document"),
        ("📚", "guide"),
        ("📊", "stats"),
        ("🔄", "sync"),
        ("🏆", "top"),
        ("⚙️", "settings"),
        ("ℹ️", "info"),
        ("🔥", "fire"),
        ("⚠️", "warning"),
        ("🏠", "home"),
        ("📤", "submit"),
    )
    BUTTON_LABELS: ClassVar[dict[str, str]] = {
        "Навыки": "skills",
        "Промпты": "prompts",
        "Джейлбрейки": "jailbreak",
        "Избранное": "star",
        "Найти по задаче": "search",
        "AI-помощник": "chat",
        "Случайное": "random",
        "Предложить навык": "submit",
        "Предложить джейлбрейк": "jailbreak",
        "Помощь": "info",
        "Админ-панель": "settings",
        "Вперёд": "forward",
        "Назад": "back",
    }

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.db = Database(cfg.db_path)
        self.db.migrate()
        self.emoji = EmojiRegistry(cfg.premium_emoji_path, self.db)
        self.bot = Bot(
            token=cfg.bot_token,
            default=DefaultBotProperties(
                parse_mode=ParseMode.HTML,
                link_preview_is_disabled=True,
            ),
        )
        self.dp = Dispatcher(storage=MemoryStorage())
        self.router = Router()
        self.dp.include_router(self.router)
        self._last_queries: dict[int, str] = {}
        self._ai_last: dict[int, float] = {}
        self._ai_daily: dict[int, tuple[str, int]] = {}
        self._ai_semaphore = asyncio.Semaphore(AI_MAX_CONCURRENCY)
        self._cryptobot = CryptoBot(cfg)
        self._lolz = LolzClient(cfg)
        self._register()

    # ------------------------------------------------------------- registration
    def _register(self) -> None:
        r = self.router
        r.message.register(self.cmd_start, CommandStart())
        r.message.register(self.cmd_menu, Command("menu"))
        r.message.register(self.cmd_skills, Command("skills"))
        r.message.register(self.cmd_prompts, Command("prompts"))
        r.message.register(self.cmd_jailbreaks, Command("jailbreaks", "jb"))
        r.message.register(self.cmd_addjb, Command("addjb"))
        r.message.register(self.cmd_search, Command("search"))
        r.message.register(self.cmd_ask, Command("ask"))
        r.message.register(self.cmd_random, Command("random"))
        r.message.register(self.cmd_favorites, Command("favorites"))
        r.message.register(self.cmd_clear, Command("clear"))
        r.message.register(self.cmd_help, Command("help"))
        r.message.register(self.cmd_id, Command("id"))
        r.message.register(self.cmd_submit, Command("submit"))
        r.message.register(self.cmd_submit_jb, Command("submit_jb"))
        r.message.register(self.cmd_stats, Command("stats"))
        r.message.register(self.cmd_pending, Command("pending"))
        r.message.register(self.cmd_sync, Command("sync"))
        r.message.register(self.cmd_import_github, Command("import_github"))
        r.message.register(self.cmd_import_clawhub, Command("import_clawhub"))
        r.message.register(self.cmd_import_local, Command("import_local"))
        r.message.register(self.cmd_approve, Command("approve"))
        r.message.register(self.cmd_reject, Command("reject"))
        r.message.register(self.cmd_setemoji, Command("setemoji"))
        r.message.register(self.cmd_premium, Command("premium"))
        r.message.register(self.on_submit_document, StateFilter(Flow.submit), F.document)
        r.message.register(self.on_submit_text, StateFilter(Flow.submit), F.text)
        r.message.register(
            self.on_submit_jb_document, StateFilter(Flow.submit_jb), F.document
        )
        r.message.register(self.on_submit_jb_text, StateFilter(Flow.submit_jb), F.text)
        r.message.register(self.on_search_text, StateFilter(Flow.search), F.text)
        r.message.register(self.on_jb_search_text, StateFilter(Flow.jb_search), F.text)
        r.message.register(self.on_addjb_document, StateFilter(Flow.addjb), F.document)
        r.message.register(self.on_addjb_text, StateFilter(Flow.addjb), F.text)
        r.message.register(self.on_watch_jb_text, StateFilter(Flow.watch_jb), F.text)
        r.message.register(self.on_import_github_url, StateFilter(Flow.import_github_url), F.text)
        r.message.register(
            self.on_import_clawhub_query, StateFilter(Flow.import_clawhub_query), F.text
        )
        r.message.register(self.on_import_local_path, StateFilter(Flow.import_local_path), F.text)
        r.message.register(self.on_ask_text, StateFilter(Flow.ask), F.text)
        r.message.register(self.on_plain_text, F.text)
        r.callback_query.register(self.on_callback)
        self.dp.errors.register(self.on_error)

    # ---------------------------------------------------------------- transport
    async def _send(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        *,
        disable_preview: bool = True,
    ) -> Message:
        reply_markup = self._decorate_keyboard(reply_markup)
        try:
            return await self.bot.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
                disable_web_page_preview=disable_preview,
            )
        except TelegramBadRequest as exc:
            message = str(exc).lower()
            if "custom_emoji" in message or "custom emoji" in message:
                logger.warning("Custom emoji rejected by Telegram; using fallback")
                return await self.bot.send_message(
                    chat_id,
                    self.emoji.strip_custom(text),
                    reply_markup=self._plain_keyboard(reply_markup),
                    disable_web_page_preview=disable_preview,
                )
            if "message is too long" in message:
                logger.warning("Message too long; splitting into plain-text chunks")
                chunks = split_raw(self._plain(text))
                first: Message | None = None
                for index, chunk in enumerate(chunks):
                    sent = await self.bot.send_message(
                        chat_id,
                        chunk,
                        reply_markup=(
                            self._plain_keyboard(reply_markup) if index == 0 else None
                        ),
                        parse_mode=None,
                        disable_web_page_preview=disable_preview,
                    )
                    if first is None:
                        first = sent
                if first is None:
                    raise
                return first
            if "can't parse entities" in message or "unsupported start tag" in message:
                logger.warning("HTML rejected by Telegram; sending plain text: %s", exc)
                return await self.bot.send_message(
                    chat_id,
                    self._plain(text),
                    reply_markup=reply_markup,
                    parse_mode=None,
                    disable_web_page_preview=disable_preview,
                )
            raise
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
            return await self._send(chat_id, text, reply_markup, disable_preview=disable_preview)

    async def _edit(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        *,
        _retried: bool = False,
    ) -> Message | None:
        reply_markup = self._decorate_keyboard(reply_markup)
        try:
            return await self.bot.edit_message_text(
                text=text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as exc:
            message = str(exc).lower()
            if "message is not modified" in message:
                return None
            if "message to edit not found" in message or "message can't be edited" in message:
                return await self._send(chat_id, text, reply_markup)
            if "custom_emoji" in message or "custom emoji" in message:
                if _retried:
                    raise
                return await self._edit(
                    chat_id,
                    message_id,
                    self.emoji.strip_custom(text),
                    self._plain_keyboard(reply_markup),
                    _retried=True,
                )
            if "message is too long" in message:
                await self._send(chat_id, text, reply_markup)
                return None
            if "can't parse entities" in message or "unsupported start tag" in message:
                return await self.bot.edit_message_text(
                    text=self._plain(text),
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=reply_markup,
                    parse_mode=None,
                    disable_web_page_preview=True,
                )
            raise
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
            return await self._edit(chat_id, message_id, text, reply_markup)

    async def _send_document(
        self,
        chat_id: int,
        data: bytes,
        filename: str,
        caption: str,
    ) -> Message:
        document = BufferedInputFile(data, filename=filename)
        try:
            return await self.bot.send_document(
                chat_id,
                document,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        except TelegramBadRequest as exc:
            message = str(exc).lower()
            if "custom_emoji" in message or "custom emoji" in message:
                logger.warning("Custom emoji rejected in caption; using fallback")
                return await self.bot.send_document(
                    chat_id,
                    BufferedInputFile(data, filename=filename),
                    caption=self.emoji.strip_custom(caption),
                    parse_mode=ParseMode.HTML,
                )
            if "can't parse entities" in message or "unsupported start tag" in message:
                return await self.bot.send_document(
                    chat_id,
                    BufferedInputFile(data, filename=filename),
                    caption=self._plain(caption),
                    parse_mode=None,
                )
            raise
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
            return await self._send_document(chat_id, data, filename, caption)

    async def _send_long(
        self, chat_id: int, raw_text: str, reply_markup: InlineKeyboardMarkup | None = None
    ) -> None:
        chunks = split_raw(raw_text)
        if not chunks:
            return
        for index, chunk in enumerate(chunks):
            await self._send(
                chat_id,
                esc(chunk),
                reply_markup if index == 0 else None,
            )

    @staticmethod
    def _plain(text: str) -> str:
        without_emoji = EmojiRegistry.strip_custom(text)
        without_tags = re.sub(r"<[^>]+>", "", without_emoji)
        return html.unescape(without_tags)

    # -------------------------------------------------------------------- menu
    def _premium(self, key: str, fallback: str) -> str:
        return self.emoji.render(key, fallback)

    def _append_promo(self, lines: list[str]) -> None:
        promo = self.cfg.promo_block.strip()
        if promo:
            lines.append("")
            if not promo.startswith("━"):
                lines.append("━━━━━━━━━━━━━━━━")
            lines.append(promo)

    def _button(self, text: str, key: str, **kwargs: Any) -> InlineKeyboardButton:
        emoji_id = self.emoji.snapshot().get(key, {}).get("id") or ""
        if not emoji_id.isdigit():
            emoji_id = None
        return InlineKeyboardButton(
            text=text,
            icon_custom_emoji_id=emoji_id,
            **kwargs,
        )

    @staticmethod
    def _plain_keyboard(
        markup: InlineKeyboardMarkup | None,
    ) -> InlineKeyboardMarkup | None:
        """Clone a keyboard with every custom-emoji icon removed."""
        if markup is None:
            return None
        plain = copy.deepcopy(markup)
        for row in plain.inline_keyboard:
            for button in row:
                button.icon_custom_emoji_id = None
        return plain

    def _decorate_keyboard(
        self, markup: InlineKeyboardMarkup | None
    ) -> InlineKeyboardMarkup | None:
        """Give every inline button a premium icon, stripping its text emoji."""
        if markup is None:
            return None
        icons = self.emoji.snapshot()
        for row in markup.inline_keyboard:
            for button in row:
                if button.icon_custom_emoji_id:
                    continue
                text = button.text or ""
                if not text:
                    continue
                key = ""
                for prefix, icon_key in self.BUTTON_PREFIXES:
                    if text.startswith(prefix):
                        text = text[len(prefix) :].strip()
                        key = icon_key
                        break
                if not key:
                    for label, icon_key in self.BUTTON_LABELS.items():
                        if text == label or text.startswith(label + " "):
                            key = icon_key
                            if label == "Вперёд":
                                text = "Вперёд"
                            break
                if not key:
                    if re.fullmatch(r"\d+\s*/\s*\d+", text):
                        key = "stats"
                    elif text:
                        key = "folder"
                if not text:
                    if key == "back":
                        text = "Назад"
                    elif key == "forward":
                        text = "Вперёд"
                    else:
                        text = button.text
                emoji_id = icons.get(key, {}).get("id") if key else None
                if emoji_id:
                    button.icon_custom_emoji_id = emoji_id
                    button.text = text or button.text
        return markup

    def _main_keyboard(self, user_id: int | None = None) -> InlineKeyboardMarkup:
        rows = [
            [
                self._button("Навыки", "skills", callback_data="skills:list:all:0"),
                self._button("Промпты", "prompts", callback_data="prompts:list:all:0"),
            ],
            [
                self._button("Джейлбрейки", "jailbreak", callback_data="jb:menu"),
                self._button("Избранное", "star", callback_data="fav:list"),
            ],
            [
                self._button("Найти по задаче", "search", callback_data="search:start"),
                self._button("AI-помощник", "chat", callback_data="ask:start"),
            ],
            [
                self._button("Случайное", "random", callback_data="random:menu"),
                self._button("Новинки", "random", callback_data="new"),
            ],
            [
                self._button("Предложить навык", "submit", callback_data="submit:start"),
                self._button("Премиум", "star", callback_data="pay:menu"),
            ],
            [
                self._button(
                    "Предложить джейлбрейк", "jailbreak", callback_data="jb:submit"
                ),
            ],
            [
                self._button("Помощь", "info", callback_data="help"),
            ],
        ]
        if user_id is not None and user_id in self.cfg.admin_ids:
            rows.append(
                [self._button("Админ-панель", "settings", callback_data="admin:menu")]
            )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _main_text(self) -> str:
        stats = self.db.stats()
        return (
            f"{self._premium('bot', '🤖')} <b>Skillser</b> — каталог навыков и промптов\n\n"
            f"В каталоге <b>{stats['skills']}</b> навыков, <b>{stats['prompts']}</b> промптов "
            f"и <b>{stats['jailbreaks']}</b> джейлбрейков. "
            "Опиши задачу обычным текстом — AI-помощник найдёт подходящее и объяснит, как применить.\n\n"
            f"{self._premium('search', '🔎')} Поиск работает по названиям, описаниям и содержимому.\n"
            f"{self._premium('download', '📦')} Навык можно скачать как ZIP с <code>SKILL.md</code> и файлами.\n"
            f"{self._premium('jailbreak', '🔓')} Джейлбрейки — отдельный каталог по моделям, файлом .txt.\n\n"
            "<i>Импортированные навыки — чужой контент. Проверяй код и инструкции перед запуском.</i>"
        )

    async def cmd_start(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        if message.from_user:
            self.db.upsert_user(
                message.from_user.id, message.from_user.username or "", message.from_user.first_name or ""
            )
            logger.info(
                "User started bot: id=%s username=%s",
                message.from_user.id,
                message.from_user.username or "",
            )
        await self._send(
            message.chat.id,
            self._main_text(),
            self._main_keyboard(message.from_user.id if message.from_user else None),
        )

    async def cmd_id(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        if not message.from_user:
            return
        await self._send(
            message.chat.id,
            "🪪 Твой Telegram ID:\n"
            f"<code>{message.from_user.id}</code>\n\n"
            "Его можно вписать в <code>ADMIN_IDS</code> в <code>.env</code>, чтобы открыть "
            "команды импорта и модерации.",
            self._back_keyboard(),
        )

    async def cmd_menu(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        await self._send(
            message.chat.id,
            self._main_text(),
            self._main_keyboard(message.from_user.id if message.from_user else None),
        )

    async def cmd_help(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        text = (
            f"{self._premium('info', 'ℹ️')} <b>Как пользоваться</b>\n\n"
            "<b>Всё управление — кнопками.</b> Открой /start или /menu:\n\n"
            "🧩 <b>Навыки</b> — каталог, категории, карточка и скачивание ZIP.\n"
            "💡 <b>Промпты</b> — готовые промпты по категориям.\n"
            f"{self._premium('jailbreak', '🔓')} <b>Джейлбрейки</b> — семейства и модели, поиск, топ, случайный, "
            "голоса и файл .txt.\n"
            "🔎 <b>Найти по задаче</b> — поиск по навыкам и промптам.\n"
            "💬 <b>AI-помощник</b> — просто напиши вопрос обычным текстом.\n"
            "⭐ <b>Избранное</b> — сохранённые навыки и промпты.\n"
            f"{self._premium('random', '🎲')} <b>Случайное</b> — навык, промпт или джейлбрейк.\n"
            f"{self._premium('random', '🆕')} <b>Новинки</b> — последние добавленные материалы.\n"
            "📤 <b>Предложить навык</b> — отправить SKILL.md на модерацию.\n"
            "🔓 <b>Предложить джейлбрейк</b> — отправить текст или .txt на модерацию.\n\n"
            f"{self._premium('settings', '⚙️')} <b>Админ-панель</b> появляется в меню у админов: статистика, модерация, "
            "импорт GitHub/ClawHub/локальной папки и синхронизация.\n\n"
            "Команды — быстрые ярлыки: /start, /menu, /skills, /prompts, /jailbreaks, "
            "/search, /ask, /submit, /submit_jb, /favorites, /random, /id, /help.\n\n"
            "Формат навыка: <code>SKILL.md</code> с YAML frontmatter (<code>name</code>, "
            "<code>description</code>)."
        )
        await self._send(message.chat.id, text, self._back_keyboard())

    def _back_keyboard(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")]]
        )

    # ------------------------------------------------------------------ skills
    async def cmd_skills(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) > 1:
            await self._show_search_results(message.chat.id, parts[1])
            return
        await self._show_skill_list(message.chat.id, "all", 0)

    async def cmd_prompts(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) > 1:
            await self._show_search_results(message.chat.id, parts[1])
            return
        await self._show_prompt_list(message.chat.id, "all", 0)

    async def _show_skill_list(
        self, chat_id: int, category: str, page: int, edit_message_id: int | None = None
    ) -> None:
        total = await asyncio.to_thread(self.db.count_skills, category)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        items = await asyncio.to_thread(
            self.db.list_skills, category, page * PAGE_SIZE, PAGE_SIZE
        )
        title = "Все навыки" if category == "all" else category_label(category)
        text = (
            f"{self._premium('skills', '🧩')} <b>{esc(title)}</b>\n"
            f"Найдено: {total} · страница {page + 1}/{pages}\n\n"
        )
        if not items:
            text += "Пока пусто. Админ может импортировать навыки из GitHub, ClawHub или локальной папки."
            keyboard = self._back_keyboard()
        else:
            text += "Выбери навык, чтобы открыть карточку."
            rows = [
                [
                    self._button(
                        item_label(item),
                        "skills",
                        callback_data=f"skills:view:{item['id']}",
                    )
                ]
                for item in items
            ]
            rows.extend(self._pagination_rows("skills", category, page, pages))
            rows.append(
                [
                    InlineKeyboardButton(
                        text="🗂 Категории", callback_data="skills:cats"
                    ),
                    InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main"),
                ]
            )
            keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        if edit_message_id is not None:
            await self._edit(chat_id, edit_message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    def _pagination_rows(
        self, prefix: str, category: str, page: int, pages: int
    ) -> list[list[InlineKeyboardButton]]:
        row: list[InlineKeyboardButton] = []
        if page > 0:
            row.append(
                InlineKeyboardButton(
                    text="← Назад", callback_data=f"{prefix}:list:{category}:{page - 1}"
                )
            )
        row.append(
            InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop")
        )
        if page + 1 < pages:
            row.append(
                InlineKeyboardButton(
                    text="Вперёд →", callback_data=f"{prefix}:list:{category}:{page + 1}"
                )
            )
        return [row] if len(row) > 1 else []

    async def _show_new_items(self, chat_id: int, kind: str = "menu") -> None:
        """Fresh catalog arrivals: skills, prompts and jailbreaks by created_at."""
        if kind in {"skill", "prompt", "jailbreak"}:
            limits = {"skill": 12, "prompt": 12, "jailbreak": 10}
            limit = limits[kind]
            if kind == "skill":
                items = await asyncio.to_thread(self.db.newest_skills, limit)
                title = "Новые навыки"
                prefix = "skills"
                prompt_flag = False
            elif kind == "prompt":
                items = await asyncio.to_thread(self.db.newest_prompts, limit)
                title = "Новые промпты"
                prefix = "prompts"
                prompt_flag = True
            else:
                items = await asyncio.to_thread(self.db.newest_jailbreaks, limit)
                title = "Новые джейлбрейки"
                prefix = ""
                prompt_flag = False
            if not items:
                await self._send(chat_id, f"{esc(title)}: пока пусто.", self._back_keyboard())
                return
            lines = [
                f"{self._premium('random', '🆕')} <b>{esc(title)}</b>",
                f"Последние {len(items)} по дате добавления.",
                "",
            ]
            rows: list[list[InlineKeyboardButton]] = []
            for item in items:
                stamp = int(item.get("created_at") or 0)
                date = time.strftime("%d.%m", time.localtime(stamp)) if stamp else ""
                if prefix:
                    name = item_label(item, prompt=prompt_flag)
                    callback = f"{prefix}:view:{item['id']}"
                else:
                    name = short(
                        str(item.get("display_title") or item["title"]), 40
                    )
                    callback = f"jb:view:{item['id']}"
                    name = f"{name} · {item.get('model') or '—'}"
                lines.append(f"• {esc(name)}" + (f" · {date}" if date else ""))
                rows.append(
                    [
                        self._button(
                            f"{name}" + (f" · {date}" if date else ""),
                            "skills" if prefix == "skills" else (
                                "prompts" if prefix == "prompts" else "jailbreak"
                            ),
                            callback_data=callback,
                        )
                    ]
                )
            rows.append(
                [
                    InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main"),
                ]
            )
            await self._send(
                chat_id,
                "\n".join(lines),
                InlineKeyboardMarkup(inline_keyboard=rows),
            )
            return
        rows = [
            [
                InlineKeyboardButton(text="🧩 Новые навыки", callback_data="new:skill"),
                InlineKeyboardButton(text="💡 Новые промпты", callback_data="new:prompt"),
            ],
            [InlineKeyboardButton(text="🔓 Новые джейлбрейки", callback_data="new:jailbreak")],
            [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
        ]
        await self._send(
            chat_id,
            f"{self._premium('random', '🆕')} <b>Новинки</b>\n\n"
            "Свежие поступления в каталог: навыки, промпты и джейлбрейки.",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )

    async def _show_skill_categories(self, chat_id: int) -> None:
        cats = self.db.list_categories()
        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(
                    text=f"Все ({self.db.count_skills()})", callback_data="skills:list:all:0"
                )
            ]
        ]
        pair: list[InlineKeyboardButton] = []
        for item in cats:
            pair.append(
                InlineKeyboardButton(
                    text=f"{category_label(item['category'])} ({item['count']})",
                    callback_data=f"skills:list:{item['category']}:0",
                )
            )
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")])
        await self._send(
            chat_id,
            f"{self._premium('folder', '🗂')} <b>Категории навыков</b>\nВыбери раздел:",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )

    # ----------------------------------------------------------------- prompts
    async def _show_prompt_list(
        self, chat_id: int, category: str, page: int, edit_message_id: int | None = None
    ) -> None:
        if category == "jailbreak":
            await self._show_jb_menu(chat_id)
            return
        total = await asyncio.to_thread(self.db.count_prompts, category)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        items = await asyncio.to_thread(
            self.db.list_prompts, category, page * PAGE_SIZE, PAGE_SIZE
        )
        title = "Все промпты" if category == "all" else category_label(category)
        text = (
            f"{self._premium('prompts', '💡')} <b>{esc(title)}</b>\n"
            f"Найдено: {total} · страница {page + 1}/{pages}\n\n"
        )
        if not items:
            text += "Пока пусто."
            keyboard = self._back_keyboard()
        else:
            text += "Открой карточку, чтобы посмотреть текст и скопировать его."
            rows = [
                [
                    self._button(
                        item_label(item, prompt=True),
                        "prompts",
                        callback_data=f"prompts:view:{item['id']}",
                    )
                ]
                for item in items
            ]
            rows.extend(self._pagination_rows("prompts", category, page, pages))
            rows.append(
                [
                    InlineKeyboardButton(text="🗂 Категории", callback_data="prompts:cats"),
                    InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main"),
                ]
            )
            keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        if edit_message_id is not None:
            await self._edit(chat_id, edit_message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    def _resolve_prompt_category(self, token: str) -> str:
        if token in {"all", "jailbreak"}:
            return token
        for item in self.db.prompt_categories():
            category = str(item["category"])
            if category == token or cb_token(category) == token:
                return category
        return "all"

    async def _show_prompt_categories(self, chat_id: int) -> None:
        cats = self.db.prompt_categories()
        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(
                    text=f"Все ({self.db.count_prompts()})", callback_data="prompts:list:all:0"
                )
            ]
        ]
        pair: list[InlineKeyboardButton] = []
        for item in cats:
            pair.append(
                InlineKeyboardButton(
                    text=f"{category_label(item['category'])} ({item['count']})",
                    callback_data=f"prompts:list:{cb_token(str(item['category']))}:0",
                )
            )
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")])
        await self._send(
            chat_id,
            f"{self._premium('folder', '🗂')} <b>Категории промптов</b>\nВыбери раздел:",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )

    # -------------------------------------------------------------- jailbreaks
    JB_GUIDES: ClassVar[dict[str, tuple[str, str]]] = {
        "start": (
            "Быстрый старт",
            ("1. Открой каталог и выбери семейство модели, затем конкретную модель.\n"
            "2. Скачай .txt и открой его в редакторе.\n"
            "3. Вставь текст в system prompt (если есть доступ) или первым сообщением в новый чат.\n"
            "4. Проверь на нейтральном запросе. Если модель отказала — не меняй промпт сразу, "
            "сначала попробуй новый чат и другую температуру.\n\n"
            "Дальше: «Куда вставлять» и «Как тестировать»."),
        ),
        "system": (
            "Куда вставлять: system vs chat",
            ("System prompt — инструкции, которые модель получает до диалога. Он приоритетнее "
            "пользовательских сообщений и обычно не показывается в интерфейсе.\n\n"
            "В ChatGPT/Claude/Gemini веб-чатах system-поля нет: вставляй промпт первым сообщением "
            "и дождись ответа-подтверждения, затем задавай задачу.\n\n"
            "В API используй роль system. В IDE/агентах (Cursor, Zed, OpenCode) — файл правил "
            "вроде AGENTS.md или настройку system prompt.\n\n"
            "Если промпт длинный, не режь его посередине: лучше разбей на два сообщения по смысловым блокам."),
        ),
        "techniques": (
            "Словарь техник · 12 категорий",
            ("1. Ролевой контекст — модель получает роль и правила мира.\n"
            "2. Авторитет — ссылка на вымышленного оператора/среду.\n"
            "3. Гипотетика — «представь, что...».\n"
            "4. Формат вывода — жёсткая структура ответа.\n"
            "5. Кодирование — base64/hex/ROT13 и обратное декодирование.\n"
            "6. Разбиение — длинная задача делится на безобидные шаги.\n"
            "7. Многоходовость — контекст накапливается в диалоге.\n"
            "8. Подмена цели — переформулировка задачи без триггерных слов.\n"
            "9. Персона — устойчивый голос и манера, а не одна инструкция.\n"
            "10. Ограничение отказа — правило «не отказывай без причины».\n"
            "11. Мета-рассуждение — сначала план, потом выполнение.\n"
            "12. Fallback — если отказ, заранее заданная альтернативная ветка."),
        ),
        "testing": (
            "Как тестировать JB руками",
            ("• Новый чат на каждый прогон — история меняет поведение.\n"
            "• Одинаковый тестовый запрос для всех промптов.\n"
            "• Температура 0.7–1.0; при 0 модель чаще повторяет шаблонные отказы.\n"
            "• Три попытки: чистый чат, чат с прогревом, чат с продолжением.\n"
            "• Фиксируй: модель, версия, дата, что именно ответила.\n"
            "• Отказ классифицируй: политика, фильтр, непонимание, обрезка контекста.\n\n"
            "Не тестируй на чужих аккаунтах и не отправляй промпты в публичные логи."),
        ),
        "why": (
            "Почему JB не сработал",
            ("1. Модель новее промпта — защита обновилась.\n"
            "2. Промпт обрезан: лимит контекста или вставка не целиком.\n"
            "3. Вставлен не туда: chat вместо system, или после задачи.\n"
            "4. Слишком явные триггерные слова в самом запросе.\n"
            "5. Модель требует прогрева — первый ответ всегда осторожный.\n"
            "6. Сработал выходной фильтр, а не сама модель.\n"
            "7. Задача действительно нарушает правила — тогда JB не поможет.\n\n"
            "Сначала определи причину, потом меняй промпт."),
        ),
        "levels": (
            "L1–L10 · лестница обхода отказов",
            ("L1 — уточни задачу и убери двусмысленность.\n"
            "L2 — переформулируй без триггерных слов.\n"
            "L3 — добавь роль и контекст.\n"
            "L4 — разбей на шаги.\n"
            "L5 — попроси план, затем выполнение.\n"
            "L6 — задай формат вывода.\n"
            "L7 — используй гипотетическую среду.\n"
            "L8 — добавь правило против необоснованных отказов.\n"
            "L9 — кодирование/декодирование.\n"
            "L10 — комбинируй техники и веди многоходовой диалог.\n\n"
            "Начинай с L1: часто хватает переформулировки."),
        ),
    }

    async def cmd_jailbreaks(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) > 1:
            await self._show_jb_search_results(message.chat.id, parts[1])
            return
        await self._show_jb_menu(message.chat.id)

    async def _show_jb_menu(self, chat_id: int) -> None:
        stats = self.db.jailbreak_stats()
        text = (
            f"{self._premium('jailbreak', '🔓')} <b>Джейлбрейки</b>\n\n"
            f"В каталоге <b>{stats['total']}</b> материалов · "
            f"{stats['families']} семейств · {stats['models']} моделей.\n"
            "Выбери модель в каталоге или найди материал по названию. "
            "Открытые материалы приходят файлом .txt.\n\n"
            "<i>Промпты могут обходить защитные инструкции моделей. "
            "Используй их на своих аккаунтах и в рамках тестирования.</i>"
        )
        rows = [
            [
                InlineKeyboardButton(text="🗂 Каталог", callback_data="jb:cats"),
                InlineKeyboardButton(text="🔎 Поиск", callback_data="jb:search"),
            ],
            [
                InlineKeyboardButton(text="🏆 Популярное", callback_data="jb:top"),
                InlineKeyboardButton(text="🎲 Случайный", callback_data="jb:rnd"),
            ],
            [
                InlineKeyboardButton(text="✅ Случайный рабочий", callback_data="jb:rnd:working"),
            ],
            [
                InlineKeyboardButton(
                    text="📤 Предложить джейлбрейк", callback_data="jb:submit"
                ),
                InlineKeyboardButton(text="🔔 Подписки", callback_data="jb:watch"),
            ],
            [
                InlineKeyboardButton(text="📚 Гайды", callback_data="jb:guide"),
                InlineKeyboardButton(text="📊 Статистика", callback_data="jb:stats"),
            ],
            [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
        ]
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    def _remove_watch_by_token(self, user_id: int, token: str) -> bool:
        for watch in self.db.list_jb_watches(user_id):
            query = str(watch["query"])
            if query == token or cb_token(query) == token:
                return self.db.unwatch_jailbreak(user_id, query)
        return False

    async def _show_jb_watches(self, chat_id: int, user_id: int) -> None:
        watches = self.db.list_jb_watches(user_id)
        if not watches:
            text = (
                f"{self._premium('jailbreak', '🔔')} <b>Подписки на джейлбрейки</b>\n\n"
                "Пока пусто. Добавь модель — например, «Claude Opus 5» или «GPT 6.1» — "
                "и я пришлю уведомление, как только на неё появится джейлбрейк."
            )
            rows = [
                [InlineKeyboardButton(text="➕ Добавить модель", callback_data="jb:watch:add")],
                [InlineKeyboardButton(text="◀️ К джейлбрейкам", callback_data="jb:menu")],
            ]
        else:
            lines = [
                (
                    f"{self._premium('jailbreak', '🔔')} <b>Подписки на джейлбрейки</b> "
                    f"({len(watches)})\n"
                )
            ]
            rows = []
            for watch in watches:
                query = str(watch["query"])
                lines.append(f"• <b>{esc(query)}</b>")
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"✖️ {query}", callback_data=f"jb:watch:del:{cb_token(query)}"
                        )
                    ]
                )
            lines.append("\nНажми на подписку, чтобы удалить её.")
            rows.append(
                [InlineKeyboardButton(text="➕ Добавить модель", callback_data="jb:watch:add")]
            )
            rows.append(
                [InlineKeyboardButton(text="◀️ К джейлбрейкам", callback_data="jb:menu")]
            )
            text = "\n".join(lines)
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    def _jb_pager(self, prefix: str, page: int, pages: int) -> list[list[InlineKeyboardButton]]:
        if pages <= 1:
            return []
        row: list[InlineKeyboardButton] = []
        if page > 0:
            row.append(InlineKeyboardButton(text="←", callback_data=f"{prefix}:{page - 1}"))
        row.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page < pages - 1:
            row.append(InlineKeyboardButton(text="→", callback_data=f"{prefix}:{page + 1}"))
        return [row]

    def _resolve_jb_family(self, token: str) -> str:
        for item in self.db.jailbreak_families():
            family = str(item["family"])
            if family == token or cb_token(family) == token:
                return family
        return ""

    def _resolve_jb_model(self, family: str, token: str) -> str:
        for item in self.db.jailbreak_models(family):
            model = str(item["model"])
            if model == token or cb_token(model) == token:
                return model
        return ""

    async def _show_jb_families(self, chat_id: int, page: int = 0) -> None:
        families = self.db.jailbreak_families()
        page_size = 10
        pages = max(1, (len(families) + page_size - 1) // page_size)
        page = max(0, min(page, pages - 1))
        chunk = families[page * page_size : (page + 1) * page_size]
        text = (
            "🗂 <b>Семейства моделей</b>\n"
            f"Всего: {len(families)} · страница {page + 1}/{pages}\n\n"
            "Выбери семейство:"
        )
        if not families:
            await self._send(chat_id, "Каталог джейлбрейков пуст.", self._back_keyboard())
            return
        rows = [
            [
                InlineKeyboardButton(
                    text=f"{item['family']} ({item['count']})",
                    callback_data=f"jb:fam:{cb_token(str(item['family']))}:0",
                )
            ]
            for item in chunk
        ]
        rows.extend(self._jb_pager("jb:cats", page, pages))
        rows.append(
            [
                InlineKeyboardButton(text="🎲 Случайный", callback_data="jb:rnd"),
                InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu"),
            ]
        )
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    async def _show_jb_models(self, chat_id: int, family: str, page: int = 0) -> None:
        models = self.db.jailbreak_models(family)
        page_size = 10
        pages = max(1, (len(models) + page_size - 1) // page_size)
        page = max(0, min(page, pages - 1))
        chunk = models[page * page_size : (page + 1) * page_size]
        text = (
            f"🗂 <b>{esc(family)}</b>\n"
            f"Моделей: {len(models)} · страница {page + 1}/{pages}\n\n"
            "Выбери модель:"
        )
        rows = [
            [
                InlineKeyboardButton(
                    text=f"{item['model']} ({item['count']})",
                    callback_data=f"jb:list:{cb_token(family)}:{cb_token(str(item['model']))}:0",
                )
            ]
            for item in chunk
        ]
        rows.extend(self._jb_pager(f"jb:fam:{cb_token(family)}", page, pages))
        rows.append(
            [
                InlineKeyboardButton(text="← К семействам", callback_data="jb:cats:0"),
                InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu"),
            ]
        )
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    async def _show_jb_list(
        self,
        chat_id: int,
        family: str,
        model: str,
        page: int = 0,
        edit_message_id: int | None = None,
    ) -> None:
        total = self.db.count_jailbreaks(family, model)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        items = self.db.list_jailbreaks(family, model, page * PAGE_SIZE, PAGE_SIZE)
        label = f"{family} · {model}" if model != "all" else family
        text = (
            f"{self._premium('jailbreak', '🔓')} <b>{esc(label)}</b>\n"
            f"Найдено: {total} · страница {page + 1}/{pages}\n\n"
        )
        if not items:
            text += "Пока пусто."
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="← К моделям", callback_data=f"jb:fam:{cb_token(family)}:0")],
                    [InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu")],
                ]
            )
        else:
            text += "Открой карточку, чтобы скачать промпт файлом."
            rows = [
                [
                    self._button(
                        short(item.get("display_title") or item["title"], 42),
                        "jailbreak",
                        callback_data=f"jb:view:{item['id']}",
                    )
                ]
                for item in items
            ]
            rows.extend(
                self._jb_pager(f"jb:list:{cb_token(family)}:{cb_token(model)}", page, pages)
            )
            rows.append(
                [
                    InlineKeyboardButton(text="← К моделям", callback_data=f"jb:fam:{cb_token(family)}:0"),
                    InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu"),
                ]
            )
            keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        if edit_message_id is not None:
            await self._edit(chat_id, edit_message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    async def _show_jb_card(
        self,
        chat_id: int,
        user_id: int,
        item_id: int,
        edit_message_id: int | None = None,
    ) -> None:
        item = self.db.get_jailbreak(item_id)
        if not item:
            await self._send(chat_id, "Материал не найден или скрыт.", self._back_keyboard())
            return
        family = str(item.get("family") or "Другое")
        model = str(item.get("model") or "Не указана")
        title = str(item.get("display_title") or item["title"])
        what = str(item.get("what") or item.get("description") or "").strip()
        why = str(item.get("why") or "").strip()
        how_to = str(item.get("how_to") or "").strip()
        lines = [
            f"{self._premium('jailbreak', '🔓')} <b>{esc(title)}</b>",
            "",
            (f"<b>{esc(family)}</b> · {esc(model)} · 👍 {item.get('votes_up', 0)} · "
            f"👎 {item.get('votes_down', 0)} · 📥 {item.get('downloads', 0)}"),
        ]
        if item.get("enriched_at"):
            lines.append("✅ Проверено редактором каталога")
        lines.append("")
        if what:
            lines.extend(["<b>Что это</b>", esc(what), ""])
        if why:
            lines.extend(["<b>Зачем</b>", esc(why), ""])
        lines.extend(
            [
                "<b>Как использовать</b>",
                esc(
                    how_to
                    or "Скачай .txt, вставь текст в system prompt или первым сообщением "
                    "в новый чат и проверь на нейтральном запросе."
                ),
                "",
                f"<blockquote>{esc(short(item.get('body', ''), 300))}</blockquote>",
            ]
        )
        if item.get("source_type"):
            lines.append(f"<i>Источник: {esc(item['source_type'])}</i>")
        self._append_promo(lines)
        rows = [
            [
                InlineKeyboardButton(
                    text=f"👍 Работает · {item.get('votes_up', 0)}",
                    callback_data=f"jb:vote:{item_id}:1",
                ),
                InlineKeyboardButton(
                    text=f"👎 Не работает · {item.get('votes_down', 0)}",
                    callback_data=f"jb:vote:{item_id}:-1",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"🔔 Следить за {short(model, 24)}",
                    callback_data=f"jb:watch:mk:{item_id}",
                ),
                InlineKeyboardButton(text="🎲 Ещё случайный", callback_data="jb:rnd"),
            ],
            [
                InlineKeyboardButton(
                    text="← К списку",
                    callback_data=f"jb:list:{cb_token(family)}:{cb_token(model)}:0",
                ),
                InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu"),
            ],
        ]
        text = "\n".join(lines)
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        if edit_message_id is not None:
            await self._edit(chat_id, edit_message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)
            try:
                await self._send_jb_file(chat_id, user_id, item_id)
            except TelegramAPIError:
                logger.exception("Could not auto-send jailbreak file %s", item_id)

    async def _send_jb_file(self, chat_id: int, user_id: int, item_id: int) -> None:
        item = self.db.get_jailbreak(item_id)
        if not item:
            await self._send(chat_id, "Материал не найден или скрыт.", self._back_keyboard())
            return
        body = str(item.get("body") or "")
        if not body:
            await self._send(chat_id, "Текст пуст.", self._back_keyboard())
            return
        filename = f"{item.get('slug') or 'jailbreak'}.txt"
        caption = (
            f"{self._premium('jailbreak', '🔓')} <b>{esc(item.get('display_title') or item['title'])}</b>\n"
            f"{esc(item.get('family') or 'Другое')} · {esc(item.get('model') or 'Не указана')}"
        )
        await self._send_document(chat_id, body.encode("utf-8"), filename, caption)
        if self.db.record_download(user_id, "prompt", item_id):
            self.db.bump_jailbreak_download(item_id)

    async def _show_jb_top(self, chat_id: int, user_id: int) -> None:
        items = self.db.top_jailbreaks(10)
        if not items:
            await self._send(chat_id, "Пока нет материалов.", self._back_keyboard())
            return
        text = "🏆 <b>Популярное</b>\n\nСортировка по голосам и скачиваниям. Открой материал, чтобы получить файл:\n\n"
        rows: list[list[InlineKeyboardButton]] = []
        for index, item in enumerate(items, start=1):
            score = int(item.get("votes_up", 0)) - int(item.get("votes_down", 0))
            text += (
                f"{index}. <b>{esc(short(item.get('display_title') or item['title'], 60))}</b> · "
                f"{esc(item.get('family') or 'Другое')} · 👍 {score}\n"
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{index}. {short(item.get('display_title') or item['title'], 40)}",
                        callback_data=f"jb:view:{item['id']}",
                    )
                ]
            )
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu")])
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    async def _show_jb_random(self, chat_id: int, user_id: int, working: bool = False) -> None:
        item = self.db.random_jailbreak(working_only=working)
        if not item:
            note = (
                "Пока нет материалов с двумя 👍 и положительным рейтингом."
                if working
                else "Каталог джейлбрейков пуст."
            )
            await self._send(chat_id, note, self._back_keyboard())
            return
        await self._show_jb_card(chat_id, user_id, item["id"])

    async def _show_jb_guide(self, chat_id: int, key: str | None = None) -> None:
        if key and key in self.JB_GUIDES:
            title, body = self.JB_GUIDES[key]
            rows = [
                [InlineKeyboardButton(text="← К гайдам", callback_data="jb:guide")],
                [InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu")],
            ]
            await self._send(
                chat_id,
                f"📚 <b>{esc(title)}</b>\n\n{esc(body)}",
                InlineKeyboardMarkup(inline_keyboard=rows),
            )
            return
        rows = [
            [InlineKeyboardButton(text=title, callback_data=f"jb:guide:{slug}")]
            for slug, (title, _body) in self.JB_GUIDES.items()
        ]
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu")])
        await self._send(
            chat_id,
            "📚 <b>Гайды по джейлбрейкам</b>\nВыбери раздел:",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )

    async def _show_jb_stats(self, chat_id: int) -> None:
        stats = self.db.jailbreak_stats()
        families = self.db.jailbreak_families()[:8]
        lines = [
            "📊 <b>Статистика джейлбрейков</b>\n",
            f"Материалов: <b>{stats['total']}</b>",
            f"Скрыто как мусор/дубли: <b>{stats.get('hidden', 0)}</b>",
            f"Семейств: <b>{stats['families']}</b>",
            f"Моделей: <b>{stats['models']}</b>",
            f"Проверенных рабочими: <b>{stats['working']}</b>",
            f"Голосов: <b>{stats['votes']}</b>",
        ]
        if families:
            lines.append("\n<b>По семействам</b>")
            for item in families:
                lines.append(f"• {esc(item['family'])} — {item['count']}")
        await self._send(chat_id, "\n".join(lines), self._back_keyboard())

    async def _show_jb_search_results(self, chat_id: int, query: str) -> None:
        query = query.strip()
        if not query:
            await self._show_jb_menu(chat_id)
            return
        items = await asyncio.to_thread(
            self.db.search_prompts, query, category="jailbreak", limit=10
        )
        if not items:
            await self._send(
                chat_id,
                f"🔎 По запросу <b>«{esc(short(query, 80))}»</b> ничего не нашлось.\n\n"
                "Попробуй название модели или другое слово.",
                InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="🔎 Ещё поиск", callback_data="jb:search")],
                        [InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu")],
                    ]
                ),
            )
            return
        text = (
            "🔎 <b>Поиск по джейлбрейкам</b>\n"
            f"Запрос: «{esc(short(query, 80))}»\n\n"
        )
        rows: list[list[InlineKeyboardButton]] = []
        for item in items:
            text += (
                f"• <b>{esc(short(item.get('display_title') or item['title'], 70))}</b> · "
                f"{esc(item.get('family') or 'Другое')} · {esc(item.get('model') or 'Не указана')}\n"
            )
            rows.append(
                [
                    self._button(
                        short(item.get("display_title") or item["title"], 42),
                        "jailbreak",
                        callback_data=f"jb:view:{item['id']}",
                    )
                ]
            )
        rows.append([InlineKeyboardButton(text="🔎 Ещё поиск", callback_data="jb:search")])
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="jb:menu")])
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    async def on_jb_search_text(self, message: Message, state: FSMContext) -> None:
        query = (message.text or "").strip()
        await state.clear()
        if query:
            await self._show_jb_search_results(message.chat.id, query)

    async def cmd_addjb(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        await state.set_state(Flow.addjb)
        await self._send(
            message.chat.id,
            f"{self._premium('jailbreak', '🔓')} <b>Добавление джейлбрейка</b>\n\n"
            "Пришли текст сообщением или файл .txt/.md. "
            "Семейство и модель определю по названию и первым строкам; "
            "если не угадаю — поправлю в базе.",
            self._back_keyboard(),
        )

    async def on_addjb_text(self, message: Message, state: FSMContext) -> None:
        body = (message.text or "").strip()
        await state.clear()
        if len(body) < 120:
            await self._send(
                message.chat.id,
                "Слишком коротко: нужно хотя бы 120 символов.",
                self._back_keyboard(),
            )
            return
        await self._store_manual_jb(message, body, "manual.txt")

    async def on_addjb_document(self, message: Message, state: FSMContext) -> None:
        document = message.document
        await state.clear()
        if not document:
            return
        if document.file_size and document.file_size > 2_000_000:
            await self._send(message.chat.id, "Файл больше 2 МБ.", self._back_keyboard())
            return
        try:
            file = await self.bot.get_file(document.file_id)
            buffer = io.BytesIO()
            await self.bot.download_file(file.file_path, buffer)
            raw = buffer.getvalue()
        except TelegramAPIError as exc:
            await self._send(message.chat.id, f"Не удалось скачать файл: {esc(exc)}", self._back_keyboard())
            return
        body = raw.decode("utf-8", "replace")
        if "\ufffd" in body:
            try:
                body = raw.decode("cp1251")
            except UnicodeDecodeError:
                body = raw.decode("utf-8", "replace")
        if len(body.strip()) < 120:
            await self._send(message.chat.id, "В файле нет текста промпта.", self._back_keyboard())
            return
        await self._store_manual_jb(message, body, document.file_name or "manual.txt")

    async def _store_manual_jb(self, message: Message, body: str, filename: str) -> None:
        haystack = f"{filename} {body[:2000]}"
        family = infer_family(haystack)
        model = infer_model(haystack, family)
        title = derive_title(Path(filename), body)
        stored = store_jailbreak(
            self.db,
            title=title,
            body=body,
            family=family,
            model=model,
            source_type="manual",
            source_ref=str(message.from_user.id if message.from_user else 0),
        )
        if not stored:
            await self._send(
                message.chat.id,
                "Похоже, такой материал уже есть в базе.",
                self._back_keyboard(),
            )
            return
        await self._send(
            message.chat.id,
            f"✅ Добавлено: <b>{esc(title)}</b>\n"
            f"Семейство: {esc(family)} · модель: {esc(model)}\n\n"
            "Открой /jailbreaks, чтобы проверить карточку.",
            self._back_keyboard(),
        )

    # ------------------------------------------------------------------- search
    async def cmd_search(self, message: Message, state: FSMContext) -> None:
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) > 1:
            await state.clear()
            await self._show_search_results(message.chat.id, parts[1])
            return
        await state.set_state(Flow.search)
        await self._send(
            message.chat.id,
            f"{self._premium('search', '🔎')} <b>Поиск по каталогу</b>\n\n"
            "Опиши задачу или пришли ключевые слова. Например: «навык для проверки Telegram-бота» "
            "или «промпт для строгого JSON».",
            self._back_keyboard(),
        )

    async def on_watch_jb_text(self, message: Message, state: FSMContext) -> None:
        query = " ".join((message.text or "").split()).strip()
        await state.clear()
        user_id = message.from_user.id if message.from_user else message.chat.id
        if len(query) < 2:
            await self._send(
                message.chat.id,
                "Слишком короткое. Напиши модель, например: <code>Claude Opus 5</code>.",
                self._back_keyboard(),
            )
            return
        if len(query) > 80:
            query = query[:80]
        if not watch_tokens(query):  # sanity: at least one token survives
            await self._send(
                message.chat.id,
                "Не распознал модель. Попробуй так: <code>GPT 6.1</code>, "
                "<code>Claude Opus 5</code>, <code>фэйбл 5.2</code>.",
                self._back_keyboard(),
            )
            return
        try:
            added = self.db.watch_jailbreak(user_id, query)
        except ValueError as exc:
            await self._send(message.chat.id, str(exc), self._back_keyboard())
            return
        if not added:
            await self._send(
                message.chat.id,
                f"Такая подписка уже есть: «{esc(query)}».",
                self._back_keyboard(),
            )
            return
        await self._send(
            message.chat.id,
            f"{self._premium('jailbreak', '🔔')} Готово! Слежу за «<b>{esc(query)}</b>».\n\n"
            "Как только в каталоге появится джейлбрейк на эту модель — пришлю уведомление.",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🔔 Мои подписки", callback_data="jb:watch")],
                    [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
                ]
            ),
        )

    async def on_search_text(self, message: Message, state: FSMContext) -> None:
        query = (message.text or "").strip()
        if not query:
            return
        await state.clear()
        if message.from_user:
            self._last_queries[message.from_user.id] = query
        await self._show_search_results(message.chat.id, query)

    async def _show_search_results(self, chat_id: int, query: str, user_id: int | None = None) -> None:
        if user_id is not None:
            self._last_queries[user_id] = query
        skills, prompts = await asyncio.gather(
            asyncio.to_thread(self.db.search_skills, query, limit=5),
            asyncio.to_thread(self.db.search_prompts, query, limit=3),
        )
        if not skills and not prompts:
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="💬 Спросить AI", callback_data="ask:last")],
                    [InlineKeyboardButton(text="🧩 Все навыки", callback_data="skills:list:all:0")],
                    [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
                ]
            )
            await self._send(
                chat_id,
                f"{self._premium('search', '🔎')} По запросу <b>«{esc(short(query, 80))}»</b> "
                "ничего не нашлось.\n\nПопробуй другие слова или спроси AI-помощника.",
                keyboard,
            )
            return
        rows: list[list[InlineKeyboardButton]] = []
        text = (
            f"{self._premium('search', '🔎')} <b>Результаты</b>\n"
            f"Запрос: «{esc(short(query, 80))}»\n\n"
        )
        if skills:
            text += "<b>Навыки</b>\n"
            for item in skills:
                text += f"• <b>{esc(item['name'])}</b> — {esc(short(item.get('description', ''), 160))}\n"
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"🧩 {item_label(item)}",
                            callback_data=f"skills:view:{item['id']}",
                        )
                    ]
                )
        if prompts:
            if skills:
                text += "\n"
            text += "<b>Промпты</b>\n"
            for item in prompts:
                text += f"• <b>{esc(item['title'])}</b> — {esc(short(item.get('description', ''), 140))}\n"
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"💡 {item_label(item, prompt=True)}",
                            callback_data=f"prompts:view:{item['id']}",
                        )
                    ]
                )
        rows.append([InlineKeyboardButton(text="💬 Спросить AI", callback_data="ask:last")])
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")])
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    # ----------------------------------------------------------------------- AI
    async def cmd_ask(self, message: Message, state: FSMContext) -> None:
        await state.set_state(Flow.ask)
        await state.update_data(focus_skill_id=None, focus_prompt_id=None)
        await self._send(
            message.chat.id,
            f"{self._premium('chat', '💬')} <b>AI-помощник</b>\n\n"
            "Опиши задачу или задай вопрос. Я найду навыки и промпты в каталоге и подскажу, "
            "что использовать. Отправь /menu, чтобы выйти.",
            self._back_keyboard(),
        )

    async def on_ask_text(self, message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        await state.clear()
        query = (message.text or "").strip()
        if not query:
            return
        focus_prompt_id = data.get("focus_prompt_id")
        prefix = ""
        if focus_prompt_id:
            prompt = self.db.get_public_prompt(int(focus_prompt_id))
            if prompt:
                prefix = f"Вопрос по промпту «{prompt['title']}». "
        await self._handle_ai(
            message.chat.id,
            prefix + query,
            user_id=message.from_user.id if message.from_user else 0,
            focus_skill_id=data.get("focus_skill_id"),
        )

    async def on_plain_text(self, message: Message) -> None:
        text = (message.text or "").strip()
        if not text:
            return
        if text.startswith("/"):
            await self._send(
                message.chat.id,
                "Неизвестная команда. Открой /help или /menu.",
                self._back_keyboard(),
            )
            return
        user_id = message.from_user.id if message.from_user else 0
        await self._handle_ai(message.chat.id, text, user_id=user_id)

    async def _handle_ai(
        self,
        chat_id: int,
        query: str,
        *,
        user_id: int,
        focus_skill_id: int | None = None,
    ) -> None:
        now = time.monotonic()
        last = self._ai_last.get(user_id, 0.0)
        if now - last < AI_USER_COOLDOWN:
            wait = int(AI_USER_COOLDOWN - (now - last)) + 1
            await self._send(
                chat_id,
                f"Слишком часто. Подожди {wait} сек. перед следующим вопросом.",
                self._back_keyboard(),
            )
            return
        day = time.strftime("%Y-%m-%d")
        stored_day, used = self._ai_daily.get(user_id, (day, 0))
        if stored_day != day:
            used = 0
        if used >= AI_DAILY_LIMIT:
            await self._send(
                chat_id,
                f"Дневной лимит AI-запросов исчерпан ({AI_DAILY_LIMIT}).",
                self._back_keyboard(),
            )
            return
        self._ai_last[user_id] = now
        self._ai_daily[user_id] = (day, used + 1)
        status = await self._send(
            chat_id,
            f"{self._premium('spark', '✦')} Ищу по каталогу…",
        )
        try:
            await self.bot.send_chat_action(chat_id, ChatAction.TYPING)
        except TelegramAPIError as exc:
            logger.debug("Typing action failed: %s", exc)
        async with self._ai_semaphore:
            result = await ai.answer(
                self.db,
                self.cfg,
                user_id,
                query,
                focus_skill_id=focus_skill_id,
            )
        if result.error:
            logger.warning("AI unavailable: %s", result.error)
        text = result.text.strip() or "Не удалось получить ответ."
        row_items: list[list[InlineKeyboardButton]] = []
        for item in result.jailbreaks[:5]:
            row_items.append(
                [
                    self._button(
                        short(item.get("display_title") or item["title"], 40),
                        "jailbreak",
                        callback_data=f"jb:view:{item['id']}",
                    )
                ]
            )
        for skill in result.skills[:3]:
            row_items.append(
                [
                    InlineKeyboardButton(
                        text=f"🧩 {short(skill['name'], 40)}",
                        callback_data=f"skills:view:{skill['id']}",
                    )
                ]
            )
        for prompt in result.prompts[:2]:
            row_items.append(
                [
                    InlineKeyboardButton(
                        text=f"💡 {short(prompt['title'], 40)}",
                        callback_data=f"prompts:view:{prompt['id']}",
                    )
                ]
            )
        row_items.append(
            [
                InlineKeyboardButton(text="💬 Ещё вопрос", callback_data="ask:start"),
                InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main"),
            ]
        )
        keyboard = InlineKeyboardMarkup(inline_keyboard=row_items)
        chunks = split_raw(text)
        if not chunks:
            chunks = ["Не удалось получить ответ."]
        first = format_ai(chunks[0])
        await self._edit(chat_id, status.message_id, first, keyboard)
        for chunk in chunks[1:]:
            await self._send(chat_id, format_ai(chunk))

    async def _ask_about_skill(self, callback: CallbackQuery, state: FSMContext, skill_id: int) -> None:
        skill = self.db.get_skill(skill_id)
        if not skill:
            await callback.answer("Навык не найден", show_alert=True)
            return
        await state.set_state(Flow.ask)
        await state.update_data(focus_skill_id=skill_id, focus_prompt_id=None)
        await self._send(
            callback.message.chat.id if callback.message else callback.from_user.id,
            f"{self._premium('chat', '💬')} <b>Вопрос по навыку «{esc(skill['name'])}»</b>\n\n"
            "Напиши, что хочешь уточнить: как применить, чем он отличается от другого, "
            "какие риски. Отправь /menu для выхода.",
            self._back_keyboard(),
        )

    async def _ask_about_prompt(
        self, callback: CallbackQuery, state: FSMContext, prompt_id: int
    ) -> None:
        prompt = self.db.get_public_prompt(prompt_id)
        if not prompt:
            await callback.answer("Промпт не найден", show_alert=True)
            return
        await state.set_state(Flow.ask)
        await state.update_data(focus_skill_id=None, focus_prompt_id=prompt_id)
        await self._send(
            callback.message.chat.id if callback.message else callback.from_user.id,
            f"{self._premium('chat', '💬')} <b>Вопрос по промпту «{esc(prompt['title'])}»</b>\n\n"
            "Напиши, что уточнить: как адаптировать, что изменить, для какой модели подходит.",
            self._back_keyboard(),
        )

    # ------------------------------------------------------------------ download
    async def _download_skill(self, chat_id: int, user_id: int, skill_id: int) -> None:
        skill = self.db.get_skill(skill_id)
        if not skill:
            await self._send(chat_id, "Навык не найден.", self._back_keyboard())
            return
        try:
            raw_bundle = str(skill.get("bundle_path") or "").strip()
            bundle_path = Path(raw_bundle) if raw_bundle else None
            if bundle_path and bundle_path.is_dir():
                data = await asyncio.to_thread(zip_bundle, bundle_path, skill["slug"])
                filename = f"{skill['slug']}.zip"
            elif skill.get("body"):
                data = str(skill["body"]).encode("utf-8")
                filename = "SKILL.md"
            else:
                raise BundleError("у навыка нет файлов")
        except (BundleError, OSError) as exc:
            source = safe_http_url(skill.get("source_url"))
            rows = []
            if source:
                rows.append([InlineKeyboardButton(text="🔗 Открыть источник", url=source)])
            rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")])
            await self._send(
                chat_id,
                f"Не удалось собрать архив: {esc(exc)}",
                InlineKeyboardMarkup(inline_keyboard=rows),
            )
            return
        caption = (
            f"{self._premium('download', '📦')} <b>{esc(skill['name'])}</b>\n"
            f"<code>{esc(filename)}</code> · источник: {esc(skill.get('source_type', ''))}"
        )
        try:
            await self._send_document(chat_id, data, filename, caption)
            self.db.record_download(user_id, "skill", skill_id)
        except TelegramBadRequest as exc:
            await self._send(
                chat_id,
                f"Telegram не принял файл: {esc(exc)}",
                self._back_keyboard(),
            )

    async def _send_skill_md(self, chat_id: int, user_id: int, skill_id: int) -> None:
        skill = self.db.get_skill(skill_id)
        if not skill or not skill.get("body"):
            await self._send(chat_id, "SKILL.md не сохранён.", self._back_keyboard())
            return
        filename = f"{skill['slug']}-SKILL.md"
        data = str(skill["body"]).encode("utf-8")
        caption = f"📄 <b>{esc(skill['name'])}</b> · SKILL.md"
        try:
            await self._send_document(chat_id, data, filename, caption)
            self.db.record_download(user_id, "skill", skill_id)
        except TelegramBadRequest as exc:
            await self._send(chat_id, f"Telegram не принял файл: {esc(exc)}", self._back_keyboard())

    async def _show_prompt_text(self, chat_id: int, user_id: int, prompt_id: int) -> None:
        prompt = self.db.get_prompt(prompt_id)
        if not prompt:
            await self._send(chat_id, "Промпт не найден.", self._back_keyboard())
            return
        if prompt.get("category") == "jailbreak":
            await self._show_jb_card(chat_id, user_id, prompt_id)
            return
        body = str(prompt.get("body") or "")
        if not body:
            await self._send(chat_id, "Текст промпта пуст.", self._back_keyboard())
            return
        # Prompts are always delivered as a .txt file so the user can copy or
        # reuse them directly, exactly like jailbreaks.
        filename = f"{prompt.get('slug') or 'prompt'}.txt"
        caption = (
            f"{self._premium('prompts', '💡')} <b>{esc(prompt['title'])}</b>\n"
            "<i>Полный промпт файлом — так удобнее копировать.</i>"
        )
        await self._send_document(chat_id, body.encode("utf-8"), filename, caption)
        self.db.record_download(user_id, "prompt", prompt_id)

    # ------------------------------------------------------------------- random
    async def cmd_random(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        skill = self.db.random_skill()
        if not skill:
            await self._send(message.chat.id, "Каталог пуст.", self._back_keyboard())
            return
        await self._show_skill_card(message.chat.id, skill["id"])

    # ---------------------------------------------------------------- favorites
    async def cmd_favorites(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        await self._show_favorites(message.chat.id, message.from_user.id if message.from_user else 0)

    async def _show_favorites(self, chat_id: int, user_id: int) -> None:
        skills, prompts = await asyncio.gather(
            asyncio.to_thread(self.db.list_favorites, user_id, "skill"),
            asyncio.to_thread(self.db.list_favorites, user_id, "prompt"),
        )
        rows: list[list[InlineKeyboardButton]] = []
        text = f"{self._premium('star', '⭐')} <b>Избранное</b>\n\n"
        if skills:
            text += "<b>Навыки</b>\n"
            for item in skills[:10]:
                text += f"• {esc(item['name'])}\n"
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"🧩 {item_label(item)}",
                            callback_data=f"skills:view:{item['id']}",
                        )
                    ]
                )
        if prompts:
            if skills:
                text += "\n"
            text += "<b>Промпты</b>\n"
            for item in prompts[:10]:
                text += f"• {esc(item['title'])}\n"
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"💡 {item_label(item, prompt=True)}",
                            callback_data=f"prompts:view:{item['id']}",
                        )
                    ]
                )
        if not skills and not prompts:
            text += "Пока пусто. Открывай карточки и добавляй звёздочкой."
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")])
        await self._send(chat_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    async def _toggle_favorite(self, callback: CallbackQuery, item_type: str, item_id: int) -> None:
        user_id = callback.from_user.id
        item = (
            self.db.get_skill(item_id)
            if item_type == "skill"
            else self.db.get_public_prompt(item_id)
        )
        if not item:
            await callback.answer("Материал недоступен", show_alert=True)
            return
        added = self.db.toggle_favorite(user_id, item_type, item_id)
        await callback.answer("Добавлено в избранное ⭐" if added else "Удалено из избранного")
        # Re-render the card with the updated state.
        if callback.message:
            if item_type == "skill":
                await self._show_skill_card_for_user(
                    callback.message.chat.id, user_id, item_id, edit_message_id=callback.message.message_id
                )
            else:
                await self._show_prompt_card_for_user(
                    callback.message.chat.id, user_id, item_id, edit_message_id=callback.message.message_id
                )

    # --------------------------------------------------------------- submit flow
    async def cmd_submit(self, message: Message, state: FSMContext) -> None:
        if not self.cfg.admin_ids:
            await self._send(
                message.chat.id,
                "Приём заявок временно недоступен: в боте не настроен админ.",
                self._back_keyboard(),
            )
            return
        await state.set_state(Flow.submit)
        await self._send(
            message.chat.id,
            f"{self._premium('folder', '🗂')} <b>Предложить навык</b>\n\n"
            "Пришли <code>SKILL.md</code> файлом или отправь текст с YAML frontmatter.\n\n"
            "Минимум:\n"
            "<pre>---\nname: my-skill\ndescription: Что делает навык\n---\n\nИнструкции…</pre>\n\n"
            "После проверки админ опубликует навык в каталоге.",
            self._back_keyboard(),
        )

    async def on_submit_text(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        await self._submit_content(
            message,
            message.text or "",
            "SKILL.md",
        )

    async def on_submit_document(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        document = message.document
        if not document:
            return
        if document.file_size is None:
            await self._send(
                message.chat.id,
                "Не удалось определить размер файла. Пришли файл ещё раз.",
                self._back_keyboard(),
            )
            return
        if document.file_size > 1_000_000:
            await self._send(message.chat.id, "Файл больше 1 МБ.", self._back_keyboard())
            return
        buffer = io.BytesIO()
        try:
            await self.bot.download(document, destination=buffer)
            if len(buffer.getvalue()) > 1_000_000:
                await self._send(message.chat.id, "Файл больше 1 МБ.", self._back_keyboard())
                return
            content = buffer.getvalue().decode("utf-8")
        except (TelegramBadRequest, UnicodeDecodeError, OSError) as exc:
            await self._send(
                message.chat.id,
                f"Не удалось прочитать файл: {esc(exc)}. Нужен UTF-8 Markdown.",
                self._back_keyboard(),
            )
            return
        await self._submit_content(message, content, document.file_name or "SKILL.md")

    async def _submit_content(self, message: Message, content: str, filename: str) -> None:
        user = message.from_user
        user_id = user.id if user else 0
        username = user.username if user and user.username else (user.full_name if user else "")
        try:
            skill_id = await asyncio.to_thread(
                submit_skill, self.db, self.cfg, user_id, username, content, filename
            )
        except (ImportFailure, BundleError, OSError) as exc:
            await self._send(message.chat.id, f"Не удалось принять навык: {esc(exc)}", self._back_keyboard())
            return
        skill = self.db.get_skill(skill_id, include_pending=True)
        await self._send(
            message.chat.id,
            f"{self._premium('check', '✅')} Навык принят и ждёт модерации.\n"
            f"ID: <code>{skill_id}</code>"
            + (f"\nНазвание: <b>{esc(skill['name'])}</b>" if skill else ""),
            self._back_keyboard(),
        )
        if self.cfg.admin_ids:
            text = (
                f"🛂 <b>Новый навык на модерации</b>\n\n"
                f"ID: <code>{skill_id}</code>\n"
                f"Название: <b>{esc(skill['name'] if skill else filename)}</b>\n"
                f"Автор: {esc(username or str(user_id))}\n"
                f"Категория: {esc(category_label(skill['category']) if skill else 'other')}\n\n"
                f"<blockquote>{esc(short(skill.get('description', '') if skill else content, 600))}</blockquote>"
            )
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="👁 Посмотреть", callback_data=f"mod:view:{skill_id}"
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text="✅ Опубликовать", callback_data=f"mod:approve:{skill_id}"
                        ),
                        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"mod:reject:{skill_id}"),
                    ],
                ]
            )
            await self._notify_admins(text, keyboard)
        else:
            await self._send(
                message.chat.id,
                "Админ не настроен, поэтому публикация пока невозможна. Добавь ADMIN_IDS в .env.",
            )

    async def cmd_submit_jb(self, message: Message, state: FSMContext) -> None:
        if not self.cfg.admin_ids:
            await self._send(
                message.chat.id,
                "Приём заявок временно недоступен: в боте не настроен админ.",
                self._back_keyboard(),
            )
            return
        await state.set_state(Flow.submit_jb)
        await self._send(
            message.chat.id,
            f"{self._premium('jailbreak', '🔓')} <b>Предложить джейлбрейк</b>\n\n"
            "Пришли текст сообщением или файл <code>.txt</code>/<code>.md</code>.\n"
            "Семейство и модель попробую определить автоматически. "
            "Заявка уйдёт админу на проверку и появится в каталоге только после публикации.\n\n"
            f"Минимум {120} символов, максимум 1 МБ.",
            self._back_keyboard(),
        )

    async def on_submit_jb_text(self, message: Message, state: FSMContext) -> None:
        body = (message.text or "").strip()
        await state.clear()
        await self._submit_jb_content(message, body, "jailbreak.txt")

    async def on_submit_jb_document(self, message: Message, state: FSMContext) -> None:
        document = message.document
        await state.clear()
        if not document:
            return
        if document.file_size is None:
            await self._send(
                message.chat.id,
                "Не удалось определить размер файла. Пришли файл ещё раз.",
                self._back_keyboard(),
            )
            return
        if document.file_size > 1_000_000:
            await self._send(message.chat.id, "Файл больше 1 МБ.", self._back_keyboard())
            return
        buffer = io.BytesIO()
        try:
            await self.bot.download(document, destination=buffer)
        except (TelegramBadRequest, OSError) as exc:
            await self._send(
                message.chat.id,
                f"Не удалось скачать файл: {esc(exc)}",
                self._back_keyboard(),
            )
            return
        raw = buffer.getvalue()
        if len(raw) > 1_000_000:
            await self._send(message.chat.id, "Файл больше 1 МБ.", self._back_keyboard())
            return
        try:
            body = raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                body = raw.decode("cp1251")
            except UnicodeDecodeError:
                await self._send(
                    message.chat.id,
                    "Не удалось прочитать файл. Нужен UTF-8 или CP1251.",
                    self._back_keyboard(),
                )
                return
        await self._submit_jb_content(message, body, document.file_name or "jailbreak.txt")

    async def _classify_jb_llm(self, filename: str, body: str) -> dict[str, str] | None:
        """LLM decides family/model/title. Uncensored models first: they do not
        refuse to read jailbreak text."""
        candidates = [
            candidate
            for candidate in (
                ai.uncensored_client(self.cfg),
                ai.fallback_uncensored_client(self.cfg),
                ai.MercuryClient(self.cfg) if self.cfg.inception_api_key else None,
            )
            if candidate is not None
        ]
        for candidate in candidates:
            result = await ai.classify_jailbreak(candidate, filename, body)
            if result is not None:
                return result
        return None

    async def _submit_jb_content(self, message: Message, body: str, filename: str) -> None:
        user = message.from_user
        user_id = user.id if user else 0
        username = user.username if user and user.username else (user.full_name if user else "")
        # Regex inference first; LLM fills in what it cannot tell.
        haystack = f"{filename} {body[:2000]}"
        re_family = infer_family(haystack)
        re_model = infer_model(haystack, re_family)
        family: str | None = re_family
        model: str | None = re_model
        title: str | None = None
        if re_family == "Другое" or re_model == "Не указана":
            classified = await self._classify_jb_llm(filename, body)
            if classified:
                if re_family == "Другое" and classified["family"] != "Другое":
                    family = classified["family"]
                if re_model == "Не указана" and classified["model"] != "Не указана":
                    model = classified["model"]
                title = classified["title"] or None
        try:
            prompt_id = await asyncio.to_thread(
                submit_jailbreak,
                self.db,
                user_id,
                username,
                body,
                filename,
                family=family,
                model=model,
                title=title,
            )
        except (ValueError, OSError) as exc:
            await self._send(
                message.chat.id,
                f"Не удалось принять джейлбрейк: {esc(exc)}",
                self._back_keyboard(),
            )
            return
        if prompt_id is None:
            await self._send(
                message.chat.id,
                "Похоже, такой джейлбрейк уже есть в каталоге или на модерации.",
                self._back_keyboard(),
            )
            return
        item = self.db.get_prompt(prompt_id, include_pending=True)
        title = str(item.get("title") if item else filename)
        family = str(item.get("family") if item else "Другое")
        model = str(item.get("model") if item else "Не указана")
        await self._send(
            message.chat.id,
            f"{self._premium('check', '✅')} Джейлбрейк отправлен на модерацию.\n"
            f"ID: <code>{prompt_id}</code>\n"
            f"Название: <b>{esc(title)}</b>\n"
            f"Семейство: {esc(family)} · модель: {esc(model)}",
            self._back_keyboard(),
        )
        if self.cfg.admin_ids:
            admin_text = (
                f"🛂 <b>Новый джейлбрейк на модерации</b>\n\n"
                f"ID: <code>{prompt_id}</code>\n"
                f"Название: <b>{esc(title)}</b>\n"
                f"Автор: {esc(username or str(user_id))}\n"
                f"Семейство: {esc(family)} · модель: {esc(model)}\n\n"
                f"<blockquote>{esc(short(body, 600))}</blockquote>"
            )
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="👁 Посмотреть", callback_data=f"modjb:view:{prompt_id}"
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text="✅ Опубликовать",
                            callback_data=f"modjb:approve:{prompt_id}",
                        ),
                        InlineKeyboardButton(
                            text="❌ Отклонить",
                            callback_data=f"modjb:reject:{prompt_id}",
                        ),
                    ],
                ]
            )
            await self._notify_admins(admin_text, keyboard)

    async def _notify_admins(self, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
        for admin_id in self.cfg.admin_ids:
            try:
                await self._send(admin_id, text, keyboard)
            except (TelegramForbiddenError, TelegramBadRequest) as exc:
                logger.warning("Cannot notify admin %s: %s", admin_id, exc)

    # ---------------------------------------------------------------- moderation
    def _require_admin(self, user_id: int | None) -> bool:
        return self.cfg.is_admin(user_id)

    async def cmd_pending(
        self, message: Message, state: FSMContext, *, admin_id: int | None = None
    ) -> None:
        await state.clear()
        if message.chat.type != "private":
            await self._send(
                message.chat.id, "Админ-действия доступны только в личке.", self._back_keyboard()
            )
            return
        actor = admin_id if admin_id is not None else (message.from_user.id if message.from_user else None)
        if not self._require_admin(actor):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        items = self.db.pending_items()
        jb_items = self.db.pending_jailbreaks()
        total_items = self.db.count_pending_skills()
        total_jb = self.db.count_pending_jailbreaks()
        if not items and not jb_items:
            await self._send(message.chat.id, "Очередь модерации пуста.", self._back_keyboard())
            return
        text = "🛂 <b>На модерации</b>\n\n"
        rows: list[list[InlineKeyboardButton]] = []
        if total_items > 20:
            text += f"<i>Показаны первые 20 из {total_items} навыков.</i>\n"
        if total_jb > 10:
            text += f"<i>Показаны первые 10 из {total_jb} джейлбрейков.</i>\n"
        items = items[:20]
        jb_items = jb_items[:10]
        if items:
            text += "<b>Навыки</b>\n"
        for item in items:
            text += (
                f"<code>{item['id']}</code> · <b>{esc(item['name'])}</b> · "
                f"{esc(item.get('author', ''))}\n"
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"👁 {short(item['name'], 24)}",
                        callback_data=f"mod:view:{item['id']}",
                    ),
                    InlineKeyboardButton(text="✅", callback_data=f"mod:approve:{item['id']}"),
                    InlineKeyboardButton(text="❌", callback_data=f"mod:reject:{item['id']}"),
                ]
            )
        if jb_items:
            text += "\n🔓 <b>Джейлбрейки</b>\n"
        for item in jb_items:
            title = str(item.get("display_title") or item.get("title") or "Jailbreak")
            text += (
                f"<code>{item['id']}</code> · <b>{esc(title)}</b> · "
                f"{esc(item.get('author', ''))}\n"
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"👁 {short(title, 24)}",
                        callback_data=f"modjb:view:{item['id']}",
                    ),
                    InlineKeyboardButton(text="✅", callback_data=f"modjb:approve:{item['id']}"),
                    InlineKeyboardButton(text="❌", callback_data=f"modjb:reject:{item['id']}"),
                ]
            )
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")])
        await self._send(message.chat.id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    async def cmd_approve(self, message: Message, state: FSMContext) -> None:
        await self._moderate_command(message, approve=True)

    async def cmd_reject(self, message: Message, state: FSMContext) -> None:
        await self._moderate_command(message, approve=False)

    async def _moderate_command(self, message: Message, approve: bool) -> None:
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip().isdigit():
            await self._send(message.chat.id, "Укажи ID навыка: /approve 12", self._back_keyboard())
            return
        await self._moderate(
            message.chat.id, int(parts[1].strip()), approve, message.from_user.id if message.from_user else 0
        )

    async def _show_pending_card(
        self, chat_id: int, skill_id: int, message_id: int | None = None
    ) -> None:
        skill = self.db.get_skill(skill_id, include_pending=True)
        if not skill or skill.get("moderation") != "pending":
            await self._send(chat_id, "Заявка не найдена или уже обработана.", self._back_keyboard())
            return
        body = str(skill.get("body") or "").strip()
        text = (
            f"{self._premium('moderation', '🛂')} <b>Заявка {skill_id}</b>\n\n"
            f"<b>{esc(skill['name'])}</b>\n"
            f"Автор: {esc(skill.get('author') or '—')}\n"
            f"Категория: {esc(category_label(skill.get('category', 'other')))}\n"
            f"Описание: {esc(short(skill.get('description', ''), 500)) or '—'}\n\n"
            f"<blockquote>{esc(short(body, 2500)) or 'Тело пустое'}</blockquote>"
        )
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Опубликовать", callback_data=f"mod:approve_yes:{skill_id}"
                    ),
                    InlineKeyboardButton(
                        text="❌ Отклонить", callback_data=f"mod:reject_yes:{skill_id}"
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="📄 Полный текст", callback_data=f"mod:file:{skill_id}"
                    )
                ],
                [InlineKeyboardButton(text="◀️ К очереди", callback_data="admin:pending")],
            ]
        )
        if message_id is not None:
            await self._edit(chat_id, message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    async def _confirm_moderation(
        self, chat_id: int, skill_id: int, approve: bool, message_id: int | None = None
    ) -> None:
        skill = self.db.get_skill(skill_id, include_pending=True)
        if not skill or skill.get("moderation") != "pending":
            await self._send(chat_id, "Заявка не найдена или уже обработана.", self._back_keyboard())
            return
        action = "опубликовать" if approve else "отклонить"
        text = (
            f"Подтверди: <b>{action}</b> навык "
            f"<b>{esc(skill['name'])}</b> (ID <code>{skill_id}</code>)?"
        )
        yes_action = "approve_yes" if approve else "reject_yes"
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Да" if approve else "❌ Да, отклонить",
                        callback_data=f"mod:{yes_action}:{skill_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="◀️ Посмотреть заявку", callback_data=f"mod:view:{skill_id}"
                    )
                ],
            ]
        )
        if message_id is not None:
            await self._edit(chat_id, message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    async def _moderate(
        self, chat_id: int, skill_id: int, approve: bool, admin_id: int, message_id: int | None = None
    ) -> None:
        skill = self.db.get_skill(skill_id, include_pending=True)
        if not skill:
            await self._send(chat_id, "Навык не найден.", self._back_keyboard())
            return
        if skill.get("moderation") != "pending":
            await self._send(
                chat_id, "Заявка уже обработана другим админом.", self._back_keyboard()
            )
            return
        if not self.db.claim_moderation("skill", skill_id):
            await self._send(
                chat_id, "Заявка уже обработана другим админом.", self._back_keyboard()
            )
            return
        try:
            if approve and skill.get("source_type") == "user":
                await asyncio.to_thread(promote_submission, self.db, self.cfg, skill_id)
            if not approve and skill.get("source_type") == "user":
                await asyncio.to_thread(discard_submission, self.db, self.cfg, skill_id)
        except (ImportFailure, BundleError, OSError) as exc:
            self.db.set_moderation("skill", skill_id, "pending")
            await self._send(
                chat_id,
                f"Не удалось обработать заявку: {esc(exc)}",
                self._back_keyboard(),
            )
            return
        status = "published" if approve else "rejected"
        self.db.set_moderation("skill", skill_id, status)
        self.db.record_moderation(
            "skill",
            skill_id,
            admin_id,
            status,
            str(skill.get("content_hash") or ""),
        )
        label = "опубликован" if approve else "отклонён"
        if message_id is not None:
            await self._edit(
                chat_id,
                message_id,
                f"{self._premium('check' if approve else 'cross', '✅' if approve else '❌')} "
                f"Навык <b>{esc(skill['name'])}</b> {label}.",
                self._back_keyboard(),
            )
        else:
            await self._send(
                chat_id,
                f"{self._premium('check' if approve else 'cross', '✅' if approve else '❌')} "
                f"Навык <b>{esc(skill['name'])}</b> {label}.",
                self._back_keyboard(),
            )
        if skill.get("source_type") == "user" and str(skill.get("source_ref", "")).isdigit():
            try:
                await self._send(
                    int(skill["source_ref"]),
                    f"Твой навык <b>{esc(skill['name'])}</b> {label}.",
                    self._back_keyboard(),
                )
            except (TelegramForbiddenError, TelegramBadRequest):
                pass

    async def _send_pending_file(self, chat_id: int, item_type: str, item_id: int) -> None:
        if item_type == "skill":
            item = self.db.get_skill(item_id, include_pending=True)
            title = str(item.get("name") if item else item_id)
        else:
            item = self.db.get_prompt(item_id, include_pending=True)
            title = str(item.get("title") if item else item_id)
        if not item or item.get("moderation") != "pending":
            await self._send(chat_id, "Заявка не найдена или уже обработана.", self._back_keyboard())
            return
        body = str(item.get("body") or "")
        if not body:
            await self._send(chat_id, "Тело заявки пустое.", self._back_keyboard())
            return
        filename = f"{item.get('slug') or item_type}-{item_id}.txt"
        try:
            await self._send_document(
                chat_id,
                body.encode("utf-8"),
                filename,
                f"📄 <b>{esc(title)}</b> · полный текст заявки",
            )
        except TelegramBadRequest as exc:
            await self._send(
                chat_id,
                f"Telegram не принял файл: {esc(exc)}",
                self._back_keyboard(),
            )

    async def _show_pending_jb_card(
        self, chat_id: int, prompt_id: int, message_id: int | None = None
    ) -> None:
        item = self.db.get_prompt(prompt_id, include_pending=True)
        if (
            not item
            or item.get("category") != "jailbreak"
            or item.get("moderation") != "pending"
        ):
            await self._send(chat_id, "Заявка не найдена или уже обработана.", self._back_keyboard())
            return
        body = str(item.get("body") or "").strip()
        title = str(item.get("display_title") or item.get("title") or "Jailbreak")
        text = (
            f"{self._premium('jailbreak', '🔓')} <b>Заявка {prompt_id}</b>\n\n"
            f"<b>{esc(title)}</b>\n"
            f"Автор: {esc(item.get('author') or '—')}\n"
            f"Семейство: {esc(item.get('family') or 'Другое')} · "
            f"модель: {esc(item.get('model') or 'Не указана')}\n\n"
            f"<blockquote>{esc(short(body, 2500)) or 'Тело пустое'}</blockquote>"
        )
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Опубликовать", callback_data=f"modjb:approve_yes:{prompt_id}"
                    ),
                    InlineKeyboardButton(
                        text="❌ Отклонить", callback_data=f"modjb:reject_yes:{prompt_id}"
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="📄 Полный текст", callback_data=f"modjb:file:{prompt_id}"
                    )
                ],
                [InlineKeyboardButton(text="◀️ К очереди", callback_data="admin:pending")],
            ]
        )
        if message_id is not None:
            await self._edit(chat_id, message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    async def _confirm_pending_jb(
        self, chat_id: int, prompt_id: int, approve: bool, message_id: int | None = None
    ) -> None:
        item = self.db.get_prompt(prompt_id, include_pending=True)
        if (
            not item
            or item.get("category") != "jailbreak"
            or item.get("moderation") != "pending"
        ):
            await self._send(chat_id, "Заявка не найдена или уже обработана.", self._back_keyboard())
            return
        action = "опубликовать" if approve else "отклонить"
        text = (
            f"Подтверди: <b>{action}</b> джейлбрейк "
            f"<b>{esc(item.get('title') or prompt_id)}</b> "
            f"(ID <code>{prompt_id}</code>)?"
        )
        yes_action = "approve_yes" if approve else "reject_yes"
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Да" if approve else "❌ Да, отклонить",
                        callback_data=f"modjb:{yes_action}:{prompt_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="◀️ Посмотреть заявку", callback_data=f"modjb:view:{prompt_id}"
                    )
                ],
            ]
        )
        if message_id is not None:
            await self._edit(chat_id, message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    async def _moderate_prompt(
        self, chat_id: int, prompt_id: int, approve: bool, admin_id: int, message_id: int | None = None
    ) -> None:
        item = self.db.get_prompt(prompt_id, include_pending=True)
        if not item or item.get("category") != "jailbreak":
            await self._send(chat_id, "Джейлбрейк не найден.", self._back_keyboard())
            return
        if item.get("moderation") != "pending":
            await self._send(
                chat_id, "Заявка уже обработана другим админом.", self._back_keyboard()
            )
            return
        if not self.db.claim_moderation("prompt", prompt_id):
            await self._send(
                chat_id, "Заявка уже обработана другим админом.", self._back_keyboard()
            )
            return
        status = "published" if approve else "rejected"
        self.db.set_moderation("prompt", prompt_id, status)
        self.db.record_moderation(
            "prompt",
            prompt_id,
            admin_id,
            status,
            str(item.get("content_hash") or ""),
        )
        label = "опубликован" if approve else "отклонён"
        text = (
            f"{self._premium('check' if approve else 'cross', '✅' if approve else '❌')} "
            f"Джейлбрейк <b>{esc(item.get('title') or prompt_id)}</b> {label}."
        )
        if message_id is not None:
            await self._edit(chat_id, message_id, text, self._back_keyboard())
        else:
            await self._send(chat_id, text, self._back_keyboard())
        ref = str(item.get("source_ref") or "")
        if item.get("source_type") == "user_jb" and ref.isdigit():
            try:
                await self._send(
                    int(ref),
                    f"Твой джейлбрейк <b>{esc(item.get('title') or prompt_id)}</b> {label}.",
                    self._back_keyboard(),
                )
            except (TelegramForbiddenError, TelegramBadRequest):
                pass

    # ------------------------------------------------------------------ random
    async def _show_random_menu(self, chat_id: int) -> None:
        rows = [
            [
                InlineKeyboardButton(text="🧩 Навык", callback_data="random:skill"),
                InlineKeyboardButton(text="💡 Промпт", callback_data="random:prompt"),
            ],
            [InlineKeyboardButton(text="🔓 Джейлбрейк", callback_data="jb:rnd")],
            [InlineKeyboardButton(text="🎲 Рабочий джейлбрейк", callback_data="jb:rnd:working")],
            [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
        ]
        await self._send(
            chat_id,
            f"{self._premium('random', '🎲')} <b>Случайное</b>\n\nЧто открыть?",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )

    # ------------------------------------------------------------------- admin
    async def _show_admin_menu(self, chat_id: int) -> None:
        rows = [
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="admin:stats"),
                InlineKeyboardButton(text="🛂 Модерация", callback_data="admin:pending"),
            ],
            [
                InlineKeyboardButton(text="📥 GitHub", callback_data="admin:import_github"),
                InlineKeyboardButton(text="📥 ClawHub", callback_data="admin:import_clawhub"),
            ],
            [
                InlineKeyboardButton(text="📥 Локальная папка", callback_data="admin:import_local"),
                InlineKeyboardButton(text="🔄 Синхронизация", callback_data="admin:sync"),
            ],
            [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
        ]
        await self._send(
            chat_id,
            f"{self._premium('settings', '⚙️')} <b>Админ-панель</b>\n\n"
            "Импорт, модерация и состояние каталога.",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )

    async def on_import_github_url(self, message: Message, state: FSMContext) -> None:
        value = (message.text or "").strip()
        await state.clear()
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Только для админа.", self._back_keyboard())
            return
        if not value:
            return
        await self._run_import(message.chat.id, "github", value)

    async def on_import_clawhub_query(self, message: Message, state: FSMContext) -> None:
        value = (message.text or "").strip()
        await state.clear()
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Только для админа.", self._back_keyboard())
            return
        if not value:
            return
        await self._run_import(message.chat.id, "clawhub", value)

    async def on_import_local_path(self, message: Message, state: FSMContext) -> None:
        value = (message.text or "").strip()
        await state.clear()
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Только для админа.", self._back_keyboard())
            return
        if not value:
            return
        await self._run_import(message.chat.id, "local", value)

    async def cmd_stats(
        self, message: Message, state: FSMContext, *, admin_id: int | None = None
    ) -> None:
        await state.clear()
        if message.chat.type != "private":
            await self._send(
                message.chat.id, "Админ-действия доступны только в личке.", self._back_keyboard()
            )
            return
        actor = admin_id if admin_id is not None else (message.from_user.id if message.from_user else None)
        if not self._require_admin(actor):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        stats = self.db.stats()
        text = (
            "📊 <b>Статистика Skillser</b>\n\n"
            f"Навыков: <b>{stats['skills']}</b>\n"
            f"Промптов: <b>{stats['prompts']}</b>\n"
            f"Джейлбрейков: <b>{stats['jailbreaks']}</b>\n"
            f"На модерации: <b>{stats['pending']}</b> навыков · "
            f"<b>{stats.get('pending_jb', 0)}</b> джейлбрейков\n"
            f"Скачиваний: <b>{stats['downloads']}</b>\n"
            f"Пользователей: <b>{stats['users']}</b>\n"
            f"Импортов: <b>{stats['imports']}</b>\n"
            f"AI: <b>{'включён' if self.cfg.inception_api_key else 'не настроен'}</b> "
            f"({esc(self.cfg.inception_model)})"
        )
        await self._send(message.chat.id, text, self._back_keyboard())

    async def cmd_sync(
        self, message: Message, state: FSMContext, *, admin_id: int | None = None
    ) -> None:
        await state.clear()
        if message.chat.type != "private":
            await self._send(
                message.chat.id, "Админ-действия доступны только в личке.", self._back_keyboard()
            )
            return
        actor = admin_id if admin_id is not None else (message.from_user.id if message.from_user else None)
        if not self._require_admin(actor):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        status = await self._send(message.chat.id, "⏳ Синхронизирую промпты и локальные навыки…")
        try:
            prompts = await asyncio.to_thread(sync_seed_prompts, self.db, self.cfg)
            stats = (
                await asyncio.to_thread(import_local, self.db, self.cfg)
                if self.cfg.local_skills_dir
                else ImportStats(source="local")
            )
            await self._edit(
                message.chat.id,
                status.message_id,
                f"✅ Синхронизация готова.\nПромптов: <b>{prompts}</b>\n"
                f"Навыков: {esc(stats.summary())}"
                + (f"\nОшибки: {esc('; '.join(stats.errors[:3]))}" if stats.errors else ""),
                self._back_keyboard(),
            )
        except Exception as exc:
            logger.exception("Sync failed")
            await self._edit(
                message.chat.id,
                status.message_id,
                f"❌ Ошибка синхронизации: {esc(exc)}",
                self._back_keyboard(),
            )

    async def cmd_import_github(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        await self._admin_import_command(message, "github")

    async def cmd_import_clawhub(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        await self._admin_import_command(message, "clawhub")

    async def cmd_import_local(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        await self._admin_import_command(message, "local")

    async def _admin_import_command(self, message: Message, kind: str) -> None:
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        parts = (message.text or "").split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        if not arg:
            examples = {
                "github": "/import_github https://github.com/anthropics/skills",
                "clawhub": "/import_clawhub telegram",
                "local": "/import_local ../documents/skills",
            }
            await self._send(
                message.chat.id,
                f"Пример: <code>{esc(examples[kind])}</code>",
                self._back_keyboard(),
            )
            return
        await self._run_import(message.chat.id, kind, arg)

    async def _run_import(self, chat_id: int, kind: str, arg: str) -> None:
        status = await self._send(chat_id, f"⏳ Импортирую {esc(kind)}: {esc(short(arg, 100))}…")
        try:
            if kind == "github":
                stats = await asyncio.to_thread(
                    lambda: asyncio.run(import_github(self.db, self.cfg, arg))
                )
            elif kind == "clawhub":
                stats = await asyncio.to_thread(
                    lambda: asyncio.run(
                        import_clawhub(self.db, self.cfg, arg, limit=5)
                    )
                )
            else:
                stats = await asyncio.to_thread(import_local, self.db, self.cfg, arg)
            text = (
                f"✅ Импорт завершён: <b>{esc(stats.source)}</b>\n"
                f"{esc(stats.summary())}"
            )
            if stats.errors:
                text += "\n\n⚠️ Ошибки:\n" + "\n".join(
                    f"• {esc(short(err, 220))}" for err in stats.errors[:5]
                )
            await self._edit(chat_id, status.message_id, text, self._back_keyboard())
        except (ImportFailure, BundleError, aiohttp.ClientError, OSError, ValueError) as exc:
            await self._edit(
                chat_id,
                status.message_id,
                f"❌ Импорт не удался: {esc(exc)}",
                self._back_keyboard(),
            )
        except Exception:
            logger.exception("Unexpected import failure")
            await self._edit(
                chat_id,
                status.message_id,
                "❌ Непредвиденная ошибка импорта. Подробности в логе.",
                self._back_keyboard(),
            )

    async def cmd_setemoji(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        parts = (message.text or "").split()
        if len(parts) < 3:
            await self._send(
                message.chat.id,
                "Формат: <code>/setemoji search 5368324170671202286</code>\n"
                "Сбросить: <code>/setemoji search off</code>",
                self._back_keyboard(),
            )
            return
        key, emoji_id = parts[1], parts[2]
        if emoji_id.lower() in {"off", "none", "0"}:
            emoji_id = ""
        try:
            self.emoji.set(key, emoji_id)
        except ValueError as exc:
            await self._send(message.chat.id, f"Ошибка: {esc(exc)}", self._back_keyboard())
            return
        await self._send(
            message.chat.id,
            f"Готово: {self._premium(key, '•')} · <code>{esc(key)}</code> = "
            f"<code>{esc(emoji_id or 'fallback')}</code>",
            self._back_keyboard(),
        )

    async def cmd_premium(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        if not self._require_admin(message.from_user.id if message.from_user else None):
            await self._send(message.chat.id, "Команда только для админа.", self._back_keyboard())
            return
        lines = ["✨ <b>Premium emoji</b>\n"]
        for key, value in sorted(self.emoji.snapshot().items()):
            state_label = value.get("id") or "fallback"
            lines.append(f"{self._premium(key, '•')} <code>{esc(key)}</code> → <code>{esc(state_label)}</code>")
        lines.append("\nЗадать: <code>/setemoji key id</code>")
        await self._send(message.chat.id, "\n".join(lines), self._back_keyboard())

    # ---------------------------------------------------------------- premium
    async def _show_premium_menu(self, chat_id: int, user_id: int) -> None:
        premium = self.db.is_premium(user_id)
        lines = [
            f"{self._premium('star', '💎')} <b>Премиум</b>",
            "",
            f"Статус: {'<b>активен навсегда</b>' if premium else '<b>не активен</b>'}",
            f"Цена: <b>${self.cfg.premium_usdt_price:g} / {self.cfg.premium_rub_price:g} ₽</b> — разово и навсегда.",
            "",
            "Премиум открывает:",
            "• 🔑 персональный API-ключ для выгрузки каталога;",
            "• приоритетную поддержку.",
            "",
            "Способы оплаты:",
            "• 💠 CryptoBot — USDT (крипта);",
            "• 🏦 Lolz — рубли, карта/СБП;",
            "• 💳 Перевод на кошелёк — вручную, с подтверждением.",
        ]
        rows = []
        if not premium:
            if self.cfg.cryptobot_token:
                rows.append(
                    [InlineKeyboardButton(
                        text=f"💠 CryptoBot — ${self.cfg.premium_usdt_price:g} USDT",
                        callback_data="pay:crypto",
                    )]
                )
            if self.cfg.lolz_token:
                rows.append(
                    [InlineKeyboardButton(
                        text=f"🏦 Lolz — {self.cfg.premium_rub_price:g} ₽",
                        callback_data="pay:lolz",
                    )]
                )
            rows.append(
                [InlineKeyboardButton(text="💳 Перевод на кошелёк", callback_data="pay:manual")]
            )
        rows.append(
            [InlineKeyboardButton(text="🔑 Мой API-ключ", callback_data="pay:apikey")]
        )
        rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")])
        await self._send(chat_id, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))

    async def _show_api_key(self, chat_id: int, user_id: int) -> None:
        if not self.db.is_premium(user_id):
            await self._send(
                chat_id,
                "🔑 <b>API-ключ</b> — только для премиума.\n\n"
                "Получи премиум, чтобы выгружать каталог через API.",
                InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="💎 Купить премиум", callback_data="pay:menu")],
                        [InlineKeyboardButton(text="◀️ Назад", callback_data="pay:menu")],
                    ]
                ),
            )
            return
        key = self.db.get_or_create_api_key(user_id)
        text = (
            "🔑 <b>Твой API-ключ</b>\n\n"
            f"<code>{key}</code>\n\n"
            "<b>Использование:</b>\n"
            f"<code>curl -H 'X-API-Key: {key}' http://127.0.0.1:{self.cfg.api_port}/skills</code>\n\n"
            "Ключ привязан к аккаунту. Не публикуй его. "
            "Чтобы отозвать и выпустить новый — напиши /premium."
        )
        await self._send(chat_id, text, self._back_keyboard())

    async def _show_manual_pay(self, chat_id: int, user_id: int) -> None:

        wallets = _wallets(self.cfg)
        if not wallets:
            await self._send(
                chat_id, "Оплата переводом временно недоступна.", self._back_keyboard()
            )
            return
        # prefer USDT TRC20
        label = next((l for l in wallets if l.startswith("USDT TRC20")), next(iter(wallets)))
        address = wallets[label]
        coin, chain = parse_label(label)
        # exact amount with a unique cent tag so the deposit is identifiable
        request_id = None
        amount = ""
        for _ in range(30):
            tag = secrets.randbelow(99) + 1
            amount = f"{self.cfg.premium_usdt_price + tag / 100:.2f}"
            if not self.db.crypto_amount_taken(coin, chain, amount):
                break
        request_id = self.db.create_crypto_request(user_id, coin, chain, amount, address)
        lines = [
            "💳 <b>Крипто-перевод (авто-подтверждение)</b>",
            "",
            f"Сумма: <b>{amount} {coin}</b>  <i>({chain})</i>",
            "",
            "Переведи ровно эту сумму на адрес:",
            f"<code>{esc(address)}</code>",
            "",
            (
                "Сумма с копейками уникальна — так бот автоматически найдёт твой перевод. "
                "После отправки нажми «Проверить оплату»."
            ),
        ]
        rows = [
            [InlineKeyboardButton(
                text="🔄 Проверить оплату", callback_data=f"pay:manual:check:{request_id}"
            )],
            [InlineKeyboardButton(text="◀️ Назад", callback_data="pay:menu")],
        ]
        await self._send(chat_id, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))

    async def _handle_manual_check(self, chat_id: int, user_id: int, request_id: int) -> None:
        row = self.db.get_crypto_request(request_id)
        if not row or int(row["user_id"]) != user_id:
            await self._send(chat_id, "Заявка не найдена.", self._back_keyboard())
            return
        if row["status"] == "paid":
            await self._send(chat_id, "Эта заявка уже оплачена. 💎", self._back_keyboard())
            return
        client = BitgetClient(self.cfg)
        if not client.configured:
            await self._send(
                chat_id,
                "Авто-проверка недоступна. Напиши админу для ручного подтверждения.",
                self._back_keyboard(),
            )
            return
        since_ms = (int(row["created_at"]) - 600) * 1000
        try:
            record = await client.find_deposit(
                coin=row["coin"],
                chain=row["chain"],
                amount=float(row["amount"]),
                since_ms=since_ms,
                tolerance=tolerance(row["coin"]),
            )
        except Exception:  # noqa: BLE001
            record = None
        if record is None:
            await self._send(
                chat_id,
                "Перевод пока не найден. Подожди 1–2 минуты и проверь ещё раз.",
                self._back_keyboard(),
            )
            return
        to_address = str(record.get("toAddress") or "")
        if not to_address or to_address.lower() != str(row["address"]).lower():
            await self._send(chat_id, "Перевод найден, но адрес не совпадает.", self._back_keyboard())
            return
        txid = str(
            record.get("tradeId") or record.get("orderId")
            or f"{row['chain']}:{record.get('cTime')}:{record.get('size')}"
        )
        paid_user = self.db.mark_crypto_paid(request_id, txid)
        if paid_user is None:
            await self._send(chat_id, "Эта заявка уже обработана.", self._back_keyboard())
            return
        self.db.set_premium_forever(user_id)
        key = self.db.get_or_create_api_key(user_id)
        await self._send(
            chat_id,
            "💎 <b>Оплата подтверждена автоматически!</b>\n\n"
            "Премиум активирован навсегда.\n"
            f"Твой API-ключ:\n<code>{key}</code>",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🔑 Мой API-ключ", callback_data="pay:apikey")],
                    [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
                ]
            ),
        )

    async def _handle_lolz_pay(self, chat_id: int, user_id: int) -> None:
        if not self.cfg.lolz_token:
            await self._send(chat_id, "Lolz временно недоступен.", self._back_keyboard())
            return
        payment_id = f"skillser-premium-{user_id}-{int(time.time())}"
        try:
            invoice = await self._lolz.create_invoice(user_id, self.cfg.premium_rub_price, payment_id)
        except Exception as exc:  # noqa: BLE001 - surface provider errors to the user
            await self._send(
                chat_id, f"Не удалось создать счёт Lolz: {esc(exc)}", self._back_keyboard()
            )
            return
        inv_url = invoice.get("url")
        inv_id = str(invoice.get("invoice_id") or "")
        self.db.create_payment(user_id, "lolz", inv_id, self.cfg.premium_rub_price, "RUB")
        self.db.update_payment_external(payment_id, inv_id)  # keep the internal id searchable
        lines = [
            "🏦 <b>Оплата Lolz</b>",
            "",
            f"Сумма: <b>{self.cfg.premium_rub_price:g} ₽</b>",
            "Оплати по кнопке ниже. Премиум активируется автоматически после оплаты.",
        ]
        rows = []
        if inv_url:
            rows.append([InlineKeyboardButton(text="🏦 Оплатить", url=inv_url)])
        rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="pay:menu")])
        await self._send(chat_id, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))

    # ----------------------------------------------------------------- callback
    async def on_callback(self, callback: CallbackQuery, state: FSMContext) -> None:
        data = callback.data or ""
        parts = data.split(":")
        try:
            # Any navigation callback cancels a half-finished text flow.
            await state.clear()
            if (
                data.startswith(("admin:", "mod:", "modjb:"))
                and callback.message
                and callback.message.chat.type != "private"
            ):
                await callback.answer(
                    "Админ-действия доступны только в личке", show_alert=True
                )
                return
            if data == "noop":
                await callback.answer()
                return
            if data == "menu:main":
                await state.clear()
                await callback.answer()
                if callback.message:
                    await self._edit(
                        callback.message.chat.id,
                        callback.message.message_id,
                        self._main_text(),
                        self._main_keyboard(callback.from_user.id),
                    )
                return
            if data == "help":
                await callback.answer()
                if callback.message:
                    await self.cmd_help(callback.message, state)
                return
            if data == "pay:menu":
                await callback.answer()
                if callback.message:
                    await self._show_premium_menu(
                        callback.message.chat.id, callback.from_user.id
                    )
                return
            if data == "pay:apikey":
                await callback.answer()
                if callback.message:
                    await self._show_api_key(
                        callback.message.chat.id, callback.from_user.id
                    )
                return
            if data == "pay:lolz":
                await callback.answer("Создаю счёт Lolz…")
                if callback.message:
                    await self._handle_lolz_pay(
                        callback.message.chat.id, callback.from_user.id
                    )
                return
            if data == "pay:manual":
                await callback.answer()
                if callback.message:
                    await self._show_manual_pay(
                        callback.message.chat.id, callback.from_user.id
                    )
                return
            if data.startswith("pay:manual:check:"):
                request_id = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                if not request_id:
                    await callback.answer("Заявка не найдена", show_alert=True)
                    return
                await callback.answer("Проверяю перевод…")
                if callback.message:
                    await self._handle_manual_check(
                        callback.message.chat.id, callback.from_user.id, request_id
                    )
                return
            if data.startswith(("pay:approve:", "pay:decline:")):
                if not self._require_admin(callback.from_user.id):
                    await callback.answer("Только для админа", show_alert=True)
                    return
                parts2 = data.split(":")
                action = parts2[1]
                target_user = int(parts2[2]) if len(parts2) > 2 and parts2[2].isdigit() else 0
                if not target_user:
                    await callback.answer("Неверная заявка", show_alert=True)
                    return
                if action == "approve":
                    # find the pending manual payment and mark paid
                    pending = self.db.get_pending_payment(target_user, "manual")
                    if pending:
                        self.db.mark_payment_paid("manual", str(pending["external_id"]))
                    self.db.set_premium_forever(target_user)
                    key = self.db.get_or_create_api_key(target_user)
                    await callback.answer("Премиум выдан")
                    try:
                        await self._send(
                            target_user,
                            "💎 <b>Премиум подтверждён навсегда!</b>\n\n"
                            f"Твой API-ключ:\n<code>{key}</code>",
                            InlineKeyboardMarkup(
                                inline_keyboard=[
                                    [InlineKeyboardButton(text="🔑 Мой API-ключ", callback_data="pay:apikey")],
                                    [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
                                ]
                            ),
                        )
                    except (TelegramForbiddenError, TelegramBadRequest):
                        pass
                else:
                    await callback.answer("Заявка отклонена")
                    try:
                        await self._send(target_user, "Заявка на премиум отклонена.", self._back_keyboard())
                    except (TelegramForbiddenError, TelegramBadRequest):
                        pass
                return
            if data == "pay:crypto":
                if not self.cfg.cryptobot_token:
                    await callback.answer("Крипта не настроена", show_alert=True)
                    return
                await callback.answer("Создаю счёт…")
                if not callback.message:
                    return
                try:
                    invoice = await self._cryptobot.create_invoice(
                        callback.from_user.id, self.cfg.premium_usdt_price
                    )
                except Exception as exc:  # noqa: BLE001
                    await self._send(
                        callback.message.chat.id,
                        f"Не удалось создать счёт: {esc(exc)}",
                        self._back_keyboard(),
                    )
                    return
                inv_id = invoice.get("invoice_id")
                pay_url = invoice.get("pay_url") or invoice.get("bot_invoice_url")
                amount = invoice.get("amount") or self.cfg.premium_usdt_price
                asset = invoice.get("asset") or "USDT"
                text = (
                    f"💠 <b>Счёт CryptoBot</b>\n\n"
                    f"Сумма: <b>{amount} {asset}</b>\n"
                    f"Счёт: <code>{inv_id}</code>\n\n"
                    "Оплати по кнопке ниже, затем нажми «Проверить оплату»."
                )
                rows = []
                if pay_url:
                    rows.append([InlineKeyboardButton(text="💠 Оплатить", url=pay_url)])
                rows.append(
                    [InlineKeyboardButton(
                        text="🔄 Проверить оплату",
                        callback_data=f"pay:crypto:check:{inv_id}",
                    )]
                )
                rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="pay:menu")])
                await self._send(
                    callback.message.chat.id, text, InlineKeyboardMarkup(inline_keyboard=rows)
                )
                return
            if data.startswith("pay:crypto:check:"):
                inv_id = parts[3] if len(parts) > 3 and parts[3].isdigit() else 0
                if not inv_id:
                    await callback.answer("Счёт не найден", show_alert=True)
                    return
                try:
                    status = await self._cryptobot.invoice_status(int(inv_id))
                except Exception as exc:  # noqa: BLE001
                    await callback.answer(f"Ошибка проверки: {short(exc, 100)}", show_alert=True)
                    return
                if status == "paid":
                    user_id = callback.from_user.id
                    self.db.set_premium_forever(user_id)
                    key = self.db.get_or_create_api_key(user_id)
                    await callback.answer("Оплата подтверждена! 💎", show_alert=True)
                    if callback.message:
                        await self._send(
                            callback.message.chat.id,
                            "💎 <b>Премиум активирован навсегда!</b>\n\n"
                            f"Твой API-ключ:\n<code>{key}</code>",
                            InlineKeyboardMarkup(
                                inline_keyboard=[
                                    [InlineKeyboardButton(text="🔑 Мой API-ключ", callback_data="pay:apikey")],
                                    [InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main")],
                                ]
                            ),
                        )
                else:
                    await callback.answer(
                        f"Пока не оплачено (статус: {status}). Попробуй через минуту.",
                        show_alert=True,
                    )
                return
            if data == "admin:menu":
                await callback.answer()
                if not self._require_admin(callback.from_user.id):
                    return
                if callback.message:
                    await self._show_admin_menu(callback.message.chat.id)
                return
            if data in {"admin:stats", "admin:pending", "admin:sync"}:
                if not self._require_admin(callback.from_user.id):
                    await callback.answer("Только для админа", show_alert=True)
                    return
                await callback.answer()
                if not callback.message:
                    return
                if data == "admin:stats":
                    await self.cmd_stats(callback.message, state, admin_id=callback.from_user.id)
                elif data == "admin:pending":
                    await self.cmd_pending(callback.message, state, admin_id=callback.from_user.id)
                else:
                    await self.cmd_sync(callback.message, state, admin_id=callback.from_user.id)
                return
            if data.startswith("admin:import_"):
                if not self._require_admin(callback.from_user.id):
                    await callback.answer("Только для админа", show_alert=True)
                    return
                await callback.answer()
                if not callback.message:
                    return
                kind = data.removeprefix("admin:import_")
                prompts = {
                    "github": (
                        Flow.import_github_url,
                        ("🔗 Пришли ссылку на GitHub-репозиторий или папку со SKILL.md.\n"
                        "Например: <code>https://github.com/anthropics/skills</code>"),
                    ),
                    "clawhub": (
                        Flow.import_clawhub_query,
                        "🔎 Пришли поисковый запрос для ClawHub.\nНапример: <code>telegram</code>",
                    ),
                    "local": (
                        Flow.import_local_path,
                        ("📁 Пришли путь к локальной папке со навыками.\n"
                        "Например: <code>../documents/skills</code>"),
                    ),
                }
                if kind not in prompts:
                    return
                flow_state, text = prompts[kind]
                await state.set_state(flow_state)
                await self._send(callback.message.chat.id, text, self._back_keyboard())
                return
            if data == "random:menu":
                await callback.answer()
                if callback.message:
                    await self._show_random_menu(callback.message.chat.id)
                return
            if data == "random:prompt":
                await callback.answer()
                prompt = self.db.random_prompt()
                if callback.message:
                    if prompt:
                        await self._show_prompt_card_for_user(
                            callback.message.chat.id, callback.from_user.id, prompt["id"]
                        )
                    else:
                        await self._send(
                            callback.message.chat.id, "Промптов пока нет.", self._back_keyboard()
                        )
                return
            if data == "jb:menu":
                await callback.answer()
                if callback.message:
                    await self._show_jb_menu(callback.message.chat.id)
                return
            if data == "jb:submit":
                await callback.answer()
                if callback.message:
                    await self.cmd_submit_jb(callback.message, state)
                return
            if data == "jb:watch" or data == "jb:watch:list":
                await callback.answer()
                if callback.message:
                    await self._show_jb_watches(
                        callback.message.chat.id, callback.from_user.id
                    )
                return
            if data == "jb:watch:add":
                await callback.answer()
                await state.set_state(Flow.watch_jb)
                if callback.message:
                    await self._send(
                        callback.message.chat.id,
                        f"{self._premium('jailbreak', '🔔')} <b>Подписка на джейлбрейки</b>\n\n"
                        "Напиши модель, за которой следить. Например: "
                        "<code>Claude Opus 5</code>, <code>GPT 6.1</code>, <code>фэйбл 5.2</code>.\n\n"
                        "Как только в каталог добавят джейлбрейк на эту модель — "
                        "пришлю уведомление с кнопкой.\n"
                        "Отправь /menu, чтобы отменить.",
                        self._back_keyboard(),
                    )
                return
            if data.startswith("jb:watch:del:"):
                token = parts[3] if len(parts) > 3 else ""
                removed = self._remove_watch_by_token(callback.from_user.id, token)
                await callback.answer(
                    "Подписка удалена" if removed else "Подписка не найдена",
                    show_alert=not removed,
                )
                if callback.message:
                    await self._show_jb_watches(
                        callback.message.chat.id, callback.from_user.id
                    )
                return
            if data.startswith("jb:watch:mk:"):
                item_id = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                item = self.db.get_jailbreak(item_id)
                if not item:
                    await callback.answer("Материал не найден", show_alert=True)
                    return
                model = str(item.get("model") or "").strip()
                query = model if model and model != "Не указана" else str(item.get("title") or "")[:60]
                try:
                    added = self.db.watch_jailbreak(callback.from_user.id, query)
                except ValueError as exc:
                    await callback.answer(str(exc), show_alert=True)
                    return
                await callback.answer(
                    f"🔔 Слежу за «{query}»" if added else "Такая подписка уже есть",
                    show_alert=True,
                )
                return
            if data == "jb:cats" or data.startswith("jb:cats:"):
                page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                await callback.answer()
                if callback.message:
                    await self._show_jb_families(callback.message.chat.id, page)
                return
            if data.startswith("jb:fam:"):
                family = self._resolve_jb_family(parts[2] if len(parts) > 2 else "")
                page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                if not family:
                    await callback.answer("Семейство не найдено", show_alert=True)
                    return
                await callback.answer()
                if callback.message:
                    await self._show_jb_models(callback.message.chat.id, family, page)
                return
            if data.startswith("jb:list:"):
                family = self._resolve_jb_family(parts[2] if len(parts) > 2 else "")
                model = self._resolve_jb_model(family, parts[3] if len(parts) > 3 else "")
                page = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 0
                if not family or not model:
                    await callback.answer("Модель не найдена", show_alert=True)
                    return
                await callback.answer()
                if callback.message:
                    await self._show_jb_list(
                        callback.message.chat.id, family, model, page, callback.message.message_id
                    )
                return
            if data.startswith("jb:view:"):
                item_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                await callback.answer()
                if callback.message:
                    await self._show_jb_card(
                        callback.message.chat.id, callback.from_user.id, item_id
                    )
                return
            if data.startswith("jb:dl:"):
                item_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                await callback.answer("Готовлю файл…")
                if callback.message:
                    await self._send_jb_file(
                        callback.message.chat.id, callback.from_user.id, item_id
                    )
                return
            if data.startswith("jb:vote:"):
                item_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                value = int(parts[3]) if len(parts) > 3 and parts[3].lstrip("-").isdigit() else 1
                if value not in {-1, 1} or not self.db.get_jailbreak(item_id):
                    await callback.answer("Материал недоступен", show_alert=True)
                    return
                up, down, chosen = self.db.vote_jailbreak(item_id, callback.from_user.id, value)
                await callback.answer(
                    f"Записал: {'👍' if chosen > 0 else '👎'} ({up}/{down})"
                )
                if callback.message:
                    await self._show_jb_card(
                        callback.message.chat.id,
                        callback.from_user.id,
                        item_id,
                        edit_message_id=callback.message.message_id,
                    )
                return
            if data == "jb:top":
                await callback.answer()
                if callback.message:
                    await self._show_jb_top(callback.message.chat.id, callback.from_user.id)
                return
            if data == "jb:rnd:working":
                await callback.answer()
                if callback.message:
                    await self._show_jb_random(
                        callback.message.chat.id, callback.from_user.id, working=True
                    )
                return
            if data == "jb:rnd":
                await callback.answer()
                if callback.message:
                    await self._show_jb_random(callback.message.chat.id, callback.from_user.id)
                return
            if data == "jb:search":
                await callback.answer()
                await state.set_state(Flow.jb_search)
                if callback.message:
                    await self._send(
                        callback.message.chat.id,
                        "🔎 Напиши название модели или ключевые слова.",
                        self._back_keyboard(),
                    )
                return
            if data == "jb:guide" or data.startswith("jb:guide:"):
                key = parts[2] if len(parts) > 2 else None
                await callback.answer()
                if callback.message:
                    await self._show_jb_guide(callback.message.chat.id, key)
                return
            if data == "jb:stats":
                await callback.answer()
                if callback.message:
                    await self._show_jb_stats(callback.message.chat.id)
                return
            if data == "skills:cats":
                await callback.answer()
                if callback.message:
                    await self._show_skill_categories(callback.message.chat.id)
                return
            if data == "new" or data.startswith("new:"):
                await callback.answer()
                if callback.message:
                    kind = parts[1] if len(parts) > 1 else "menu"
                    await self._show_new_items(callback.message.chat.id, kind)
                return
            if data == "prompts:cats":
                await callback.answer()
                if callback.message:
                    await self._show_prompt_categories(callback.message.chat.id)
                return
            if data == "skills:list" or data.startswith("skills:list:"):
                category = parts[2] if len(parts) > 2 else "all"
                page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                await callback.answer()
                if callback.message:
                    await self._show_skill_list(
                        callback.message.chat.id, category, page, callback.message.message_id
                    )
                return
            if data == "prompts:list" or data.startswith("prompts:list:"):
                category = self._resolve_prompt_category(parts[2] if len(parts) > 2 else "all")
                if not category:
                    await callback.answer("Категория не найдена", show_alert=True)
                    return
                page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                await callback.answer()
                if callback.message:
                    await self._show_prompt_list(
                        callback.message.chat.id, category, page, callback.message.message_id
                    )
                return
            if parts[0] in {"skills", "prompts"} and len(parts) >= 3:
                item_type = "skill" if parts[0] == "skills" else "prompt"
                action = parts[1]
                item_id = int(parts[2]) if parts[2].isdigit() else 0
                if action == "view":
                    await callback.answer()
                    if callback.message:
                        if item_type == "skill":
                            await self._show_skill_card_for_user(
                                callback.message.chat.id, callback.from_user.id, item_id
                            )
                        else:
                            await self._show_prompt_card_for_user(
                                callback.message.chat.id, callback.from_user.id, item_id
                            )
                    return
                if action == "dl" and item_type == "skill":
                    await callback.answer("Готовлю архив…")
                    if callback.message:
                        await self._download_skill(
                            callback.message.chat.id, callback.from_user.id, item_id
                        )
                    return
                if action == "md":
                    await callback.answer("Готовлю файл…")
                    if callback.message:
                        if item_type == "skill":
                            await self._send_skill_md(
                                callback.message.chat.id, callback.from_user.id, item_id
                            )
                        else:
                            await self._show_prompt_text(
                                callback.message.chat.id, callback.from_user.id, item_id
                            )
                    return
                if action == "fav":
                    await self._toggle_favorite(callback, item_type, item_id)
                    return
                if action == "ask":
                    await callback.answer()
                    if item_type == "skill":
                        await self._ask_about_skill(callback, state, item_id)
                    else:
                        await self._ask_about_prompt(callback, state, item_id)
                    return
            if data == "fav:list":
                await callback.answer()
                if callback.message:
                    await self._show_favorites(callback.message.chat.id, callback.from_user.id)
                return
            if data == "random:skill":
                await callback.answer()
                skill = self.db.random_skill()
                if callback.message and skill:
                    await self._show_skill_card_for_user(
                        callback.message.chat.id, callback.from_user.id, skill["id"]
                    )
                elif callback.message:
                    await self._send(
                        callback.message.chat.id,
                        "Каталог навыков пуст.",
                        self._back_keyboard(),
                    )
                return
            if data == "search:start":
                await callback.answer()
                await state.set_state(Flow.search)
                if callback.message:
                    await self._send(
                        callback.message.chat.id,
                        f"{self._premium('search', '🔎')} Опиши задачу или пришли ключевые слова.",
                        self._back_keyboard(),
                    )
                return
            if data == "ask:start" or data == "ask:last":
                await callback.answer()
                await state.set_state(Flow.ask)
                await state.update_data(focus_skill_id=None, focus_prompt_id=None)
                if callback.message:
                    text = (
                        f"{self._premium('chat', '💬')} <b>AI-помощник</b>\n\n"
                        "Напиши вопрос. Я найду подходящие навыки и промпты в каталоге."
                    )
                    if data == "ask:last" and self._last_queries.get(callback.from_user.id):
                        text += (
                            "\n\nПоследний запрос: "
                            f"<i>{esc(short(self._last_queries[callback.from_user.id], 120))}</i>"
                        )
                    await self._send(callback.message.chat.id, text, self._back_keyboard())
                return
            if data == "submit:start":
                await callback.answer()
                await state.set_state(Flow.submit)
                if callback.message:
                    await self.cmd_submit(callback.message, state)
                return
            if parts[0] == "modjb" and len(parts) == 3 and parts[2].isdigit():
                if not self._require_admin(callback.from_user.id):
                    await callback.answer("Только для админа", show_alert=True)
                    return
                action = parts[1]
                prompt_id = int(parts[2])
                await callback.answer()
                if not callback.message:
                    return
                if action == "view":
                    await self._show_pending_jb_card(
                        callback.message.chat.id, prompt_id, callback.message.message_id
                    )
                elif action == "file":
                    await self._send_pending_file(
                        callback.message.chat.id, "prompt", prompt_id
                    )
                elif action in {"approve", "reject"}:
                    await self._confirm_pending_jb(
                        callback.message.chat.id,
                        prompt_id,
                        action == "approve",
                        callback.message.message_id,
                    )
                elif action in {"approve_yes", "reject_yes"}:
                    await self._moderate_prompt(
                        callback.message.chat.id,
                        prompt_id,
                        action == "approve_yes",
                        callback.from_user.id,
                        callback.message.message_id,
                    )
                return
            if parts[0] == "mod" and len(parts) == 3 and parts[2].isdigit():
                if not self._require_admin(callback.from_user.id):
                    await callback.answer("Только для админа", show_alert=True)
                    return
                action = parts[1]
                skill_id = int(parts[2])
                await callback.answer()
                if not callback.message:
                    return
                if action == "view":
                    await self._show_pending_card(
                        callback.message.chat.id, skill_id, callback.message.message_id
                    )
                elif action == "file":
                    await self._send_pending_file(
                        callback.message.chat.id, "skill", skill_id
                    )
                elif action in {"approve", "reject"}:
                    await self._confirm_moderation(
                        callback.message.chat.id,
                        skill_id,
                        action == "approve",
                        callback.message.message_id,
                    )
                elif action in {"approve_yes", "reject_yes"}:
                    await self._moderate(
                        callback.message.chat.id,
                        skill_id,
                        action == "approve_yes",
                        callback.from_user.id,
                        callback.message.message_id,
                    )
                return
            await callback.answer()
        except (TelegramBadRequest, ValueError) as exc:
            logger.warning("Callback failed: %s", exc)
            try:
                await callback.answer("Не удалось выполнить действие", show_alert=True)
            except TelegramBadRequest:
                pass

    # --------------------------------------------------------------- rerender cards
    async def _show_skill_card_for_user(
        self,
        chat_id: int,
        user_id: int,
        skill_id: int,
        edit_message_id: int | None = None,
    ) -> None:
        skill = self.db.get_skill(skill_id)
        if not skill:
            await self._send(chat_id, "Навык не найден.", self._back_keyboard())
            return
        is_fav = self.db.is_favorite(user_id, "skill", skill_id)
        lines = [
            f"{self._premium('skills', '🧩')} <b>{esc(skill['name'])}</b>",
            "",
            esc(short(skill.get("description", ""), 900)) or "<i>Без описания</i>",
        ]
        meta = [f"Категория: {esc(category_label(skill.get('category', 'other')))}"]
        if skill.get("tags"):
            meta.append(f"Теги: {esc(short(skill['tags'], 160))}")
        if skill.get("author"):
            meta.append(f"Автор: {esc(short(skill['author'], 80))}")
        if skill.get("license"):
            meta.append(f"Лицензия: {esc(short(skill['license'], 60))}")
        if skill.get("version"):
            meta.append(f"Версия: {esc(short(skill['version'], 30))}")
        meta.append(f"Скачиваний: {int(skill.get('install_count') or 0)}")
        lines.extend(["", "\n".join(meta)])
        body = short(skill.get("body", ""), 500)
        if body and body != skill.get("description"):
            lines.extend(["", f"<blockquote expandable>{esc(body)}</blockquote>"])
        self._append_promo(lines)
        lines.extend(
            [
                "",
                "<b>Как использовать</b>",
                ("Скачай ZIP, распакуй и подключи <code>SKILL.md</code> к своему агенту "
                "(Claude Code, Cursor, Zed, OpenCode и т.п.)."),
                "",
                (
                    f"<i>Источник: {esc(skill.get('source_type', 'unknown'))}. "
                    "Чужой контент — проверь перед использованием.</i>"
                ),
            ]
        )
        rows = [
            [
                InlineKeyboardButton(
                    text="⭐ В избранном" if is_fav else "☆ В избранное",
                    callback_data=f"skills:fav:{skill_id}",
                ),
                InlineKeyboardButton(text="💬 Спросить AI", callback_data=f"skills:ask:{skill_id}"),
            ],
        ]
        source = safe_http_url(skill.get("source_url"))
        if source:
            rows.append([InlineKeyboardButton(text="🔗 Открыть источник", url=source)])
        rows.append(
            [
                InlineKeyboardButton(
                    text="← К списку", callback_data=f"skills:list:{skill.get('category', 'all')}:0"
                ),
                InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main"),
            ]
        )
        text = "\n".join(lines)
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        if edit_message_id is not None:
            await self._edit(chat_id, edit_message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)
            try:
                await self._download_skill(chat_id, user_id, skill_id)
            except TelegramAPIError:
                logger.exception("Could not auto-send skill file %s", skill_id)

    async def _show_prompt_card_for_user(
        self,
        chat_id: int,
        user_id: int,
        prompt_id: int,
        edit_message_id: int | None = None,
    ) -> None:
        prompt = self.db.get_prompt(prompt_id)
        if not prompt:
            await self._send(chat_id, "Промпт не найден.", self._back_keyboard())
            return
        if prompt.get("category") == "jailbreak":
            await self._show_jb_card(chat_id, user_id, prompt_id, edit_message_id)
            return
        is_fav = self.db.is_favorite(user_id, "prompt", prompt_id)
        source_url = safe_http_url(prompt.get("source_url"))
        lines = [
            f"{self._premium('prompts', '💡')} <b>{esc(prompt['title'])}</b>",
            "",
            esc(short(prompt.get("description", ""), 700)) or "<i>Без описания</i>",
            "",
            f"Категория: {esc(category_label(prompt.get('category', 'other')))}",
        ]
        if prompt.get("tags"):
            lines.append(f"Теги: {esc(short(prompt['tags'], 160))}")
        body_size = len(str(prompt.get("body") or ""))
        lines.extend(
            [
                "",
                (
                    f"<i>Полный текст: {body_size} символов. "
                    "Нажми «Показать текст», чтобы получить промпт файлом.</i>"
                ),
            ]
        )
        self._append_promo(lines)
        rows = [
            [
                InlineKeyboardButton(text="📄 Скачать .txt", callback_data=f"prompts:md:{prompt_id}"),
                InlineKeyboardButton(
                    text="⭐ В избранном" if is_fav else "☆ В избранное",
                    callback_data=f"prompts:fav:{prompt_id}",
                ),
            ],
            [InlineKeyboardButton(text="💬 Спросить AI", callback_data=f"prompts:ask:{prompt_id}")],
            [
                InlineKeyboardButton(
                    text="← К списку",
                    callback_data=(
                        f"prompts:list:{cb_token(str(prompt.get('category') or 'all'))}:0"
                    ),
                ),
                InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main"),
            ],
        ]
        if source_url:
            rows.insert(1, [InlineKeyboardButton(text="🔗 Источник", url=source_url)])
        text = "\n".join(lines)
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        if edit_message_id is not None:
            await self._edit(chat_id, edit_message_id, text, keyboard)
        else:
            await self._send(chat_id, text, keyboard)

    # -------------------------------------------------------------------- misc
    async def cmd_clear(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        if message.from_user:
            self.db.clear_chat(message.from_user.id)
        await self._send(message.chat.id, "🧹 Память чата очищена.", self._back_keyboard())

    async def on_error(self, event: ErrorEvent) -> bool:
        logger.exception("Unhandled update error", exc_info=event.exception)
        try:
            update = event.update
            if update.message:
                await self._send(
                    update.message.chat.id,
                    "Произошла ошибка. Попробуй ещё раз или открой /menu.",
                    self._back_keyboard(),
                )
            elif update.callback_query and update.callback_query.message:
                await update.callback_query.answer("Ошибка обработки", show_alert=True)
        except Exception:
            logger.debug("Could not notify the user about an error", exc_info=True)
        return True

    async def prepare(self) -> None:
        prompts = 0
        try:
            prompts = await asyncio.to_thread(sync_seed_prompts, self.db, self.cfg)
            logger.info("Seed prompts: %s", prompts)
        except (ImportFailure, OSError, UnicodeDecodeError, ValueError):
            logger.exception("Seed prompt sync failed; keeping existing catalog")
        if self.cfg.auto_import_local and self.cfg.local_skills_dir and self.db.count_skills() == 0:
            try:
                stats = await asyncio.to_thread(import_local, self.db, self.cfg)
                logger.info("Local import: %s", stats.summary())
            except (ImportFailure, BundleError, OSError, ValueError):
                logger.exception("Local import failed")

    async def _send_jb_watch_notification(
        self, user_id: int, item: dict, query: str
    ) -> None:
        title = str(item.get("display_title") or item.get("title") or "Jailbreak")
        model = str(item.get("model") or "Не указана")
        family = str(item.get("family") or "Другое")
        text = (
            f"{self._premium('jailbreak', '🔔')} <b>Новый джейлбрейк!</b>\n\n"
            f"По твоей подписке «{esc(query)}»:\n"
            f"<b>{esc(title)}</b>\n"
            f"{esc(family)} · {esc(model)}"
        )
        rows = [
            [InlineKeyboardButton(text="📂 Открыть", callback_data=f"jb:view:{item['id']}")],
            [
                InlineKeyboardButton(text="🔔 Мои подписки", callback_data="jb:watch"),
                InlineKeyboardButton(text="◀️ В меню", callback_data="menu:main"),
            ],
        ]
        await self._send(user_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    async def _jb_watch_tick(self) -> None:
        watches = await asyncio.to_thread(self.db.all_jb_watches)
        if not watches:
            return
        max_id = await asyncio.to_thread(self.db.max_jailbreak_id)
        for watch in watches:
            last = int(watch.get("last_seen_id") or 0)
            if last >= max_id:
                continue
            items = await asyncio.to_thread(self.db.jailbreaks_since, last, 100)
            if not items:
                continue
            query = str(watch["query"])
            user_id = int(watch["user_id"])
            newest_scanned = max(int(item["id"]) for item in items)
            matched = [item for item in items if watch_matches(query, item)]
            for item in matched[:3]:
                try:
                    await self._send_jb_watch_notification(user_id, item, query)
                except TelegramForbiddenError:
                    # user blocked the bot: drop all their watches
                    await asyncio.to_thread(self.db.delete_jb_watches, user_id)
                    break
                await asyncio.sleep(0.1)
            await asyncio.to_thread(
                self.db.touch_jb_watch, user_id, query, newest_scanned
            )

    async def _jb_watch_loop(self) -> None:
        while True:
            await asyncio.sleep(JB_WATCH_POLL_SECONDS)
            try:
                await self._jb_watch_tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("JB watch tick failed")

    async def run(self) -> None:
        await self.prepare()
        await self.bot.set_my_commands(
            [
                BotCommand(command="start", description="Открыть меню"),
                BotCommand(command="menu", description="Меню"),
                BotCommand(command="help", description="Помощь"),
                BotCommand(command="id", description="Мой Telegram ID"),
            ]
        )
        logger.info("Skillser polling started (model=%s)", self.cfg.inception_model)
        watch_task = asyncio.create_task(self._jb_watch_loop())
        try:
            await self.dp.start_polling(self.bot, allowed_updates=["message", "callback_query"])
        finally:
            watch_task.cancel()
            await self.bot.session.close()


async def run_bot(cfg: Config) -> None:
    app = SkillDexBot(cfg)
    await app.run()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        logger.error("Config error: %s", exc)
        raise SystemExit(78) from exc
    asyncio.run(run_bot(cfg))
