"""Import high-install skill sources discovered through skills.sh."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.config import Config
from skilldex.importers import import_github
from skilldex.storage import Database

REPOS = [
    "https://github.com/microsoft/azure-skills",
    "https://github.com/supabase/agent-skills",
    "https://github.com/prisma/skills",
    "https://github.com/firebase/agent-skills",
    "https://github.com/cloudflare/skills",
    "https://github.com/vercel-labs/agent-skills",
    "https://github.com/vercel-labs/agent-browser",
    "https://github.com/github/awesome-copilot",
    "https://github.com/mattpocock/skills",
    "https://github.com/emilkowalski/skills",
    "https://github.com/leonxlnx/taste-skill",
    "https://github.com/designed-by-ai/skills",
    "https://github.com/obra/superpowers",
    "https://github.com/convex/agent-skills",
    "https://github.com/samber/cc-skills-golang",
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
        except Exception as exc:  # noqa: BLE001 - one repo must not stop the batch
            print(f"{repo}: FAILED {type(exc).__name__}: {exc}", flush=True)
    print("STATS", db.stats(), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
