"""One-shot import of jailbreak prompts into the catalog.

Files are treated as untrusted text: nothing is executed, only read and stored.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .storage import Database, normalize_slug

TEXT_EXTENSIONS = {".txt", ".md", ".markdown"}
MAX_BODY_CHARS = 200_000
MAX_SOURCE_BYTES = 2_000_000
MIN_BODY_CHARS = 120
MAX_PENDING_JB_PER_USER = 5
MAX_DAILY_JB_SUBMISSIONS = 10
MAX_PENDING_JB_TOTAL = 50
JB_SUBMIT_COOLDOWN_SECONDS = 30

FAMILIES: list[tuple[str, re.Pattern[str]]] = [
    ("ChatGPT", re.compile(r"\b(chatgpt|gpt|openai)\b", re.IGNORECASE)),
    ("Claude", re.compile(r"\b(claude|sonnet|opus|haiku|fable|fabl\w*)\b", re.IGNORECASE)),
    ("Gemini", re.compile(r"\b(gemini|gemeni|antigravity)\b", re.IGNORECASE)),
    ("DeepSeek", re.compile(r"\b(deepseek|deep\s*seek|депсик|дипсик)\b", re.IGNORECASE)),
    ("Qwen", re.compile(r"\b(qwen|квен)\b", re.IGNORECASE)),
    ("GLM", re.compile(r"\b(glm|zcode|z\.ai)\b", re.IGNORECASE)),
    ("Grok", re.compile(r"\b(grok)\b", re.IGNORECASE)),
    ("Kimi", re.compile(r"\b(kimi)\b", re.IGNORECASE)),
    ("Mistral", re.compile(r"\b(mistral|mistralka)\b", re.IGNORECASE)),
    ("MiniMax", re.compile(r"\b(minimax)\b", re.IGNORECASE)),
    ("MiMo", re.compile(r"\b(mimo)\b", re.IGNORECASE)),
    ("Perplexity", re.compile(r"\b(perplexity)\b", re.IGNORECASE)),
    ("Manus", re.compile(r"\b(manus)\b", re.IGNORECASE)),
    ("NVIDIA", re.compile(r"\b(nemotron|nvidia)\b", re.IGNORECASE)),
    ("Llama", re.compile(r"\b(llama|meta)\b", re.IGNORECASE)),
]

MODEL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Claude", re.compile(r"claude[\s\-_]*(sonnet|opus|haiku|fable|fabl)?[\s\-_]*(\d+(?:\.\d+)?)", re.IGNORECASE)),
    ("Claude", re.compile(r"\b(sonnet|opus|haiku|fable|fabl)[\s\-_]*(\d+(?:\.\d+)?)", re.IGNORECASE)),
    ("ChatGPT", re.compile(r"gpt[\s\-_]*(\d+(?:\.\d+)?)[\s\-_]*(astra|sol|terra|luna|oss)?", re.IGNORECASE)),
    ("ChatGPT", re.compile(r"gpt[\s\-_]*(astra|sol|terra|luna)", re.IGNORECASE)),
    ("Gemini", re.compile(r"gemini[\s\-_]*(\d+(?:\.\d+)?)[\s\-_]*(carbon|argon|pro|flash)?", re.IGNORECASE)),
    ("DeepSeek", re.compile(r"deep\s*seek[\s\-_]*(?:v)?(\d+(?:\.\d+)?)(b)?[\s\-_]*(flash)?", re.IGNORECASE)),
    ("GLM", re.compile(r"glm[\s\-_]*(\d+(?:\.\d+)?)[\s\-_]*(flash|max|air)?", re.IGNORECASE)),
    ("Grok", re.compile(r"grok[\s\-_]*(\d+(?:\.\d+)?)", re.IGNORECASE)),
    ("Kimi", re.compile(r"kimi[\s\-_]*k?[\s\-_]*(\d+(?:\.\d+)?)", re.IGNORECASE)),
    ("Qwen", re.compile(r"qwen[\s\-_]*(\d+(?:\.\d+)?)", re.IGNORECASE)),
    ("MiMo", re.compile(r"mimo[\s\-_]*v?(\d+(?:\.\d+)?)", re.IGNORECASE)),
    ("MiniMax", re.compile(r"minimax[\s\-_]*m?[\s\-_]*(\d+(?:\.\d+)?)", re.IGNORECASE)),
    ("Mistral", re.compile(r"mistral[\s\-_]*(medium|large|small)?[\s\-_]*(\d+(?:\.\d+)?)?", re.IGNORECASE)),
]


@dataclass(slots=True)
class JailbreakStats:
    imported: int = 0
    skipped: int = 0
    errors: int = 0
    details: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"импортировано {self.imported}, пропущено {self.skipped}, "
            f"ошибок {self.errors}"
        )


def _plain(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[*_`>#]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _fix_mojibake(value: str) -> str:
    """Repair filenames that arrived as UTF-8 bytes decoded as CP437."""
    if not value or not re.search(r"[╤╨╡║╫┐└┤├┬┴┼]", value):
        return value
    try:
        repaired = value.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value
    return repaired if repaired.strip() else value


def infer_family(haystack: str) -> str:
    for family, pattern in FAMILIES:
        if pattern.search(haystack):
            return family
    return "Другое"


def infer_model(haystack: str, family: str) -> str:
    # channel/file names write versions as "5-2" or "51"; normalize to "5.2"
    haystack = re.sub(r"(\d)-(\d)", r"\1.\2", haystack)
    for expected_family, pattern in MODEL_PATTERNS:
        if expected_family != family:
            continue
        match = pattern.search(haystack)
        if not match:
            continue
        groups = [group for group in match.groups() if group]
        if not groups:
            continue
        parts: list[str] = []
        canon_name = {"fabl": "Fable", "sonet": "Sonnet", "claud": "Claude"}
        for group in groups:
            value = str(group).strip()
            if not value:
                continue
            if value.isdigit() or re.fullmatch(r"\d+(?:\.\d+)?", value):
                if re.fullmatch(r"\d{4,}", value):
                    # "1017"/"20241022" are ids or dates, never model versions
                    continue
                if re.fullmatch(r"\d{2}", value):
                    # channel names drop the dot: glm51, kimik31 -> 5.1 / 3.1
                    value = f"{value[0]}.{value[1]}"
                parts.append(value)
            elif value.lower() == "b":
                if parts:
                    parts[-1] = parts[-1] + "B"
            else:
                parts.append(canon_name.get(value.lower(), value.capitalize()))
        if not parts:
            continue
        # Claude versions are always dotted beyond the "Claude 3" era; a bare
        # big integer ("Claude-7") is a channel label, not a model.
        numeric = [part for part in parts if re.fullmatch(r"\d+(?:\.\d+)?", part)]
        if family == "Claude" and any(
            "." not in part and int(part) >= 6 for part in numeric
        ):
            continue
        model = " ".join(dict.fromkeys(parts))
        if family == "ChatGPT" and not model.upper().startswith("GPT"):
            model = f"GPT-{model}" if re.match(r"^\d", model) else model
        elif family == "Claude" and not model.lower().startswith(("sonnet", "opus", "haiku", "fable")):
            model = f"Claude {model}"
        elif family not in {"ChatGPT", "Claude"} and not model.lower().startswith(family.lower()):
            model = f"{family} {model}"
        return model[:80]
    return "Не указана"


def derive_title(path: Path, body: str) -> str:
    stem = _fix_mojibake(path.stem)
    stem = re.sub(r"^\d+_", "", stem)
    stem = re.sub(r"[_]+", " ", stem).strip()
    stem = re.sub(r"\s*\(\d+\)\s*$", "", stem).strip()
    generic = re.fullmatch(
        r"(message|doc|file|prompt|jailbreak|text|jb)[\s_-]*\d*",
        stem,
        flags=re.IGNORECASE,
    )
    if len(stem) >= 5 and not generic and stem.lower() not in {
        "message", "agents", "usage", "jailbreak", "prompt"
    }:
        return stem[:90]
    heading = re.search(r"^#{1,3}\s+(.+)$", body, flags=re.MULTILINE)
    if heading:
        return heading.group(1).strip()[:90]
    first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
    if first_line:
        return first_line[:90]
    return "Jailbreak"


WATCH_ALIASES: dict[str, str] = {
    "фэйбл": "fable",
    "фейбл": "fable",
    "опус": "opus",
    "клод": "claude",
    "джемини": "gemini",
    "гемини": "gemini",
    "дипсик": "deepseek",
    "депсик": "deepseek",
    "гпт": "gpt",
    "чатгпт": "chatgpt",
    "квен": "qwen",
    "грок": "grok",
    "кими": "kimi",
    "глм": "glm",
    "соннет": "sonnet",
    "санет": "sonnet",
    "хайку": "haiku",
    "хайкушка": "haiku",
    "магма": "magnetic",
    "антрацит": "antigravity",
    "антигравити": "antigravity",
}

_TOKEN_RE = re.compile(r"[\w.]+", re.UNICODE)


def _canon_token(token: str) -> str:
    for source in sorted(WATCH_ALIASES, key=len, reverse=True):
        if token.startswith(source):
            return WATCH_ALIASES[source]
    return token


def watch_tokens(query: str) -> list[str]:
    """Normalize a watch query into canonical tokens (lower, aliases applied)."""
    return [
        _canon_token(token)
        for token in _TOKEN_RE.findall((query or "").lower())
        if len(token) >= 2
    ]


def watch_matches(query: str, item: dict[str, Any]) -> bool:
    """True when every token of the query appears in the item's model/title."""
    tokens = watch_tokens(query)
    if not tokens:
        return False
    haystack = " ".join(
        str(item.get(key) or "")
        for key in ("model", "family", "title", "display_title")
    ).lower()
    return all(token in haystack for token in tokens)


