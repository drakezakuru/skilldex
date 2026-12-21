"""Re-derive family/model for every jailbreak and drop non-jailbreak rows.

Dry run by default; --apply writes changes.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.config import Config
from skilldex.jailbreaks import infer_family, infer_model
from skilldex.storage import Database

# L1B3RT4S doc sections (usage notes, system-prompt dumps) are not jailbreaks.
# Marker-based detection breaks on unicode-fancy text, so we match titles only.
DOC_TITLES = {"usage notes", "good artifacts are...", "don't use artifacts for...", "claude-3.5-sonnet system prompts"}



def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    cfg = Config.from_env(require_token=False)
    db = Database(cfg.db_path)
    db.migrate()

    with db.connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT id, title, display_title, body, family, model, source_type "
                "FROM prompts WHERE category = 'jailbreak' AND moderation = 'published'"
            )
        ]
    print(f"published jailbreaks: {len(rows)}")

    docs: list[dict] = []
    changes: list[tuple[dict, str, str]] = []
    for row in rows:
        title = str(row.get("title") or "")
        body = str(row.get("body") or "")
        family = str(row.get("family") or "")
        model = str(row.get("model") or "")
        # non-jailbreak doc imports (L1B3RT4S system-prompt/usage sections)
        if row["source_type"] == "l1b3rt4s" and title.strip().lower() in DOC_TITLES:
            docs.append(row)
            continue
        haystack = f"{title} {body[:400]}"
        new_family = infer_family(haystack) or "Другое"
        new_model = infer_model(title, new_family)
        if new_model == "Не указана":
            new_model = infer_model(haystack, new_family)
        if new_family != family or new_model != model:
            changes.append((row, new_family, new_model))

    print(f"non-jailbreak doc rows to delete: {len(docs)}")
    for row in docs:
        print(f"  - [{row['id']}] {row['title'][:70]}")
    print(f"family/model changes: {len(changes)}")
    for row, fam, mod in changes[:40]:
        print(
            f"  [{row['id']}] {row['family']!r}/{row['model']!r} -> {fam!r}/{mod!r}  "
            f"{str(row['title'])[:50]}"
        )
    if not args.apply:
        print("dry run: nothing changed. Use --apply to write.")
        return

    with db.connect() as conn:
        for row in docs:
            conn.execute("DELETE FROM prompts WHERE id = ?", (row["id"],))
            conn.execute("DELETE FROM prompt_votes WHERE prompt_id = ?", (row["id"],))
            conn.execute(
                "DELETE FROM favorites WHERE item_type = 'prompt' AND item_id = ?",
                (row["id"],),
            )
            conn.execute(
                "DELETE FROM downloads WHERE item_type = 'prompt' AND item_id = ?",
                (row["id"],),
            )
        for row, fam, mod in changes:
            conn.execute(
                "UPDATE prompts SET family = ?, model = ? WHERE id = ?",
                (fam, mod, row["id"]),
            )
    print(f"applied: deleted {len(docs)}, updated {len(changes)}")


if __name__ == "__main__":
    main()
