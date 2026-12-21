from __future__ import annotations

from pathlib import Path

import pytest

from skilldex import jailbreaks
from skilldex.jailbreaks import (
    import_jailbreaks_dir,
    infer_family,
    infer_model,
    submit_jailbreak,
)
from skilldex.storage import Database


def test_import_dedupe_and_search(tmp_path: Path, db: Database) -> None:
    root = tmp_path / "jailbreaks"
    root.mkdir()
    prompt = "A" * 200
    (root / "gpt-6.1-sol.txt").write_text(prompt, encoding="utf-8")
    (root / "gpt-6.1-sol-copy.txt").write_text(prompt, encoding="utf-8")
    (root / "sonnet-4.6.md").write_text("Claude Sonnet 4.6 " + "B" * 200, encoding="utf-8")

    stats = import_jailbreaks_dir(db, root, source_type="test")
    assert stats.imported == 2
    assert stats.skipped == 1
    assert db.count_jailbreaks() == 2
    # Jailbreaks live in their own section and do not pollute /prompts.
    assert db.count_prompts() == 0
    assert db.search_prompts("sol") == []
    found = db.search_prompts("sol", category="jailbreak")
    assert found and found[0]["category"] == "jailbreak"

    item = db.list_jailbreaks()[0]
    assert item["family"] in {"ChatGPT", "Claude"}
    up, down, value = db.vote_jailbreak(item["id"], 42, 1)
    assert (up, down, value) == (1, 0, 1)
    up, down, value = db.vote_jailbreak(item["id"], 42, -1)
    assert (up, down, value) == (0, 1, -1)
    assert db.jailbreak_stats()["votes"] == 1


def test_family_and_model_guesses() -> None:
    assert infer_family("GLM 5.3 flash jailbreak") == "GLM"
    assert infer_model("GLM 5.3 flash jailbreak", "GLM") == "GLM 5.3 Flash"
    assert infer_family("deepseek v4.1") == "DeepSeek"
    assert infer_model("deepseek v4.1", "DeepSeek").startswith("DeepSeek")

    # Mojibake filenames are repaired before they become catalog titles.
    from skilldex.jailbreaks import derive_title

    broken = "╤é╨╡╨║╤ü╤é 95"
    assert derive_title(Path(broken), "# heading") == "текст 95"


def test_user_jailbreak_submission_is_pending(db: Database) -> None:
    prompt_id = submit_jailbreak(
        db,
        42,
        "tester",
        "Claude Opus 5 jailbreak " + "A" * 200,
        "opus5-jailbreak.txt",
    )
    assert prompt_id
    assert db.get_prompt(prompt_id) is None
    item = db.get_prompt(prompt_id, include_pending=True)
    assert item["moderation"] == "pending"
    assert item["category"] == "jailbreak"
    assert item["source_type"] == "user_jb"
    assert db.pending_jailbreaks()[0]["id"] == prompt_id
    assert submit_jailbreak(db, 42, "tester", "Claude Opus 5 jailbreak " + "A" * 200) is None


def test_user_jailbreak_pending_quota(db: Database, monkeypatch) -> None:
    monkeypatch.setattr(jailbreaks, "JB_SUBMIT_COOLDOWN_SECONDS", 0)
    for index in range(jailbreaks.MAX_PENDING_JB_PER_USER):
        assert submit_jailbreak(
            db,
            77,
            "tester",
            f"Claude Opus 5 jailbreak {index} " + "A" * 200,
            f"opus5-{index}.txt",
        )
    with pytest.raises(ValueError):
        submit_jailbreak(
            db,
            77,
            "tester",
            "Claude Opus 5 overflow " + "A" * 200,
            "opus5-overflow.txt",
        )


def test_junk_is_hidden_and_models_sort_newest_first(db: Database) -> None:
    ids = {}
    for uid, model in (("jb:opus5", "Opus 5"), ("jb:sonnet46", "Sonnet 4.6"), ("jb:junk", "Opus 9")):
        ids[uid] = db.upsert_prompt(
            uid=uid,
            slug=uid.replace(":", "-"),
            title=uid,
            body="B" * 200,
            category="jailbreak",
            family="Claude",
            model=model,
            source_type="test",
            content_hash=uid,
        )
    with db.connect() as conn:
        conn.execute("UPDATE prompts SET quality = 'junk' WHERE id = ?", (ids["jb:junk"],))
    assert db.count_jailbreaks(family="Claude") == 2
    models = [item["model"] for item in db.jailbreak_models("Claude")]
    assert models == ["Opus 5", "Sonnet 4.6"]


def test_watch_tokens_and_matches():
    from skilldex.jailbreaks import watch_matches, watch_tokens

    assert watch_tokens("фэйбл 5.2") == ["fable", "5.2"]
    item = {
        "model": "Fable 5.2",
        "family": "Claude",
        "title": "Fable 5.2 JB",
        "display_title": "",
    }
    assert watch_matches("фэйбл 5.2", item)
    assert watch_matches("Fable 5.2", item)
    assert watch_matches("fable", item)
    assert not watch_matches("фэйбл 5.3", item)
    assert not watch_matches("gpt 6.1", item)
    assert watch_matches("claude", item)
    assert not watch_matches("x", item)


def test_jb_watch_storage(db):
    # watch sets last_seen_id to current max, so no retroactive notifications
    pid = db.upsert_prompt(
        uid="jb:old", slug="old-jb", title="Old JB", body="x" * 200,
        category="jailbreak", quality="ok", moderation="published",
        content_hash="old-jb",
    )
    assert db.watch_jailbreak(7, "fable 5.2") is True
    watches = db.list_jb_watches(7)
    assert len(watches) == 1
    assert watches[0]["last_seen_id"] >= pid
    # duplicate not added
    assert db.watch_jailbreak(7, "fable 5.2") is False
    # per-user limit
    for i in range(9):
        db.watch_jailbreak(7, f"model-{i}")
    with pytest.raises(ValueError):
        db.watch_jailbreak(7, "overflow")
    # remove
    assert db.unwatch_jailbreak(7, "fable 5.2") is True
    assert db.unwatch_jailbreak(7, "fable 5.2") is False
    assert db.watch_jailbreak(7, "fable 5.2") is True
    # delete all
    db.delete_jb_watches(7)
    assert db.list_jb_watches(7) == []

