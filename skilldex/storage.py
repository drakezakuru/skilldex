"""SQLite storage and full-text search for the skill and prompt catalog."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SKILL_COLUMNS = (
    "uid",
    "slug",
    "name",
    "description",
    "body",
    "category",
    "tags",
    "source_type",
    "source_ref",
    "source_url",
    "author",
    "license",
    "version",
    "bundle_path",
    "content_hash",
    "moderation",
)

PROMPT_COLUMNS = (
    "uid",
    "slug",
    "title",
    "description",
    "body",
    "category",
    "tags",
    "family",
    "model",
    "source_type",
    "source_ref",
    "source_url",
    "author",
    "license",
    "version",
    "content_hash",
    "moderation",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    tags TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'local',
    source_ref TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    bundle_path TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    moderation TEXT NOT NULL DEFAULT 'published',
    install_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skills_category ON skills(category, moderation);
CREATE INDEX IF NOT EXISTS idx_skills_popular ON skills(install_count DESC);
CREATE INDEX IF NOT EXISTS idx_skills_updated ON skills(updated_at DESC);

CREATE TABLE IF NOT EXISTS prompts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    tags TEXT NOT NULL DEFAULT '',
    family TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    display_title TEXT NOT NULL DEFAULT '',
    what TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '',
    how_to TEXT NOT NULL DEFAULT '',
    quality TEXT NOT NULL DEFAULT 'ok',
    sort_order INTEGER NOT NULL DEFAULT 0,
    enriched_at INTEGER NOT NULL DEFAULT 0,
    source_type TEXT NOT NULL DEFAULT 'seed',
    source_ref TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    moderation TEXT NOT NULL DEFAULT 'published',
    usage_count INTEGER NOT NULL DEFAULT 0,
    votes_up INTEGER NOT NULL DEFAULT 0,
    votes_down INTEGER NOT NULL DEFAULT 0,
    downloads INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prompts_category ON prompts(category, moderation);
CREATE TABLE IF NOT EXISTS prompt_votes (
    prompt_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    value INTEGER NOT NULL CHECK (value IN (-1, 1)),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (prompt_id, user_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(
    name, description, tags, body,
    content='skills', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS prompts_fts USING fts5(
    title, description, tags, body, display_title, what, why, how_to,
    content='prompts', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS skills_ai AFTER INSERT ON skills BEGIN
    INSERT INTO skills_fts(rowid, name, description, tags, body)
    VALUES (new.id, new.name, new.description, new.tags, new.body);
END;
CREATE TRIGGER IF NOT EXISTS skills_ad AFTER DELETE ON skills BEGIN
    INSERT INTO skills_fts(skills_fts, rowid, name, description, tags, body)
    VALUES ('delete', old.id, old.name, old.description, old.tags, old.body);
END;
CREATE TRIGGER IF NOT EXISTS skills_au AFTER UPDATE ON skills BEGIN
    INSERT INTO skills_fts(skills_fts, rowid, name, description, tags, body)
    VALUES ('delete', old.id, old.name, old.description, old.tags, old.body);
    INSERT INTO skills_fts(rowid, name, description, tags, body)
    VALUES (new.id, new.name, new.description, new.tags, new.body);
END;

CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL,
    item_type TEXT NOT NULL CHECK (item_type IN ('skill', 'prompt')),
    item_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, item_type, item_id)
);
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    item_type TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    external_id TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at INTEGER NOT NULL,
    paid_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE(provider, external_id)
);
CREATE TABLE IF NOT EXISTS crypto_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    coin TEXT NOT NULL,
    chain TEXT NOT NULL,
    amount TEXT NOT NULL,
    address TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    txid TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    paid_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_crypto_pending ON crypto_requests(coin, chain, amount, status);
CREATE TABLE IF NOT EXISTS jb_watches (
    user_id INTEGER NOT NULL,
    query TEXT NOT NULL,
    last_seen_id INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, query)
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_user ON chat_messages(user_id, id DESC);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    status TEXT NOT NULL,
    imported INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS moderation_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    admin_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    content_hash TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
"""


def now() -> int:
    return int(time.time())


def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def normalize_slug(value: str) -> str:
    value = value.strip().lower().replace("_", "-")
    value = re.sub(r"[^\w.-]+", "-", value, flags=re.UNICODE)
    value = re.sub(r"-{2,}", "-", value).strip("-.")
    return value[:96] or "item"


def _match_expr(query: str) -> str:
    tokens = re.findall(r"[^\W_]+", query.lower(), flags=re.UNICODE)
    tokens = [token for token in tokens if len(token) >= 2][:8]
    return " OR ".join(f'"{token}"*' for token in tokens)


SEARCH_ALIASES = {
    "дизайн игры": "game design",
    "геймдизайн": "game design",
    "игровой дизайн": "game design",
    "геймдев": "game development",
    "разработка игр": "game development",
    "разработка игры": "game development",
    "создание игры": "game development",
    "создать игру": "game development",
    "сделать игру": "game development",
    "разработать игру": "game development",
    "игровые механики": "game mechanics",
    "проектирование игр": "game design",
    "уровни": "level design",
    # unicode61 does not stem Russian, so common forms must map explicitly.
    "игра": "game",
    "игры": "game",
    "игру": "game",
    "игре": "game",
    "игрой": "game",
    "игр": "game",
    "играм": "game",
    "играх": "game",
    "играми": "game",
    "играть": "game",
    "игровой": "game",
    "игровая": "game",
    "игровые": "game",
    "игрового": "game",
    "игровым": "game",
    "игровых": "game",
    "геймплей": "gameplay",
}


