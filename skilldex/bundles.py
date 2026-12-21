"""Safe local bundles, archive extraction, frontmatter parsing and ZIP delivery.

Imported skills are treated as data. Nothing from an imported bundle is executed.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import tarfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

MAX_FILE_BYTES = 2_000_000
MAX_TOTAL_BYTES = 20_000_000
MAX_FILES = 200
MAX_ARCHIVE_BYTES = 30_000_000
MAX_ZIP_BYTES = 20_000_000
MAX_FRONTMATTER_BYTES = 10_000
MAX_YAML_DEPTH = 20
SKIP_PARTS = {".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv"}

CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("telegram", ("telegram", "телеграм", "aiogram", "bot api", "telegram bot")),
    (
        "coding",
        (
            "coding",
            "code",
            "developer",
            "development",
            "python",
            "javascript",
            "typescript",
            "react",
            "git",
            "debug",
            "pytest",
            "api",
            "разработ",
            "код",
            "тест",
        ),
    ),
    (
        "design",
        ("design", "ui", "ux", "css", "figma", "frontend", "animation", "дизайн", "верстк"),
    ),
    ("security", ("security", "pentest", "audit", "reverse", "privacy", "безопас", "аудит")),
    ("research", ("research", "science", "academic", "analysis", "исследован", "анализ")),
    ("writing", ("writing", "copywriting", "content", "seo", "text", "docs", "текст", "копирайт")),
    (
        "productivity",
        ("productivity", "task", "notion", "calendar", "email", "workflow", "продуктив", "задач"),
    ),
    ("marketing", ("marketing", "growth", "ads", "sales", "маркет", "реклам", "продаж")),
    ("data", ("sql", "database", "analytics", "excel", "dataset", "данн", "таблиц")),
)

CATEGORY_LABELS = {
    "all": "Все",
    "telegram": "Telegram",
    "coding": "Кодинг",
    "design": "Дизайн",
    "security": "Безопасность",
    "research": "Исследования",
    "writing": "Тексты",
    "productivity": "Продуктивность",
    "marketing": "Маркетинг",
    "data": "Данные",
    "model-tests": "Проверка моделей",
    "benchmarks": "Бенчмарки",
    "other": "Другое",
}


class BundleError(RuntimeError):
    """A bundle cannot be read or written safely."""


class UnsafeArchive(BundleError):
    """An archive contains traversal, links or oversized members."""


@dataclass(slots=True)
class SkillData:
    slug: str
    name: str
    description: str
    body: str
    category: str
    tags: str
    version: str
    license: str
    metadata: dict[str, Any]
    content_hash: str
    files_count: int
    total_bytes: int


def normalize_slug(value: str) -> str:
    value = value.strip().lower().replace("_", "-")
    value = re.sub(r"[^\w.-]+", "-", value, flags=re.UNICODE)
    value = re.sub(r"-{2,}", "-", value).strip("-.")
    return value[:96] or "item"


def normalize_category(value: str | None, text: str = "") -> str:
    if value:
        slug = normalize_slug(value)
        if slug in CATEGORY_LABELS:
            return slug
    haystack = f"{value or ''} {text}".lower()
    for category, words in CATEGORY_KEYWORDS:
        if any(word in haystack for word in words):
            return category
    return "other"


def category_label(category: str) -> str:
    return CATEGORY_LABELS.get(category, category.replace("-", " ").title())


def _is_skipped_member(name: str) -> bool:
    parts = PurePosixPath(name.replace("\\", "/")).parts
    return any(part in SKIP_PARTS for part in parts)


def _safe_member(name: str) -> PurePosixPath:
    name = name.replace("\\", "/").lstrip("/")
    if not name or "\x00" in name:
        raise UnsafeArchive("empty archive member name")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in {"..", ".", ""} for part in path.parts):
        raise UnsafeArchive(f"unsafe archive member: {name}")
    if any(part in SKIP_PARTS for part in path.parts):
        raise UnsafeArchive(f"skipped archive member: {name}")
    if len(str(path)) > 300:
        raise UnsafeArchive("archive member path is too long")
    return path


def _write_member(dest: Path, relative: PurePosixPath, stream: io.BufferedIOBase, size: int) -> int:
    target = dest.joinpath(*relative.parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    resolved = target.resolve()
    root = dest.resolve()
    if root not in resolved.parents and resolved != root:
        raise UnsafeArchive("archive member escapes destination")
    written = 0
    with target.open("wb") as handle:
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > MAX_FILE_BYTES:
                raise UnsafeArchive(f"file too large: {relative}")
            handle.write(chunk)
    if size and written != size:
        raise UnsafeArchive(f"truncated member: {relative}")
    return written


def extract_zip_bytes(data: bytes, dest: Path) -> tuple[int, int]:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise UnsafeArchive("archive is too large")
    dest.mkdir(parents=True, exist_ok=True)
    files = 0
    total = 0
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise UnsafeArchive("invalid ZIP archive") from exc
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UnsafeArchive("symlinks are not allowed in skill archives")
            if _is_skipped_member(info.filename):
                continue
            relative = _safe_member(info.filename)
            files += 1
            if files > MAX_FILES:
                raise UnsafeArchive("archive contains too many files")
            if info.file_size > MAX_FILE_BYTES:
                raise UnsafeArchive(f"file too large: {relative}")
            with archive.open(info, "r") as stream:
                written = _write_member(dest, relative, stream, info.file_size)
            total += written
            if total > MAX_TOTAL_BYTES:
                raise UnsafeArchive("archive expands beyond the size limit")
    if files == 0:
        raise UnsafeArchive("archive is empty")
    return files, total


def extract_tar_bytes(
    data: bytes,
    dest: Path,
    *,
    max_files: int = MAX_FILES,
    max_total: int = MAX_TOTAL_BYTES,
    include_prefixes: Iterable[str] | None = None,
    skip_links: bool = False,
    skip_oversized: bool = False,
    max_archive_bytes: int = MAX_ARCHIVE_BYTES,
) -> tuple[int, int]:
    if len(data) > max_archive_bytes:
        raise UnsafeArchive("archive is too large")
    dest.mkdir(parents=True, exist_ok=True)
    prefixes = None
    if include_prefixes is not None:
        prefixes = tuple(
            str(prefix).replace("\\", "/").strip("/") for prefix in include_prefixes if prefix
        )
    files = 0
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            for member in archive.getmembers():
                if member.isdir():
                    continue
                if not member.isfile():
                    if skip_links:
                        continue
                    raise UnsafeArchive("links and special files are not allowed in skills")
                if _is_skipped_member(member.name):
                    continue
                if prefixes is not None:
                    name = member.name.replace("\\", "/").lstrip("./")
                    if not any(
                        name == prefix or name.startswith(prefix + "/") for prefix in prefixes
                    ):
                        continue
                relative = _safe_member(member.name)
                files += 1
                if files > max_files:
                    raise UnsafeArchive("archive contains too many files")
                if member.size > MAX_FILE_BYTES:
                    if skip_oversized:
                        continue
                    raise UnsafeArchive(f"file too large: {relative}")
                stream = archive.extractfile(member)
                if stream is None:
                    raise UnsafeArchive(f"cannot read archive member: {relative}")
                with stream:
                    written = _write_member(dest, relative, stream, member.size)
                total += written
                if total > max_total:
                    raise UnsafeArchive("archive expands beyond the size limit")
    except tarfile.TarError as exc:
        raise UnsafeArchive("invalid tar archive") from exc
    if files == 0:
        raise UnsafeArchive("archive is empty")
    return files, total


def tar_skill_paths(
    data: bytes, *, max_archive_bytes: int = MAX_ARCHIVE_BYTES
) -> tuple[str | None, list[str]]:
    """Return the common top-level directory and every SKILL.md path in a tar."""
    if len(data) > max_archive_bytes:
        raise UnsafeArchive("archive is too large")
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            names = [
                member.name
                for member in archive.getmembers()
                if member.isfile() and not _is_skipped_member(member.name)
            ]
    except tarfile.TarError as exc:
        raise UnsafeArchive("invalid tar archive") from exc
    if not names:
        raise UnsafeArchive("archive is empty")
    top_parts = {
        PurePosixPath(name.replace("\\", "/")).parts[0]
        for name in names
        if PurePosixPath(name.replace("\\", "/")).parts
    }
    top = next(iter(top_parts)) if len(top_parts) == 1 else None
    skills = [
        name
        for name in names
        if PurePosixPath(name.replace("\\", "/")).name.lower() == "skill.md"
    ]
    return top, sorted(skills)


def copy_local_tree(src: Path, dest: Path) -> tuple[int, int]:
    """Copy a local skill directory without following symlinks."""
    if not src.is_dir():
        raise BundleError(f"not a directory: {src}")
    dest.mkdir(parents=True, exist_ok=True)
    files = 0
    total = 0
    for path in sorted(src.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(src)
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        files += 1
        if files > MAX_FILES:
            raise BundleError("skill directory contains too many files")
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise BundleError(f"file too large: {relative}")
        total += size
        if total > MAX_TOTAL_BYTES:
            raise BundleError("skill directory is too large")
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    if files == 0:
        raise BundleError("skill directory is empty")
    return files, total


def find_skill_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            relative_parts = path.relative_to(root).parts
        except ValueError:
            continue
        if any(part in SKIP_PARTS for part in relative_parts):
            continue
        if path.name.lower() == "skill.md":
            found.append(path)
    return sorted(found, key=lambda item: (len(item.parts), str(item)), reverse=False)


def read_skill_file(path: Path) -> tuple[dict[str, Any], str]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise BundleError("cannot read SKILL.md") from exc
    if size > MAX_FILE_BYTES:
        raise BundleError("SKILL.md is too large")
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise BundleError("SKILL.md is too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleError("SKILL.md must be UTF-8") from exc
    return parse_frontmatter(text)


class _NoAliasSafeLoader(yaml.SafeLoader):
    """SafeLoader without YAML aliases (blocks billion-laughs style DAGs)."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise yaml.YAMLError(
                f"YAML aliases are not allowed (line {event.start_mark.line + 1})"
            )
        return super().compose_node(parent, index)


