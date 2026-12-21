"""Export all published skills into a folder tree (one folder per skill).

Each folder: SKILL.md (the body) + all bundle files when the bundle exists.
Optionally writes a skills-index.json manifest.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.config import Config
from skilldex.storage import Database, normalize_slug


def resolve_bundle(cfg: Config, raw: str) -> Path | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    if candidate.is_dir():
        return candidate
    parts = candidate.parts
    if "library" in parts:
        idx = parts.index("library")
        rebased = cfg.library_dir.joinpath(*parts[idx + 1 :])
        if rebased.is_dir():
            return rebased
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="output folder")
    parser.add_argument("--no-bundles", action="store_true", help="SKILL.md only, skip bundle files")
    args = parser.parse_args()

    cfg = Config.from_env(require_token=False)
    db = Database(cfg.db_path)
    db.migrate()
    with db.connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM skills WHERE moderation = 'published' ORDER BY category, name"
            )
        ]

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    index = []
    used: set[str] = set()
    for row in rows:
        slug = normalize_slug(row["slug"] or row["name"]) or f"skill-{row['id']}"
        # ensure unique folder name
        folder = slug
        n = 2
        while folder in used:
            folder = f"{slug}-{n}"
            n += 1
        used.add(folder)
        dest = out / folder
        dest.mkdir(parents=True, exist_ok=True)
        body = str(row.get("body") or "")
        (dest / "SKILL.md").write_text(body, encoding="utf-8")
        files = 1
        bundle = resolve_bundle(cfg, str(row.get("bundle_path") or "")) if not args.no_bundles else None
        if bundle is not None:
            for path in bundle.rglob("*"):
                if path.is_symlink() or not path.is_file():
                    continue
                if path.name == "SKILL.md":
                    continue
                rel = path.relative_to(bundle)
                target = dest.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copyfile(path, target)
                    files += 1
                except OSError:
                    pass
        index.append(
            {
                "id": row["id"],
                "slug": slug,
                "name": row["name"],
                "category": row["category"],
                "folder": folder,
                "files": files,
                "source_url": row.get("source_url", ""),
            }
        )
    (out / "skills-index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"exported {len(index)} skills to {out}")


if __name__ == "__main__":
    main()
