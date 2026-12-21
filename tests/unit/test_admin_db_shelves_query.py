# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for read-only /admin/db/shelves, /admin/db/shelf/<id>/books, and /admin/db/query."""

import ast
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


class _FakeArgs:
    def __init__(self, items=None):
        self._items = {}
        for k, v in (items or {}).items():
            if isinstance(v, (list, tuple)):
                self._items[k] = [str(x) for x in v]
            else:
                self._items[k] = [str(v)]

    def get(self, key, default=None):
        vals = self._items.get(key)
        return vals[0] if vals else default

    def getlist(self, key):
        return list(self._items.get(key, []))


def _fake_jsonify(payload):
    return _FakeResponse(json.dumps(payload), status=200, mimetype="application/json")


def _load_api(calibre_dir, app_db_path, user_id=1, request_method="GET", args=None):
    source = ADMIN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(ADMIN_PATH))
    wanted = {
        "_is_sqlite_busy_error",
        "_run_db_query_off_loop",
        "_parse_truthy_param",
        "_parse_tri_bool_param",
        "_parse_bounded_int",
        "_parse_list_params",
        "_json_response",
        "_query_app_db_shelves",
        "_query_app_db_shelf_books",
        "_resolve_custom_column_map",
        "_hydrate_compact_books",
        "_query_metadata_db_shelf_books",
        "_query_metadata_db_hydrate_books",
        "_query_metadata_db_filter",
        "admin_metadata_db_shelves",
        "admin_metadata_db_shelf_books",
        "admin_metadata_db_query",
    }
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "_SQLITE_MAX_INT" for t in n.targets
        ):
            nodes.append(n)
        elif isinstance(n, ast.FunctionDef) and n.name in wanted:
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
        "ub": SimpleNamespace(app_DB_path=str(app_db_path) if app_db_path is not None else None),
        "current_user": SimpleNamespace(id=user_id),
        "request": SimpleNamespace(method=request_method, args=_FakeArgs(args)),
        "Response": _FakeResponse,
        "jsonify": _fake_jsonify,
        "abort": lambda code: (_ for _ in ()).throw(RuntimeError(f"abort({code})")),
        "log": SimpleNamespace(error=lambda *a, **k: None, warning=lambda *a, **k: None),
    }
    exec(compile(mod, str(ADMIN_PATH), "exec"), ns)
    return ns


def _seed_app_db(db_path: Path):
    with closing(sqlite3.connect(db_path)) as con:
        con.execute("CREATE TABLE shelf (id INTEGER PRIMARY KEY, name TEXT, is_public INTEGER, user_id INTEGER)")
        con.execute(
            'CREATE TABLE book_shelf_link (id INTEGER PRIMARY KEY, book_id INTEGER, "order" INTEGER, shelf INTEGER)'
        )
        # User 1 public shelf, User 1 private shelf, User 2 private shelf
        con.execute("INSERT INTO shelf VALUES (1, 'Public Sci-Fi', 1, 2)")
        con.execute("INSERT INTO shelf VALUES (2, 'My Private', 0, 1)")
        con.execute("INSERT INTO shelf VALUES (3, 'Other Private', 0, 2)")
        con.execute("INSERT INTO shelf VALUES (4, 'Empty Public', 1, 1)")
        # Book order on shelf 1: book 20 before book 10
        con.execute("INSERT INTO book_shelf_link VALUES (1, 20, 1, 1)")
        con.execute("INSERT INTO book_shelf_link VALUES (2, 10, 2, 1)")
        con.execute("INSERT INTO book_shelf_link VALUES (3, 30, 1, 2)")
        con.execute("INSERT INTO book_shelf_link VALUES (4, 40, 1, 3)")
        con.commit()


