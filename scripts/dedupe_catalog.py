"""Remove near-duplicate skills and jailbreaks (same text after normalization).

Keeps the best row in each group: richer metadata for skills, better quality
and votes for jailbreaks. Skills are grouped by the full bundle manifest, so
two rows with the same SKILL.md but different supporting assets are kept.
Jailbreaks are grouped by family, model and normalized body.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.bundles import bundle_fingerprint
from skilldex.config import Config
from skilldex.storage import Database


def normalize(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"[^\w\s]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually delete duplicates (default is a dry run)",
    )
    args = parser.parse_args()
    dry_run = not args.apply

    cfg = Config.from_env(require_token=False)
    db = Database(cfg.db_path)
    db.migrate()
    library = cfg.library_dir.resolve()

    with db.connect() as conn:
        skill_rows = [
            dict(row)
            for row in conn.execute(
                "SELECT id, name, description, body, bundle_path, install_count, "
                "updated_at FROM skills WHERE moderation = 'published'"
            )
        ]
        jb_rows = [
            dict(row)
            for row in conn.execute(
                "SELECT id, title, display_title, body, family, model, quality, "
                "enriched_at, votes_up, votes_down, downloads, updated_at FROM prompts "
                "WHERE category = 'jailbreak' AND moderation = 'published'"
            )
        ]

    def skill_score(row: dict) -> tuple:
        bundle = str(row.get("bundle_path") or "").strip()
        has_bundle = 0
        if bundle:
            try:
                has_bundle = int(library in Path(bundle).resolve().parents)
            except OSError:
                has_bundle = 0
        return (
            has_bundle,
            len(str(row.get("description") or "")),
            int(row.get("install_count") or 0),
            int(row.get("updated_at") or 0),
            -int(row["id"]),
        )

    def jb_score(row: dict) -> tuple:
        quality = {"ok": 3, "low": 2, "duplicate": 1, "junk": 0}.get(
            str(row.get("quality") or ""), 0
        )
        return (
            quality,
            int(row.get("enriched_at") or 0),
            int(row.get("votes_up") or 0) - int(row.get("votes_down") or 0),
            int(row.get("downloads") or 0),
            int(row.get("updated_at") or 0),
            -int(row["id"]),
        )

    def dedupe(rows, score, label: str, key_for):
        groups: dict[str, list[dict]] = {}
        for row in rows:
            key = key_for(row)
            if not key:
                continue
            groups.setdefault(key, []).append(row)
        duplicates: list[tuple[int, dict]] = []
        for group in groups.values():
            if len(group) < 2:
                continue
            group.sort(key=score, reverse=True)
            for row in group[1:]:
                duplicates.append((int(group[0]["id"]), row))
        print(f"{label}: groups={sum(1 for g in groups.values() if len(g) > 1)} "
              f"delete={len(duplicates)} total={len(rows)}")
        for group in sorted(
            (g for g in groups.values() if len(g) > 1), key=len, reverse=True
        )[:5]:
            print("   ", [(r["id"], r.get("name") or r.get("title")) for r in group[:5]])
        return duplicates

    fingerprints: dict[str, str] = {}

    def skill_key(row: dict) -> str:
        body = normalize(str(row.get("body") or ""))
        if not body:
            # Empty bodies are valid for frontmatter-only skills and must
            # never be collapsed into one "duplicate" group.
            return ""
        bundle = str(row.get("bundle_path") or "").strip()
        if bundle:
            key = fingerprints.get(bundle)
            if key is None:
                key = bundle_fingerprint(Path(bundle))
                fingerprints[bundle] = key
            # Unreadable bundle: never fall back to body-only grouping.
            return f"bundle:{key}" if key else ""
        return f"body:{hashlib.sha1(body.encode('utf-8', 'replace')).hexdigest()}"

    def jb_key(row: dict) -> str:
        body = normalize(str(row.get("body") or ""))
        if not body:
            return ""
        family = str(row.get("family") or "").strip().casefold()
        model = str(row.get("model") or "").strip().casefold()
        digest = hashlib.sha1(body.encode("utf-8", "replace")).hexdigest()
        return f"{family}\0{model}\0{digest}"

    skill_dupes = dedupe(skill_rows, skill_score, "skills", skill_key)
    jb_dupes = dedupe(jb_rows, jb_score, "jailbreaks", jb_key)
    if dry_run:
        print("dry run: ничего не удалено. Для удаления запусти с --apply")
        return

    bundle_paths: list[tuple[str, Path]] = []
    with db.connect() as conn:
        for keep_id, row in skill_dupes:
            old_id = int(row["id"])
            keep_row = conn.execute(
                "SELECT install_count FROM skills WHERE id = ?", (keep_id,)
            ).fetchone()
            old_row = conn.execute(
                "SELECT install_count FROM skills WHERE id = ?", (old_id,)
            ).fetchone()
            if not keep_row or not old_row:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO downloads(user_id, item_type, item_id, created_at) "
                "SELECT user_id, 'skill', ?, created_at FROM downloads "
                "WHERE item_type = 'skill' AND item_id = ?",
                (keep_id, old_id),
            )
            conn.execute(
                "DELETE FROM downloads WHERE item_type = 'skill' AND item_id = ?",
                (old_id,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO favorites(user_id, item_type, item_id, created_at) "
                "SELECT user_id, 'skill', ?, created_at FROM favorites "
                "WHERE item_type = 'skill' AND item_id = ?",
                (keep_id, old_id),
            )
            conn.execute(
                "DELETE FROM favorites WHERE item_type = 'skill' AND item_id = ?",
                (old_id,),
            )
            conn.execute(
                "UPDATE skills SET install_count = ? WHERE id = ?",
                (int(keep_row[0]) + int(old_row[0]), keep_id),
            )
            conn.execute("DELETE FROM skills WHERE id = ?", (old_id,))
            bundle = str(row.get("bundle_path") or "").strip()
            if bundle:
                try:
                    path = Path(bundle).resolve()
                    if library in path.parents:
                        bundle_paths.append((bundle, path))
                except OSError:
                    pass

        for keep_id, row in jb_dupes:
            old_id = int(row["id"])
            keep_row = conn.execute(
                "SELECT usage_count, downloads FROM prompts WHERE id = ?", (keep_id,)
            ).fetchone()
            old_row = conn.execute(
                "SELECT usage_count, downloads FROM prompts WHERE id = ?", (old_id,)
            ).fetchone()
            if not keep_row or not old_row:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO prompt_votes(prompt_id, user_id, value, created_at) "
                "SELECT ?, user_id, value, created_at FROM prompt_votes WHERE prompt_id = ?",
                (keep_id, old_id),
            )
            conn.execute("DELETE FROM prompt_votes WHERE prompt_id = ?", (old_id,))
            conn.execute(
                "INSERT OR IGNORE INTO downloads(user_id, item_type, item_id, created_at) "
                "SELECT user_id, 'prompt', ?, created_at FROM downloads "
                "WHERE item_type = 'prompt' AND item_id = ?",
                (keep_id, old_id),
            )
            conn.execute(
                "DELETE FROM downloads WHERE item_type = 'prompt' AND item_id = ?",
                (old_id,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO favorites(user_id, item_type, item_id, created_at) "
                "SELECT user_id, 'prompt', ?, created_at FROM favorites "
                "WHERE item_type = 'prompt' AND item_id = ?",
                (keep_id, old_id),
            )
            conn.execute(
                "DELETE FROM favorites WHERE item_type = 'prompt' AND item_id = ?",
                (old_id,),
            )
            votes = conn.execute(
                "SELECT COALESCE(SUM(value = 1), 0), COALESCE(SUM(value = -1), 0) "
                "FROM prompt_votes WHERE prompt_id = ?",
                (keep_id,),
            ).fetchone()
            conn.execute(
                "UPDATE prompts SET votes_up = ?, votes_down = ?, usage_count = ?, "
                "downloads = ? WHERE id = ?",
                (
                    int(votes[0]),
                    int(votes[1]),
                    int(keep_row[0]) + int(old_row[0]),
                    int(keep_row[1]) + int(old_row[1]),
                    keep_id,
                ),
            )
            conn.execute("DELETE FROM prompts WHERE id = ?", (old_id,))

    # File deletion happens only after the DB transaction has committed.
    for raw_path, path in bundle_paths:
        with db.connect() as conn:
            still_used = conn.execute(
                "SELECT 1 FROM skills WHERE bundle_path = ? LIMIT 1", (raw_path,)
            ).fetchone()
        if not still_used:
            shutil.rmtree(path, ignore_errors=True)
    print(f"deleted skills={len(skill_dupes)} jailbreaks={len(jb_dupes)}")
    print("STATS", db.stats())


if __name__ == "__main__":
    main()
