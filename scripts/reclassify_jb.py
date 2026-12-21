"""Re-classify existing jailbreaks with the LLM (family/model).

Targets rows where the regex inference gave up (family "Другое" or model
"Не указана"). Dry run by default; --apply writes changes.

    .venv/bin/python scripts/reclassify_jb.py --limit 40          # preview
    .venv/bin/python scripts/reclassify_jb.py --limit 40 --apply  # apply
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.ai import classify_jailbreak, fallback_uncensored_client, uncensored_client
from skilldex.config import Config
from skilldex.storage import Database


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--all", action="store_true", help="reclassify every jailbreak, not only unresolved")
    args = parser.parse_args()

    cfg = Config.from_env(require_token=False)
    db = Database(cfg.db_path)
    db.migrate()

    client = uncensored_client(cfg) or fallback_uncensored_client(cfg)
    if client is None:
        raise SystemExit("uncensored LLM не настроен (UNCENSORED_BASE_URL/API_KEY)")

    sql = (
        "SELECT id, title, body, family, model FROM prompts "
        "WHERE category = 'jailbreak' AND moderation = 'published'"
    )
    if not args.all:
        sql += " AND (family = 'Другое' OR model = 'Не указана')"
    sql += " ORDER BY id DESC LIMIT ?"
    with db.connect() as conn:
        rows = [dict(row) for row in conn.execute(sql, (args.limit,))]
    print(f"candidates: {len(rows)}")

    changed = 0
    lock = asyncio.Lock()

    async def worker(row: dict) -> None:
        nonlocal changed
        result = await classify_jailbreak(client, str(row["title"]), str(row["body"] or ""))
        if result is None:
            print(f"  [{row['id']}] LLM не ответила", flush=True)
            return
        fam = result["family"]
        mod = result["model"]
        new_fam = fam if fam != "Другое" else row["family"]
        new_mod = mod if mod != "Не указана" else row["model"]
        if new_fam != row["family"] or new_mod != row["model"]:
            print(
                f"  [{row['id']}] {row['family']}/{row['model']} -> {new_fam}/{new_mod}  "
                f"{row['title'][:50]}",
                flush=True,
            )
            if args.apply:
                async with lock:
                    with db.connect() as conn:
                        conn.execute(
                            "UPDATE prompts SET family = ?, model = ? WHERE id = ?",
                            (new_fam, new_mod, row["id"]),
                        )
            changed += 1

    sem = asyncio.Semaphore(8)

    async def guarded(row: dict) -> None:
        async with sem:
            await worker(row)

    await asyncio.gather(*(guarded(row) for row in rows))
    print(f"changed: {changed} (applied={args.apply})", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
