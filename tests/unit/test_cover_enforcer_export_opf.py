# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests verifying Book.get_new_metadata_path uses calibredb export."""

import atexit
import importlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SAMPLE_OPF_WITH_COVER = """<?xml version='1.0' encoding='utf-8'?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uuid_id" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier opf:scheme="calibre" id="calibre_id">42</dc:identifier>
    <dc:identifier opf:scheme="uuid" id="uuid_id">12345678-1234-5678-1234-567812345678</dc:identifier>
    <dc:title>Café Résumé</dc:title>
  </metadata>
  <guide>
    <reference type="cover" title="Cover" href="cover.jpg"/>
  </guide>
</package>
"""

SAMPLE_OPF_NO_COVER = """<?xml version='1.0' encoding='utf-8'?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uuid_id" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier opf:scheme="uuid" id="uuid_id">87654321-4321-8765-4321-876543218765</dc:identifier>
    <dc:title>Coverless Book</dc:title>
  </metadata>
  <guide/>
</package>
"""

SAMPLE_OPF_NO_UUID = """<?xml version='1.0' encoding='utf-8'?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uuid_id" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier opf:scheme="calibre" id="calibre_id">42</dc:identifier>
    <dc:title>Missing UUID</dc:title>
  </metadata>
  <guide/>
</package>
"""


def _import_cover_enforcer():
    if "cover_enforcer" in sys.modules:
        return sys.modules["cover_enforcer"]
    isolated_tmp = tempfile.mkdtemp(prefix="cwa-ce-test-")
    orig_gettempdir = tempfile.gettempdir
    tempfile.gettempdir = lambda: isolated_tmp
    try:
        mod = importlib.import_module("cover_enforcer")
    finally:
        tempfile.gettempdir = orig_gettempdir

    def _cleanup_isolated_lock():
        shutil.rmtree(isolated_tmp, ignore_errors=True)

    atexit.unregister(mod.removeLock)
    atexit.register(_cleanup_isolated_lock)
    return mod


def _make_book(ce, library="/calibre-books", book_id="42", extra_env=None, cover_path=None):
    b = ce.Book.__new__(ce.Book)
    b.calibre_library = library
    b.book_id = book_id
    b.calibre_env = {"HOME": "/config", **(extra_env or {})}
    if cover_path is not None:
        b.cover_path = str(cover_path)
    return b


def _extract_to_dir(cmd):
    idx = cmd.index("--to-dir")
    return Path(cmd[idx + 1])


