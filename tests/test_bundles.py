from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from skilldex.bundles import (
    BundleError,
    UnsafeArchive,
    extract_tar_bytes,
    extract_zip_bytes,
    parse_frontmatter,
    read_skill_bundle,
    tar_skill_paths,
    zip_bundle,
)


def make_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def make_tar(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_frontmatter_and_skill_reading(tmp_path: Path) -> None:
    skill_dir = tmp_path / "my-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        """---
name: my-skill
description: Helps with Telegram bots and tests JSON output.
tags: [telegram, json]
category: telegram
license: MIT
version: 2.1.0
---

# My Skill

Use this when you need a focused bot check.
""",
        encoding="utf-8",
    )
    (skill_dir / "reference.md").write_text("details", encoding="utf-8")

    data = read_skill_bundle(skill_dir)
    assert data.slug == "my-skill"
    assert data.category == "telegram"
    assert data.tags == "telegram, json"
    assert data.license == "MIT"
    assert data.version == "2.1.0"
    assert data.files_count == 2
    assert "focused bot check" in data.body


def test_frontmatter_absent_is_plain_body() -> None:
    metadata, body = parse_frontmatter("# Just markdown\n\ntext")
    assert metadata == {}
    assert body.startswith("# Just markdown")


def test_yaml_alias_bomb_is_rejected() -> None:
    bomb = (
        "---\n"
        "a0: &a0 [x, x]\n"
        "a1: &a1 [*a0, *a0]\n"
        "a2: &a2 [*a1, *a1]\n"
        "name: *a2\n"
        "---\n\nbody\n"
    )
    with pytest.raises(BundleError):
        parse_frontmatter(bomb)


def test_non_scalar_metadata_does_not_become_a_name(tmp_path: Path) -> None:
    skill_dir = tmp_path / "safe-name"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: [one, two]\ndescription: {nested: value}\n---\n\nbody\n",
        encoding="utf-8",
    )
    data = read_skill_bundle(skill_dir)
    assert data.name == "Safe Name"
    assert data.description == "body"


def test_zip_slip_is_rejected(tmp_path: Path) -> None:
    data = make_zip({"../evil.txt": b"owned", "SKILL.md": b"---\nname: x\n---\n"})
    with pytest.raises(UnsafeArchive):
        extract_zip_bytes(data, tmp_path / "bundle")
    assert not (tmp_path.parent / "evil.txt").exists()


def test_tar_slip_is_rejected(tmp_path: Path) -> None:
    data = make_tar({"../evil.txt": b"owned"})
    with pytest.raises(UnsafeArchive):
        extract_tar_bytes(data, tmp_path / "bundle")
    assert not (tmp_path.parent / "evil.txt").exists()


def test_zip_bundle_round_trip(tmp_path: Path) -> None:
    skill_dir = tmp_path / "bundle"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: demo\n---\n\nhello", encoding="utf-8")
    (skill_dir / "ref.txt").write_text("docs", encoding="utf-8")

    archive = zip_bundle(skill_dir, "demo")
    target = tmp_path / "unpacked"
    files, total = extract_zip_bytes(archive, target)
    assert files == 2
    assert total > 0
    assert (target / "demo" / "SKILL.md").is_file()
    assert (target / "demo" / "ref.txt").read_text(encoding="utf-8") == "docs"


def test_tar_extracts_only_selected_skill_dirs(tmp_path: Path) -> None:
    archive = make_tar(
        {
            "repo-main/skills/demo/SKILL.md": b"---\nname: demo\n---\n",
            "repo-main/skills/demo/ref.md": b"details",
            "repo-main/docs/unrelated.md": b"large docs",
            "repo-main/LICENSE": b"MIT License",
        }
    )
    top, skills = tar_skill_paths(archive)
    assert top == "repo-main"
    assert skills == ["repo-main/skills/demo/SKILL.md"]

    target = tmp_path / "selected"
    files, _ = extract_tar_bytes(
        archive,
        target,
        include_prefixes=["repo-main/skills/demo", "repo-main/LICENSE"],
    )
    assert files == 3
    assert (target / "repo-main" / "skills" / "demo" / "SKILL.md").is_file()
    assert (target / "repo-main" / "LICENSE").is_file()
    assert not (target / "repo-main" / "docs" / "unrelated.md").exists()


def test_empty_bundle_is_rejected(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(BundleError):
        zip_bundle(empty)


def test_bundle_fingerprint_includes_supporting_assets(tmp_path):
    from skilldex.bundles import bundle_fingerprint

    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    for root in (first, second):
        (root / "SKILL.md").write_text("---\nname: demo\n---\n\nBody", encoding="utf-8")
    assert bundle_fingerprint(first) == bundle_fingerprint(second)

    (first / "helper.py").write_text("print('one')", encoding="utf-8")
    (second / "helper.py").write_text("print('two')", encoding="utf-8")
    assert bundle_fingerprint(first) != bundle_fingerprint(second)

    (second / "helper.py").write_text("print('one')", encoding="utf-8")
    (second / "extra.md").write_text("extra", encoding="utf-8")
    assert bundle_fingerprint(first) != bundle_fingerprint(second)
