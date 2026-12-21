import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.config import Config
from skilldex.importers import import_github
from skilldex.storage import Database


async def main() -> None:
    cfg = Config.from_env(require_token=False)
    cfg.max_download_bytes = 900_000_000
    cfg.max_import_skills = 10_000
    cfg.http_timeout = 1800
    db = Database(cfg.db_path)
    db.migrate()
    stats = await import_github(db, cfg, "https://github.com/sickn33/agentic-awesome-skills")
    print(stats.summary(), flush=True)
    for error in stats.errors[:10]:
        print("  !", error, flush=True)
    print("STATS", db.stats(), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
