from __future__ import annotations

import json

from skilldex.importers import sync_seed_prompts
from skilldex.storage import Database


def make_skill(db: Database, **overrides):
    values = {
        "uid": "test:telegram-skill",
        "slug": "telegram-skill",
        "name": "Telegram Skill",
        "description": "Навык для проверки Telegram-ботов и кнопок",
        "body": "Use this skill to review a Telegram bot, its handlers and menu.",
        "category": "telegram",
        "tags": "telegram, bot, кнопки",
        "source_type": "test",
        "source_ref": "test",
        "source_url": "https://example.com/skill",
        "author": "tester",
        "license": "MIT",
        "version": "1.0",
        "bundle_path": "",
        "content_hash": "abc",
        "moderation": "published",
    }
    values.update(overrides)
    return db.upsert_skill(**values)


def test_seed_prompts_and_search(cfg, db):
    count = sync_seed_prompts(db, cfg)
    assert count == 61
    assert db.count_prompts() == 61
    results = db.search_prompts("aquarium", limit=5)
    assert results
    assert any(
        "aquarium" in item["title"].lower() or "aquarium" in item["body"].lower()
        for item in results
    )


def test_upsert_search_and_favorite(db):
    skill_id = make_skill(db)
    assert db.count_skills() == 1
    found = db.search_skills("Telegram", limit=5)
    assert found and found[0]["id"] == skill_id
    assert found[0]["name"] == "Telegram Skill"

    assert db.is_favorite(7, "skill", skill_id) is False
    assert db.toggle_favorite(7, "skill", skill_id) is True
    assert db.is_favorite(7, "skill", skill_id) is True
    assert db.list_favorites(7, "skill")[0]["id"] == skill_id
    assert db.toggle_favorite(7, "skill", skill_id) is False

    db.record_download(7, "skill", skill_id)
    assert db.get_skill(skill_id)["install_count"] == 1


def test_russian_prefix_search(db):
    make_skill(
        db,
        uid="test:ru",
        slug="ru-skill",
        name="Проверка ботов",
        description="Помогает проверять ботов и меню",
        body="Инструкция для проверки ботов",
        tags="боты, проверка",
    )
    found = db.search_skills("бот", limit=5)
    assert found
    assert found[0]["slug"] == "ru-skill"


def test_pending_moderation(db):
    skill_id = make_skill(
        db, uid="test:pending", slug="pending", name="Pending", moderation="pending"
    )
    assert db.get_skill(skill_id) is None
    assert db.get_skill(skill_id, include_pending=True)["moderation"] == "pending"
    assert len(db.pending_items()) == 1
    db.set_moderation("skill", skill_id, "published")
    assert db.get_skill(skill_id) is not None
    assert db.pending_items() == []


def test_chat_history_and_clear(db):
    db.add_chat_message(1, "user", "hello")
    db.add_chat_message(1, "assistant", "hi")
    assert [item["role"] for item in db.chat_history(1)] == ["user", "assistant"]
    db.clear_chat(1)
    assert db.chat_history(1) == []


def test_settings_and_export(db):
    db.set_setting("premium_emoji_overrides", '{"star": "123"}')
    assert db.get_setting("premium_emoji_overrides") == '{"star": "123"}'
    db.upsert_prompt(
        uid="seed:x",
        slug="x",
        title="X",
        description="",
        body="Body",
        category="other",
        tags="",
        source_type="seed",
        source_ref="",
        source_url="",
        author="",
        license="",
        version="",
        content_hash="",
        moderation="published",
    )
    snapshot = db.export_json()
    assert "seed:x" in snapshot


def test_moderation_claim_is_atomic(db):
    skill_id = db.upsert_skill(
        uid="test:claim",
        slug="claim",
        name="Claim",
        description="d",
        body="b",
        category="other",
        tags="",
        source_type="user",
        source_ref="1",
        author="t",
        bundle_path="",
        content_hash="claim",
        moderation="pending",
    )
    assert db.claim_moderation("skill", skill_id) is True
    assert db.claim_moderation("skill", skill_id) is False


def test_chat_history_expires_after_ten_minutes(db):
    db.add_chat_message(3, "user", "old")
    with db.connect() as conn:
        conn.execute("UPDATE chat_messages SET created_at = 0 WHERE user_id = 3")
    assert db.chat_history(3) == []
    db.add_chat_message(3, "user", "fresh")
    assert [item["content"] for item in db.chat_history(3)] == ["fresh"]


def test_russian_game_design_query_maps_to_english(db):
    db.upsert_skill(
        uid="test:game-design",
        slug="game-design",
        name="Game Design",
        description="Game design, level design and mechanics",
        body="Design game mechanics and levels.",
        category="coding",
        tags="game design, level design, геймдизайн",
        source_type="test",
        content_hash="game-design",
    )
    results = db.search_skills("дизайн игры", limit=5)
    assert results
    assert any(item["name"] == "Game Design" for item in results)


