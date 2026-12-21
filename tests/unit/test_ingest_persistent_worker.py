# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for persistent ingest_processor --worker mode."""

import importlib
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit


def _import_ingest_processor(monkeypatch):
    try:
        import fcntl  # noqa: F401
    except ImportError:
        monkeypatch.setitem(
            sys.modules,
            "fcntl",
            SimpleNamespace(flock=lambda *a, **k: None, LOCK_EX=2, LOCK_NB=4, LOCK_UN=8),
        )
    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts_dir))
    return importlib.import_module("ingest_processor")


def test_worker_reuses_warm_runtime_and_releases_lock_per_job(monkeypatch, tmp_path):
    ip = _import_ingest_processor(monkeypatch)

    lock_events = []

    class TrackingLock:
        def acquire(self, timeout=5):
            lock_events.append(("acquire", timeout))
            return True

        def release(self):
            lock_events.append(("release",))

    processed = []
    init_calls = []

    monkeypatch.setattr(ip, "ProcessLock", TrackingLock)
    monkeypatch.setattr(ip, "initialize_runtime", lambda: init_calls.append("init") or True)
    monkeypatch.setattr(ip, "_refresh_worker_job_state", lambda: None)
    monkeypatch.setattr(ip, "main", lambda fp: processed.append(fp) or 0)

    f1 = tmp_path / "book1.epub"
    f2 = tmp_path / "book2.epub"
    f1.write_bytes(b"a")
    f2.write_bytes(b"b")

    rc1, counted1 = ip._handle_worker_request(json.dumps({"filepath": str(f1)}).encode("utf-8"))
    rc2, counted2 = ip._handle_worker_request(json.dumps({"filepath": str(f2)}).encode("utf-8"))

    assert (rc1, counted1) == (0, True)
    assert (rc2, counted2) == (0, True)
    assert processed == [str(f1), str(f2)]
    assert init_calls == []  # warm runtime already marked initialized; no per-job re-init
    # Lock acquired and released cleanly around EACH job (never held while idle)
    assert lock_events == [("acquire", 10.0), ("release",), ("acquire", 10.0), ("release",)]


def test_worker_returns_exit_2_when_process_lock_contended(monkeypatch, tmp_path):
    ip = _import_ingest_processor(monkeypatch)
    book = tmp_path / "contended.epub"
    book.write_bytes(b"ebook")

    class BusyLock:
        def acquire(self, timeout=5):
            return False

        def release(self):
            pass

    monkeypatch.setattr(ip, "ProcessLock", BusyLock)
    rc, counted = ip._handle_worker_request(json.dumps({"filepath": str(book)}).encode("utf-8"))
    assert rc == 2
    assert counted is False


def test_worker_skips_missing_and_sidecar_without_locking(monkeypatch, tmp_path):
    ip = _import_ingest_processor(monkeypatch)

    class ForbidLock:
        def acquire(self, timeout=5):
            raise AssertionError("ProcessLock must not be acquired for missing or sidecar files")

    monkeypatch.setattr(ip, "ProcessLock", ForbidLock)

    rc_missing, counted_missing = ip._handle_worker_request(
        json.dumps({"filepath": str(tmp_path / "ghost.epub")}).encode("utf-8")
    )
    assert (rc_missing, counted_missing) == (0, False)

    sidecar = tmp_path / "book.epub.cwa.json"
    sidecar.write_text("{}", encoding="utf-8")
    rc_sc, counted_sc = ip._handle_worker_request(json.dumps({"filepath": str(sidecar)}).encode("utf-8"))
    assert (rc_sc, counted_sc) == (0, False)


def test_worker_rejects_malformed_json_without_crashing(monkeypatch):
    ip = _import_ingest_processor(monkeypatch)
    assert ip._handle_worker_request(b"not-json") == (1, False)
    assert ip._handle_worker_request(b"{}") == (1, False)


def test_prepare_unix_socket_refuses_to_unlink_regular_file(monkeypatch, tmp_path):
    ip = _import_ingest_processor(monkeypatch)
    regular = tmp_path / "important.txt"
    regular.write_text("do not delete", encoding="utf-8")

    with pytest.raises(RuntimeError, match="non-socket"):
        ip._prepare_unix_socket_path(str(regular))
    assert regular.exists()
    assert regular.read_text(encoding="utf-8") == "do not delete"


