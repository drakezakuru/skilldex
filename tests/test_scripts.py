from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from skilldex.config import PROJECT_ROOT
from skilldex.storage import Database


def run_export(db: Path, out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "scripts/export_hilrag_corpus.py",
            "--db",
            str(db),
            "--out",
            str(out),
        ],
        cwd=PROJECT_ROOT,
        env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_export_refuses_missing_database(tmp_path):
    db = tmp_path / "missing.db"
    out = tmp_path / "corpus"
    result = run_export(db, out)
    assert result.returncode != 0
    assert not db.exists()
    assert not out.exists()


def test_export_refuses_empty_database(tmp_path):
    db = tmp_path / "empty.db"
    Database(db).migrate()
    out = tmp_path / "corpus"
    result = run_export(db, out)
    assert result.returncode != 0
    assert "no published items" in (result.stdout + result.stderr)
    assert not out.exists()