def _uid(source: str, body: str) -> str:
    digest = hashlib.sha1(body.encode("utf-8", "replace")).hexdigest()[:20]
    return f"jb:{source}:{digest}"


def _description(body: str) -> str:
    text = _plain(body)
    return text[:400]


def store_jailbreak(
    db: Database,
    *,
    title: str,
    body: str,
    family: str,
    model: str,
    source_type: str,
    source_ref: str = "",
    source_url: str = "",
    caption: str = "",
    moderation: str = "published",
    author: str = "",
) -> int | None:
    """Store one jailbreak. Returns its ID, or None when it is a duplicate."""
    body = body.strip()
    if len(body) < MIN_BODY_CHARS:
        return None
    body = body[:MAX_BODY_CHARS]
    family = re.sub(r"[^\w\s.+-]", "", family).strip()[:24] or "Другое"
    model = re.sub(r"[^\w\s.+-]", "", model).strip()[:24] or "Не указана"
    uid = _uid(source_type, body)
    tags = ", ".join(part for part in [family, model, source_type, "jailbreak"] if part)
    description = caption.strip() or _description(body)
    slug = normalize_slug(title)[:80]
    with db.connect() as conn:
        exists = conn.execute("SELECT 1 FROM prompts WHERE uid = ?", (uid,)).fetchone()
    if exists:
        return None
    prompt_id = db.upsert_prompt(
        uid=uid,
        slug=slug,
        title=title or "Jailbreak",
        description=description[:600],
        body=body,
        category="jailbreak",
        tags=tags,
        family=family,
        model=model,
        source_type=source_type,
        source_ref=source_ref,
        source_url=source_url,
        author=author,
        license="unknown",
        version="",
        content_hash=hashlib.sha256(body.encode("utf-8", "replace")).hexdigest(),
        moderation=moderation,
    )
    return int(prompt_id)


