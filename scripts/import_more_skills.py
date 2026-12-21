"""One-shot import of additional GitHub/ClawHub skill sources."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.config import Config
from skilldex.importers import import_clawhub, import_github
from skilldex.storage import Database

REPOS = [
    "https://github.com/google/skills",
    "https://github.com/ever-just/agentskills",
]

CLAWHUB_QUERIES = [
    "design",
    "coding",
    "telegram",
    "research",
    "writing",
    "security",
    "data",
    "productivity",
    "marketing",
    "ai",
]


async def main() -> None:
    cfg = Config.from_env(require_token=False)
    cfg.max_download_bytes = 900_000_000
    cfg.max_import_skills = 10_000
    cfg.http_timeout = 600
    db = Database(cfg.db_path)
    db.migrate()
    for repo in REPOS:
        try:
            stats = await import_github(db, cfg, repo)
            print(f"{repo}: {stats.summary()}", flush=True)
            for error in stats.errors[:5]:
                print(f"  ! {error}", flush=True)
        except Exception as exc:  # noqa: BLE001 - keep going
            print(f"{repo}: FAILED {type(exc).__name__}: {exc}", flush=True)
    for query in CLAWHUB_QUERIES:
        try:
            stats = await import_clawhub(db, cfg, query, limit=10)
            print(f"clawhub:{query}: {stats.summary()}", flush=True)
            for error in stats.errors[:5]:
                print(f"  ! {error}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"clawhub:{query}: FAILED {type(exc).__name__}: {exc}", flush=True)
    print("STATS", db.stats(), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
