from __future__ import annotations

import json
from pathlib import Path

from skilldex.emoji import EmojiRegistry
from skilldex.storage import Database


def write_registry(path: Path, emoji_id: str = "") -> None:
    path.write_text(
        json.dumps(
            {
                "star": {"id": emoji_id, "fallback": "⭐"},
                "bot": {"id": "", "fallback": "🤖"},
            }
        ),
        encoding="utf-8",
    )


def test_fallback_and_custom_emoji(tmp_path: Path):
    path = tmp_path / "emoji.json"
    write_registry(path)
    registry = EmojiRegistry(path)
    assert registry.render("bot") == "🤖"
    assert registry.render("star") == "⭐"
    registry.set("star", "5368324170671202286")
    rendered = registry.render("star")
    assert "tg-emoji" in rendered
    assert 'emoji-id="5368324170671202286"' in rendered
    assert registry.strip_custom(rendered) == "⭐"
    assert registry.has_custom(rendered) is True


def test_empty_id_clears_custom(tmp_path: Path):
    path = tmp_path / "emoji.json"
    write_registry(path, "123")
    registry = EmojiRegistry(path)
    assert "tg-emoji" in registry.render("star")
    registry.set("star", "")
    assert registry.render("star") == "⭐"


def test_override_is_persisted_in_database(tmp_path: Path):
    path = tmp_path / "emoji.json"
    write_registry(path)
    db = Database(tmp_path / "db.sqlite")
    db.migrate()
    registry = EmojiRegistry(path, db)
    registry.set("star", "999")
    reloaded = EmojiRegistry(path, db)
    assert 'emoji-id="999"' in reloaded.render("star")