def _seed_metadata_db(db_path: Path):
    with closing(sqlite3.connect(db_path)) as con:
        con.execute(
            "CREATE TABLE books ("
            "id INTEGER PRIMARY KEY, title TEXT, series_index REAL, has_cover INTEGER, "
            "timestamp TEXT, pubdate TEXT, path TEXT)"
        )
        con.execute("CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT)")
        con.execute("CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INTEGER, author INTEGER)")
        con.execute("CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT)")
        con.execute("CREATE TABLE books_series_link (id INTEGER PRIMARY KEY, book INTEGER, series INTEGER)")
        con.execute("CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT)")
        con.execute("CREATE TABLE books_tags_link (id INTEGER PRIMARY KEY, book INTEGER, tag INTEGER)")
        con.execute("CREATE TABLE data (id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT)")
        con.execute("CREATE TABLE comments (id INTEGER PRIMARY KEY, book INTEGER, text TEXT)")
        con.execute("CREATE TABLE identifiers (id INTEGER PRIMARY KEY, book INTEGER, type TEXT, val TEXT)")
        # Deliberately non-sequential custom column IDs to verify dynamic resolution by label
        con.execute("CREATE TABLE custom_columns (id INTEGER PRIMARY KEY, label TEXT, datatype TEXT)")
        con.execute("INSERT INTO custom_columns VALUES (11, 'sorted', 'bool')")
        con.execute("INSERT INTO custom_columns VALUES (12, 'cleaned', 'bool')")
        con.execute("INSERT INTO custom_columns VALUES (13, 'shelf', 'text')")
        con.execute("CREATE TABLE custom_column_11 (id INTEGER PRIMARY KEY, book INTEGER, value INTEGER)")
        con.execute("CREATE TABLE custom_column_12 (id INTEGER PRIMARY KEY, book INTEGER, value INTEGER)")
        con.execute("CREATE TABLE custom_column_13 (id INTEGER PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE books_custom_column_13_link (id INTEGER PRIMARY KEY, book INTEGER, value INTEGER)")

        # Books
        con.execute(
            "INSERT INTO books VALUES (10, 'Dune', 1.0, 1, '2026-01-01 00:00:00', '1965-08-01', 'Herbert/Dune (10)')"
        )
        con.execute(
            "INSERT INTO books VALUES (20, '100% Wild_Story', 2.0, 0, '2026-02-01 00:00:00', '2020-01-01', 'Doe/Wild (20)')"
        )
        con.execute(
            "INSERT INTO books VALUES (30, 'Fanfic Chronicles', 1.0, 1, '2026-03-01 00:00:00', '2024-05-01', 'A/Fanfic (30)')"
        )
        con.execute(
            "INSERT INTO books VALUES (40, 'Alpha Comic', NULL, NULL, '2025-12-01 00:00:00', '2018-03-01', 'B/Comic (40)')"
        )

        # Authors
        con.execute("INSERT INTO authors VALUES (1, 'Frank Herbert')")
        con.execute("INSERT INTO authors VALUES (2, 'Jane Doe')")
        con.execute("INSERT INTO authors VALUES (3, 'Alex Writer')")
        con.execute("INSERT INTO books_authors_link VALUES (1, 10, 1)")
        con.execute("INSERT INTO books_authors_link VALUES (2, 20, 2)")
        con.execute("INSERT INTO books_authors_link VALUES (3, 30, 3)")
        con.execute("INSERT INTO books_authors_link VALUES (4, 40, 2)")

        # Series
        con.execute("INSERT INTO series VALUES (1, 'Dune Saga')")
        con.execute("INSERT INTO books_series_link VALUES (1, 10, 1)")

        # Tags
        con.execute("INSERT INTO tags VALUES (1, 'Sci-Fi')")
        con.execute("INSERT INTO tags VALUES (2, 'Custom Cover')")
        con.execute("INSERT INTO tags VALUES (3, 'Fanfiction')")
        con.execute("INSERT INTO tags VALUES (4, 'Complete')")
        con.execute("INSERT INTO books_tags_link VALUES (1, 10, 1)")
        con.execute("INSERT INTO books_tags_link VALUES (2, 20, 1)")
        con.execute("INSERT INTO books_tags_link VALUES (3, 20, 2)")
        con.execute("INSERT INTO books_tags_link VALUES (4, 30, 3)")
        con.execute("INSERT INTO books_tags_link VALUES (5, 30, 4)")

        # Formats
        con.execute("INSERT INTO data VALUES (1, 10, 'EPUB', 'dune')")
        con.execute("INSERT INTO data VALUES (2, 20, 'MOBI', 'wild')")
        con.execute("INSERT INTO data VALUES (3, 30, 'EPUB', 'fanfic')")
        con.execute("INSERT INTO data VALUES (4, 40, 'CBZ', 'comic')")

        # Comments
        con.execute("INSERT INTO comments VALUES (1, 10, 'Spice must flow')")
        con.execute("INSERT INTO comments VALUES (2, 20, '   ')")
        con.execute("INSERT INTO comments VALUES (3, 30, 'Great fic')")

        # Identifiers
        con.execute("INSERT INTO identifiers VALUES (1, 30, 'url', 'https://archiveofourown.org/works/123')")
        con.execute("INSERT INTO identifiers VALUES (2, 10, 'isbn', '9780441172719')")

        # Custom column values
        # sorted: 10=True, 20=False, 30=unset, 40=True
        con.execute("INSERT INTO custom_column_11 VALUES (1, 10, 1)")
        con.execute("INSERT INTO custom_column_11 VALUES (2, 20, 0)")
        con.execute("INSERT INTO custom_column_11 VALUES (3, 40, 1)")
        # cleaned: 10=True, 30=False
        con.execute("INSERT INTO custom_column_12 VALUES (1, 10, 1)")
        con.execute("INSERT INTO custom_column_12 VALUES (2, 30, 0)")
        # shelf: 10='Fiction', 30='Fanfic', 40='Comics (Adult)'
        con.execute("INSERT INTO custom_column_13 VALUES (1, 'Fiction')")
        con.execute("INSERT INTO custom_column_13 VALUES (2, 'Fanfic')")
        con.execute("INSERT INTO custom_column_13 VALUES (3, 'Comics (Adult)')")
        con.execute("INSERT INTO books_custom_column_13_link VALUES (1, 10, 1)")
        con.execute("INSERT INTO books_custom_column_13_link VALUES (2, 30, 2)")
        con.execute("INSERT INTO books_custom_column_13_link VALUES (3, 40, 3)")
        con.commit()


