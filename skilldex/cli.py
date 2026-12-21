"""CLI entry point for initialization, imports, search and one-off AI questions."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import ai
from .config import Config, ConfigError
from .importers import (
    import_clawhub,
    import_github,
    import_local,
    sync_seed_prompts,
)
from .jailbreaks import import_jailbreak_table, import_jailbreaks_dir
from .storage import Database


def _db(cfg: Config) -> Database:
    db = Database(cfg.db_path)
    db.migrate()
    return db


def cmd_init(cfg: Config, _args: argparse.Namespace) -> int:
    db = _db(cfg)
    prompts = sync_seed_prompts(db, cfg)
    print(f"prompts: {prompts}")
    if cfg.local_skills_dir:
        stats = import_local(db, cfg)
        print(f"local: {stats.summary()}")
        for error in stats.errors[:10]:
            print(f"  ! {error}")
    print(json.dumps(db.stats(), ensure_ascii=False))
    return 0


def cmd_sync(cfg: Config, _args: argparse.Namespace) -> int:
    db = _db(cfg)
    print(f"prompts: {sync_seed_prompts(db, cfg)}")
    if not cfg.local_skills_dir:
        print("local: LOCAL_SKILLS_DIR is not configured")
        return 0
    stats = import_local(db, cfg)
    print(f"local: {stats.summary()}")
    for error in stats.errors[:10]:
        print(f"  ! {error}")
    return 0


def cmd_search(cfg: Config, args: argparse.Namespace) -> int:
    db = _db(cfg)
    skills = db.search_skills(args.query, limit=args.limit)
    prompts = db.search_prompts(args.query, limit=args.limit)
    if not skills and not prompts:
        print("nothing found")
        return 1
    if skills:
        print("SKILLS")
        for item in skills:
            print(f"  {item['id']:>4}  {item['name']}  [{item['category']}]  {item.get('description', '')[:100]}")
    if prompts:
        print("PROMPTS")
        for item in prompts:
            print(f"  {item['id']:>4}  {item['title']}  [{item['category']}]  {item.get('description', '')[:100]}")
    return 0


def cmd_stats(cfg: Config, _args: argparse.Namespace) -> int:
    db = _db(cfg)
    print(json.dumps(db.stats(), ensure_ascii=False, indent=2))
    return 0


def cmd_import_github(cfg: Config, args: argparse.Namespace) -> int:
    db = _db(cfg)
    stats = asyncio.run(import_github(db, cfg, args.url))
    print(stats.summary())
    for error in stats.errors[:20]:
        print(f"  ! {error}")
    return 0 if stats.imported else 1


def cmd_import_clawhub(cfg: Config, args: argparse.Namespace) -> int:
    db = _db(cfg)
    stats = asyncio.run(import_clawhub(db, cfg, args.query, limit=args.limit))
    print(stats.summary())
    for error in stats.errors[:20]:
        print(f"  ! {error}")
    return 0 if stats.imported else 1


def cmd_import_local(cfg: Config, args: argparse.Namespace) -> int:
    db = _db(cfg)
    stats = import_local(db, cfg, args.path)
    print(stats.summary())
    for error in stats.errors[:20]:
        print(f"  ! {error}")
    return 0 if stats.imported else 1


def cmd_import_jailbreaks(cfg: Config, args: argparse.Namespace) -> int:
    db = _db(cfg)
    path = Path(args.path)
    if args.source.strip().lower() == "seed":
        print("source 'seed' is reserved for prompts.json", file=sys.stderr)
        return 1
    if not path.exists():
        print(f"path not found: {path}", file=sys.stderr)
        return 1
    if path.is_dir():
        stats = import_jailbreaks_dir(
            db, path, source_type=args.source, limit=args.limit
        )
    else:
        stats = import_jailbreak_table(
            db, path, source_type=args.source, limit=args.limit
        )
    print(stats.summary())
    for detail in stats.details[:20]:
        print(f"  ! {detail}")
    return 0 if stats.imported else 1


def cmd_ask(cfg: Config, args: argparse.Namespace) -> int:
    db = _db(cfg)
    result = asyncio.run(ai.answer(db, cfg, 0, args.query))
    print(result.text)
    if result.skills:
        print("\nskills:", ", ".join(f"{item['id']}:{item['name']}" for item in result.skills))
    if result.prompts:
        print("prompts:", ", ".join(f"{item['id']}:{item['title']}" for item in result.prompts))
    return 0 if result.used_ai else 2


def cmd_export(cfg: Config, args: argparse.Namespace) -> int:
    db = _db(cfg)
    Path(args.path).write_text(db.export_json(), encoding="utf-8")
    print(f"exported to {args.path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="skilldex", description="Skillser catalog CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="seed prompts and import local skills").set_defaults(func=cmd_init)
    sub.add_parser("sync", help="re-sync prompts and local skills").set_defaults(func=cmd_sync)
    sub.add_parser("stats", help="show catalog stats").set_defaults(func=cmd_stats)
    sub.add_parser("search", help="search skills and prompts").set_defaults(func=cmd_search)
    parser_search = sub.choices["search"]
    parser_search.add_argument("query")
    parser_search.add_argument("--limit", type=int, default=5)

    github = sub.add_parser("import-github", help="import SKILL.md from a GitHub repo")
    github.add_argument("url")
    github.set_defaults(func=cmd_import_github)

    clawhub = sub.add_parser("import-clawhub", help="import skills from ClawHub")
    clawhub.add_argument("query")
    clawhub.add_argument("--limit", type=int, default=5)
    clawhub.set_defaults(func=cmd_import_clawhub)

    local = sub.add_parser("import-local", help="import a local skills folder")
    local.add_argument("path")
    local.set_defaults(func=cmd_import_local)

    jb = sub.add_parser("import-jailbreaks", help="one-shot import of jailbreak prompts")
    jb.add_argument("path", help="file (.txt/.md/.csv/.jsonl) or folder")
    jb.add_argument("--source", default="jailbreaks")
    jb.add_argument("--limit", type=int, default=None)
    jb.set_defaults(func=cmd_import_jailbreaks)

    ask = sub.add_parser("ask", help="ask the RAG assistant")
    ask.add_argument("query")
    ask.set_defaults(func=cmd_ask)

    export = sub.add_parser("export", help="export catalog to JSON")
    export.add_argument("path")
    export.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cfg = Config.from_env(require_token=False)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    try:
        return int(args.func(cfg, args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI prints a concise error and exits
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