def test_worker_refreshes_cps_db_on_library_change_and_cleans_sessions_on_error(monkeypatch, tmp_path):
    ip = _import_ingest_processor(monkeypatch)
    lib1 = tmp_path / "lib1"
    lib2 = tmp_path / "lib2"
    lib1.mkdir()
    lib2.mkdir()
    (lib1 / "metadata.db").write_bytes(b"db1")
    (lib2 / "metadata.db").write_bytes(b"db2")

    events = []

    class FakeFactory:
        @staticmethod
        def remove():
            events.append("session_remove")

    class FakeCalibreDB:
        session_factory = FakeFactory
        engine = object()
        _init = True

        @classmethod
        def dispose(cls):
            # Real CalibreDB.dispose() leaves class-level session_factory non-None!
            events.append("dispose")
            cls.engine = None

    def fake_init_db(_app_db_path):
        # Real init_calibre_db_from_app_db() short-circuits if session_factory is still set!
        if FakeCalibreDB.session_factory is not None:
            events.append("short_circuited_stale")
            return True
        events.append(("init_db", cfg.config_calibre_dir))
        FakeCalibreDB.session_factory = FakeFactory
        FakeCalibreDB.engine = object()
        FakeCalibreDB._init = True
        return True

    cfg = SimpleNamespace(config_calibre_dir=str(lib1))
    monkeypatch.setattr(ip, "_CPS_AVAILABLE", True)
    monkeypatch.setattr(ip, "_GDRIVE_AVAILABLE", False)
    monkeypatch.setattr(ip, "_cps_config", cfg)
    monkeypatch.setattr(ip, "_worker_calibre_db_cls", FakeCalibreDB)
    monkeypatch.setattr(ip, "_worker_init_calibre_db", fake_init_db)
    monkeypatch.setattr(ip, "_worker_cps_db_state", None)
    monkeypatch.setattr(ip, "_load_cps_settings_from_app_db", lambda: None)
    monkeypatch.setattr(ip, "_ensure_processed_books_dirs", lambda: None)
    monkeypatch.setattr(ip, "_load_backup_destinations", lambda: None)

    # First refresh initializes lib1
    ip._refresh_worker_job_state()
    assert ("init_db", str(lib1)) in events

    # Second refresh with unchanged lib1/inode does NOT dispose/re-init
    events.clear()
    ip._refresh_worker_job_state()
    assert events == []

    # Switching library dir to lib2 MUST dispose and re-init
    cfg.config_calibre_dir = str(lib2)
    ip._refresh_worker_job_state()
    assert events == ["dispose", ("init_db", str(lib2))]

    # Even when main() raises, _handle_worker_request must still remove CPS scoped session
    events.clear()
    book = tmp_path / "err.epub"
    book.write_bytes(b"x")

    class OkLock:
        def acquire(self, timeout=5):
            return True

        def release(self):
            events.append("lock_release")

    monkeypatch.setattr(ip, "ProcessLock", OkLock)
    monkeypatch.setattr(ip, "main", lambda fp: (_ for _ in ()).throw(RuntimeError("boom")))
    rc, counted = ip._handle_worker_request(json.dumps({"filepath": str(book)}).encode("utf-8"))
    assert (rc, counted) == (1, True)
    assert "session_remove" in events
    assert "lock_release" in events


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX required for socket round-trip test")
def test_worker_unix_socket_round_trip_and_max_jobs_recycle(monkeypatch, tmp_path):
    ip = _import_ingest_processor(monkeypatch)
    sock_path = str(tmp_path / "worker.sock")

    monkeypatch.setattr(ip, "initialize_worker_runtime", lambda: None)
    monkeypatch.setattr(ip.signal, "signal", lambda *a, **k: None)
    monkeypatch.setattr(ip.os, "setsid", lambda: None, raising=False)

    seen = []

    def fake_handle(line):
        data = json.loads(line.decode("utf-8"))
        seen.append(data["filepath"])
        return 0, True

    monkeypatch.setattr(ip, "_handle_worker_request", fake_handle)

    t = threading.Thread(target=ip.run_worker_server, args=(sock_path, 2), daemon=True)
    t.start()

    # Wait for socket to bind
    deadline = time.monotonic() + 5.0
    while not os.path.exists(sock_path) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert os.path.exists(sock_path)

    # Request without required trailing newline must be rejected (exit_code=1, not counted)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5.0)
        s.connect(sock_path)
        s.sendall(json.dumps({"filepath": "/ingest/no_newline.epub"}).encode("utf-8"))
        s.shutdown(socket.SHUT_WR)
        resp = json.loads(s.recv(4096).decode("utf-8"))
        assert resp == {"exit_code": 1}

    for idx in (1, 2):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5.0)
            s.connect(sock_path)
            s.sendall((json.dumps({"filepath": f"/ingest/b{idx}.epub"}) + "\n").encode("utf-8"))
            resp = json.loads(s.recv(4096).decode("utf-8"))
            assert resp == {"exit_code": 0}

    t.join(timeout=5.0)
    assert not t.is_alive()
    assert seen == ["/ingest/b1.epub", "/ingest/b2.epub"]
    assert not os.path.exists(sock_path)