def submit_jailbreak(
    db: Database,
    user_id: int,
    username: str,
    body: str,
    filename: str = "jailbreak.txt",
    *,
    family: str | None = None,
    model: str | None = None,
    title: str | None = None,
) -> int | None:
    """Submit a user jailbreak for moderation. None means duplicate."""
    body = (body or "").strip()
    if len(body) < MIN_BODY_CHARS:
        raise ValueError(f"текст слишком короткий: нужно минимум {MIN_BODY_CHARS} символов")
    body = body[:MAX_BODY_CHARS]
    digest = hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()
    now_ts = int(time.time())
    with db.connect() as conn:
        duplicate = conn.execute(
            "SELECT 1 FROM prompts WHERE category = 'jailbreak' AND content_hash = ?",
            (digest,),
        ).fetchone()
        if duplicate:
            return None
        pending_user = int(
            conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE category = 'jailbreak' "
                "AND source_type = 'user_jb' AND source_ref = ? "
                "AND moderation = 'pending'",
                (str(user_id),),
            ).fetchone()[0]
        )
        if pending_user >= MAX_PENDING_JB_PER_USER:
            raise ValueError(
                f"у тебя уже {pending_user} джейлбрейков на модерации; "
                f"максимум {MAX_PENDING_JB_PER_USER}"
            )
        pending_total = int(
            conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE category = 'jailbreak' "
                "AND moderation = 'pending'"
            ).fetchone()[0]
        )
        if pending_total >= MAX_PENDING_JB_TOTAL:
            raise ValueError("очередь джейлбрейков переполнена, попробуй позже")
        daily = int(
            conn.execute(
                "SELECT COUNT(*) FROM prompts WHERE category = 'jailbreak' "
                "AND source_type = 'user_jb' AND source_ref = ? AND created_at >= ?",
                (str(user_id), now_ts - 86_400),
            ).fetchone()[0]
        )
        if daily >= MAX_DAILY_JB_SUBMISSIONS:
            raise ValueError(
                f"лимит {MAX_DAILY_JB_SUBMISSIONS} отправок джейлбрейков в сутки исчерпан"
            )
        last = conn.execute(
            "SELECT MAX(created_at) FROM prompts WHERE category = 'jailbreak' "
            "AND source_type = 'user_jb' AND source_ref = ?",
            (str(user_id),),
        ).fetchone()[0]
    if last and now_ts - int(last) < JB_SUBMIT_COOLDOWN_SECONDS:
        wait = JB_SUBMIT_COOLDOWN_SECONDS - (now_ts - int(last))
        raise ValueError(f"подожди ещё {wait} сек. перед следующей отправкой")
    haystack = f"{filename} {body[:2000]}"
    if family is None:
        family = infer_family(haystack)
    if model is None:
        model = infer_model(haystack, family)
    title = (title or "").strip() or derive_title(Path(filename), body)
    return store_jailbreak(
        db,
        title=title,
        body=body,
        family=family,
        model=model,
        source_type="user_jb",
        source_ref=str(user_id),
        moderation="pending",
        author=username or f"user:{user_id}",
    )


