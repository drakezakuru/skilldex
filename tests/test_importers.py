from __future__ import annotations

from pathlib import Path

import pytest

from skilldex import importers
from skilldex.bundles import BundleError
from skilldex.importers import (
    ImportFailure,
    _detect_license,
    import_local,
    parse_clawhub_ref,
    parse_github_url,
    promote_submission,
    submit_skill,
    sync_seed_prompts,
)


def test_parse_github_urls():
    ref = parse_github_url("https://github.com/anthropics/skills")
    assert (ref.owner, ref.repo, ref.ref, ref.path) == ("anthropics", "skills", None, None)

    ref = parse_github_url("https://github.com/owner/repo/tree/dev/skills/demo")
    assert (ref.owner, ref.repo, ref.ref, ref.path) == ("owner", "repo", "dev", "skills/demo")

    ref = parse_github_url("owner/repo")
    assert (ref.owner, ref.repo) == ("owner", "repo")


def test_parse_clawhub_refs():
    assert parse_clawhub_ref("@openclaw/telegram") == ("openclaw", "telegram")
    assert parse_clawhub_ref("https://clawhub.ai/seanford/skills/telegram") == (
        "seanford",
        "telegram",
    )
    assert parse_clawhub_ref("telegram") == (None, "telegram")


def test_local_import(tmp_path: Path, cfg, db):
    root = tmp_path / "skills"
    alpha = root / "alpha"
    beta = root / "beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: Alpha skill for testing\ncategory: coding\n---\n\nAlpha body",
        encoding="utf-8",
    )
    (alpha / "ref.md").write_text("reference", encoding="utf-8")
    (beta / "SKILL.md").write_text(
        "---\nname: beta\ndescription: Beta skill\n---\n\nBeta body",
        encoding="utf-8",
    )
    cfg.local_skills_dir = root
    stats = import_local(db, cfg)
    assert stats.imported == 2
    assert not stats.errors
    assert db.count_skills() == 2
    imported = db.search_skills("Alpha", limit=2)[0]
    assert imported["bundle_path"]
    assert Path(imported["bundle_path"]).is_dir()
    assert (Path(imported["bundle_path"]) / "SKILL.md").is_file()


def test_detect_license(tmp_path: Path):
    (tmp_path / "LICENSE").write_text("MIT License\n\nPermission is hereby granted", encoding="utf-8")
    assert _detect_license(tmp_path) == "MIT"


def test_submit_skill_is_pending(cfg, db):
    skill_id = submit_skill(
        db,
        cfg,
        user_id=42,
        username="tester",
        content="---\nname: submitted\ndescription: From a user\n---\n\nDo the thing.",
        filename="SKILL.md",
    )
    assert db.get_skill(skill_id) is None
    pending = db.get_skill(skill_id, include_pending=True)
    assert pending["moderation"] == "pending"
    assert pending["source_type"] == "user"
    assert pending["source_ref"] == "42"


def test_submit_skill_rejects_duplicate(cfg, db):
    content = "---\nname: submitted\ndescription: From a user\n---\n\nDo the thing."
    submit_skill(db, cfg, user_id=42, username="tester", content=content)
    with pytest.raises(ImportFailure):
        submit_skill(db, cfg, user_id=42, username="tester", content=content)


def test_submit_skill_pending_quota(cfg, db, monkeypatch):
    monkeypatch.setattr(importers, "SUBMIT_COOLDOWN_SECONDS", 0)
    for index in range(importers.MAX_PENDING_PER_USER):
        submit_skill(
            db,
            cfg,
            user_id=77,
            username="tester",
            content=f"---\nname: skill-{index}\ndescription: q\n---\n\nbody {index}",
        )
    with pytest.raises(ImportFailure):
        submit_skill(
            db,
            cfg,
            user_id=77,
            username="tester",
            content="---\nname: overflow\ndescription: q\n---\n\nbody overflow",
        )


def test_seed_prompts_include_real_benchmarks(cfg, db):
    sync_seed_prompts(db, cfg)
    prompts = db.list_prompts("benchmarks", limit=100)
    assert len(prompts) == 61
    assert any(item["slug"] == "bench-svg-pelican" for item in prompts)
    assert any(item["slug"] == "bench-aquarium-canvas" for item in prompts)
    assert any(item["slug"] == "bench-aquarium-threejs" for item in prompts)
    assert db.search_prompts("тест модели", category="model-tests", limit=10) == []


def test_seed_sync_prunes_old_model_checks(cfg, db):
    old_id = db.upsert_prompt(
        uid="seed:model-check-old",
        slug="model-check-old",
        title="Old model check",
        body="old generic prompt",
        category="model-tests",
        source_type="seed",
        content_hash="old-model-check",
    )
    sync_seed_prompts(db, cfg)
    assert db.get_prompt(old_id) is None


def test_promote_submission_rejects_empty_bundle(cfg, db):
    skill_id = db.upsert_skill(
        uid="test:empty-bundle",
        slug="empty-bundle",
        name="Empty bundle",
        description="broken",
        body="body",
        category="other",
        tags="",
        source_type="user",
        source_ref="1",
        author="tester",
        bundle_path="",
        content_hash="empty",
        moderation="pending",
    )
    with pytest.raises(ImportFailure):
        promote_submission(db, cfg, skill_id)


def test_invalid_submission_cleans_quarantine(cfg, db):
    with pytest.raises(BundleError):
        submit_skill(
            db,
            cfg,
            user_id=99,
            username="tester",
            content="---\na: [\n---\n\nbroken",
        )
    pending_root = cfg.tmp_dir / "pending"
    assert not pending_root.exists() or not any(pending_root.iterdir())


def test_empty_seed_file_does_not_prune(cfg, db, tmp_path):
    db.upsert_prompt(
        uid="seed:keep-me",
        slug="keep-me",
        title="Keep me",
        body="seed body",
        category="benchmarks",
        source_type="seed",
        content_hash="keep-me",
    )
    empty = tmp_path / "prompts.json"
    empty.write_text('{"prompts": []}', encoding="utf-8")
    cfg.prompts_seed_path = empty
    with pytest.raises(ImportFailure):
        sync_seed_prompts(db, cfg)
    assert db.search_prompts("Keep me", limit=1)
