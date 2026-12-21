"""Catalog importers for local folders, GitHub archives and ClawHub."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlparse

import aiohttp

from .bundles import (
    BundleError,
    copy_local_tree,
    extract_tar_bytes,
    extract_zip_bytes,
    find_skill_files,
    normalize_slug,
    read_skill_bundle,
    remove_bundle,
    tar_skill_paths,
    write_text_bundle,
)
from .config import Config
from .storage import Database

USER_AGENT = "Skillser/0.1 (+local Telegram skill catalog)"
MAX_PENDING_PER_USER = 5
MAX_DAILY_SUBMISSIONS = 10
MAX_PENDING_TOTAL = 100
SUBMIT_COOLDOWN_SECONDS = 30


class ImportFailure(RuntimeError):
    """A source could not be imported; the message is safe to show to an admin."""


@dataclass(slots=True)
class ImportStats:
    source: str
    imported: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"импортировано: {self.imported}"]
        if self.skipped:
            parts.append(f"пропущено: {self.skipped}")
        if self.errors:
            parts.append(f"ошибок: {len(self.errors)}")
        return " · ".join(parts)


@dataclass(slots=True)
class GitHubRef:
    owner: str
    repo: str
    ref: str | None = None
    path: str | None = None


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _dest_for(cfg: Config, source: str, uid: str, slug: str) -> Path:
    return cfg.library_dir / source / f"{normalize_slug(slug)}-{_hash(uid)}"


def _replace_bundle(source_dir: Path, dest: Path, cfg: Config) -> tuple[int, int]:
    staging = cfg.tmp_dir / f"bundle-{_hash(str(dest))}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    files, total = copy_local_tree(source_dir, staging)
    dest.parent.mkdir(parents=True, exist_ok=True)
    backup = dest.with_name(dest.name + ".old")
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    if dest.exists():
        dest.rename(backup)
    try:
        shutil.move(str(staging), str(dest))
    except Exception:
        if backup.exists() and not dest.exists():
            backup.rename(dest)
        raise
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    return files, total


def _detect_license(root: Path) -> str:
    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING", "COPYING.md"):
        path = root / name
        if path.is_file() and not path.is_symlink():
            text = path.read_text(encoding="utf-8", errors="replace")[:8000].lower()
            known = {
                "mit license": "MIT",
                "apache license": "Apache-2.0",
                "gnu general public license": "GPL",
                "gnu lesser general public license": "LGPL",
                "bsd 3-clause": "BSD-3-Clause",
                "bsd 2-clause": "BSD-2-Clause",
                "creative commons zero": "CC0-1.0",
                "creative commons attribution": "CC-BY",
                "mozilla public license": "MPL-2.0",
                "the unlicense": "Unlicense",
            }
            for needle, label in known.items():
                if needle in text:
                    return label
            return "see source"
    return ""


def import_local(db: Database, cfg: Config, root: Path | str | None = None) -> ImportStats:
    if root is None:
        if not cfg.local_skills_dir:
            raise ImportFailure("LOCAL_SKILLS_DIR is not configured")
        source_root = cfg.local_skills_dir
    else:
        source_root = cfg.assert_import_path(root)
    if not source_root.is_dir():
        raise ImportFailure(f"каталог не найден: {source_root}")

    stats = ImportStats(source=f"local:{source_root}")
    seen: set[str] = set()
    for skill_md in find_skill_files(source_root):
        relative_dir = skill_md.parent.relative_to(source_root)
        uid = f"local:{relative_dir.as_posix() or skill_md.parent.name}"
        if uid in seen:
            stats.skipped += 1
            continue
        seen.add(uid)
        try:
            data = read_skill_bundle(skill_md.parent, fallback_name=skill_md.parent.name)
            dest = _dest_for(cfg, "local", uid, data.slug)
            _replace_bundle(skill_md.parent, dest, cfg)
            db.upsert_skill(
                uid=uid,
                slug=data.slug,
                name=data.name,
                description=data.description,
                body=data.body,
                category=data.category,
                tags=data.tags,
                source_type="local",
                source_ref=str(skill_md.parent),
                source_url="",
                author="local",
                license=data.license,
                version=data.version,
                bundle_path=str(dest),
                content_hash=data.content_hash,
                moderation="published",
            )
            stats.imported += 1
        except (BundleError, OSError, ValueError) as exc:
            stats.errors.append(f"{relative_dir}: {exc}")
    db.record_import("local", str(source_root), "ok" if not stats.errors else "partial", stats.imported, stats.skipped)
    return stats


def parse_github_url(raw: str) -> GitHubRef:
    raw = raw.strip()
    if raw.startswith("git@github.com:"):
        raw = "https://github.com/" + raw.split(":", 1)[1]
    if not raw.startswith(("http://", "https://")):
        raw = "https://github.com/" + raw
    parsed = urlparse(raw)
    if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        raise ImportFailure("нужна ссылка на github.com")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        raise ImportFailure("в ссылке нет owner/repo")
    if any(part in {".", ".."} for part in parts):
        raise ImportFailure("в ссылке недопустимый путь")
    owner, repo = parts[0], parts[1]
    repo = repo.removesuffix(".git")
    ref: str | None = None
    subpath: str | None = None
    if len(parts) >= 4 and parts[2] in {"tree", "blob"}:
        ref = parts[3]
        subpath = "/".join(parts[4:]) if len(parts) > 4 else None
    elif len(parts) >= 3 and parts[2] not in {"issues", "pulls", "releases"}:
        subpath = "/".join(parts[2:])
    return GitHubRef(owner=owner, repo=repo, ref=ref, path=subpath)


async def _fetch(
    session: aiohttp.ClientSession,
    url: str,
    cfg: Config,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    merged = {"User-Agent": USER_AGENT, **(headers or {})}
    async with session.get(url, headers=merged) as response:
        if response.status >= 400:
            text = (await response.content.read(300)).decode("utf-8", errors="replace").strip()
            raise ImportFailure(f"HTTP {response.status}: {text[:200]}")
        length = response.content_length or 0
        if length > cfg.max_download_bytes:
            raise ImportFailure("файл больше лимита загрузки")
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.content.iter_chunked(64 * 1024):
            total += len(chunk)
            if total > cfg.max_download_bytes:
                raise ImportFailure("файл больше лимита загрузки")
            chunks.append(chunk)
        content_type = response.headers.get("Content-Type", "")
        return b"".join(chunks), content_type


async def _github_archive(
    session: aiohttp.ClientSession, ref: GitHubRef, cfg: Config
) -> tuple[bytes, str]:
    refs = [ref.ref] if ref.ref else ["main", "master"]
    last_error = ""
    github_headers: dict[str, str] = {}
    if cfg.github_token:
        github_headers["Authorization"] = f"Bearer {cfg.github_token}"
    for branch in refs:
        if not branch:
            continue
        url = (
            f"https://codeload.github.com/{quote(ref.owner)}/{quote(ref.repo)}"
            f"/tar.gz/{quote(branch, safe='')}"
        )
        try:
            data, _ = await _fetch(session, url, cfg, github_headers)
            return data, branch
        except ImportFailure as exc:
            last_error = str(exc)
            if "HTTP 404" not in last_error:
                raise
    raise ImportFailure(f"не удалось скачать репозиторий ({last_error or 'нет ветки main/master'})")


async def import_github(
    db: Database,
    cfg: Config,
    raw_url: str,
    *,
    session: aiohttp.ClientSession | None = None,
) -> ImportStats:
    ref = parse_github_url(raw_url)
    stats = ImportStats(source=f"github:{ref.owner}/{ref.repo}")
    own_session = session is None
    if session is None:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=cfg.http_timeout))
    temp_root = Path(tempfile.mkdtemp(prefix="github-", dir=cfg.tmp_dir))
    try:
        assert session is not None
        archive, branch = await _github_archive(session, ref, cfg)
        top, archive_skills = tar_skill_paths(
            archive, max_archive_bytes=cfg.max_download_bytes
        )
        relative_skills: list[str] = []
        for name in archive_skills:
            relative = name[len(top) + 1 :] if top and name.startswith(top + "/") else name
            if ref.path:
                subpath = ref.path.strip("/")
                if relative != subpath and not relative.startswith(subpath + "/"):
                    continue
            relative_skills.append(relative)
        if not relative_skills:
            raise ImportFailure("в репозитории нет подходящих SKILL.md")
        skill_dirs = sorted({PurePosixPath(path).parent.as_posix() for path in relative_skills})
        prefixes: list[str] = []
        for relative_dir in skill_dirs:
            if top:
                prefixes.append(top if relative_dir == "." else f"{top}/{relative_dir}")
            else:
                prefixes.append(relative_dir if relative_dir != "." else "")
        if top:
            for license_name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"):
                prefixes.append(f"{top}/{license_name}")
        extract_tar_bytes(
            archive,
            temp_root,
            max_files=max(5000, min(cfg.max_import_skills * 6, 80_000)),
            max_total=max(150_000_000, min(cfg.max_import_skills * 120_000, 1_500_000_000)),
            include_prefixes=prefixes if top else None,
            skip_links=True,
            skip_oversized=True,
            max_archive_bytes=cfg.max_download_bytes,
        )
        roots = [path for path in temp_root.iterdir() if path.is_dir()]
        repo_root = roots[0] if len(roots) == 1 else temp_root
        candidate_root = repo_root
        if ref.path:
            candidate_path = Path(ref.path)
            if candidate_path.name.lower() == "skill.md":
                candidate_path = candidate_path.parent
            candidate_root = repo_root.joinpath(*candidate_path.parts)
            if not candidate_root.exists():
                raise ImportFailure(f"путь не найден в репозитории: {ref.path}")
            if candidate_root.resolve() != repo_root.resolve() and (
                repo_root.resolve() not in candidate_root.resolve().parents
            ):
                raise ImportFailure("путь выходит за пределы репозитория")
        skill_files = find_skill_files(candidate_root)
        if not skill_files:
            raise ImportFailure("в репозитории нет SKILL.md")
        license_name = _detect_license(repo_root)
        for skill_md in skill_files[: cfg.max_import_skills]:
            try:
                skill_dir = skill_md.parent
                relative_dir = skill_dir.relative_to(repo_root)
                uid = f"github:{ref.owner}/{ref.repo}:{relative_dir.as_posix()}"
                data = read_skill_bundle(skill_dir, fallback_name=skill_dir.name)
                dest = _dest_for(cfg, "github", uid, data.slug)
                _replace_bundle(skill_dir, dest, cfg)
                rel_url = relative_dir.as_posix()
                source_url = (
                    f"https://github.com/{ref.owner}/{ref.repo}/tree/{branch}/{rel_url}"
                    if rel_url != "."
                    else f"https://github.com/{ref.owner}/{ref.repo}"
                )
                db.upsert_skill(
                    uid=uid,
                    slug=data.slug,
                    name=data.name,
                    description=data.description,
                    body=data.body,
                    category=data.category,
                    tags=data.tags,
                    source_type="github",
                    source_ref=raw_url,
                    source_url=source_url,
                    author=f"{ref.owner}/{ref.repo}",
                    license=data.license or license_name,
                    version=data.version,
                    bundle_path=str(dest),
                    content_hash=data.content_hash,
                    moderation="published",
                )
                stats.imported += 1
            except (BundleError, OSError, ValueError) as exc:
                stats.errors.append(f"{skill_md.parent.name}: {exc}")
        if len(skill_files) > cfg.max_import_skills:
            stats.skipped += len(skill_files) - cfg.max_import_skills
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
        if own_session:
            await session.close()
    db.record_import(
        "github", raw_url, "ok" if not stats.errors else "partial", stats.imported, stats.skipped
    )
    return stats


def parse_clawhub_ref(raw: str) -> tuple[str | None, str]:
    raw = raw.strip()
    if raw.startswith(("https://clawhub.ai/", "http://clawhub.ai/")):
        parts = [part for part in urlparse(raw).path.split("/") if part]
        if len(parts) >= 3 and parts[1] == "skills":
            return parts[0], parts[2]
    raw = raw.removeprefix("@")
    if "/" in raw and " " not in raw:
        owner, slug = raw.split("/", 1)
        if owner and slug and "/" not in slug:
            return owner, slug
    return None, raw


async def _clawhub_search(
    session: aiohttp.ClientSession, cfg: Config, query: str, limit: int
) -> list[dict[str, Any]]:
    url = f"{cfg.clawhub_base_url}/api/v1/search"
    params = {"q": query, "limit": str(max(1, min(limit, 20))), "nonSuspiciousOnly": "true"}
    async with session.get(url, params=params, headers={"User-Agent": USER_AGENT}) as response:
        body = await response.text()
        if response.status >= 400:
            raise ImportFailure(f"ClawHub HTTP {response.status}: {body[:200]}")
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise ImportFailure("ClawHub вернул не JSON") from exc
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in results:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "").strip()
        owner = str(item.get("ownerHandle") or "").strip()
        if not slug or not owner or (owner, slug) in seen:
            continue
        seen.add((owner, slug))
        cleaned.append(item)
    return cleaned


async def _clawhub_download(
    session: aiohttp.ClientSession, cfg: Config, owner: str, slug: str
) -> tuple[bytes, str]:
    url = f"{cfg.clawhub_base_url}/api/v1/download"
    params = {"slug": slug, "ownerHandle": owner}
    async with session.get(url, params=params, headers={"User-Agent": USER_AGENT}) as response:
        if response.status >= 400:
            text = (await response.content.read(300)).decode("utf-8", errors="replace")
            raise ImportFailure(f"ClawHub HTTP {response.status}: {text[:200]}")
        length = response.content_length or 0
        if length > cfg.max_download_bytes:
            raise ImportFailure("архив ClawHub больше лимита")
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.content.iter_chunked(64 * 1024):
            total += len(chunk)
            if total > cfg.max_download_bytes:
                raise ImportFailure("архив ClawHub больше лимита")
            chunks.append(chunk)
        content_type = response.headers.get("Content-Type", "")
        return b"".join(chunks), content_type


def _clawhub_github_handoff(payload: dict[str, Any]) -> str | None:
    for key in ("githubUrl", "repository", "repo", "url", "archiveUrl", "tarball"):
        value = payload.get(key)
        if isinstance(value, str) and "github.com" in value:
            return value
    source = payload.get("source")
    if isinstance(source, dict):
        for key in ("url", "repository", "repo", "githubUrl"):
            value = source.get(key)
            if isinstance(value, str) and "github.com" in value:
                return value
    return None


async def import_clawhub(
    db: Database,
    cfg: Config,
    query: str,
    *,
    limit: int = 5,
    session: aiohttp.ClientSession | None = None,
) -> ImportStats:
    stats = ImportStats(source=f"clawhub:{query}")
    own_session = session is None
    if session is None:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=cfg.http_timeout))
    try:
        assert session is not None
        owner, slug = parse_clawhub_ref(query)
        if owner and slug:
            results = [{"ownerHandle": owner, "slug": slug, "summary": ""}]
        else:
            results = await _clawhub_search(session, cfg, query, limit)
        if not results:
            raise ImportFailure("ClawHub ничего не нашёл")
        for item in results[:limit]:
            owner = str(item.get("ownerHandle") or "").strip()
            slug = str(item.get("slug") or "").strip()
            summary = str(item.get("summary") or "").strip()
            if not owner or not slug:
                continue
            temp_root = Path(tempfile.mkdtemp(prefix="clawhub-", dir=cfg.tmp_dir))
            try:
                archive, content_type = await _clawhub_download(session, cfg, owner, slug)
                if "json" in content_type.lower() or archive.lstrip()[:1] == b"{":
                    payload = json.loads(archive.decode("utf-8", errors="replace"))
                    github_url = _clawhub_github_handoff(payload)
                    if github_url:
                        github_stats = await import_github(db, cfg, github_url, session=session)
                        stats.imported += github_stats.imported
                        stats.skipped += github_stats.skipped
                        stats.errors.extend(github_stats.errors)
                        continue
                    raise ImportFailure("ClawHub отдал JSON-ссылку без поддерживаемого GitHub URL")
                extract_zip_bytes(archive, temp_root)
                data = read_skill_bundle(temp_root, fallback_name=slug)
                description = data.description or summary
                uid = f"clawhub:{owner}/{slug}"
                dest = _dest_for(cfg, "clawhub", uid, data.slug or slug)
                _replace_bundle(temp_root, dest, cfg)
                db.upsert_skill(
                    uid=uid,
                    slug=data.slug or normalize_slug(slug),
                    name=data.name,
                    description=description,
                    body=data.body,
                    category=data.category,
                    tags=data.tags,
                    source_type="clawhub",
                    source_ref=query,
                    source_url=f"{cfg.clawhub_base_url}/{quote(owner)}/skills/{quote(slug)}",
                    author=owner,
                    license=data.license,
                    version=data.version,
                    bundle_path=str(dest),
                    content_hash=data.content_hash,
                    moderation="published",
                )
                stats.imported += 1
            except (BundleError, OSError, ValueError, json.JSONDecodeError) as exc:
                stats.errors.append(f"{owner}/{slug}: {exc}")
            finally:
                shutil.rmtree(temp_root, ignore_errors=True)
    finally:
        if own_session:
            await session.close()
    db.record_import(
        "clawhub", query, "ok" if not stats.errors else "partial", stats.imported, stats.skipped
    )
    return stats


async def sync_all(db: Database, cfg: Config) -> ImportStats:
    sync_seed_prompts(db, cfg)
    combined = ImportStats(source="all")
    if cfg.auto_import_local and cfg.local_skills_dir:
        try:
            local = import_local(db, cfg)
            combined.imported += local.imported
            combined.skipped += local.skipped
            combined.errors.extend(local.errors)
        except ImportFailure as exc:
            combined.errors.append(str(exc))
    return combined


def sync_seed_prompts(db: Database, cfg: Config) -> int:
    path = cfg.prompts_seed_path
    if not path.is_file():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ImportFailure(f"не удалось прочитать prompts.json: {exc}") from exc
    items = payload.get("prompts") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ImportFailure("prompts.json должен содержать список prompts")
    imported = 0
    seed_slugs: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        slug = normalize_slug(str(item.get("slug") or item.get("title") or "prompt"))
        title = str(item.get("title") or slug).strip()[:200]
        body = str(item.get("body") or "").strip()[:200_000]
        if not title or not body:
            continue
        order = len(seed_slugs)
        seed_slugs.add(slug)
        tags = item.get("tags") or []
        if isinstance(tags, list):
            tags = ", ".join(str(tag).strip() for tag in tags if str(tag).strip())
        category = normalize_slug(str(item.get("category") or "other")) or "other"
        values = {
            "uid": f"seed:{slug}",
            "slug": slug,
            "title": title,
            "description": str(item.get("description") or "").strip()[:2000],
            "body": body,
            "category": category,
            "tags": str(tags)[:1000],
            "source_type": "seed",
            "source_ref": str(path),
            "source_url": str(item.get("source_url") or "").strip(),
            "author": "Skillser",
            "license": str(item.get("license") or "CC0-1.0"),
            "version": str(item.get("version") or "1.0"),
            "content_hash": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "moderation": "published",
        }
        existing = db.get_prompt_by_uid(values["uid"])
        if existing and all(
            str(existing.get(key) or "") == str(values[key] or "")
            for key in (
                "slug",
                "title",
                "description",
                "body",
                "category",
                "tags",
                "source_ref",
                "source_url",
                "author",
                "license",
                "version",
                "content_hash",
                "moderation",
            )
        ):
            # Re-running a sync must not re-stamp updated_at and reshuffle
            # the "recently updated" view; only curated order may change.
            if int(existing.get("sort_order") or 0) != order:
                db.set_prompt_sort_order(int(existing["id"]), order)
            imported += 1
            continue
        prompt_id = db.upsert_prompt(**values)
        db.set_prompt_sort_order(prompt_id, order)
        imported += 1
    # prompts.json is the source of truth for seed prompts: drop old seeds
    # that are no longer listed there, but never touch user/imported prompts.
    if not seed_slugs:
        raise ImportFailure(
            "prompts.json не содержит валидных промптов; pruning отменён"
        )
    with db.connect() as conn:
        placeholders = ", ".join("?" for _ in seed_slugs)
        conn.execute(
            f"DELETE FROM prompts WHERE source_type = 'seed' "
            f"AND slug NOT IN ({placeholders})",
            tuple(seed_slugs),
        )
    db.record_import("prompts", str(path), "ok", imported, 0)
    return imported


def submit_skill(
    db: Database,
    cfg: Config,
    user_id: int,
    username: str,
    content: str,
    filename: str = "SKILL.md",
) -> int:
    content = content.strip()
    if not content:
        raise ImportFailure("пустой файл")
    if len(content.encode("utf-8")) > 1_000_000:
        raise ImportFailure("файл больше 1 МБ")
    if not content.startswith("---"):
        content = (
            "---\n"
            f"name: {normalize_slug(Path(filename).stem)}\n"
            "description: Пользовательский навык из Telegram\n"
            "---\n\n"
            + content
        )
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    uid = f"user:{user_id}:{digest[:16]}"
    now_ts = int(time.time())
    with db.connect() as conn:
        existing = conn.execute(
            "SELECT id FROM skills WHERE uid = ?", (uid,)
        ).fetchone()
        if existing:
            raise ImportFailure("этот навык уже отправлен — не дублируй отправку")
        pending_user = int(
            conn.execute(
                "SELECT COUNT(*) FROM skills WHERE source_type = 'user' "
                "AND source_ref = ? AND moderation = 'pending'",
                (str(user_id),),
            ).fetchone()[0]
        )
        if pending_user >= MAX_PENDING_PER_USER:
            raise ImportFailure(
                f"у тебя уже {pending_user} навыков на модерации; "
                f"максимум {MAX_PENDING_PER_USER}"
            )
        pending_total = int(
            conn.execute(
                "SELECT COUNT(*) FROM skills WHERE moderation = 'pending'"
            ).fetchone()[0]
        )
        if pending_total >= MAX_PENDING_TOTAL:
            raise ImportFailure("очередь модерации переполнена, попробуй позже")
        daily = int(
            conn.execute(
                "SELECT COUNT(*) FROM skills WHERE source_type = 'user' "
                "AND source_ref = ? AND created_at >= ?",
                (str(user_id), now_ts - 86_400),
            ).fetchone()[0]
        )
        if daily >= MAX_DAILY_SUBMISSIONS:
            raise ImportFailure(
                f"лимит {MAX_DAILY_SUBMISSIONS} отправок в сутки исчерпан"
            )
        last = conn.execute(
            "SELECT MAX(created_at) FROM skills WHERE source_type = 'user' "
            "AND source_ref = ?",
            (str(user_id),),
        ).fetchone()[0]
    if last and now_ts - int(last) < SUBMIT_COOLDOWN_SECONDS:
        wait = SUBMIT_COOLDOWN_SECONDS - (now_ts - int(last))
        raise ImportFailure(f"подожди ещё {wait} сек. перед следующей отправкой")
    # Keep the bundle in quarantine until an admin approves it.
    dest = cfg.tmp_dir / "pending" / uid
    if dest.exists():
        remove_bundle(dest, cfg.tmp_dir)
    try:
        data = write_text_bundle(dest, content, filename="SKILL.md")
        skill_id = db.upsert_skill(
            uid=uid,
            slug=data.slug,
            name=data.name,
            description=data.description,
            body=data.body,
            category=data.category,
            tags=data.tags,
            source_type="user",
            source_ref=str(user_id),
            source_url="",
            author=username or f"user:{user_id}",
            license=data.license,
            version=data.version,
            bundle_path=str(dest),
            content_hash=data.content_hash,
            moderation="pending",
        )
    except Exception:
        if dest.exists():
            remove_bundle(dest, cfg.tmp_dir)
        raise
    db.record_import("user", str(user_id), "pending", 1, 0)
    return skill_id


def promote_submission(db: Database, cfg: Config, skill_id: int) -> None:
    """Move an approved quarantine bundle into the public library."""
    skill = db.get_skill(skill_id, include_pending=True)
    if not skill:
        raise ImportFailure("заявка не найдена")
    raw = str(skill.get("bundle_path") or "").strip()
    if not raw:
        raise ImportFailure("у заявки нет карантинного bundle")
    candidate = Path(raw)
    if candidate.is_symlink():
        raise ImportFailure("bundle заявки является symlink")
    current = candidate.resolve()
    if not current.is_dir():
        raise ImportFailure("файлы заявки потеряны — опубликовать нельзя")
    pending_root = (cfg.tmp_dir / "pending").resolve()
    library_root = cfg.library_dir.resolve()
    if pending_root not in current.parents and library_root not in current.parents:
        raise ImportFailure("bundle заявки вне карантина")
    if library_root in current.parents:
        return
    dest = _dest_for(cfg, "user", str(skill["uid"]), str(skill["slug"] or skill["name"]))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        remove_bundle(dest, cfg.library_dir)
    shutil.move(str(current), str(dest))
    db.set_skill_bundle(skill_id, str(dest))


def discard_submission(db: Database, cfg: Config, skill_id: int) -> None:
    """Delete a rejected quarantine bundle (and tolerate old library paths)."""
    skill = db.get_skill(skill_id, include_pending=True)
    if not skill:
        return
    raw = str(skill.get("bundle_path") or "").strip()
    if raw:
        path = Path(raw)
        if path.is_symlink():
            try:
                path.unlink()
            except OSError:
                pass
        else:
            for root in (cfg.tmp_dir, cfg.library_dir):
                try:
                    remove_bundle(path, root)
                    break
                except BundleError:
                    continue
    db.clear_skill_bundle(skill_id)


async def validate_github(url: str) -> None:
    """Cheap syntax validation used by command handlers before network work."""
    parse_github_url(url)
    await asyncio.sleep(0)
