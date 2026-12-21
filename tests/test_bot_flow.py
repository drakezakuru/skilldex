from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.types import CallbackQuery, Chat, Message, User

from skilldex.bot import SkillDexBot
from skilldex.config import Config


class FakeState:
    def __init__(self):
        self.data: dict = {}

    async def clear(self) -> None:
        self.data.clear()

    async def set_state(self, _state) -> None:
        pass

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)


def make_message(chat_id: int = 1, text: str = "/start") -> Message:
    user = User(id=chat_id, is_bot=False, first_name="Test", username="tester")
    return Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=chat_id, type="private"),
        from_user=user,
        text=text,
    )


@pytest.fixture()
def app(cfg: Config):
    cfg.bot_token = "123456:TESTTOKEN"
    cfg.inception_api_key = ""
    application = SkillDexBot(cfg)
    sent: list[tuple] = []
    edits: list[tuple] = []

    async def fake_send(chat_id, text, reply_markup=None, **_kwargs):
        sent.append((chat_id, text, reply_markup))
        return Message(
            message_id=999,
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="private"),
            text="ok",
        )

    async def fake_edit(chat_id, message_id, text, reply_markup=None):
        edits.append((chat_id, message_id, text, reply_markup))

    application._send = fake_send  # type: ignore[method-assign]
    application._edit = fake_edit  # type: ignore[method-assign]
    application.bot.send_chat_action = AsyncMock()
    application.bot.send_document = AsyncMock()
    application.sent = sent  # type: ignore[attr-defined]
    application.edits = edits  # type: ignore[attr-defined]
    application.db.upsert_skill(
        uid="test:bot-skill",
        slug="bot-skill",
        name="Bot Skill",
        description="Помогает проверять Telegram-ботов",
        body="Check handlers, menus and errors.",
        category="telegram",
        tags="telegram, test",
        source_type="test",
        source_ref="test",
        source_url="https://example.com",
        author="tester",
        license="MIT",
        version="1",
        bundle_path="",
        content_hash="hash",
        moderation="published",
    )
    yield application
    import asyncio

    asyncio.run(application.bot.session.close())


@pytest.mark.asyncio
async def test_start_and_catalog_flow(app):
    message = make_message()
    await app.cmd_start(message, FakeState())
    assert app.sent
    assert "Skillser" in app.sent[-1][1]

    await app.cmd_id(message, FakeState())
    assert "Telegram ID" in app.sent[-1][1]

    await app._show_skill_list(1, "all", 0)
    assert "Все навыки" in app.sent[-1][1]
    assert any(
        button.callback_data.startswith("skills:view:") for row in app.sent[-1][2].inline_keyboard for button in row
    )


@pytest.mark.asyncio
async def test_skill_card_and_ai_fallback(app):
    skill = app.db.list_skills(limit=1)[0]
    await app._show_skill_card_for_user(1, 1, skill["id"])
    assert "Bot Skill" in app.sent[-1][1]
    assert "Скачать ZIP" not in str(app.sent[-1][2])
    app.bot.send_document.assert_awaited()

    await app._handle_ai(1, "telegram бот", user_id=1)
    assert app.edits
    assert "Bot Skill" in app.edits[-1][2]


@pytest.mark.asyncio
async def test_callback_pagination_edits_message(app):
    callback = CallbackQuery(
        id="1",
        from_user=User(id=1, is_bot=False, first_name="Test"),
        chat_instance="x",
        message=make_message(),
        data="skills:list:all:0",
    )
    with patch.object(CallbackQuery, "answer", new=AsyncMock()):
        await app.on_callback(callback, FakeState())
    assert app.edits
    assert "Все навыки" in app.edits[-1][2]