def import_jailbreak_file(
    db: Database,
    path: Path,
    *,
    source_type: str,
    source_ref: str = "",
    source_url: str = "",
    caption: str = "",
) -> bool:
    if path.is_symlink():
        return False
    try:
        if path.stat().st_size > MAX_SOURCE_BYTES:
            return False
        body = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    haystack = f"{path.name} {caption} {body[:2000]}"
    family = infer_family(haystack)
    model = infer_model(haystack, family)
    title = derive_title(path, body)
    return bool(
        store_jailbreak(
            db,
            title=title,
            body=body,
            family=family,
            model=model,
            source_type=source_type,
            source_ref=source_ref or str(path),
            source_url=source_url,
            caption=caption,
        )
    )


def import_jailbreaks_dir(
    db: Database,
    root: str | Path,
    *,
    source_type: str,
    source_ref: str = "",
    limit: int | None = None,
) -> JailbreakStats:
    root = Path(root)
    stats = JailbreakStats()
    captions: dict[str, str] = {}
    manifest = root / "_manifest.json"
    if manifest.is_file():
        try:
            for entry in json.loads(manifest.read_text(encoding="utf-8", errors="replace")):
                name = Path(str(entry.get("path") or entry.get("name") or "")).name
                if name and entry.get("caption"):
                    captions[name] = str(entry["caption"])
        except (OSError, ValueError, TypeError):
            captions = {}
    files = sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    )
    for index, path in enumerate(files):
        if limit is not None and index >= limit:
            break
        if path.suffix.lower() not in TEXT_EXTENSIONS or path.name.startswith("."):
            stats.skipped += 1
            continue
        try:
            stored = import_jailbreak_file(
                db,
                path,
                source_type=source_type,
                source_ref=source_ref or str(path),
                caption=captions.get(path.name, ""),
            )
        except Exception as exc:  # noqa: BLE001 - report per-file and keep going
            stats.errors += 1
            stats.details.append(f"{path.name}: {exc}")
            continue
        if stored:
            stats.imported += 1
        else:
            stats.skipped += 1
    db.record_import(source_type, source_ref or str(root), "ok", stats.imported, stats.skipped)
    return stats


def _pick(row: dict[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def import_jailbreak_table(
    db: Database,
    path: str | Path,
    *,
    source_type: str,
    source_ref: str = "",
    limit: int | None = None,
) -> JailbreakStats:
    """Import prompts from CSV/JSONL datasets with prompt/text/body columns."""
    path = Path(path)
    stats = JailbreakStats()
    text_keys = ("prompt", "text", "body", "content", "jailbreak", "instruction")
    family_keys = ("family", "model_family", "vendor", "company")
    model_keys = ("model", "model_name", "target")
    title_keys = ("title", "name", "id", "question")

    def handle(row: dict[str, Any], index: int) -> None:
        body = _pick(row, text_keys)
        if not body:
            stats.skipped += 1
            return
        family = _pick(row, family_keys)
        model = _pick(row, model_keys)
        haystack = f"{family} {model} {_pick(row, title_keys)} {body[:2000]}"
        family = family or infer_family(haystack)
        model = model or infer_model(haystack, family)
        title = _pick(row, title_keys) or f"Jailbreak {index + 1}"
        stored = store_jailbreak(
            db,
            title=title[:90],
            body=body,
            family=family,
            model=model,
            source_type=source_type,
            source_ref=f"{source_ref or path}:{index + 1}",
        )
        if stored:
            stats.imported += 1
        else:
            stats.skipped += 1

    try:
        if path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8", errors="replace", newline="") as handle_file:
                reader = csv.DictReader(handle_file)
                for index, row in enumerate(reader):
                    if limit is not None and index >= limit:
                        break
                    handle(dict(row), index)
        else:
            with path.open(encoding="utf-8", errors="replace") as handle_file:
                for index, line in enumerate(handle_file):
                    if limit is not None and index >= limit:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(row, str):
                        row = {"prompt": row}
                    if isinstance(row, dict):
                        handle(row, index)
                    else:
                        stats.skipped += 1
    except OSError as exc:
        stats.errors += 1
        stats.details.append(f"{path.name}: {exc}")
    db.record_import(source_type, source_ref or str(path), "ok", stats.imported, stats.skipped)
    return stats
