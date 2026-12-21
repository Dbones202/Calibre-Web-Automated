# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the admin-only WAL-safe metadata.db snapshot helper and route decorators."""

import ast
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
ADMIN_PATH = REPO_ROOT / "cps" / "admin.py"


def _load_snapshot_helper():
    source = ADMIN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(ADMIN_PATH))
    fn = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_create_metadata_db_snapshot"
    )
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(ADMIN_PATH), "exec"), ns)
    return ns["_create_metadata_db_snapshot"]


def test_snapshot_route_requires_login_and_admin():
    source = ADMIN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(ADMIN_PATH))
    route_fn = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "download_metadata_db_snapshot"
    )
    decorators = [ast.unparse(d) for d in route_fn.decorator_list]
    assert any("/admin/db/snapshot" in d for d in decorators)
    assert "user_login_required" in decorators
    assert "admin_required" in decorators


def test_snapshot_captures_uncheckpointed_wal_writes(tmp_path):
    create_snapshot = _load_snapshot_helper()
    src_db = tmp_path / "metadata.db"
    dst_db = tmp_path / "snapshot.db"

    # Keep a writer connection open in WAL mode with autocheckpoint disabled so the
    # newest row sits exclusively in metadata.db-wal (not yet flushed to main DB file).
    with closing(sqlite3.connect(src_db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL;")
        writer.execute("PRAGMA wal_autocheckpoint=0;")
        writer.execute("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT)")
        writer.execute("INSERT INTO books (id, title) VALUES (1, 'Initial Book')")
        writer.commit()

        # Second write lives in -wal while writer stays open
        writer.execute("INSERT INTO books (id, title) VALUES (2, 'Fresh WAL Book')")
        writer.commit()

        create_snapshot(str(src_db), str(dst_db))

    with closing(sqlite3.connect(dst_db)) as reader:
        assert reader.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        rows = reader.execute("SELECT id, title FROM books ORDER BY id").fetchall()
        assert rows == [(1, "Initial Book"), (2, "Fresh WAL Book")]
