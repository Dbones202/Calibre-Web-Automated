# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for lightweight read-only /admin/db/stats and /admin/db/book/<id> endpoints."""

import ast
import hashlib
import json
import os
import sqlite3
import sys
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
        self.headers = dict(headers or {})


def _fake_jsonify(payload):
    return _FakeResponse(json.dumps(payload), status=200, mimetype="application/json")


def _load_query_api(calibre_dir, request_method="GET"):
    source = ADMIN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(ADMIN_PATH))
    wanted = {
        "_fingerprint_sqlite_row",
        "_is_sqlite_busy_error",
        "_query_metadata_db_stats",
        "_query_metadata_db_book",
        "_run_db_query_off_loop",
        "admin_metadata_db_stats",
        "admin_metadata_db_book",
    }
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in wanted:
            nodes.append(
                ast.FunctionDef(
                    name=n.name,
                    args=n.args,
                    body=n.body,
                    decorator_list=[],
                    returns=n.returns,
                    type_comment=n.type_comment,
                )
            )
    mod = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    ns = {
        "os": os,
        "sys": sys,
        "json": json,
        "config": SimpleNamespace(config_calibre_dir=str(calibre_dir)),
        "request": SimpleNamespace(method=request_method),
        "Response": _FakeResponse,
        "jsonify": _fake_jsonify,
        "abort": lambda code: (_ for _ in ()).throw(RuntimeError(f"abort({code})")),
        "log": SimpleNamespace(error=lambda *a, **k: None, warning=lambda *a, **k: None),
    }
    exec(compile(mod, str(ADMIN_PATH), "exec"), ns)
    return ns


def _seed_calibre_db(db_path: Path, wal_extra_row: bool = False):
    with closing(sqlite3.connect(db_path)) as con:
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA wal_autocheckpoint=0;")
        con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, path TEXT)")
        con.execute("CREATE TABLE data (id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT)")
        con.execute("CREATE TABLE comments (id INTEGER PRIMARY KEY, book INTEGER, text TEXT)")
        con.execute("CREATE TABLE conversion_options (id INTEGER PRIMARY KEY, book INTEGER, data BLOB)")
        con.execute("CREATE TABLE library_id (id INTEGER PRIMARY KEY, uuid TEXT)")
        con.execute("INSERT INTO library_id VALUES (1, '11111111-2222-3333-4444-555555555555')")
        con.execute("INSERT INTO books VALUES (10, 'Dune', 'Frank Herbert/Dune (10)')")
        con.execute("INSERT INTO data VALUES (1, 10, 'EPUB', 'Dune - Frank Herbert')")
        con.execute("INSERT INTO comments VALUES (1, 10, 'Spice must flow')")
        con.execute("INSERT INTO conversion_options VALUES (1, 10, ?)", (b"\x01\x02blob",))
        con.commit()
        if wal_extra_row:
            con.execute("INSERT INTO books VALUES (11, 'Dune Messiah', 'Frank Herbert/Dune Messiah (11)')")
            con.commit()


def test_query_routes_require_login_and_admin():
    source = ADMIN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(ADMIN_PATH))
    for fn_name, route_sub in (
        ("admin_metadata_db_stats", "/admin/db/stats"),
        ("admin_metadata_db_book", "/admin/db/book/<int(signed=True):book_id>"),
    ):
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
        decorators = [ast.unparse(d) for d in fn.decorator_list]
        assert any(route_sub in d for d in decorators)
        assert "user_login_required" in decorators
        assert "admin_required" in decorators


def test_stats_endpoint_reads_wal_committed_books_and_uuid(tmp_path):
    db_file = tmp_path / "metadata.db"
    _seed_calibre_db(db_file, wal_extra_row=True)

    ns = _load_query_api(tmp_path)
    resp = ns["admin_metadata_db_stats"]()
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    data = json.loads(resp.body)
    assert data == {
        "max_book_id": 11,
        "book_count": 2,
        "library_uuid": "11111111-2222-3333-4444-555555555555",
    }