def expand_search_aliases(query: str) -> str:
    """Expand Russian search terms anywhere in the query, not only as the
    whole phrase. Longest aliases run first so "дизайн игры" wins over a
    shorter overlapping term."""
    if query.lower() in SEARCH_ALIASES:
        return SEARCH_ALIASES[query.lower()]
    expanded = query
    for alias in sorted(SEARCH_ALIASES, key=len, reverse=True):
        pattern = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)", re.IGNORECASE)
        expanded = pattern.sub(SEARCH_ALIASES[alias], expanded)
    return expanded


def _like_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def migrate(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            user_columns = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
            for name, ddl in {
                "premium_until": "INTEGER NOT NULL DEFAULT 0",
                "api_key": "TEXT NOT NULL DEFAULT ''",
            }.items():
                if name not in user_columns:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(prompts)").fetchall()}
            for name, ddl in {
                "family": "TEXT NOT NULL DEFAULT ''",
                "model": "TEXT NOT NULL DEFAULT ''",
                "display_title": "TEXT NOT NULL DEFAULT ''",
                "what": "TEXT NOT NULL DEFAULT ''",
                "why": "TEXT NOT NULL DEFAULT ''",
                "how_to": "TEXT NOT NULL DEFAULT ''",
                "quality": "TEXT NOT NULL DEFAULT 'ok'",
                "sort_order": "INTEGER NOT NULL DEFAULT 0",
                "enriched_at": "INTEGER NOT NULL DEFAULT 0",
                "votes_up": "INTEGER NOT NULL DEFAULT 0",
                "votes_down": "INTEGER NOT NULL DEFAULT 0",
                "downloads": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE prompts ADD COLUMN {name} {ddl}")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_prompts_family "
                "ON prompts(category, family, model)"
            )
            conn.execute(
                "DELETE FROM downloads WHERE id NOT IN ("
                "SELECT MIN(id) FROM downloads GROUP BY user_id, item_type, item_id)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_downloads_unique "
                "ON downloads(user_id, item_type, item_id)"
            )
            fts_columns = {
                row[1] for row in conn.execute("PRAGMA table_info(prompts_fts)").fetchall()
            }
            if not {"display_title", "what", "why", "how_to"} <= fts_columns:
                # Older databases indexed only title/description/tags/body.
                # Recreate the external-content index once so editor-enriched
                # fields become searchable, then rebuild from prompts.
                conn.executescript(
                    """
                    DROP TRIGGER IF EXISTS prompts_ai;
                    DROP TRIGGER IF EXISTS prompts_ad;
                    DROP TRIGGER IF EXISTS prompts_au;
                    DROP TABLE IF EXISTS prompts_fts;
                    CREATE VIRTUAL TABLE prompts_fts USING fts5(
                        title, description, tags, body, display_title, what, why, how_to,
                        content='prompts', content_rowid='id',
                        tokenize='unicode61 remove_diacritics 2'
                    );
                    INSERT INTO prompts_fts(
                        rowid, title, description, tags, body,
                        display_title, what, why, how_to
                    )
                    SELECT id, title, description, tags, body,
                           display_title, what, why, how_to
                    FROM prompts;
                    """
                )
            conn.executescript(
                """
                DROP TRIGGER IF EXISTS skills_au;
                CREATE TRIGGER skills_au AFTER UPDATE OF name, description, tags, body ON skills BEGIN
                    INSERT INTO skills_fts(skills_fts, rowid, name, description, tags, body)
                    VALUES ('delete', old.id, old.name, old.description, old.tags, old.body);
                    INSERT INTO skills_fts(rowid, name, description, tags, body)
                    VALUES (new.id, new.name, new.description, new.tags, new.body);
                END;
                DROP TRIGGER IF EXISTS prompts_ai;
                DROP TRIGGER IF EXISTS prompts_ad;
                DROP TRIGGER IF EXISTS prompts_au;
                CREATE TRIGGER prompts_ai AFTER INSERT ON prompts BEGIN
                    INSERT INTO prompts_fts(
                        rowid, title, description, tags, body,
                        display_title, what, why, how_to
                    )
                    VALUES (
                        new.id, new.title, new.description, new.tags, new.body,
                        new.display_title, new.what, new.why, new.how_to
                    );
                END;
                CREATE TRIGGER prompts_ad AFTER DELETE ON prompts BEGIN
                    INSERT INTO prompts_fts(
                        prompts_fts, rowid, title, description, tags, body,
                        display_title, what, why, how_to
                    )
                    VALUES (
                        'delete', old.id, old.title, old.description, old.tags, old.body,
                        old.display_title, old.what, old.why, old.how_to
                    );
                END;
                CREATE TRIGGER prompts_au AFTER UPDATE OF
                    title, description, tags, body, display_title, what, why, how_to
                ON prompts BEGIN
                    INSERT INTO prompts_fts(
                        prompts_fts, rowid, title, description, tags, body,
                        display_title, what, why, how_to
                    )
                    VALUES (
                        'delete', old.id, old.title, old.description, old.tags, old.body,
                        old.display_title, old.what, old.why, old.how_to
                    );
                    INSERT INTO prompts_fts(
                        rowid, title, description, tags, body,
                        display_title, what, why, how_to
                    )
                    VALUES (
                        new.id, new.title, new.description, new.tags, new.body,
                        new.display_title, new.what, new.why, new.how_to
                    );
                END;
                CREATE INDEX IF NOT EXISTS idx_skills_list
                    ON skills(install_count DESC, name COLLATE NOCASE ASC, id ASC)
                    WHERE moderation = 'published';
                CREATE INDEX IF NOT EXISTS idx_skills_category_list
                    ON skills(category, install_count DESC, name COLLATE NOCASE ASC, id ASC)
                    WHERE moderation = 'published';
                CREATE INDEX IF NOT EXISTS idx_prompts_list
                    ON prompts(sort_order ASC, title COLLATE NOCASE ASC, id ASC)
                    WHERE moderation = 'published' AND category != 'jailbreak';
                CREATE INDEX IF NOT EXISTS idx_jb_list
                    ON prompts(created_at DESC, id DESC)
                    WHERE moderation = 'published' AND category = 'jailbreak' AND quality = 'ok';
                CREATE INDEX IF NOT EXISTS idx_jb_top
                    ON prompts((votes_up - votes_down) DESC, votes_up DESC, downloads DESC,
                               created_at DESC, id DESC)
                    WHERE moderation = 'published' AND category = 'jailbreak' AND quality = 'ok';
                """
            )
            conn.execute("PRAGMA user_version=3")

    # ------------------------------------------------------------------ users
    def upsert_user(self, telegram_id: int, username: str = "", first_name: str = "") -> None:
        ts = now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO users(telegram_id, username, first_name, created_at, last_seen)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    username=excluded.username,
                    first_name=excluded.first_name,
                    last_seen=excluded.last_seen
                """,
                (telegram_id, username or "", first_name or "", ts, ts),
            )

    PREMIUM_FOREVER = 2_000_000_000_000  # ~year 60333, effectively lifetime

    def set_premium_forever(self, user_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO users(telegram_id, username, first_name, created_at, last_seen, "
                "premium_until) VALUES (?, '', '', ?, ?, ?) "
                "ON CONFLICT(telegram_id) DO UPDATE SET premium_until = excluded.premium_until",
                (user_id, now(), now(), self.PREMIUM_FOREVER),
            )

    def is_premium(self, user_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT premium_until FROM users WHERE telegram_id = ?", (user_id,)
            ).fetchone()
            return bool(row and int(row[0]) > now())

    def get_or_create_api_key(self, user_id: int) -> str:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT api_key FROM users WHERE telegram_id = ?", (user_id,)
            ).fetchone()
            if row and str(row[0]).strip():
                return str(row[0])
            key = "sk_" + secrets.token_urlsafe(24)
            conn.execute(
                "INSERT INTO users(telegram_id, username, first_name, created_at, last_seen, "
                "api_key) VALUES (?, '', '', ?, ?, ?) "
                "ON CONFLICT(telegram_id) DO UPDATE SET api_key = excluded.api_key",
                (user_id, now(), now(), key),
            )
            return key

    def user_id_by_api_key(self, key: str) -> int | None:
        key = (key or "").strip()
        if not key.startswith("sk_"):
            return None
        with self.connect() as conn:
            row = conn.execute(
                "SELECT telegram_id FROM users WHERE api_key = ?", (key,)
            ).fetchone()
            return int(row[0]) if row else None

    def user_count(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    # ------------------------------------------------------------------ skills
    def upsert_skill(self, **values: Any) -> int:
        data = {column: values.get(column, "") for column in SKILL_COLUMNS}
        data["name"] = data["name"] or data["slug"] or "Untitled skill"
        data["category"] = data["category"] or "other"
        data["moderation"] = data["moderation"] or "published"
        data["slug"] = normalize_slug(str(data["slug"] or data["name"]))
        data["uid"] = str(data["uid"]).strip()
        if not data["uid"]:
            raise ValueError("uid is required")
        ts = now()
        with self.connect() as conn:
            row = conn.execute(
                f"""
                INSERT INTO skills({", ".join(SKILL_COLUMNS)}, created_at, updated_at)
                VALUES ({", ".join("?" for _ in SKILL_COLUMNS)}, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    slug=excluded.slug,
                    name=excluded.name,
                    description=excluded.description,
                    body=excluded.body,
                    category=excluded.category,
                    tags=excluded.tags,
                    source_type=excluded.source_type,
                    source_ref=excluded.source_ref,
                    source_url=excluded.source_url,
                    author=excluded.author,
                    license=excluded.license,
                    version=excluded.version,
                    bundle_path=excluded.bundle_path,
                    content_hash=excluded.content_hash,
                    moderation=excluded.moderation,
                    updated_at=excluded.updated_at
                RETURNING id
                """,
                tuple(data[column] for column in SKILL_COLUMNS) + (ts, ts),
            ).fetchone()
            return int(row[0])

    def get_skill(self, skill_id: int, include_pending: bool = False) -> dict[str, Any] | None:
        query = "SELECT * FROM skills WHERE id = ?"
        params: list[Any] = [skill_id]
        if not include_pending:
            query += " AND moderation = 'published'"
        with self.connect() as conn:
            return _dict(conn.execute(query, params).fetchone())

    def get_skill_by_uid(self, uid: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return _dict(conn.execute("SELECT * FROM skills WHERE uid = ?", (uid,)).fetchone())

    def delete_skill(self, skill_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM skills WHERE id = ?", (skill_id,))

    def set_skill_bundle(self, skill_id: int, bundle_path: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE skills SET bundle_path = ?, updated_at = ? WHERE id = ?",
                (bundle_path, now(), skill_id),
            )

    def clear_skill_bundle(self, skill_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE skills SET bundle_path = '', updated_at = ? WHERE id = ?",
                (now(), skill_id),
            )

    def list_skills(
        self, category: str | None = None, offset: int = 0, limit: int = 8
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM skills WHERE moderation = 'published'"
        params: list[Any] = []
        if category and category != "all":
            query += " AND category = ?"
            params.append(category)
        query += " ORDER BY install_count DESC, name COLLATE NOCASE ASC, id ASC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self.connect() as conn:
            return _dicts(conn.execute(query, params).fetchall())

    def count_skills(self, category: str | None = None) -> int:
        query = "SELECT COUNT(*) FROM skills WHERE moderation = 'published'"
        params: list[Any] = []
        if category and category != "all":
            query += " AND category = ?"
            params.append(category)
        with self.connect() as conn:
            return int(conn.execute(query, params).fetchone()[0])

    def search_skills(
        self, query: str, category: str | None = None, limit: int = 8
    ) -> list[dict[str, Any]]:
        query = query.strip()
        query = expand_search_aliases(query)
        if not query:
            return self.list_skills(category, 0, limit)
        expr = _match_expr(query)
        rows: list[sqlite3.Row] = []
        if expr:
            sql = """
                SELECT s.*, bm25(skills_fts, 8.0, 4.0, 3.0, 1.0) AS search_rank
                FROM skills_fts
                JOIN skills s ON s.id = skills_fts.rowid
                WHERE skills_fts MATCH ? AND s.moderation = 'published'
            """
            params: list[Any] = [expr]
            if category and category != "all":
                sql += " AND s.category = ?"
                params.append(category)
            sql += " ORDER BY search_rank ASC, s.install_count DESC, s.id ASC LIMIT ?"
            params.append(limit)
            try:
                with self.connect() as conn:
                    rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            if len(query) < 2:
                return []
            sql = """
                SELECT * FROM skills
                WHERE moderation = 'published'
                  AND (name LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\'
                       OR tags LIKE ? ESCAPE '\\')
            """
            pattern = _like_pattern(query)
            params = [pattern, pattern, pattern]
            if category and category != "all":
                sql += " AND category = ?"
                params.append(category)
            sql += " ORDER BY install_count DESC, name COLLATE NOCASE ASC, id ASC LIMIT ?"
            params.append(limit)
            with self.connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        return _dicts(rows)

    def list_categories(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT category, COUNT(*) AS count
                FROM skills WHERE moderation = 'published'
                GROUP BY category ORDER BY count DESC, category ASC
                """
            ).fetchall()
            return _dicts(rows)

    def random_skill(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            return _dict(
                conn.execute(
                    "SELECT * FROM skills WHERE moderation = 'published' "
                    "ORDER BY RANDOM() LIMIT 1"
                ).fetchone()
            )

    def set_moderation(self, item_type: str, item_id: int, status: str) -> None:
        table = "skills" if item_type == "skill" else "prompts"
        with self.connect() as conn:
            conn.execute(
                f"UPDATE {table} SET moderation = ?, updated_at = ? WHERE id = ?",
                (status, now(), item_id),
            )

    def claim_moderation(
        self, item_type: str, item_id: int, expected: str = "pending"
    ) -> bool:
        """Atomically claim a pending item so two admins cannot act twice."""
        table = "skills" if item_type == "skill" else "prompts"
        with self.connect() as conn:
            cursor = conn.execute(
                f"UPDATE {table} SET moderation = 'processing', updated_at = ? "
                f"WHERE id = ? AND moderation = ?",
                (now(), item_id, expected),
            )
            return cursor.rowcount == 1

    def record_moderation(
        self,
        item_type: str,
        item_id: int,
        admin_id: int,
        action: str,
        content_hash: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO moderation_audit"
                "(item_type, item_id, admin_id, action, content_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (item_type, item_id, admin_id, action, content_hash, now()),
            )

    def count_pending_skills(self) -> int:
        with self.connect() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM skills WHERE moderation = 'pending'"
                ).fetchone()[0]
            )

    def count_pending_jailbreaks(self) -> int:
        with self.connect() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM prompts WHERE category = 'jailbreak' "
                    "AND moderation = 'pending'"
                ).fetchone()[0]
            )

    def pending_items(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(
                conn.execute(
                    "SELECT * FROM skills WHERE moderation = 'pending' "
                    "ORDER BY created_at ASC LIMIT 30"
                ).fetchall()
            )

    def pending_jailbreaks(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(
                conn.execute(
                    "SELECT * FROM prompts WHERE category = 'jailbreak' "
                    "AND moderation = 'pending' ORDER BY created_at ASC LIMIT 30"
                ).fetchall()
            )

    # ----------------------------------------------------------------- prompts
    def upsert_prompt(self, **values: Any) -> int:
        data = {column: values.get(column, "") for column in PROMPT_COLUMNS}
        data["title"] = data["title"] or data["slug"] or "Untitled prompt"
        data["category"] = data["category"] or "other"
        data["moderation"] = data["moderation"] or "published"
        data["slug"] = normalize_slug(str(data["slug"] or data["title"]))
        data["uid"] = str(data["uid"]).strip()
        if not data["uid"]:
            raise ValueError("uid is required")
        ts = now()
        with self.connect() as conn:
            row = conn.execute(
                f"""
                INSERT INTO prompts({", ".join(PROMPT_COLUMNS)}, created_at, updated_at)
                VALUES ({", ".join("?" for _ in PROMPT_COLUMNS)}, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    slug=excluded.slug,
                    title=excluded.title,
                    description=excluded.description,
                    body=excluded.body,
                    category=excluded.category,
                    tags=excluded.tags,
                    source_type=excluded.source_type,
                    source_ref=excluded.source_ref,
                    source_url=excluded.source_url,
                    author=excluded.author,
                    license=excluded.license,
                    version=excluded.version,
                    content_hash=excluded.content_hash,
                    moderation=excluded.moderation,
                    updated_at=excluded.updated_at
                RETURNING id
                """,
                tuple(data[column] for column in PROMPT_COLUMNS) + (ts, ts),
            ).fetchone()
            return int(row[0])

    def get_prompt(self, prompt_id: int, include_pending: bool = False) -> dict[str, Any] | None:
        query = "SELECT * FROM prompts WHERE id = ?"
        params: list[Any] = [prompt_id]
        if not include_pending:
            query += " AND moderation = 'published'"
        with self.connect() as conn:
            return _dict(conn.execute(query, params).fetchone())

    def get_prompt_by_uid(self, uid: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return _dict(
                conn.execute("SELECT * FROM prompts WHERE uid = ?", (uid,)).fetchone()
            )

    def set_prompt_sort_order(self, prompt_id: int, sort_order: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE prompts SET sort_order = ? WHERE id = ?",
                (int(sort_order), prompt_id),
            )

    def get_public_prompt(self, prompt_id: int) -> dict[str, Any] | None:
        """A normal prompt card: published and never a jailbreak item."""
        with self.connect() as conn:
            return _dict(
                conn.execute(
                    "SELECT * FROM prompts WHERE id = ? AND moderation = 'published' "
                    "AND category != 'jailbreak'",
                    (prompt_id,),
                ).fetchone()
            )

    def get_jailbreak(self, prompt_id: int) -> dict[str, Any] | None:
        """A visible jailbreak card: published, jailbreak, quality-approved."""
        with self.connect() as conn:
            return _dict(
                conn.execute(
                    "SELECT * FROM prompts WHERE id = ? AND moderation = 'published' "
                    "AND category = 'jailbreak' AND quality = 'ok'",
                    (prompt_id,),
                ).fetchone()
            )

    def list_prompts(
        self, category: str | None = None, offset: int = 0, limit: int = 8
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM prompts WHERE moderation = 'published'"
        params: list[Any] = []
        if category == "jailbreak":
            query += " AND category = 'jailbreak' AND quality = 'ok'"
        elif category and category != "all":
            query += " AND category = ?"
            params.append(category)
        else:
            query += " AND category != 'jailbreak'"
        query += " ORDER BY sort_order ASC, title COLLATE NOCASE ASC, id ASC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self.connect() as conn:
            return _dicts(conn.execute(query, params).fetchall())

    def count_prompts(self, category: str | None = None) -> int:
        query = "SELECT COUNT(*) FROM prompts WHERE moderation = 'published'"
        params: list[Any] = []
        if category == "jailbreak":
            query += " AND category = 'jailbreak' AND quality = 'ok'"
        elif category and category != "all":
            query += " AND category = ?"
            params.append(category)
        else:
            query += " AND category != 'jailbreak'"
        with self.connect() as conn:
            return int(conn.execute(query, params).fetchone()[0])

    def search_prompts(
        self, query: str, category: str | None = None, limit: int = 6
    ) -> list[dict[str, Any]]:
        query = query.strip()
        query = expand_search_aliases(query)
        if not query:
            return self.list_prompts(category, 0, limit)
        expr = _match_expr(query)
        rows: list[sqlite3.Row] = []
        if expr:
            sql = """
                SELECT p.*, bm25(
                    prompts_fts, 8.0, 4.0, 3.0, 1.0, 7.0, 3.0, 2.0, 2.0
                ) AS search_rank
                FROM prompts_fts
                JOIN prompts p ON p.id = prompts_fts.rowid
                WHERE prompts_fts MATCH ? AND p.moderation = 'published'
            """
            params: list[Any] = [expr]
            if category and category != "all":
                sql += " AND p.category = ?"
                params.append(category)
                if category == "jailbreak":
                    sql += " AND p.quality = 'ok'"
            elif category != "jailbreak":
                sql += " AND p.category != 'jailbreak'"
            sql += " ORDER BY search_rank ASC, p.id ASC LIMIT ?"
            params.append(limit)
            try:
                with self.connect() as conn:
                    rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            if len(query) < 2:
                return []
            pattern = _like_pattern(query)
            enriched = (
                "display_title LIKE ? ESCAPE '\\' OR what LIKE ? ESCAPE '\\' "
                "OR why LIKE ? ESCAPE '\\' OR how_to LIKE ? ESCAPE '\\'"
            )
            if category == "jailbreak":
                sql = f"""
                    SELECT * FROM prompts
                    WHERE moderation = 'published'
                      AND (title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\'
                           OR tags LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\'
                           OR {enriched})
                """
                params = [pattern] * 8
            else:
                sql = f"""
                    SELECT * FROM prompts
                    WHERE moderation = 'published'
                      AND (title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\'
                           OR tags LIKE ? ESCAPE '\\' OR {enriched})
                """
                params = [pattern] * 7
            if category and category != "all":
                sql += " AND category = ?"
                params.append(category)
                if category == "jailbreak":
                    sql += " AND quality = 'ok'"
            elif category != "jailbreak":
                sql += " AND category != 'jailbreak'"
            sql += " ORDER BY sort_order ASC, id ASC LIMIT ?"
            params.append(limit)
            with self.connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        return _dicts(rows)

    def prompt_categories(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT category, COUNT(*) AS count
                FROM prompts WHERE moderation = 'published' AND category != 'jailbreak'
                GROUP BY category ORDER BY count DESC, category ASC
                """
            ).fetchall()
            return _dicts(rows)

    # ------------------------------------------------------------- jailbreaks
    @staticmethod
    def _jailbreak_filter(
        family: str | None, model: str | None, include_junk: bool = False
    ) -> tuple[str, list[Any]]:
        sql = " AND category = 'jailbreak'"
        if not include_junk:
            sql += " AND quality = 'ok'"
        params: list[Any] = []
        if family and family != "all":
            sql += " AND family = ?"
            params.append(family)
        if model and model != "all":
            sql += " AND model = ?"
            params.append(model)
        return sql, params

    # -------------------------------------------------------- crypto requests
    def create_crypto_request(
        self, user_id: int, coin: str, chain: str, amount: str, address: str
    ) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "INSERT INTO crypto_requests(user_id, coin, chain, amount, address, "
                "status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (user_id, coin, chain, amount, address, now()),
            )
            return int(row.lastrowid)

    def crypto_amount_taken(self, coin: str, chain: str, amount: str) -> bool:
        with self.connect() as conn:
            return bool(
                conn.execute(
                    "SELECT 1 FROM crypto_requests WHERE coin = ? AND chain = ? "
                    "AND amount = ? AND status = 'pending'",
                    (coin, chain, amount),
                ).fetchone()
            )

    def get_crypto_request(self, request_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            return _dict(
                conn.execute(
                    "SELECT * FROM crypto_requests WHERE id = ?", (request_id,)
                ).fetchone()
            )

    def mark_crypto_paid(self, request_id: int, txid: str) -> int | None:
        """pending -> paid once; returns user_id. Unique txid guard."""
        with self.connect() as conn:
            clash = conn.execute(
                "SELECT 1 FROM crypto_requests WHERE txid = ? AND id != ?",
                (txid, request_id),
            ).fetchone()
            if clash:
                return None
            cursor = conn.execute(
                "UPDATE crypto_requests SET status = 'paid', txid = ?, paid_at = ? "
                "WHERE id = ? AND status = 'pending'",
                (txid, now(), request_id),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT user_id FROM crypto_requests WHERE id = ?", (request_id,)
            ).fetchone()
            return int(row[0]) if row else None

    def expire_stale_crypto(self, ttl_seconds: int = 3600) -> None:
        cutoff = now() - max(60, ttl_seconds)
        with self.connect() as conn:
            conn.execute(
                "UPDATE crypto_requests SET status = 'expired' "
                "WHERE status = 'pending' AND created_at < ?",
                (cutoff,),
            )

    # --------------------------------------------------------------- payments
    def create_payment(
        self,
        user_id: int,
        provider: str,
        external_id: str,
        amount: float,
        currency: str,
    ) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "INSERT INTO payments(user_id, provider, external_id, amount, currency, "
                "status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (user_id, provider, external_id, amount, currency, now()),
            )
            return int(row.lastrowid)

    def get_payment(self, provider: str, external_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return _dict(
                conn.execute(
                    "SELECT * FROM payments WHERE provider = ? AND external_id = ?",
                    (provider, external_id),
                ).fetchone()
            )

    def mark_payment_paid(self, provider: str, external_id: str) -> int | None:
        """Mark paid once. Returns user_id, or None if already paid/unknown."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT user_id, status FROM payments WHERE provider = ? AND external_id = ?",
                (provider, external_id),
            ).fetchone()
            if not row or row[1] == "paid":
                return None
            conn.execute(
                "UPDATE payments SET status = 'paid', paid_at = ? "
                "WHERE provider = ? AND external_id = ?",
                (now(), provider, external_id),
            )
            return int(row[0])

    def update_payment_external(self, old_external_id: str, new_external_id: str) -> None:
        """Replace a provisional external id with the provider's invoice id."""
        with self.connect() as conn:
            conn.execute(
                "UPDATE payments SET external_id = ? WHERE external_id = ?",
                (new_external_id, old_external_id),
            )

    def get_pending_payment(self, user_id: int, provider: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return _dict(
                conn.execute(
                    "SELECT * FROM payments WHERE user_id = ? AND provider = ? "
                    "AND status = 'pending' ORDER BY id DESC LIMIT 1",
                    (user_id, provider),
                ).fetchone()
            )

    # ------------------------------------------------------------ jb watches
    MAX_JB_WATCHES_PER_USER = 10

    def watch_jailbreak(self, user_id: int, query: str) -> bool:
        """Subscribe user to new jailbreaks matching query. False = exists/limit."""
        query = " ".join(query.split()).strip()
        if not query:
            return False
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT 1 FROM jb_watches WHERE user_id = ? AND query = ?",
                (user_id, query),
            ).fetchone()
            if existing:
                return False
            count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM jb_watches WHERE user_id = ?", (user_id,)
                ).fetchone()[0]
            )
            if count >= self.MAX_JB_WATCHES_PER_USER:
                raise ValueError(
                    f"максимум {self.MAX_JB_WATCHES_PER_USER} подписок на джейлбрейки"
                )
            last_seen = int(
                conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM prompts "
                    "WHERE moderation = 'published' AND category = 'jailbreak' "
                    "AND quality = 'ok'"
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO jb_watches(user_id, query, last_seen_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (user_id, query, last_seen, now()),
            )
            return True

    def unwatch_jailbreak(self, user_id: int, query: str) -> bool:
        with self.connect() as conn:
            cursor = conn.execute(
                "DELETE FROM jb_watches WHERE user_id = ? AND query = ?",
                (user_id, query),
            )
            return cursor.rowcount > 0

    def list_jb_watches(self, user_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(
                conn.execute(
                    "SELECT * FROM jb_watches WHERE user_id = ? "
                    "ORDER BY created_at ASC, query ASC",
                    (user_id,),
                ).fetchall()
            )

    def all_jb_watches(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(conn.execute("SELECT * FROM jb_watches").fetchall())

    def touch_jb_watch(self, user_id: int, query: str, last_seen_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE jb_watches SET last_seen_id = ? WHERE user_id = ? AND query = ?",
                (last_seen_id, user_id, query),
            )

    def delete_jb_watches(self, user_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM jb_watches WHERE user_id = ?", (user_id,))

    def max_jailbreak_id(self) -> int:
        with self.connect() as conn:
            return int(
                conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM prompts "
                    "WHERE moderation = 'published' AND category = 'jailbreak' "
                    "AND quality = 'ok'"
                ).fetchone()[0]
            )

    def jailbreaks_since(self, last_id: int, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(
                conn.execute(
                    "SELECT * FROM prompts WHERE moderation = 'published' "
                    "AND category = 'jailbreak' AND quality = 'ok' AND id > ? "
                    "ORDER BY id ASC LIMIT ?",
                    (last_id, limit),
                ).fetchall()
            )

    def newest_skills(self, limit: int = 8) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(
                conn.execute(
                    "SELECT * FROM skills WHERE moderation = 'published' "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            )

    def newest_prompts(self, limit: int = 8) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(
                conn.execute(
                    "SELECT * FROM prompts WHERE moderation = 'published' "
                    "AND category != 'jailbreak' "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            )

    def newest_jailbreaks(self, limit: int = 8) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return _dicts(
                conn.execute(
                    "SELECT * FROM prompts WHERE moderation = 'published' "
                    "AND category = 'jailbreak' AND quality = 'ok' "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            )

    def list_jailbreaks(
        self,
        family: str | None = None,
        model: str | None = None,
        offset: int = 0,
        limit: int = 8,
        include_junk: bool = False,
    ) -> list[dict[str, Any]]:
        filter_sql, params = self._jailbreak_filter(family, model, include_junk)
        sql = (
            "SELECT * FROM prompts WHERE moderation = 'published'"
            + filter_sql
            + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])
        with self.connect() as conn:
            return _dicts(conn.execute(sql, params).fetchall())

    def count_jailbreaks(
        self,
        family: str | None = None,
        model: str | None = None,
        include_junk: bool = False,
    ) -> int:
        filter_sql, params = self._jailbreak_filter(family, model, include_junk)
        sql = "SELECT COUNT(*) FROM prompts WHERE moderation = 'published'" + filter_sql
        with self.connect() as conn:
            return int(conn.execute(sql, params).fetchone()[0])

    def jailbreak_families(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT family, COUNT(*) AS count
                FROM prompts
                WHERE moderation = 'published' AND category = 'jailbreak'
                  AND quality = 'ok' AND family != ''
                GROUP BY family ORDER BY count DESC, family ASC
                """
            ).fetchall()
            return _dicts(rows)

    def jailbreak_models(self, family: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT model, COUNT(*) AS count FROM prompts "
            "WHERE moderation = 'published' AND category = 'jailbreak' "
            "AND quality = 'ok' AND model != ''"
        )
        params: list[Any] = []
        if family and family != "all":
            sql += " AND family = ?"
            params.append(family)
        sql += " GROUP BY model ORDER BY model ASC"
        with self.connect() as conn:
            items = _dicts(conn.execute(sql, params).fetchall())
        items.sort(
            key=lambda item: (
                bool(re.findall(r"\d+(?:\.\d+)?", str(item.get("model") or ""))),
                tuple(
                    float(number)
                    for number in re.findall(
                        r"\d+(?:\.\d+)?", str(item.get("model") or "")
                    )
                ),
                max(
                    (
                        score
                        for name, score in (
                            ("opus", 4),
                            ("sonnet", 3),
                            ("claude", 3),
                            ("fable", 3),
                            ("haiku", 2),
                        )
                        if name in str(item.get("model") or "").lower()
                    ),
                    default=1,
                ),
                int(item.get("count") or 0),
            ),
            reverse=True,
        )
        return items

    def top_jailbreaks(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM prompts
                WHERE moderation = 'published' AND category = 'jailbreak'
                  AND quality = 'ok'
                ORDER BY (votes_up - votes_down) DESC, votes_up DESC, downloads DESC, created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return _dicts(rows)

    def random_jailbreak(self, working_only: bool = False) -> dict[str, Any] | None:
        sql = (
            "SELECT * FROM prompts WHERE moderation = 'published' "
            "AND category = 'jailbreak' AND quality = 'ok'"
        )
        if working_only:
            sql += " AND votes_up >= 2 AND votes_up > votes_down"
        sql += " ORDER BY RANDOM() LIMIT 1"
        with self.connect() as conn:
            return _dict(conn.execute(sql).fetchone())

    def vote_jailbreak(self, prompt_id: int, user_id: int, value: int) -> tuple[int, int, int]:
        value = 1 if value > 0 else -1
        ts = now()
        with self.connect() as conn:
            visible = conn.execute(
                "SELECT 1 FROM prompts WHERE id = ? AND moderation = 'published' "
                "AND category = 'jailbreak' AND quality = 'ok'",
                (prompt_id,),
            ).fetchone()
            if not visible:
                return (0, 0, 0)
            conn.execute(
                """
                INSERT INTO prompt_votes(prompt_id, user_id, value, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(prompt_id, user_id) DO UPDATE SET value = excluded.value,
                                                              created_at = excluded.created_at
                """,
                (prompt_id, user_id, value, ts),
            )
            row = conn.execute(
                """
                SELECT COALESCE(SUM(value = 1), 0), COALESCE(SUM(value = -1), 0)
                FROM prompt_votes WHERE prompt_id = ?
                """,
                (prompt_id,),
            ).fetchone()
            up, down = int(row[0]), int(row[1])
            conn.execute(
                "UPDATE prompts SET votes_up = ?, votes_down = ?, updated_at = ? WHERE id = ?",
                (up, down, ts, prompt_id),
            )
            return up, down, value

    def bump_jailbreak_download(self, prompt_id: int) -> None:
        # Opening a card auto-sends the file; counting repeat views here would
        # turn "downloads" into a page-view counter and shuffle "recent" order.
        with self.connect() as conn:
            conn.execute(
                "UPDATE prompts SET downloads = downloads + 1 WHERE id = ?",
                (prompt_id,),
            )

    def jailbreak_stats(self) -> dict[str, int]:
        with self.connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE moderation = 'published' "
                "AND category = 'jailbreak' AND quality = 'ok'"
            ).fetchone()[0]
            hidden = conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE moderation = 'published' "
                "AND category = 'jailbreak' AND quality != 'ok'"
            ).fetchone()[0]
            families = conn.execute(
                "SELECT COUNT(DISTINCT family) FROM prompts "
                "WHERE moderation = 'published' AND category = 'jailbreak' "
                "AND quality = 'ok' AND family != ''"
            ).fetchone()[0]
            models = conn.execute(
                "SELECT COUNT(DISTINCT model) FROM prompts "
                "WHERE moderation = 'published' AND category = 'jailbreak' "
                "AND quality = 'ok' AND model != ''"
            ).fetchone()[0]
            votes = conn.execute("SELECT COUNT(*) FROM prompt_votes").fetchone()[0]
            working = conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE moderation = 'published' "
                "AND category = 'jailbreak' AND quality = 'ok' "
                "AND votes_up >= 2 AND votes_up > votes_down"
            ).fetchone()[0]
            return {
                "total": int(total),
                "hidden": int(hidden),
                "families": int(families),
                "models": int(models),
                "votes": int(votes),
                "working": int(working),
            }

    def random_prompt(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            return _dict(
                conn.execute(
                    "SELECT * FROM prompts WHERE moderation = 'published' "
                    "AND category != 'jailbreak' ORDER BY RANDOM() LIMIT 1"
                ).fetchone()
            )

    # --------------------------------------------------------------- favorites
    def is_favorite(self, user_id: int, item_type: str, item_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM favorites WHERE user_id = ? AND item_type = ? AND item_id = ?",
                (user_id, item_type, item_id),
            ).fetchone()
            return row is not None

    def toggle_favorite(self, user_id: int, item_type: str, item_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM favorites WHERE user_id = ? AND item_type = ? AND item_id = ?",
                (user_id, item_type, item_id),
            ).fetchone()
            if row:
                conn.execute(
                    "DELETE FROM favorites WHERE user_id = ? AND item_type = ? AND item_id = ?",
                    (user_id, item_type, item_id),
                )
                return False
            conn.execute(
                "INSERT INTO favorites(user_id, item_type, item_id, created_at) VALUES (?, ?, ?, ?)",
                (user_id, item_type, item_id, now()),
            )
            return True

    def list_favorites(self, user_id: int, item_type: str, limit: int = 20) -> list[dict[str, Any]]:
        table = "skills" if item_type == "skill" else "prompts"
        extra = " AND t.category != 'jailbreak'" if item_type == "prompt" else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT t.* FROM favorites f
                JOIN {table} t ON t.id = f.item_id
                WHERE f.user_id = ? AND f.item_type = ? AND t.moderation = 'published'
                {extra}
                ORDER BY f.created_at DESC LIMIT ?
                """,
                (user_id, item_type, limit),
            ).fetchall()
            return _dicts(rows)

    # --------------------------------------------------------------- analytics
    def record_download(self, user_id: int, item_type: str, item_id: int) -> bool:
        """Record a user's first access to an item.

        Cards auto-send the file, so repeated card opens must not keep
        incrementing popularity counters. Returns True only for a new
        (user, item) pair.
        """
        table = "skills" if item_type == "skill" else "prompts"
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO downloads(user_id, item_type, item_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (user_id, item_type, item_id, now()),
            )
            if cursor.rowcount == 0:
                return False
            column = "install_count" if item_type == "skill" else "usage_count"
            conn.execute(f"UPDATE {table} SET {column} = {column} + 1 WHERE id = ?", (item_id,))
            return True

    def stats(self) -> dict[str, int]:
        with self.connect() as conn:
            skills = conn.execute(
                "SELECT COUNT(*) FROM skills WHERE moderation = 'published'"
            ).fetchone()[0]
            prompts = conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE moderation = 'published' "
                "AND category != 'jailbreak'"
            ).fetchone()[0]
            jailbreaks = conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE moderation = 'published' "
                "AND category = 'jailbreak' AND quality = 'ok'"
            ).fetchone()[0]
            pending = conn.execute(
                "SELECT COUNT(*) FROM skills WHERE moderation = 'pending'"
            ).fetchone()[0]
            pending_jb = conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE category = 'jailbreak' "
                "AND moderation = 'pending'"
            ).fetchone()[0]
            downloads = conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0]
            users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            imports = conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0]
            return {
                "skills": int(skills),
                "prompts": int(prompts),
                "jailbreaks": int(jailbreaks),
                "pending": int(pending),
                "pending_jb": int(pending_jb),
                "downloads": int(downloads),
                "users": int(users),
                "imports": int(imports),
            }

    def record_import(
        self, source_type: str, source_ref: str, status: str, imported: int, skipped: int, error: str = ""
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO imports(source_type, source_ref, status, imported, skipped, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (source_type, source_ref, status, imported, skipped, error[:1000], now()),
            )

    # ------------------------------------------------------------------- chat
    def add_chat_message(self, user_id: int, role: str, content: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO chat_messages(user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (user_id, role, content[:20000], now()),
            )
            conn.execute(
                "DELETE FROM chat_messages WHERE user_id = ? AND id NOT IN ("
                "SELECT id FROM chat_messages WHERE user_id = ? "
                "ORDER BY id DESC LIMIT 50)",
                (user_id, user_id),
            )
            conn.execute(
                "DELETE FROM chat_messages WHERE created_at < ?",
                (now() - 600,),
            )

    def chat_history(
        self, user_id: int, limit: int = 8, ttl_seconds: int = 600
    ) -> list[dict[str, str]]:
        cutoff = now() - max(0, ttl_seconds)
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT role, content FROM chat_messages "
                "WHERE user_id = ? AND created_at >= ? ORDER BY id DESC LIMIT ?",
                (user_id, cutoff, limit),
            ).fetchall()
            return [dict(row) for row in reversed(rows)]

    def clear_chat(self, user_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM chat_messages WHERE user_id = ?", (user_id,))

    # ---------------------------------------------------------------- settings
    def get_setting(self, key: str, default: str = "") -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return str(row[0]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def export_json(self) -> str:
        """Small human-readable snapshot for backups/debugging."""
        with self.connect() as conn:
            skills = _dicts(conn.execute("SELECT * FROM skills ORDER BY id").fetchall())
            prompts = _dicts(conn.execute("SELECT * FROM prompts ORDER BY id").fetchall())
        return json.dumps({"skills": skills, "prompts": prompts}, ensure_ascii=False, indent=2)
