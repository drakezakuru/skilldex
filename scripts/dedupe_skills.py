"""Remove exact duplicate skill bundles (same full manifest), keeping the oldest row."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.bundles import bundle_fingerprint
from skilldex.config import Config
from skilldex.storage import Database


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
    groups: dict[str, list[dict]] = {}
    with db.connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT id, content_hash, body, bundle_path FROM skills "
                "WHERE moderation = 'published'"
            )
        ]
    fingerprints: dict[str, str] = {}
    for row in rows:
        bundle = str(row.get("bundle_path") or "").strip()
        if bundle:
            key = fingerprints.get(bundle)
            if key is None:
                key = bundle_fingerprint(Path(bundle))
                fingerprints[bundle] = key
            if not key:
                # A bundle exists but cannot be read safely: never group it by
                # SKILL.md alone, or unique supporting files would be deleted.
                continue
        elif row.get("content_hash"):
            key = f"body:{row['content_hash']}"
        else:
            continue
        groups.setdefault(key, []).append(row)

    to_delete: list[tuple[int, int, str]] = []
    for group in groups.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda row: int(row["id"]))
        keep = group[0]
        for row in group[1:]:
            to_delete.append((int(keep["id"]), int(row["id"]), str(row["bundle_path"] or "")))
    print(f"duplicate groups: {sum(1 for g in groups.values() if len(g) > 1)}; "
          f"rows to delete: {len(to_delete)}")
    if dry_run:
        print("dry run: nothing deleted. Use --apply to delete.")
        return

    library = cfg.library_dir.resolve()
    bundle_paths: list[tuple[str, Path]] = []
    with db.connect() as conn:
        for keep_id, old_id, bundle_path in to_delete:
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
            if bundle_path:
                path = Path(bundle_path)
                try:
                    resolved = path.resolve()
                    if library in resolved.parents:
                        bundle_paths.append((bundle_path, resolved))
                except OSError:
                    pass
    for raw_path, path in bundle_paths:
        with db.connect() as conn:
            still_used = conn.execute(
                "SELECT 1 FROM skills WHERE bundle_path = ? LIMIT 1", (raw_path,)
            ).fetchone()
        if not still_used:
            shutil.rmtree(path, ignore_errors=True)
    print(f"deleted: {len(to_delete)}")
    print("STATS", db.stats())


if __name__ == "__main__":
    main()