def test_book_endpoint_returns_row_relations_formats_and_blob_fingerprints(tmp_path):
    db_file = tmp_path / "metadata.db"
    _seed_calibre_db(db_file)

    ns = _load_query_api(tmp_path)
    resp = ns["admin_metadata_db_book"](10)
    assert resp.status_code == 200
    data = json.loads(resp.body)
    assert data["exists"] is True
    assert data["book_id"] == 10
    assert data["row"] == {"id": 10, "title": "Dune", "path": "Frank Herbert/Dune (10)"}
    assert data["data_formats"] == [{"format": "EPUB", "name": "Dune - Frank Herbert"}]
    assert data["relations"]["comments"] == [{"id": 1, "book": 10, "text": "Spice must flow"}]
    assert data["relations"]["conversion_options"] == [
        {
            "id": 1,
            "book": 10,
            "data": {"blob_sha256": hashlib.sha256(b"\x01\x02blob").hexdigest(), "size": 6},
        }
    ]

    missing = ns["admin_metadata_db_book"](99999)
    assert missing.status_code == 404
    assert json.loads(missing.body) == {"exists": False, "book_id": 99999}


def test_query_endpoints_return_503_retry_after_on_sqlite_lock(tmp_path):
    db_file = tmp_path / "metadata.db"
    _seed_calibre_db(db_file)

    ns = _load_query_api(tmp_path)
    ns["_query_metadata_db_stats"] = lambda _p: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))
    ns["_query_metadata_db_book"] = lambda _p, _b: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))

    r1 = ns["admin_metadata_db_stats"]()
    r2 = ns["admin_metadata_db_book"](10)
    assert r1.status_code == 503 and r1.headers.get("Retry-After") == "1"
    assert r2.status_code == 503 and r2.headers.get("Retry-After") == "1"


def test_stats_empty_library_and_non_busy_operational_error_aborts_500(tmp_path):
    db_file = tmp_path / "metadata.db"
    with closing(sqlite3.connect(db_file)) as con:
        con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, path TEXT)")
        con.execute("CREATE TABLE data (id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT)")
        con.commit()

    ns = _load_query_api(tmp_path)
    resp = ns["admin_metadata_db_stats"]()
    assert resp.status_code == 200
    assert json.loads(resp.body) == {"max_book_id": None, "book_count": 0, "library_uuid": None}

    # Missing table literally named "locked" has SQLITE_ERROR (code 1), NOT SQLITE_BUSY/LOCKED
    locked_name_err = sqlite3.OperationalError("no such table: locked")
    locked_name_err.sqlite_errorcode = 1  # SQLITE_ERROR
    assert ns["_is_sqlite_busy_error"](locked_name_err) is False

    # Extended SQLITE_BUSY_SNAPSHOT (517 = 5 | (2 << 8)) must classify as busy
    ext_busy = sqlite3.OperationalError("database is locked")
    ext_busy.sqlite_errorcode = 517
    assert ns["_is_sqlite_busy_error"](ext_busy) is True

    # Negative book_id returns structured JSON 404
    r_neg = ns["admin_metadata_db_book"](-1)
    assert r_neg.status_code == 404
    assert json.loads(r_neg.body) == {"exists": False, "book_id": -1}

    # Missing table raises OperationalError that is NOT busy/locked -> must abort(500), not 503
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    with closing(sqlite3.connect(bad_dir / "metadata.db")) as con:
        con.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        con.commit()
    ns_bad = _load_query_api(bad_dir)
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_bad["admin_metadata_db_stats"]()
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_bad["admin_metadata_db_book"](10)


def test_head_book_checks_existence_and_returns_empty_body(tmp_path):
    db_file = tmp_path / "metadata.db"
    _seed_calibre_db(db_file)

    ns = _load_query_api(tmp_path, request_method="HEAD")
    r_ok = ns["admin_metadata_db_book"](10)
    assert r_ok.status_code == 200
    assert r_ok.body == b""
    assert r_ok.headers.get("Cache-Control") == "no-store"

    r_missing = ns["admin_metadata_db_book"](99999)
    assert r_missing.status_code == 404
    assert r_missing.body == b""

    r_zero = ns["admin_metadata_db_book"](0)
    assert r_zero.status_code == 404
    assert r_zero.body == b""
