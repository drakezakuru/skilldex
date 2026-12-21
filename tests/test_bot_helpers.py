from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message

from skilldex.bot import SkillDexBot, cb_token, esc, format_ai, safe_http_url, short, split_raw
from skilldex.config import Config


def test_esc_and_short():
    assert esc("<b>&") == "&lt;b&gt;&amp;"
    assert short(" a   b\n c ", 10) == "a b c"
    assert short("abcdef", 4) == "abc…"


def test_format_ai_escapes_and_converts_markdown():
    text = format_ai("**bold** и *italic* и `code` и <script>")
    assert text == "<b>bold</b> и <i>italic</i> и <code>code</code> и &lt;script&gt;"


def test_split_raw_prefers_newline():
    text = "a" * 100 + "\n" + "b" * 100
    parts = split_raw(text, 120)
    assert parts[0].startswith("a")
    assert "b" in parts[1]
    assert all(len(part) <= 120 for part in parts)


def test_safe_http_url():
    assert safe_http_url("https://example.com") == "https://example.com"
    assert safe_http_url("javascript:alert(1)") is None
    assert safe_http_url("file:///etc/passwd") is None


def test_split_raw_uses_utf16_units():
    parts = split_raw("😀" * 5000, 100)
    assert parts
    assert all(len(part.encode("utf-16-le")) // 2 <= 100 for part in parts)


def test_callback_tokens_fit_telegram_limit():
    callback = f"jb:list:{cb_token('ОченьДлинноеСемейство' * 4)}:{cb_token('ОченьДлиннаяМодель' * 4)}:0"
    assert len(callback.encode("utf-8")) <= 64


def test_plain_keyboard_clears_custom_emoji(cfg: Config):
    cfg.bot_token = "123456:TESTTOKEN"
    app = SkillDexBot(cfg)
    try:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="test",
                        callback_data="test",
                        icon_custom_emoji_id="123456789",
                    )
                ]
            ]
        )
        plain = app._plain_keyboard(markup)
        assert plain is not None
        assert plain.inline_keyboard[0][0].icon_custom_emoji_id is None
        assert markup.inline_keyboard[0][0].icon_custom_emoji_id == "123456789"
    finally:
        asyncio.run(app.bot.session.close())


@pytest.mark.asyncio
async def test_edit_retries_custom_emoji_once(cfg: Config):
    cfg.bot_token = "123456:TESTTOKEN"
    app = SkillDexBot(cfg)
    calls: list[dict] = []

    async def fake_edit_message_text(**kwargs):
        calls.append(kwargs)
        raise TelegramBadRequest(method=None, message="custom emoji")

    try:
        app.bot.edit_message_text = fake_edit_message_text  # type: ignore[method-assign]
        with pytest.raises(TelegramBadRequest):
            await app._edit(1, 1, '<tg-emoji emoji-id="1">x</tg-emoji>')
        assert len(calls) == 2
        assert "tg-emoji" not in calls[1]["text"]
    finally:
        await app.bot.session.close()


@pytest.mark.asyncio
async def test_send_splits_too_long_message(cfg: Config):
    cfg.bot_token = "123456:TESTTOKEN"
    app = SkillDexBot(cfg)
    calls: list[tuple[str, dict]] = []

    async def fake_send_message(chat_id, text, **kwargs):
        calls.append((text, kwargs))
        if len(calls) == 1:
            raise TelegramBadRequest(method=None, message="message is too long")
        return Message(
            message_id=1,
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="private"),
            text=text,
        )

    try:
        app.bot.send_message = fake_send_message  # type: ignore[method-assign]
        await app._send(1, "x" * 5000)
        assert len(calls) >= 2
        assert calls[1][1]["parse_mode"] is None
        assert all(len(chunk) <= 3900 for chunk, _ in calls[1:])
    finally:
        await app.bot.session.close()


def test_bot_constructs_with_dummy_token(cfg: Config):
    cfg.bot_token = "123456:TESTTOKEN"
    app = SkillDexBot(cfg)
    try:
        assert len(app.router.message.handlers) > 10
        assert app._main_keyboard().inline_keyboard
        assert "Skillser" in app._main_text()
        for row in app._main_keyboard().inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64
    finally:
        asyncio.run(app.bot.session.close())