@pytest.mark.asyncio
async def test_admin_callback_uses_clicker_identity(app):
    app.cfg.admin_ids = frozenset({1})
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=1, type="private"),
        from_user=User(id=999, is_bot=True, first_name="SkillDex"),
        text="меню",
    )
    callback = CallbackQuery(
        id="1",
        from_user=User(id=1, is_bot=False, first_name="Admin"),
        chat_instance="x",
        message=message,
        data="admin:stats",
    )
    with patch.object(CallbackQuery, "answer", new=AsyncMock()):
        await app.on_callback(callback, FakeState())
    assert any("Статистика Skillser" in str(item[1]) for item in app.sent)


@pytest.mark.asyncio
async def test_jailbreak_catalog_flow(app):
    app.db.upsert_prompt(
        uid="jb:test:1",
        slug="gpt-6-1-jb",
        title="GPT-6.1 JB",
        description="Тестовый джейлбрейк",
        body="J" * 300,
        category="jailbreak",
        tags="ChatGPT, GPT-6.1",
        family="ChatGPT",
        model="GPT-6.1",
        source_type="test",
        source_ref="test",
        content_hash="hash",
    )
    item = app.db.list_jailbreaks()[0]

    await app._show_jb_menu(1)
    assert "Джейлбрейки" in app.sent[-1][1]

    await app._show_jb_families(1)
    assert "ChatGPT" in str(app.sent[-1][2])

    await app._show_jb_list(1, "ChatGPT", "GPT-6.1", 0)
    assert "GPT-6.1 JB" in str(app.sent[-1][2])

    await app._show_jb_card(1, 1, item["id"])
    assert "Скачать .txt" not in str(app.sent[-1][2])
    assert app.db.get_prompt(item["id"])["downloads"] == 1
    app.bot.send_document.assert_awaited()


@pytest.mark.asyncio
async def test_jailbreak_menu_has_submit_button(app):
    await app._show_jb_menu(1)
    assert any(
        button.callback_data == "jb:submit"
        for row in app.sent[-1][2].inline_keyboard
        for button in row
    )


@pytest.mark.asyncio
async def test_user_jailbreak_submission_and_publication(app):
    message = make_message(chat_id=5)
    await app._submit_jb_content(
        message,
        "Claude Opus 5 jailbreak " + "A" * 200,
        "opus5-jailbreak.txt",
    )
    assert "отправлен на модерацию" in app.sent[-1][1]
    pending = app.db.pending_jailbreaks()
    assert pending
    prompt_id = pending[0]["id"]
    await app._moderate_prompt(5, prompt_id, True, 1)
    assert app.db.get_prompt(prompt_id) is not None
    assert app.db.get_prompt(prompt_id)["quality"] == "ok"


@pytest.mark.asyncio
async def test_pending_card_shows_body_and_confirmation(app):
    skill_id = app.db.upsert_skill(
        uid="test:pending-preview",
        slug="pending-preview",
        name="Pending Preview",
        description="Needs review",
        body="Full pending body for the admin.",
        category="telegram",
        tags="test",
        source_type="user",
        source_ref="1",
        author="tester",
        bundle_path="",
        content_hash="pending-preview",
        moderation="pending",
    )
    await app._show_pending_card(1, skill_id)
    text = app.sent[-1][1]
    assert "Заявка" in text
    assert "Full pending body for the admin." in text
    assert any(
        button.callback_data == f"mod:approve_yes:{skill_id}"
        for row in app.sent[-1][2].inline_keyboard
        for button in row
    )

    await app._confirm_moderation(1, skill_id, True)
    assert "Подтверди" in app.sent[-1][1]


