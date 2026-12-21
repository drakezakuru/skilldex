"""Export the SkillDex catalog as a HiLRAG corpus.

One Markdown file per item, with a stable ``ID: <type>:<db_id>`` line so the
retrieval service can map a chunk back to the Telegram catalog card.

    python scripts/export_hilrag_corpus.py --out ~/hilrag/corpus
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
from pathlib import Path

from skilldex.config import PROJECT_ROOT, Config
from skilldex.storage import Database, normalize_slug


def _validate_output(out: Path, cfg: Config, db_path: Path) -> Path:
    resolved = out.expanduser().resolve()
    protected = {
        Path("/").resolve(),
        Path.home().resolve(),
        PROJECT_ROOT.resolve(),
        cfg.data_dir.resolve(),
        cfg.library_dir.resolve(),
        db_path.resolve().parent,
    }
    if resolved in protected:
        raise SystemExit(f"refusing to delete protected path: {resolved}")
    if resolved in PROJECT_ROOT.resolve().parents:
        raise SystemExit(f"refusing to delete a parent of the project: {resolved}")
    if cfg.data_dir.resolve() in resolved.parents:
        raise SystemExit(f"refusing to delete inside the data directory: {resolved}")
    if PROJECT_ROOT.resolve() in resolved.parents and resolved.name not in {
        "hilrag_corpus",
        "corpus",
    }:
        raise SystemExit(f"refusing to delete a project subdirectory: {resolved}")
    if path_is_symlink(out):
        raise SystemExit(f"refusing to delete a symlink: {resolved}")
    return resolved


def path_is_symlink(path: Path) -> bool:
    try:
        return path.is_symlink()
    except OSError:
        return True


def write_item(root: Path, folder: str, item_id: int, slug: str, text: str) -> None:
    target = root / folder / f"{item_id:06d}-{normalize_slug(slug)[:60] or 'item'}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="hilrag_corpus")
    parser.add_argument("--db", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--force",
        action="store_true",
        help="replace an existing output directory",
    )
    args = parser.parse_args()
    if args.limit < 0:
        raise SystemExit("--limit must be zero or positive")

    cfg = Config.from_env(require_token=False)
    db_path = Path(args.db) if args.db else cfg.db_path
    if not db_path.is_file():
        raise SystemExit(f"database does not exist: {db_path}")
    Database(db_path).migrate()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    expected = int(
        conn.execute(
            "SELECT (SELECT COUNT(*) FROM skills WHERE moderation = 'published') + "
            "(SELECT COUNT(*) FROM prompts WHERE moderation = 'published')"
        ).fetchone()[0]
    )
    if expected == 0:
        conn.close()
        raise SystemExit("database has no published items; refusing to replace the corpus")
    final = _validate_output(Path(args.out), cfg, db_path)
    if final.exists() and not args.force:
        raise SystemExit(
            f"output already exists: {final}\n"
            "use --force to replace it (a temp directory + atomic swap is used)"
        )
    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = final.with_name(f".{final.name}.tmp-{os.getpid()}")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    out = tmp

    total = 0
    skills = conn.execute(
        "SELECT id, slug, name, description, body, category, tags "
        "FROM skills WHERE moderation = 'published' ORDER BY id"
    )
    for row in skills:
        body = (row["body"] or "").strip()
        text = (
            f"# {row['name']}\n"
            f"ID: skill:{row['id']}\n"
            f"Категория: {row['category']}\n"
            f"Теги: {row['tags']}\n\n"
            f"{row['description'] or ''}\n\n{body}\n"
        )
        write_item(out, "skills", row["id"], row["slug"] or row["name"], text)
        total += 1
        if args.limit and total >= args.limit:
            break

    if not args.limit or total < args.limit:
        prompts = conn.execute(
            "SELECT id, slug, title, display_title, description, what, why, how_to, body, "
            "category, tags, family, model FROM prompts "
            "WHERE moderation = 'published' AND category = 'jailbreak' AND quality = 'ok' "
            "ORDER BY id"
        )
        for row in prompts:
            body = (row["body"] or "").strip()
            title = row["display_title"] or row["title"]
            text = (
                f"# {title}\n"
                f"ID: jailbreak:{row['id']}\n"
                f"Семейство: {row['family']}\n"
                f"Модель: {row['model']}\n"
                f"Теги: {row['tags']}\n\n"
                f"{row['what'] or row['description'] or ''}\n"
                f"{row['why'] or ''}\n{row['how_to'] or ''}\n\n{body}\n"
            )
            write_item(out, "jailbreaks", row["id"], row["slug"] or title, text)
            total += 1

    if not args.limit or total < args.limit:
        prompts = conn.execute(
            "SELECT id, slug, title, description, body, category, tags "
            "FROM prompts WHERE moderation = 'published' AND category != 'jailbreak' "
            "ORDER BY id"
        )
        for row in prompts:
            body = (row["body"] or "").strip()
            text = (
                f"# {row['title']}\n"
                f"ID: prompt:{row['id']}\n"
                f"Категория: {row['category']}\n"
                f"Теги: {row['tags']}\n\n"
                f"{row['description'] or ''}\n\n{body}\n"
            )
            write_item(out, "prompts", row["id"], row["slug"] or row["title"], text)
            total += 1

    conn.close()
    if total == 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise SystemExit("export produced no files; refusing to replace the corpus")
    backup: Path | None = None
    try:
        if final.exists():
            backup = final.with_name(f".{final.name}.old-{os.getpid()}")
            if backup.exists():
                shutil.rmtree(backup)
            final.rename(backup)
        tmp.rename(final)
    except Exception:
        if backup is not None and backup.exists() and not final.exists():
            backup.rename(final)
        raise
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        if backup is not None and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
    print(f"exported {total} files to {final}")


if __name__ == "__main__":
    main()
