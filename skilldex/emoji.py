"""Telegram premium/custom emoji with graceful Unicode fallback."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from .storage import Database

TAG_RE = re.compile(r'<tg-emoji\s+emoji-id="(\d+)">(.*?)</tg-emoji>', re.DOTALL)


class EmojiRegistry:
    def __init__(self, path: Path, db: Database | None = None):
        self.path = path
        self.db = db
        self._items: dict[str, dict[str, str]] = {}
        self.reload()

    def reload(self) -> None:
        raw: dict[str, Any] = {}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except (OSError, json.JSONDecodeError):
                raw = {}
        overrides: dict[str, str] = {}
        if self.db is not None:
            try:
                loaded = json.loads(self.db.get_setting("premium_emoji_overrides", "{}"))
                if isinstance(loaded, dict):
                    overrides = {
                        str(key): str(value)
                        for key, value in loaded.items()
                        if str(value).isdigit() or str(value) == "off"
                    }
            except (ValueError, TypeError):
                overrides = {}
        items: dict[str, dict[str, str]] = {}
        for key, value in raw.items():
            if key.startswith("_") or not isinstance(value, dict):
                continue
            emoji_id = str(value.get("id") or "").strip()
            if emoji_id and not emoji_id.isdigit():
                emoji_id = ""
            items[key] = {
                "id": emoji_id,
                "fallback": str(value.get("fallback") or "•"),
            }
        for key, emoji_id in overrides.items():
            items.setdefault(key, {"id": "", "fallback": "•"})
            items[key]["id"] = "" if emoji_id == "off" else emoji_id
        self._items = items

    def set(self, key: str, emoji_id: str) -> None:
        key = key.strip().lower()
        emoji_id = emoji_id.strip()
        if not re.fullmatch(r"[a-z0-9_-]{1,40}", key):
            raise ValueError("invalid emoji key")
        if emoji_id and not emoji_id.isdigit():
            raise ValueError("custom_emoji_id must be numeric")
        item = self._items.setdefault(key, {"id": "", "fallback": "•"})
        item["id"] = emoji_id
        if self.db is not None:
            overrides = {
                existing: (value["id"] or "off")
                for existing, value in self._items.items()
            }
            self.db.set_setting(
                "premium_emoji_overrides", json.dumps(overrides, ensure_ascii=False)
            )

    def plain(self, key: str, fallback: str | None = None) -> str:
        item = self._items.get(key, {})
        return item.get("fallback") or fallback or "•"

    def render(self, key: str, fallback: str | None = None) -> str:
        item = self._items.get(key, {})
        emoji_id = item.get("id") or ""
        text = html.escape(item.get("fallback") or fallback or "•")
        if emoji_id.isdigit():
            return f'<tg-emoji emoji-id="{emoji_id}">{text}</tg-emoji>'
        return text

    @staticmethod
    def strip_custom(text: str) -> str:
        return TAG_RE.sub(lambda match: match.group(2), text)

    @staticmethod
    def has_custom(text: str) -> bool:
        return bool(TAG_RE.search(text))

    def snapshot(self) -> dict[str, dict[str, str]]:
        return {key: dict(value) for key, value in self._items.items()}
