# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for the admin-only WAL-safe metadata.db snapshot helper and route."""

import ast
import os
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
ADMIN_PATH = REPO_ROOT / "cps" / "admin.py"


class _FakeResponse:
    def __init__(self, body, status=200, mimetype=None, headers=None):
        self.body = body
        self.status_code = status
        self.mimetype = mimetype
        self.headers = headers or {}
        self._on_close = []

    def call_on_close(self, fn):
        self._on_close.append(fn)
        return fn

    def close(self):
        for fn in list(self._on_close):
            fn()


def _load_snapshot_symbols(calibre_dir, request_method="GET"):
    source = ADMIN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(ADMIN_PATH))
    wanted_fns = {"_create_metadata_db_snapshot", "_run_snapshot_in_worker", "download_metadata_db_snapshot"}
    wanted_assigns = {"_SNAPSHOT_SEMAPHORE", "_SNAPSHOT_TIMEOUT_SECONDS"}
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id in wanted_assigns:
                    nodes.append(n)
        elif isinstance(n, ast.FunctionDef) and n.name in wanted_fns:
            # Strip Flask route/auth decorators for standalone execution
            cloned = ast.FunctionDef(
                name=n.name,
                args=n.args,
                body=n.body,
                decorator_list=[],
                returns=n.returns,
                type_comment=n.type_comment,
            )
            nodes.append(cloned)
    mod = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    aborted = []

    def _abort(code):
        aborted.append(code)
        raise RuntimeError(f"abort({code})")

    ns = {
        "os": os,
        "sys": sys,
        "time": time,
        "tempfile": tempfile,
        "threading": threading,
        "config": SimpleNamespace(config_calibre_dir=str(calibre_dir)),
        "request": SimpleNamespace(method=request_method),
        "Response": _FakeResponse,
        "abort": _abort,
        "log": SimpleNamespace(error=lambda *a, **k: None, warning=lambda *a, **k: None),
    }
    exec(compile(mod, str(ADMIN_PATH), "exec"), ns)
    return ns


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
    ns = _load_snapshot_symbols(tmp_path)
    create_snapshot = ns["_create_metadata_db_snapshot"]
    src_db = tmp_path / "metadata.db"
    dst_db = tmp_path / "snapshot.db"

    with closing(sqlite3.connect(src_db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL;")
        writer.execute("PRAGMA wal_autocheckpoint=0;")
        writer.execute("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT)")
        writer.execute("INSERT INTO books (id, title) VALUES (1, 'Initial Book')")
        writer.commit()
        writer.execute("INSERT INTO books (id, title) VALUES (2, 'Fresh WAL Book')")
        writer.commit()

        create_snapshot(str(src_db), str(dst_db))

    with closing(sqlite3.connect(dst_db)) as reader:
        assert reader.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        rows = reader.execute("SELECT id, title FROM books ORDER BY id").fetchall()
        assert rows == [(1, "Initial Book"), (2, "Fresh WAL Book")]


def test_head_request_creates_no_backup_and_leaks_no_temp_files(tmp_path, monkeypatch):
    src_db = tmp_path / "metadata.db"
    with closing(sqlite3.connect(src_db)) as con:
        con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY)")
        con.commit()

    ns = _load_snapshot_symbols(tmp_path, request_method="HEAD")
    called = []
    ns["_run_snapshot_in_worker"] = lambda *a, **k: called.append(a)

    resp = ns["download_metadata_db_snapshot"]()
    assert resp.status_code == 200
    assert resp.body == b""
    assert called == []


def test_unconsumed_get_response_cleans_up_temp_file_via_call_on_close(tmp_path, monkeypatch):
    src_db = tmp_path / "metadata.db"
    with closing(sqlite3.connect(src_db)) as con:
        con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY)")
        con.commit()

    tmp_dir = tmp_path / "snap_tmp"
    tmp_dir.mkdir()
    real_mkstemp = tempfile.mkstemp
    created_paths = []

    def tracking_mkstemp(*args, **kwargs):
        kwargs["dir"] = str(tmp_dir)
        fd, p = real_mkstemp(*args, **kwargs)
        created_paths.append(Path(p))
        return fd, p

    ns = _load_snapshot_symbols(tmp_path, request_method="GET")
    monkeypatch.setattr(tempfile, "mkstemp", tracking_mkstemp)

    resp = ns["download_metadata_db_snapshot"]()
    assert resp.status_code == 200
    assert len(created_paths) == 1
    assert created_paths[0].exists()

    # Close response WITHOUT iterating the generator (simulates aborted client / HEAD)
    resp.close()
    assert not created_paths[0].exists()


def test_concurrent_snapshot_returns_503_retry_after(tmp_path):
    src_db = tmp_path / "metadata.db"
    with closing(sqlite3.connect(src_db)) as con:
        con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY)")
        con.commit()

    ns = _load_snapshot_symbols(tmp_path, request_method="GET")
    assert ns["_SNAPSHOT_SEMAPHORE"].acquire(blocking=False)
    try:
        resp = ns["download_metadata_db_snapshot"]()
        assert resp.status_code == 503
        assert resp.headers.get("Retry-After") == "2"
    finally:
        ns["_SNAPSHOT_SEMAPHORE"].release()


def test_mkstemp_failure_releases_semaphore_for_subsequent_requests(tmp_path, monkeypatch):
    src_db = tmp_path / "metadata.db"
    with closing(sqlite3.connect(src_db)) as con:
        con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY)")
        con.commit()

    ns = _load_snapshot_symbols(tmp_path, request_method="GET")
    real_mkstemp = tempfile.mkstemp
    call_count = {"n": 0}

    def flaky_mkstemp(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise OSError("No space left on device")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", flaky_mkstemp)

    # First call fails during temp-file allocation -> aborts with 500, MUST release semaphore
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns["download_metadata_db_snapshot"]()

    # Second call must succeed with 200 (not permanently stuck at 503!)
    resp = ns["download_metadata_db_snapshot"]()
    assert resp.status_code == 200
    resp.close()