def test_routes_require_login_and_admin():
    source = ADMIN_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(ADMIN_PATH))
    for fn_name, route_sub in (
        ("admin_metadata_db_shelves", "/admin/db/shelves"),
        ("admin_metadata_db_shelf_books", "/admin/db/shelf/<int(signed=True):shelf_id>/books"),
        ("admin_metadata_db_query", "/admin/db/query"),
    ):
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
        decorators = [ast.unparse(d) for d in fn.decorator_list]
        assert any(route_sub in d for d in decorators)
        assert "user_login_required" in decorators
        assert "admin_required" in decorators


def test_list_shelves_ownership_and_all_users(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    ns = _load_api(tmp_path, app_db, user_id=1)
    resp = ns["admin_metadata_db_shelves"]()
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    shelves = json.loads(resp.body)["shelves"]
    assert [s["id"] for s in shelves] == [4, 1, 2]
    assert shelves[0]["is_public"] is True and shelves[0]["owned_by_me"] is True and shelves[0]["book_count"] == 0
    assert shelves[1]["is_public"] is True and shelves[1]["owned_by_me"] is False and shelves[1]["book_count"] == 2
    assert shelves[2]["is_public"] is False and shelves[2]["owned_by_me"] is True and shelves[2]["book_count"] == 1

    ns_all = _load_api(tmp_path, app_db, user_id=1, args={"all_users": "1"})
    all_shelves = json.loads(ns_all["admin_metadata_db_shelves"]().body)["shelves"]
    assert [s["id"] for s in all_shelves] == [4, 1, 2, 3]


def test_shelf_books_ownership_pagination_and_hydration(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    ns = _load_api(tmp_path, app_db, user_id=1)
    resp = ns["admin_metadata_db_shelf_books"](1)
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    data = json.loads(resp.body)
    assert data["exists"] is True
    assert data["total"] == 2
    assert data["limit"] == 200
    assert data["offset"] == 0
    assert [b["id"] for b in data["books"]] == [20, 10]
    dune = data["books"][1]
    assert dune["title"] == "Dune"
    assert dune["authors"] == ["Frank Herbert"]
    assert dune["series"] == "Dune Saga"
    assert dune["tags"] == ["Sci-Fi"]
    assert dune["formats"] == ["EPUB"]
    assert dune["has_cover"] is True
    assert dune["custom_columns"] == {"sorted": True, "cleaned": True, "shelf": "Fiction"}
    assert dune["identifiers"] == [{"type": "isbn", "val": "9780441172719"}]

    # Pagination
    ns_page = _load_api(tmp_path, app_db, user_id=1, args={"limit": "1", "offset": "1"})
    page_data = json.loads(ns_page["admin_metadata_db_shelf_books"](1).body)
    assert page_data["total"] == 2
    assert [b["id"] for b in page_data["books"]] == [10]

    # Private shelf owned by user 2 is hidden (404) without all_users
    r_other = ns["admin_metadata_db_shelf_books"](3)
    assert r_other.status_code == 404
    assert json.loads(r_other.body) == {"exists": False, "shelf_id": 3}

    # Visible with all_users=true
    ns_all = _load_api(tmp_path, app_db, user_id=1, args={"all_users": "true"})
    r_other_all = ns_all["admin_metadata_db_shelf_books"](3)
    assert r_other_all.status_code == 200
    assert [b["id"] for b in json.loads(r_other_all.body)["books"]] == [40]

    # Negative / zero / missing
    for bad_id in (-5, 0, 9999):
        r_bad = ns["admin_metadata_db_shelf_books"](bad_id)
        assert r_bad.status_code == 404
        assert json.loads(r_bad.body) == {"exists": False, "shelf_id": bad_id}


def test_query_filters_and_like_escaping(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    def _query(**kwargs):
        ns = _load_api(tmp_path, app_db, user_id=1, args=kwargs)
        resp = ns["admin_metadata_db_query"]()
        assert resp.status_code == 200
        assert resp.headers.get("Cache-Control") == "no-store"
        return json.loads(resp.body)

    # Default order: timestamp_desc
    all_res = _query()
    assert all_res["total"] == 4
    assert [b["id"] for b in all_res["books"]] == [30, 20, 10, 40]

    # shelf_id filter + ownership
    assert [b["id"] for b in _query(shelf_id=1)["books"]] == [20, 10]
    ns_other = _load_api(tmp_path, app_db, user_id=1, args={"shelf_id": "3"})
    assert ns_other["admin_metadata_db_query"]().status_code == 404

    # Custom column shelf filter
    comics = _query(shelf="Comics (Adult)")
    assert [b["id"] for b in comics["books"]] == [40]

    # Tri-state sorted & cleaned
    assert [b["id"] for b in _query(sorted="true", order="id_asc")["books"]] == [10, 40]
    assert [b["id"] for b in _query(sorted="false")["books"]] == [20]
    assert [b["id"] for b in _query(sorted="null")["books"]] == [30]
    assert [b["id"] for b in _query(cleaned="true")["books"]] == [10]
    assert [b["id"] for b in _query(cleaned="false")["books"]] == [30]
    assert [b["id"] for b in _query(cleaned="null", order="id_asc")["books"]] == [20, 40]

    # Tag AND + exclude_tag
    assert [b["id"] for b in _query(tag=["fanfiction", "complete"])["books"]] == [30]
    assert [b["id"] for b in _query(tag="sci-fi", exclude_tag="custom cover")["books"]] == [10]

    # Format filter (repeatable/comma-separated, case-insensitive)
    assert [b["id"] for b in _query(format="epub,cbz", order="id_asc")["books"]] == [10, 30, 40]

    # Search with LIKE metacharacters (% and _)
    assert [b["id"] for b in _query(search="100% Wild_")["books"]] == [20]
    assert [b["id"] for b in _query(search="herbert")["books"]] == [10]

    # Identifiers included in query results
    fic = _query(tag="fanfiction")["books"][0]
    assert fic["identifiers"] == [{"type": "url", "val": "https://archiveofourown.org/works/123"}]

    # missing_cover / missing_description
    assert [b["id"] for b in _query(missing_cover="true", order="id_asc")["books"]] == [20, 40]
    assert [b["id"] for b in _query(missing_description="1", order="id_asc")["books"]] == [20, 40]

    # Orders
    assert [b["id"] for b in _query(order="id_desc")["books"]] == [40, 30, 20, 10]
    assert [b["id"] for b in _query(order="title_asc")["books"]] == [20, 40, 10, 30]


def test_head_requests_and_validation_errors(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    ns_head = _load_api(tmp_path, app_db, user_id=1, request_method="HEAD")
    r1 = ns_head["admin_metadata_db_shelves"]()
    assert r1.status_code == 200 and r1.body == b""
    r2 = ns_head["admin_metadata_db_shelf_books"](1)
    assert r2.status_code == 200 and r2.body == b""
    r3 = ns_head["admin_metadata_db_shelf_books"](3)
    assert r3.status_code == 404 and r3.body == b""
    r4 = ns_head["admin_metadata_db_query"]()
    assert r4.status_code == 200 and r4.body == b""

    for bad_args in (
        {"limit": "abc"},
        {"limit": "0"},
        {"limit": "-5"},
        {"offset": "-1"},
        {"order": "bogus"},
        {"sorted": "maybe"},
        {"cleaned": "yes"},
        {"shelf_id": "xyz"},
    ):
        ns_bad = _load_api(tmp_path, app_db, user_id=1, args=bad_args)
        resp = ns_bad["admin_metadata_db_query"]()
        assert resp.status_code == 400
        assert "error" in json.loads(resp.body)


def test_busy_503_vs_schema_error_500(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    ns = _load_api(tmp_path, app_db, user_id=1)
    busy = sqlite3.OperationalError("database is locked")
    busy.sqlite_errorcode = 5
    ns["_query_app_db_shelves"] = lambda *a: (_ for _ in ()).throw(busy)
    ns["_query_app_db_shelf_books"] = lambda *a: (_ for _ in ()).throw(busy)
    ns["_query_metadata_db_filter"] = lambda *a: (_ for _ in ()).throw(busy)

    for resp in (
        ns["admin_metadata_db_shelves"](),
        ns["admin_metadata_db_shelf_books"](1),
        ns["admin_metadata_db_query"](),
    ):
        assert resp.status_code == 503
        assert resp.headers.get("Retry-After") == "1"

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    bad_app = bad_dir / "app.db"
    bad_meta = bad_dir / "metadata.db"
    for p in (bad_app, bad_meta):
        with closing(sqlite3.connect(p)) as con:
            con.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
            con.commit()

    ns_bad = _load_api(bad_dir, bad_app, user_id=1)
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_bad["admin_metadata_db_shelves"]()
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_bad["admin_metadata_db_query"]()


def test_shelf_books_filters_stale_ids_before_total_and_paging(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    with closing(sqlite3.connect(meta_db)) as con:
        con.executemany(
            "INSERT INTO books VALUES (?, ?, 1.0, 0, '2026-01-01 00:00:00', '2026-01-01', ?)",
            [(1000 + i, f"Book {i}", f"Author/Book {i} ({1000 + i})") for i in range(1201)],
        )
        con.commit()

    with closing(sqlite3.connect(app_db)) as con:
        con.execute("INSERT INTO shelf VALUES (50, 'Large With Stale', 1, 1)")
        # Position 0 is a stale/deleted book ID (999999), followed by 1201 live books in reverse order
        rows = [(100, 999999, 0, 50)]
        rows.extend((101 + i, 2200 - i, i + 1, 50) for i in range(1201))
        con.executemany("INSERT INTO book_shelf_link VALUES (?, ?, ?, ?)", rows)
        con.commit()

    ns = _load_api(tmp_path, app_db, user_id=1, args={"limit": "1", "offset": "0"})
    resp = ns["admin_metadata_db_shelf_books"](50)
    assert resp.status_code == 200
    data = json.loads(resp.body)
    assert data["total"] == 1201
    assert [b["id"] for b in data["books"]] == [2200]


def test_out_of_range_int64_params_and_shelf_ids(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)
    too_big = 2 ** 63

    # offset = 2**63 -> 400 on both shelf books and query
    ns_off = _load_api(tmp_path, app_db, user_id=1, args={"offset": str(too_big)})
    for resp in (ns_off["admin_metadata_db_shelf_books"](1), ns_off["admin_metadata_db_query"]()):
        assert resp.status_code == 400
        assert "error" in json.loads(resp.body)

    # shelf_id = 2**63 -> 404 JSON on both shelf books and query
    ns_sid = _load_api(tmp_path, app_db, user_id=1, args={"shelf_id": str(too_big)})
    r_shelf = ns_sid["admin_metadata_db_shelf_books"](too_big)
    assert r_shelf.status_code == 404
    assert json.loads(r_shelf.body) == {"exists": False, "shelf_id": too_big}
    r_query = ns_sid["admin_metadata_db_query"]()
    assert r_query.status_code == 404
    assert json.loads(r_query.body) == {"exists": False, "shelf_id": too_big}

    # HEAD returns empty 400/404 for the same out-of-range values
    ns_off_h = _load_api(tmp_path, app_db, user_id=1, request_method="HEAD", args={"offset": str(too_big)})
    assert ns_off_h["admin_metadata_db_shelf_books"](1).status_code == 400
    assert ns_off_h["admin_metadata_db_shelf_books"](1).body == b""
    assert ns_off_h["admin_metadata_db_query"]().status_code == 400
    assert ns_off_h["admin_metadata_db_query"]().body == b""

    ns_sid_h = _load_api(tmp_path, app_db, user_id=1, request_method="HEAD", args={"shelf_id": str(too_big)})
    assert ns_sid_h["admin_metadata_db_shelf_books"](too_big).status_code == 404
    assert ns_sid_h["admin_metadata_db_shelf_books"](too_big).body == b""
    assert ns_sid_h["admin_metadata_db_query"]().status_code == 404
    assert ns_sid_h["admin_metadata_db_query"]().body == b""


def test_head_checks_db_errors_and_busy_503(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    busy = sqlite3.OperationalError("database is locked")
    busy.sqlite_errorcode = 5
    ns_busy = _load_api(tmp_path, app_db, user_id=1, request_method="HEAD")
    ns_busy["_query_app_db_shelves"] = lambda *a: (_ for _ in ()).throw(busy)
    ns_busy["_query_metadata_db_shelf_books"] = lambda *a: (_ for _ in ()).throw(busy)
    ns_busy["_query_metadata_db_filter"] = lambda *a: (_ for _ in ()).throw(busy)

    for resp in (
        ns_busy["admin_metadata_db_shelves"](),
        ns_busy["admin_metadata_db_shelf_books"](1),
        ns_busy["admin_metadata_db_query"](),
    ):
        assert resp.status_code == 503
        assert resp.body == b""
        assert resp.headers.get("Retry-After") == "1"

    # HEAD with broken metadata.db schema (valid app.db) aborts 500 on shelf books (including empty shelf) and query
    meta_broken_dir = tmp_path / "meta_broken"
    meta_broken_dir.mkdir()
    with closing(sqlite3.connect(meta_broken_dir / "metadata.db")) as con:
        con.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        con.commit()
    ns_meta_bad = _load_api(meta_broken_dir, app_db, user_id=1, request_method="HEAD")
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_meta_bad["admin_metadata_db_shelf_books"](1)
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_meta_bad["admin_metadata_db_shelf_books"](4)
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_meta_bad["admin_metadata_db_query"]()

    # HEAD with broken app.db schema aborts 500 on shelves
    app_broken = tmp_path / "app_broken.db"
    with closing(sqlite3.connect(app_broken)) as con:
        con.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        con.commit()
    ns_app_bad = _load_api(tmp_path, app_broken, user_id=1, request_method="HEAD")
    with pytest.raises(RuntimeError, match="abort\\(500\\)"):
        ns_app_bad["admin_metadata_db_shelves"]()


def test_is_public_requires_exact_one_across_all_routes(tmp_path):
    app_db = tmp_path / "app.db"
    meta_db = tmp_path / "metadata.db"
    _seed_app_db(app_db)
    _seed_metadata_db(meta_db)

    with closing(sqlite3.connect(app_db)) as con:
        con.execute("INSERT INTO shelf VALUES (9, 'NonOne Public', 2, 2)")
        con.execute("INSERT INTO book_shelf_link VALUES (9, 40, 1, 9)")
        con.commit()

    ns = _load_api(tmp_path, app_db, user_id=1, args={"shelf_id": "9"})
    shelves = json.loads(ns["admin_metadata_db_shelves"]().body)["shelves"]
    assert 9 not in [s["id"] for s in shelves]
    assert ns["admin_metadata_db_shelf_books"](9).status_code == 404
    assert ns["admin_metadata_db_query"]().status_code == 404

    ns_all = _load_api(tmp_path, app_db, user_id=1, args={"all_users": "yes", "shelf_id": "9"})
    all_shelves = json.loads(ns_all["admin_metadata_db_shelves"]().body)["shelves"]
    shelf_9 = next(s for s in all_shelves if s["id"] == 9)
    assert shelf_9["is_public"] is False

    r_books = ns_all["admin_metadata_db_shelf_books"](9)
    assert r_books.status_code == 200
    assert json.loads(r_books.body)["shelf"]["is_public"] is False

    r_query = ns_all["admin_metadata_db_query"]()
    assert r_query.status_code == 200
    assert [b["id"] for b in json.loads(r_query.body)["books"]] == [40]
