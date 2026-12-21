from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from skilldex.config import PROJECT_ROOT, Config
from skilldex.storage import Database


@pytest.fixture()
def cfg(tmp_path: Path) -> Config:
    cfg = Config.from_env(require_token=False)
    cfg.data_dir = tmp_path / "data"
    cfg.db_path = cfg.data_dir / "test.db"
    cfg.library_dir = cfg.data_dir / "library"
    cfg.tmp_dir = cfg.data_dir / "tmp"
    cfg.prompts_seed_path = PROJECT_ROOT / "data" / "prompts.json"
    cfg.premium_emoji_path = PROJECT_ROOT / "data" / "premium_emoji.json"
    cfg.local_skills_dir = None
    cfg.auto_import_local = False
    cfg.import_roots = (tmp_path, PROJECT_ROOT)
    cfg.inception_api_key = ""
    cfg.admin_ids = frozenset()
    cfg.promo_block = ""
    cfg.ensure_dirs()
    return cfg


@pytest.fixture()
def db(cfg: Config) -> Database:
    database = Database(cfg.db_path)
    database.migrate()
    return database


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