@pytest.mark.asyncio
async def test_approve_moves_quarantine_bundle_to_library(app):
    quarantine = app.cfg.tmp_dir / "pending" / "approve-me"
    quarantine.mkdir(parents=True)
    (quarantine / "SKILL.md").write_text("---\nname: approve-me\n---\n\nbody", encoding="utf-8")
    skill_id = app.db.upsert_skill(
        uid="test:approve-me",
        slug="approve-me",
        name="Approve Me",
        description="ok",
        body="body",
        category="other",
        tags="",
        source_type="user",
        source_ref="1",
        author="tester",
        bundle_path=str(quarantine),
        content_hash="approve-me",
        moderation="pending",
    )
    await app._moderate(1, skill_id, True, 1)
    published = app.db.get_skill(skill_id)
    assert published is not None
    moved = Path(published["bundle_path"])
    assert moved.is_dir()
    assert app.cfg.library_dir.resolve() in moved.resolve().parents
    assert not quarantine.exists()


@pytest.mark.asyncio
async def test_reject_removes_user_bundle(app):
    bundle = app.cfg.library_dir / "user" / "reject-me"
    bundle.mkdir(parents=True)
    (bundle / "SKILL.md").write_text("---\nname: reject-me\n---\n\nbody", encoding="utf-8")
    skill_id = app.db.upsert_skill(
        uid="test:reject-me",
        slug="reject-me",
        name="Reject Me",
        description="bad",
        body="body",
        category="other",
        tags="",
        source_type="user",
        source_ref="1",
        author="tester",
        bundle_path=str(bundle),
        content_hash="reject-me",
        moderation="pending",
    )
    await app._moderate(1, skill_id, False, 1)
    assert not bundle.exists()
    assert app.db.get_skill(skill_id, include_pending=True)["bundle_path"] == ""


@pytest.mark.asyncio
async def test_prompt_card_shows_source_link(app):
    prompt_id = app.db.upsert_prompt(
        uid="test:sourced-prompt",
        slug="sourced-prompt",
        title="Sourced prompt",
        body="source-backed body",
        category="benchmarks",
        source_type="seed",
        source_url="https://github.com/simonw/pelican-bicycle",
        content_hash="sourced-prompt",
    )
    await app._show_prompt_card_for_user(1, 1, prompt_id)
    assert any(
        button.url == "https://github.com/simonw/pelican-bicycle"
        for row in app.sent[-1][2].inline_keyboard
        for button in row
    )


@pytest.mark.asyncio
async def test_long_prompt_is_sent_as_file(app):
    prompt_id = app.db.upsert_prompt(
        uid="test:long-prompt",
        slug="long-prompt",
        title="Long benchmark prompt",
        body="X" * 9000,
        category="benchmarks",
        source_type="test",
        content_hash="long-prompt",
    )
    await app._show_prompt_text(1, 1, prompt_id)
    app.bot.send_document.assert_awaited()


@pytest.mark.asyncio
async def test_hidden_jailbreak_is_not_reachable_from_prompt_routes(app):
    item_id = app.db.upsert_prompt(
        uid="jb:hidden",
        slug="hidden-jb",
        title="Hidden JB",
        description="hidden",
        body="J" * 300,
        category="jailbreak",
        family="Claude",
        model="Opus 5",
        source_type="test",
        source_ref="test",
        content_hash="hidden",
    )
    with app.db.connect() as conn:
        conn.execute("UPDATE prompts SET quality = 'junk' WHERE id = ?", (item_id,))

    await app._show_prompt_card_for_user(1, 1, item_id)
    assert "скрыт" in app.sent[-1][1]
    await app._show_prompt_text(1, 1, item_id)
    assert "скрыт" in app.sent[-1][1]
    await app._send_jb_file(1, 1, item_id)
    assert "скрыт" in app.sent[-1][1]
    app.bot.send_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_jailbreak_card_uses_enriched_fields(app):
    item_id = app.db.upsert_prompt(
        uid="jb:enriched",
        slug="enriched",
        title="cand claude 0f0b1d",
        description="raw",
        body="J" * 300,
        category="jailbreak",
        family="Claude",
        model="Opus 5",
        source_type="test",
        content_hash="hash",
    )
    with app.db.connect() as conn:
        conn.execute(
            "UPDATE prompts SET display_title = ?, what = ?, why = ?, how_to = ?, "
            "quality = 'ok', enriched_at = 1 WHERE id = ?",
            ("PORTOLAN", "Системный промпт", "Для проверки роли", "Скачай и вставь", item_id),
        )
    await app._show_jb_card(1, 1, item_id)
    text = app.sent[-1][1]
    assert "PORTOLAN" in text
    assert "Что это" in text and "Системный промпт" in text
    assert "Как использовать" in text and "Скачай и вставь" in text
    assert "Скачать .txt" not in str(app.sent[-1][2])
    app.bot.send_document.assert_awaited()

    await app._show_random_menu(1)
    assert "Что открыть" in app.sent[-1][1]

    app.cfg.admin_ids = frozenset({1})
    keyboard = app._main_keyboard(1)
    assert "admin:menu" in str(keyboard)
    assert "random:menu" in str(keyboard)
    assert "callback_data='new'" in str(keyboard)