def _check_yaml_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_YAML_DEPTH:
        raise BundleError("YAML frontmatter is nested too deeply")
    if isinstance(value, dict):
        for key, item in value.items():
            _check_yaml_depth(key, depth + 1)
            _check_yaml_depth(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 1000:
            raise BundleError("YAML frontmatter has too many items")
        for item in value:
            _check_yaml_depth(item, depth + 1)


def _scalar_text(value: Any) -> str:
    """Return metadata text only for scalar YAML values, never for containers."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return ""


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    text = text.replace("\r\n", "\n")
    if not text.startswith("---"):
        return {}, text
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return {}, text
    closing = None
    for index in range(1, min(len(lines), 2000)):
        if lines[index].strip() in {"---", "..."}:
            closing = index
            break
    if closing is None:
        return {}, text
    frontmatter = "\n".join(lines[1:closing])
    body = "\n".join(lines[closing + 1 :]).lstrip("\n")
    if len(frontmatter.encode("utf-8")) > MAX_FRONTMATTER_BYTES:
        raise BundleError("YAML frontmatter is too large")
    try:
        metadata = yaml.load(frontmatter, Loader=_NoAliasSafeLoader) or {}
    except (yaml.YAMLError, RecursionError, MemoryError) as exc:
        raise BundleError("invalid YAML frontmatter") from exc
    if not isinstance(metadata, dict):
        metadata = {}
    _check_yaml_depth(metadata)
    return metadata, body


def _tags(metadata: dict[str, Any]) -> str:
    raw = metadata.get("tags")
    if isinstance(raw, str):
        values = [part.strip() for part in re.split(r"[,;]", raw) if part.strip()]
    elif isinstance(raw, list):
        values = [str(value).strip() for value in raw if str(value).strip()]
    else:
        values = []
    meta = metadata.get("metadata")
    if isinstance(meta, dict):
        extra = meta.get("tags")
        if isinstance(extra, list):
            values.extend(str(value).strip() for value in extra)
    seen: list[str] = []
    for value in values:
        value = value[:40]
        if value and value.lower() not in {item.lower() for item in seen}:
            seen.append(value)
    return ", ".join(seen[:12])


def read_skill_bundle(bundle_dir: Path, fallback_name: str = "") -> SkillData:
    candidates = [
        p
        for p in bundle_dir.iterdir()
        if p.is_file() and not p.is_symlink() and p.name.lower() == "skill.md"
    ]
    if not candidates:
        candidates = [
            p
            for p in bundle_dir.rglob("*")
            if p.is_file() and not p.is_symlink() and p.name.lower() == "skill.md"
        ]
    if not candidates:
        raise BundleError("SKILL.md is missing")
    skill_file = min(candidates, key=lambda item: len(item.parts))
    metadata, body = read_skill_file(skill_file)
    raw_name = ""
    for key in ("display_name", "title", "name"):
        raw_name = _scalar_text(metadata.get(key)).strip()
        if raw_name:
            break
    raw_name = raw_name or fallback_name or skill_file.parent.name
    name = raw_name.replace("-", " ").replace("_", " ").strip() or "Untitled skill"
    if name == name.lower():
        name = name.title()
    description = _scalar_text(metadata.get("description")).strip()
    if not description:
        for line in body.splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "---", "```")):
                description = line[:500]
                break
    tags = _tags(metadata)
    category = normalize_category(
        _scalar_text(metadata.get("category")) or _scalar_text(metadata.get("kind")),
        " ".join([name, description, tags, body[:3000]]),
    )
    meta_block = metadata.get("metadata")
    version = _scalar_text(metadata.get("version")) or (
        _scalar_text(meta_block.get("version")) if isinstance(meta_block, dict) else ""
    )
    license_name = _scalar_text(metadata.get("license")).strip()
    content_hash = hashlib.sha256(skill_file.read_bytes()).hexdigest()
    files_count = sum(1 for path in bundle_dir.rglob("*") if path.is_file() and not path.is_symlink())
    total_bytes = sum(
        path.stat().st_size for path in bundle_dir.rglob("*") if path.is_file() and not path.is_symlink()
    )
    return SkillData(
        slug=normalize_slug(
            _scalar_text(metadata.get("name")) or fallback_name or skill_file.parent.name
        ),
        name=name[:200],
        description=description[:2000],
        body=body[:200_000],
        category=category,
        tags=tags,
        version=version[:64],
        license=license_name[:100],
        metadata=metadata,
        content_hash=content_hash,
        files_count=files_count,
        total_bytes=total_bytes,
    )


def bundle_fingerprint(bundle_dir: Path) -> str:
    """Hash a bundle's relative paths and file bytes.

    Two skills with the same SKILL.md but different supporting assets are not
    duplicates. Returns an empty string when the bundle is missing, empty,
    unreadable or exceeds the import limits, so callers keep such rows.
    """
    root = Path(bundle_dir)
    if not root.is_dir() or root.is_symlink():
        return ""
    digest = hashlib.sha256()
    files = 0
    total = 0
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                name
                for name in dirnames
                if name not in SKIP_PARTS and not (Path(dirpath) / name).is_symlink()
            )
            for filename in sorted(filenames):
                if filename in SKIP_PARTS:
                    continue
                path = Path(dirpath) / filename
                if path.is_symlink() or not path.is_file():
                    continue
                files += 1
                if files > MAX_FILES:
                    return ""
                digest.update(path.relative_to(root).as_posix().encode("utf-8"))
                digest.update(b"\0")
                with path.open("rb") as handle:
                    while chunk := handle.read(64 * 1024):
                        total += len(chunk)
                        if total > MAX_TOTAL_BYTES:
                            return ""
                        digest.update(chunk)
                digest.update(b"\0")
    except OSError:
        return ""
    if not files:
        return ""
    return f"sha256:{digest.hexdigest()}"


def write_text_bundle(dest: Path, text: str, filename: str = "SKILL.md") -> SkillData:
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / filename
    target.write_text(text, encoding="utf-8")
    return read_skill_bundle(dest, fallback_name=dest.name)


def zip_bundle(bundle_dir: Path, root_name: str | None = None) -> bytes:
    if not bundle_dir.is_dir():
        raise BundleError("bundle is missing")
    root_name = normalize_slug(root_name or bundle_dir.name)
    buffer = io.BytesIO()
    total = 0
    files = 0
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(bundle_dir.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(bundle_dir)
            if any(part in SKIP_PARTS for part in relative.parts):
                continue
            size = path.stat().st_size
            total += size
            files += 1
            if files > MAX_FILES or total > MAX_ZIP_BYTES:
                raise BundleError("bundle is too large for Telegram delivery")
            archive.write(path, arcname=str(PurePosixPath(root_name) / PurePosixPath(*relative.parts)))
    if files == 0:
        raise BundleError("bundle is empty")
    data = buffer.getvalue()
    if len(data) > MAX_ZIP_BYTES:
        raise BundleError("compressed bundle is too large for Telegram delivery")
    return data


def bundle_file_count(bundle_dir: Path) -> int:
    if not bundle_dir.is_dir():
        return 0
    return sum(1 for path in bundle_dir.rglob("*") if path.is_file() and not path.is_symlink())


def safe_child(root: Path, *parts: str) -> Path:
    target = root.joinpath(*parts).resolve()
    root = root.resolve()
    if root not in target.parents and target != root:
        raise BundleError("path escapes the library root")
    return target


def remove_bundle(path: Path, library_root: Path) -> None:
    """Remove only a directory that is demonstrably inside the library root."""
    resolved = path.resolve()
    root = library_root.resolve()
    if resolved == root or root not in resolved.parents:
        raise BundleError("refusing to remove a path outside the library")
    if resolved.exists():
        shutil.rmtree(resolved)


def iter_files(bundle_dir: Path) -> Iterable[Path]:
    for path in sorted(bundle_dir.rglob("*")):
        if path.is_file() and not path.is_symlink():
            yield path
