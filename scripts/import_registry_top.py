"""Import the best unique skills from the claude-skill-registry public index.

The registry mirrors 40 GB of skill bodies. We only read its 4 MB public index
and fetch individual SKILL.md files, so nothing huge is cloned.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys
from pathlib import Path
from urllib.parse import quote

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.bundles import parse_frontmatter
from skilldex.config import Config
from skilldex.storage import Database, normalize_slug

INDEX_URL = "https://majiayu000.github.io/claude-skill-registry/search-index-lite.json"
CATEGORY_MAP = {
    "development": "coding",
    "testing": "coding",
    "devops": "coding",
    "design": "design",
    "documents": "writing",
    "productivity": "productivity",
    "security": "security",
    "marketing": "marketing",
    "data": "data",
    "product": "productivity",
    "business": "productivity",
    "writing": "writing",
    "api": "coding",
    "orchestration": "coding",
    "ai-llm": "coding",
}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", type=int, default=120, help="top registry items to consider")
    parser.add_argument("--max", type=int, default=50, help="max new skills to import")
    args = parser.parse_args()

    cfg = Config.from_env(require_token=False)
    db = Database(cfg.db_path)
    db.migrate()
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=60)
    ) as session:
        async with session.get(INDEX_URL) as response:
            index = await response.json()
        items = [
            item
            for item in index.get("skills", [])
            if item.get("security_status") == "passed"
            and item.get("install_status") == "known_good"
            and item.get("repo")
            and item.get("path")
        ]
        items.sort(
            key=lambda item: (
                int(item.get("quality_score") or 0),
                int(item.get("trust_score") or 0),
                int(item.get("stars") or 0),
            ),
            reverse=True,
        )
        with db.connect() as conn:
            names = {
                str(row[0]).strip().lower()
                for row in conn.execute("SELECT name FROM skills")
            }
            hashes = {
                str(row[0])
                for row in conn.execute(
                    "SELECT content_hash FROM skills WHERE content_hash != ''"
                )
            }
        imported = 0
        errors = 0
        for item in items[: args.items]:
            if imported >= args.max:
                break
            name = str(item.get("name") or "").strip()
            if not name or name.lower() in names:
                continue
            repo = str(item["repo"]).strip("/")
            branch = str(item.get("branch") or "main")
            path = str(item["path"]).strip("/")
            url = (
                "https://raw.githubusercontent.com/"
                f"{repo}/{quote(branch, safe='')}/{quote(path)}/SKILL.md"
            )
            try:
                async with session.get(url) as response:
                    if response.status != 200:
                        errors += 1
                        continue
                    text = await response.text()
                meta, body = parse_frontmatter(text)
                body = (body or text).strip()
                if not body:
                    errors += 1
                    continue
                digest = hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()
                if digest in hashes:
                    continue
                title = str(meta.get("name") or name).strip() or name
                description = str(
                    meta.get("description") or item.get("description") or ""
                ).strip()
                category = CATEGORY_MAP.get(
                    str(item.get("category") or ""), "other"
                )
                tags = ", ".join(
                    [
                        str(tag)
                        for tag in (item.get("tags") or [])[:8]
                        if str(tag).strip()
                    ]
                    + [repo]
                )
                db.upsert_skill(
                    uid=f"registry:{item.get('id') or digest}",
                    slug=normalize_slug(title),
                    name=title,
                    description=description[:900],
                    body=body,
                    category=category,
                    tags=tags,
                    source_type="registry",
                    source_ref=str(item.get("install") or url),
                    source_url=(
                        f"https://github.com/{repo}/tree/{branch}/{path}"
                    ),
                    author=repo.split("/")[0],
                    license=str(meta.get("license") or ""),
                    version=str(meta.get("version") or ""),
                    bundle_path="",
                    content_hash=digest,
                    moderation="published",
                )
                names.add(title.lower())
                hashes.add(digest)
                imported += 1
                print(
                    f"+ {title}  [{item.get('category')}]  {repo}  "
                    f"stars={item.get('stars')}",
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001 - keep going
                errors += 1
                print(f"! {name}: {type(exc).__name__}: {exc}", flush=True)
        print(f"imported={imported} errors={errors}", flush=True)
        print("STATS", db.stats(), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