def test_download_counter_counts_unique_users_once(db):
    skill_id = make_skill(db)
    assert db.record_download(7, "skill", skill_id) is True
    assert db.record_download(7, "skill", skill_id) is False
    assert db.get_skill(skill_id)["install_count"] == 1
    assert db.record_download(8, "skill", skill_id) is True
    assert db.get_skill(skill_id)["install_count"] == 2


def test_seed_sync_preserves_updated_at_and_curates_order(cfg, db, tmp_path):
    path = tmp_path / "prompts.json"
    first = {
        "slug": "first",
        "title": "First",
        "body": "First body",
        "category": "benchmarks",
    }
    second = {
        "slug": "second",
        "title": "Second",
        "body": "Second body",
        "category": "benchmarks",
    }
    path.write_text(json.dumps({"prompts": [first, second]}), encoding="utf-8")
    cfg.prompts_seed_path = path
    sync_seed_prompts(db, cfg)
    before = {
        item["slug"]: db.get_prompt_by_uid(f"seed:{item['slug']}")
        for item in (first, second)
    }
    assert [p["slug"] for p in db.list_prompts("benchmarks", limit=10)] == ["first", "second"]

    path.write_text(json.dumps({"prompts": [second, first]}), encoding="utf-8")
    sync_seed_prompts(db, cfg)
    after = {
        item["slug"]: db.get_prompt_by_uid(f"seed:{item['slug']}")
        for item in (first, second)
    }
    assert after["first"]["id"] == before["first"]["id"]
    assert after["second"]["id"] == before["second"]["id"]
    assert after["first"]["updated_at"] == before["first"]["updated_at"]
    assert after["second"]["updated_at"] == before["second"]["updated_at"]
    assert after["first"]["sort_order"] == 1
    assert after["second"]["sort_order"] == 0
    assert [p["slug"] for p in db.list_prompts("benchmarks", limit=10)] == ["second", "first"]


def test_prompt_search_includes_enriched_fields(db):
    prompt_id = db.upsert_prompt(
        uid="seed:enriched-search",
        slug="enriched-search",
        title="Enriched",
        body="unrelated body",
        category="benchmarks",
        content_hash="enriched",
        moderation="published",
    )
    with db.connect() as conn:
        conn.execute(
            "UPDATE prompts SET display_title = ?, what = ?, why = ?, how_to = ? "
            "WHERE id = ?",
            (
                "SVG Pelican",
                "Нарисуй пеликана на велосипеде",
                "Проверка пространственного мышления",
                "Скопируй промпт целиком",
                prompt_id,
            ),
        )
    found = db.search_prompts("пеликана", category="benchmarks", limit=5)
    assert any(item["slug"] == "enriched-search" for item in found)


def test_search_alias_inside_sentence(db):
    make_skill(
        db,
        uid="test:game-design",
        slug="game-design",
        name="Game Design",
        description="Level design and game mechanics",
        body="Design game levels",
        tags="game design",
    )
    found = db.search_skills("хочу геймдизайн", limit=5)
    assert any(item["slug"] == "game-design" for item in found)


def test_russian_game_forms_reach_game_catalog(cfg, db):
    make_skill(
        db,
        uid="test:game-forms",
        slug="game-forms",
        name="Game Development",
        description="Build browser games and gameplay systems",
        body="Create a game from scratch",
        tags="game development",
    )
    sync_seed_prompts(db, cfg)
    for query in ("игра", "игры", "создать игру", "хочу сделать игру"):
        skills = db.search_skills(query, limit=10)
        assert any(item["slug"] == "game-forms" for item in skills), query
        prompts = db.search_prompts(query, limit=10)
        assert prompts, query
        assert any(
            "game" in (item["title"] + " " + item["body"]).lower()
            for item in prompts
        ), query


def test_newest_queries_return_fresh_items_first(db):
    first = make_skill(db, uid="test:old", slug="old", name="Old Skill")
    second = make_skill(db, uid="test:new", slug="new", name="New Skill")
    with db.connect() as conn:
        conn.execute("UPDATE skills SET created_at = 100 WHERE id = ?", (first,))
        conn.execute("UPDATE skills SET created_at = 200 WHERE id = ?", (second,))
    assert [item["id"] for item in db.newest_skills(2)] == [second, first]

    prompt_old = db.upsert_prompt(
        uid="seed:old-prompt", slug="old-prompt", title="Old Prompt", body="b",
        category="other", content_hash="o", moderation="published",
    )
    prompt_new = db.upsert_prompt(
        uid="seed:new-prompt", slug="new-prompt", title="New Prompt", body="b",
        category="other", content_hash="n", moderation="published",
    )
    with db.connect() as conn:
        conn.execute("UPDATE prompts SET created_at = 100 WHERE id = ?", (prompt_old,))
        conn.execute("UPDATE prompts SET created_at = 200 WHERE id = ?", (prompt_new,))
    assert [item["id"] for item in db.newest_prompts(2)] == [prompt_new, prompt_old]
