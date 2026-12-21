"""Wave-2 import: verified GitHub repos with real SKILL.md bundles.

Repos chosen by API tree inspection (contain SKILL.md, reasonable size,
real collections rather than one tool fragmented into sub-agents).
Run: .venv/bin/python scripts/import_skills_wave2.py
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
    # canonical / large curated collections
    "https://github.com/anthropics/skills",
    "https://github.com/K-Dense-AI/scientific-agent-skills",
    "https://github.com/OpenMontageInc/OpenMontage",
    "https://github.com/paperclipai/paperclip/tree/master",
    "https://github.com/code-yeongyu/oh-my-openagent/tree/dev",
    "https://github.com/thedotmack/claude-mem",
    "https://github.com/pbakaus/impeccable",
    "https://github.com/JuliusBrussee/caveman",
    "https://github.com/nextlevelbuilder/ui-ux-pro-max-skill",
    "https://github.com/rtk-ai/rtk/tree/develop",
    "https://github.com/career-ops-hq/career-ops",
    # small focused ones
    "https://github.com/shareAI-lab/learn-claude-code",
    "https://github.com/shanraisshan/claude-code-best-practice",
    "https://github.com/Egonex-AI/Understand-Anything",
    "https://github.com/headroomlabs-ai/headroom",
    "https://github.com/cloudflare/security-audit-skill",
    "https://github.com/multica-ai/andrej-karpathy-skills",
    "https://github.com/blader/humanizer",
    "https://github.com/ayghri/i-have-adhd",
    "https://github.com/Panniantong/Agent-Reach",
    "https://github.com/hugohe3/ppt-master",
    "https://github.com/mvanhorn/last30days-skill",
    "https://github.com/cathrynlavery/diagram-design",
]


async def main() -> None:
    cfg = Config.from_env(require_token=False)
    cfg.max_download_bytes = 1_200_000_000
    cfg.max_import_skills = 12_000
    cfg.http_timeout = 900
    db = Database(cfg.db_path)
    db.migrate()
    total = 0
    for repo in REPOS:
        try:
            stats = await import_github(db, cfg, repo)
            print(f"{repo}: {stats.summary()}", flush=True)
            total += stats.imported
            for error in stats.errors[:3]:
                print(f"  ! {error}", flush=True)
        except Exception as exc:  # noqa: BLE001 - one repo must not stop the batch
            print(f"{repo}: FAILED {type(exc).__name__}: {exc}", flush=True)
    print(f"TOTAL imported: {total}", flush=True)
    print("STATS", db.stats(), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
