"""One-shot import of public GitHub skill collections.

Run manually: .venv/bin/python scripts/import_github_collections.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.config import Config
from skilldex.importers import import_github
from skilldex.storage import Database

REPOS = [
    "https://github.com/wshobson/agents",
    "https://github.com/alirezarezvani/claude-skills",
    "https://github.com/ComposioHQ/awesome-claude-skills",
    "https://github.com/w95/awesome-claude-corporate-skills",
    "https://github.com/addyosmani/agent-skills",
    "https://github.com/coreyhaines31/marketingskills",
]


async def main() -> None:
    cfg = Config.from_env(require_token=False)
    cfg.max_download_bytes = 700_000_000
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
        except Exception as exc:  # noqa: BLE001 - one bad repo must not stop the batch
            print(f"{repo}: FAILED {type(exc).__name__}: {exc}", flush=True)
    print("STATS", db.stats(), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
