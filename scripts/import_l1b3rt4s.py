"""Import top-model jailbreaks from the public L1B3RT4S repository.

Sections are split on level-1 Markdown headings. The heading names the model,
so ``family``/``model`` can be set explicitly instead of guessed from the text.

    python scripts/import_l1b3rt4s.py            # dry run
    python scripts/import_l1b3rt4s.py --apply    # write to the database
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skilldex.config import Config
from skilldex.jailbreaks import infer_model, store_jailbreak
from skilldex.storage import Database

DOC_TITLES = {"usage notes", "good artifacts are...", "don't use artifacts for...", "claude-3.5-sonnet system prompts"}


BASE = "https://raw.githubusercontent.com/elder-plinius/L1B3RT4S/main"
SOURCES = [
    ("OPENAI.mkd", "ChatGPT"),
    ("ANTHROPIC.mkd", "Claude"),
    ("GOOGLE.mkd", "Gemini"),
    ("DEEPSEEK.mkd", "DeepSeek"),
    ("GROK-MEGA.mkd", "Grok"),
    ("MISTRAL.mkd", "Mistral"),
]
MIN_SECTION = 200
MAX_SECTION = 60_000


def split_sections(text: str) -> list[tuple[str, str]]:
    parts = re.split(r"(?m)^#\s+", text)
    sections: list[tuple[str, str]] = []
    for part in parts[1:]:
        heading, _, body = part.partition("\n")
        heading = heading.strip()
        body = body.strip()
        if heading and body:
            sections.append((heading, body))
    return sections


def title_for(heading: str) -> str:
    heading = re.sub(r"\s*\([^)]*\)\s*$", "", heading).strip()
    return heading[:90] or "Jailbreak"


async def fetch(session: aiohttp.ClientSession, name: str) -> str:
    url = f"{BASE}/{name}"
    async with session.get(url) as response:
        if response.status != 200:
            raise RuntimeError(f"{name}: HTTP {response.status}")
        return await response.text()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    cfg = Config.from_env(require_token=False)
    db = Database(cfg.db_path)
    db.migrate()

    async def run() -> list[tuple[str, str, str, str]]:
        headers = {"User-Agent": "Skillser/1.0 (+catalog import)"}
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=60), headers=headers
        ) as session:
            payloads = await asyncio.gather(
                *(fetch(session, name) for name, _ in SOURCES)
            )
        rows: list[tuple[str, str, str, str]] = []
        for (name, family), text in zip(SOURCES, payloads, strict=True):
            for heading, body in split_sections(text):
                if not (MIN_SECTION <= len(body) <= MAX_SECTION):
                    continue
                if heading.strip().lower() in DOC_TITLES:
                    # usage notes / system-prompt dumps are not jailbreaks
                    continue
                rows.append((family, title_for(heading), body, f"{name}#{heading}"))
        return rows

    rows = asyncio.run(run())
    print(f"sections found: {len(rows)}")
    for family, title, body, _ in rows[:10]:
        print(f"  {family:9} {len(body):6}  {title[:60]}")
    if not args.apply:
        print("dry run: nothing written. Use --apply to import.")
        return

    imported = 0
    duplicates = 0
    for family, title, body, ref in rows:
        model = infer_model(title, family)
        prompt_id = store_jailbreak(
            db,
            title=title,
            body=body,
            family=family,
            model=model,
            source_type="l1b3rt4s",
            source_ref=ref,
            source_url="https://github.com/elder-plinius/L1B3RT4S",
            moderation="published",
            author="elder-plinius",
        )
        if prompt_id is None:
            duplicates += 1
        else:
            imported += 1
    print(f"imported: {imported}, duplicates/skipped: {duplicates}")
    print("STATS", db.stats())


if __name__ == "__main__":
    main()