def test_export_opf_writes_utf8_opf_with_uuid_and_cover_ref_and_cleans_up(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    monkeypatch.setattr(ce.time, "sleep", lambda _s: None)

    recorded = {}

    def fake_run(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        recorded["cmd"] = cmd
        recorded["kwargs"] = kwargs
        recorded["export_dir"] = export_dir
        (export_dir / "cover.opf").write_text(SAMPLE_OPF_WITH_COVER, encoding="utf-8")
        (export_dir / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", fake_run)

    book = _make_book(ce, extra_env={"CALIBRE_OVERRIDE_DATABASE_PATH": "/local/metadata.db"})
    opf_path = book.get_new_metadata_path()

    export_dir = recorded["export_dir"]
    assert export_dir.parent == temp_dir
    assert export_dir.name.startswith("export-42-")
    assert recorded["cmd"] == [
        "calibredb",
        "export",
        "--single-dir",
        "--dont-save-extra-files",
        "--dont-update-metadata",
        "--formats",
        "__cwa_no_format__",
        "--template",
        "cover",
        "--to-dir",
        str(export_dir),
        "--with-library",
        "/calibre-books",
        "42",
    ]
    assert recorded["kwargs"]["env"]["CALIBRE_OVERRIDE_DATABASE_PATH"] == "/local/metadata.db"
    assert Path(opf_path) == temp_dir / "metadata-42.opf"
    content = Path(opf_path).read_text(encoding="utf-8")
    assert "Café Résumé" in content
    assert 'opf:scheme="uuid"' in content
    assert "12345678-1234-5678-1234-567812345678" in content
    assert '<reference type="cover" title="Cover" href="cover.jpg"/>' in content
    assert content.endswith("\n")
    assert not export_dir.exists()
    assert list(temp_dir.iterdir()) == [temp_dir / "metadata-42.opf"]


def test_export_opf_coverless_book_succeeds(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    monkeypatch.setattr(ce.time, "sleep", lambda _s: None)

    def fake_run(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        (export_dir / "cover.opf").write_text(SAMPLE_OPF_NO_COVER, encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", fake_run)

    book = _make_book(ce)
    opf_path = book.get_new_metadata_path()

    content = Path(opf_path).read_text(encoding="utf-8")
    assert "Coverless Book" in content
    assert "87654321-4321-8765-4321-876543218765" in content
    assert list(temp_dir.iterdir()) == [temp_dir / "metadata-42.opf"]


def test_export_opf_falls_back_to_other_opf_filename(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    monkeypatch.setattr(ce.time, "sleep", lambda _s: None)

    def fake_run(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        (export_dir / "metadata.opf").write_text(SAMPLE_OPF_NO_COVER, encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", fake_run)

    book = _make_book(ce)
    opf_path = book.get_new_metadata_path()

    assert Path(opf_path).is_file()
    assert "87654321-4321-8765-4321-876543218765" in Path(opf_path).read_text(encoding="utf-8")
    assert list(temp_dir.iterdir()) == [temp_dir / "metadata-42.opf"]


@pytest.mark.parametrize(
    "stderr_msg",
    [
        "sqlite3.OperationalError: database is locked",
        "apsw.BusyError: database table is locked",
    ],
)
def test_export_opf_retries_on_database_locked_and_cleans_temp_dirs(tmp_path, monkeypatch, stderr_msg):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    sleeps = []
    monkeypatch.setattr(ce.time, "sleep", sleeps.append)

    export_dirs = []

    def fake_run(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        export_dirs.append(export_dir)
        if len(export_dirs) == 1:
            (export_dir / "cover.jpg").write_bytes(b"partial")
            return SimpleNamespace(returncode=1, stdout="", stderr=stderr_msg, args=cmd)
        (export_dir / "cover.opf").write_text(SAMPLE_OPF_WITH_COVER, encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", fake_run)

    book = _make_book(ce)
    opf_path = book.get_new_metadata_path()

    assert len(export_dirs) == 2
    assert sleeps == [0.5, 2]
    assert all(not d.exists() for d in export_dirs)
    assert Path(opf_path).is_file()
    assert list(temp_dir.iterdir()) == [temp_dir / "metadata-42.opf"]


def test_export_opf_retries_on_timeout_and_cleans_temp_dirs(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    sleeps = []
    monkeypatch.setattr(ce.time, "sleep", sleeps.append)

    export_dirs = []

    def fake_run(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        export_dirs.append(export_dir)
        if len(export_dirs) == 1:
            (export_dir / "cover.jpg").write_bytes(b"partial")
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=60)
        (export_dir / "cover.opf").write_text(SAMPLE_OPF_WITH_COVER, encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", fake_run)

    book = _make_book(ce)
    opf_path = book.get_new_metadata_path()

    assert len(export_dirs) == 2
    assert sleeps == [0.5, 2]
    assert all(not d.exists() for d in export_dirs)
    assert Path(opf_path).is_file()
    assert list(temp_dir.iterdir()) == [temp_dir / "metadata-42.opf"]


@pytest.mark.parametrize(
    "opf_text",
    [
        None,
        "",
        "Warning: something happened\n" + SAMPLE_OPF_WITH_COVER,
        "<package xmlns='http://www.idpf.org/2007/opf'><metadata><dc:title>Truncated",
        "<package xmlns='http://www.idpf.org/2007/opf'><guide/></package>",
        "<html/>",
        SAMPLE_OPF_NO_UUID,
        """<?xml version='1.0' encoding='utf-8'?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier opf:scheme="uuid">   </dc:identifier>
    <dc:title>Empty UUID</dc:title>
  </metadata>
</package>
""",
    ],
)
def test_export_opf_rejects_missing_malformed_or_uuidless_opf(tmp_path, monkeypatch, opf_text):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    monkeypatch.setattr(ce.time, "sleep", lambda _s: None)

    export_dirs = []

    def fake_run(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        export_dirs.append(export_dir)
        (export_dir / "cover.jpg").write_bytes(b"temp-cover")
        if opf_text is not None:
            (export_dir / "cover.opf").write_text(opf_text, encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", fake_run)

    book = _make_book(ce)
    with pytest.raises(FileNotFoundError):
        book.get_new_metadata_path()

    assert not (temp_dir / "metadata-42.opf").exists()
    assert len(export_dirs) == 1
    assert not export_dirs[0].exists()
    assert list(temp_dir.iterdir()) == []


SAMPLE_OPF3_URN_UUID = """<?xml version='1.0' encoding='utf-8'?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="pub-id" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="pub-id">urn:uuid:12345678-1234-5678-1234-567812345678</dc:identifier>
    <dc:title>OPF 3 Book</dc:title>
  </metadata>
  <guide>
    <reference type="cover" title="Cover" href="cover.jpg"/>
  </guide>
</package>
"""


def test_export_opf_requires_cover_ref_when_library_cover_exists(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    book_dir = tmp_path / "book"
    book_dir.mkdir()
    cover_file = book_dir / "cover.jpg"
    cover_file.write_bytes(b"\xff\xd8\xff\xe0cover")
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    monkeypatch.setattr(ce.time, "sleep", lambda _s: None)

    monkeypatch.setattr(
        ce.subprocess,
        "run",
        lambda cmd, **kwargs: (
            (_extract_to_dir(cmd) / "cover.opf").write_text(SAMPLE_OPF_NO_COVER, encoding="utf-8"),
            SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd),
        )[1],
    )

    book = _make_book(ce, cover_path=cover_file)
    with pytest.raises(FileNotFoundError, match="cover.jpg"):
        book.get_new_metadata_path()
    assert list(temp_dir.iterdir()) == []


def test_export_opf_accepts_cover_ref_when_library_cover_exists(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    book_dir = tmp_path / "book"
    book_dir.mkdir()
    cover_file = book_dir / "cover.jpg"
    cover_file.write_bytes(b"\xff\xd8\xff\xe0cover")
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    monkeypatch.setattr(ce.time, "sleep", lambda _s: None)

    monkeypatch.setattr(
        ce.subprocess,
        "run",
        lambda cmd, **kwargs: (
            (_extract_to_dir(cmd) / "cover.opf").write_text(SAMPLE_OPF_WITH_COVER, encoding="utf-8"),
            SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd),
        )[1],
    )

    book = _make_book(ce, cover_path=cover_file)
    opf_path = book.get_new_metadata_path()
    assert Path(opf_path).is_file()
    assert 'href="cover.jpg"' in Path(opf_path).read_text(encoding="utf-8")


def test_export_opf_accepts_opf3_urn_uuid_and_rejects_bad_uuid_or_namespace(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    assert ce.Book._is_valid_opf_xml(SAMPLE_OPF3_URN_UUID, require_cover=True)

    bad_uuid_value = """<?xml version='1.0' encoding='utf-8'?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier opf:scheme="uuid">garbage</dc:identifier>
  </metadata>
</package>
"""
    wrong_namespace = """<?xml version='1.0' encoding='utf-8'?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:x="http://example.invalid/ns" xmlns:opf="http://www.idpf.org/2007/opf">
    <x:identifier opf:scheme="uuid">12345678-1234-5678-1234-567812345678</x:identifier>
  </metadata>
</package>
"""
    assert not ce.Book._is_valid_opf_xml(bad_uuid_value)
    assert not ce.Book._is_valid_opf_xml(wrong_namespace)


def test_export_opf_fallback_skips_malformed_and_rejects_ambiguous(tmp_path, monkeypatch):
    ce = _import_cover_enforcer()
    temp_dir = tmp_path / "metadata_temp"
    monkeypatch.setattr(ce, "metadata_temp_dir", str(temp_dir))
    monkeypatch.setattr(ce.time, "sleep", lambda _s: None)

    def run_mixed(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        (export_dir / "a.opf").write_text("<broken", encoding="utf-8")
        (export_dir / "b.OPF").write_text(SAMPLE_OPF_NO_COVER, encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", run_mixed)
    book = _make_book(ce)
    opf_path = book.get_new_metadata_path()
    assert "87654321-4321-8765-4321-876543218765" in Path(opf_path).read_text(encoding="utf-8")

    def run_ambiguous(cmd, **kwargs):
        export_dir = _extract_to_dir(cmd)
        (export_dir / "a.opf").write_text(SAMPLE_OPF_NO_COVER, encoding="utf-8")
        (export_dir / "b.opf").write_text(SAMPLE_OPF_WITH_COVER, encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="", args=cmd)

    monkeypatch.setattr(ce.subprocess, "run", run_ambiguous)
    with pytest.raises(FileNotFoundError, match="Ambiguous"):
        book.get_new_metadata_path()