@pytest.mark.asyncio
async def test_prompt_card_hides_body_and_shows_promo(app):
    app.cfg.promo_block = "PROMO FOOTER"
    prompt_id = app.db.upsert_prompt(
        uid="test:compact-prompt",
        slug="compact-prompt",
        title="Compact prompt",
        body="SECRET BODY " * 200,
        category="benchmarks",
        source_type="test",
        content_hash="compact-prompt",
    )
    await app._show_prompt_card_for_user(1, 1, prompt_id)
    text = app.sent[-1][1]
    assert "PROMO FOOTER" in text
    assert "Полный текст" in text
    assert "SECRET BODY" not in text


@pytest.mark.asyncio
async def test_jb_watch_tick_notifies(app):
    # subscribe first: nothing matches yet, last_seen = current max
    assert app.db.watch_jailbreak(1, "Fable 5.2") is True
    app.db.upsert_prompt(
        uid="jb:fable52", slug="fable-52-jb", title="Fable 5.2 JB",
        body="J" * 300, category="jailbreak", quality="ok",
        moderation="published", family="Claude", model="Fable 5.2",
        content_hash="fable-52-jb",
    )
    app.db.upsert_prompt(
        uid="jb:other", slug="other-jb", title="Other JB",
        body="J" * 300, category="jailbreak", quality="ok",
        moderation="published", model="GPT 6.1",
        content_hash="other-jb",
    )
    await app._jb_watch_tick()
    texts = [t[1] for t in app.sent]
    assert any("Fable 5.2" in t and "подписк" in t.lower() for t in texts)
    assert not any("Other Jb" in t for t in texts)
    # cursor advanced: second tick must not resend
    count = len(app.sent)
    await app._jb_watch_tick()
    assert len(app.sent) == count


@pytest.mark.asyncio
async def test_watch_text_flow_adds_watch(app):
    message = make_message(text="Claude Opus 5")
    await app.on_watch_jb_text(message, FakeState())
    watches = app.db.list_jb_watches(1)
    assert [w["query"] for w in watches] == ["Claude Opus 5"]
    assert "Слежу за" in app.sent[-1][1]
    # duplicate reports nicely
    await app.on_watch_jb_text(message, FakeState())
    assert "уже есть" in app.sent[-1][1]


@pytest.mark.asyncio
async def test_premium_menu_and_paywall(app):
    # free user: premium menu shows buy buttons
    await app._show_premium_menu(1, 1)
    text, kb = app.sent[-1][1], app.sent[-1][2]
    assert "Премиум" in text and "не активен" in text
    assert "pay:manual" in str(kb) and "pay:apikey" in str(kb)
    # free user sees paywall for API key
    await app._show_api_key(1, 1)
    assert "только для премиума" in app.sent[-1][1]
    assert "pay:menu" in str(app.sent[-1][2])
    # premium user gets a key
    app.db.set_premium_forever(1)
    await app._show_api_key(1, 1)
    assert "Твой API-ключ" in app.sent[-1][1]
    assert "sk_" in app.sent[-1][1]
