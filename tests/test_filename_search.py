"""Recursive filename search never reads contents or follows links."""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

core = sys.modules["advanced_drive"].core


@pytest.fixture
def drive(tmp_path, monkeypatch):
    root = tmp_path / "drive"
    (root / "Docs" / "nested").mkdir(parents=True)
    (root / "Docs" / "nested" / "Report.TXT").write_text("not indexed")
    (root / "Docs" / "other.txt").write_text("report")
    conf = {"plugins": {"entries": {"advanced-drive": {"settings": {
        "roots": [{"label": "Drive", "path": str(root)}]}}}}}
    monkeypatch.setattr(core, "_profile_config", lambda: conf)
    monkeypatch.setattr(core, "_root_config", lambda: {})
    return root


def test_search_scoped_to_folder_and_root_relative(drive, monkeypatch):
    (drive / "report-outside.txt").write_text("x")
    (drive / "Docs" / "report-inside.txt").write_text("x")
    out = core.search_filenames("drive", "report", "Docs")
    assert {entry["path"] for entry in out["entries"]} == {
        "Docs/report-inside.txt", "Docs/nested/Report.TXT"}
    monkeypatch.setattr(core, "SEARCH_MAX_DEPTH", 0)
    out = core.search_filenames("drive", "report", "Docs")
    assert [entry["path"] for entry in out["entries"]] == ["Docs/report-inside.txt"]
    assert out["partial"] is True


def test_search_start_rejects_hidden_links_and_bad_paths(drive, tmp_path):
    (drive / ".private").mkdir()
    (drive / "secret-folder").mkdir()
    (drive / core.TRASH).mkdir()
    (tmp_path / "outside").mkdir()
    os.symlink(drive / "Docs", drive / "alias")
    os.symlink(tmp_path / "outside", drive / "escape")
    for path in (".private", "secret-folder", core.TRASH, "alias", "escape", "../outside", "missing", "Docs/other.txt"):
        for query in ("report", ""):
            with pytest.raises(core.DriveError):
                core.search_filenames("drive", query, path)


def test_search_names_recursively_case_insensitive(drive):
    out = core.search_filenames("drive", "report")
    assert out == {"root": "drive", "query": "report", "entries": [
        {"name": "Report.TXT", "path": "Docs/nested/Report.TXT", "dir": False}], "partial": False}
    assert core.search_filenames("drive", "not indexed")["entries"] == []


def test_excludes_hidden_credentials_and_symlinks(drive, tmp_path):
    (drive / ".private").mkdir()
    (drive / ".private" / "report.txt").write_text("x")
    (drive / "report-secret.txt").write_text("x")
    (drive / "auth.json").write_text("x")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "report.txt").write_text("x")
    os.symlink(tmp_path / "outside", drive / "reports-link")
    os.symlink(drive / ".private", drive / "report-private")
    out = core.search_filenames("drive", "report")
    assert [e["path"] for e in out["entries"]] == ["Docs/nested/Report.TXT"]


def test_bounds_and_empty_query(drive, monkeypatch):
    assert core.search_filenames("drive", " ")["entries"] == []
    monkeypatch.setattr(core, "SEARCH_MAX_ENTRIES", 1)
    assert core.search_filenames("drive", "missing")["partial"] is True
    monkeypatch.setattr(core, "SEARCH_MAX_ENTRIES", 100)
    monkeypatch.setattr(core, "SEARCH_MAX_DEPTH", 0)
    assert core.search_filenames("drive", "report")["partial"] is True
    monkeypatch.setattr(core, "SEARCH_MAX_DEPTH", 10)
    monkeypatch.setattr(core, "SEARCH_MAX_RESULTS", 1)
    (drive / "report2.txt").write_text("x")
    (drive / "report3.txt").write_text("x")
    out = core.search_filenames("drive", "report")
    assert len(out["entries"]) == 1 and out["partial"] is True


def test_vault_ignore_and_hermes_home_guard(drive, monkeypatch):
    (drive / "private").mkdir()
    (drive / "private" / "report.txt").write_text("x")
    conf = {"plugins": {"entries": {"advanced-drive": {"settings": {
        "roots": [{"label": "Vault", "path": str(drive), "type": "vault", "ignore": ["private"]}]}}}}}
    monkeypatch.setattr(core, "_profile_config", lambda: conf)
    out = core.search_filenames("vault", "report")
    assert [e["path"] for e in out["entries"]] == ["Docs/nested/Report.TXT"]
    with pytest.raises(core.DriveError):
        core.search_filenames("vault", "report", "private")
    monkeypatch.setattr(core, "_holds_hermes_home", lambda root: True)
    with pytest.raises(core.DriveError) as err:
        core.search_filenames("vault", "report")
    assert err.value.status == 403


def test_deadline_returns_partial(drive, monkeypatch):
    monkeypatch.setattr(core, "SEARCH_MAX_SECONDS", 0)
    assert core.search_filenames("drive", "report")["partial"] is True


def test_root_swap_after_open_does_not_redirect_traversal(drive, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "report-leaked.txt").write_text("x")
    original_scandir = os.scandir
    swapped = False

    def swap_then_scan(path):
        nonlocal swapped
        if isinstance(path, int) and not swapped:
            swapped = True
            drive.rename(tmp_path / "original-drive")
            drive.symlink_to(outside, target_is_directory=True)
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", swap_then_scan)
    monkeypatch.setattr(os, "supports_fd", os.supports_fd | {swap_then_scan})
    out = core.search_filenames("drive", "report")
    assert swapped
    assert [e["path"] for e in out["entries"]] == ["Docs/nested/Report.TXT"]


def test_root_swap_before_open_rechecks_pinned_home(drive, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "report.txt").write_text("private")
    monkeypatch.setattr(core, "root_home", lambda: home)
    monkeypatch.setattr(core, "profile_home", lambda: home)
    find_root = core.find_root

    def swap_after_guard(roots, key):
        root = find_root(roots, key)
        drive.rename(tmp_path / "original-drive")
        drive.symlink_to(home, target_is_directory=True)
        return root

    monkeypatch.setattr(core, "find_root", swap_after_guard)
    with pytest.raises(core.DriveError) as err:
        core.search_filenames("drive", "report")
    assert err.value.status == 403


def test_start_depth_is_bounded_before_open(drive, monkeypatch):
    monkeypatch.setattr(core, "SEARCH_MAX_DEPTH", 2)
    from advanced_drive import fsops
    monkeypatch.setattr(fsops, "Folder", lambda *a, **kw: pytest.fail("opened root"))
    with pytest.raises(core.DriveError) as err:
        core.search_filenames("drive", "report", "a/b/c")
    assert err.value.status == 400


def test_deadline_includes_root_lookup(drive, monkeypatch):
    import time
    clock = iter((0.0, 3.0))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(core, "SEARCH_MAX_SECONDS", 2.0)
    assert core.search_filenames("drive", "report")["partial"] is True


def test_search_route_and_errors(drive):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    spec = importlib.util.spec_from_file_location("filename_api", Path(core.__file__).parent / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    response = client.get("/filenames", params={"root": "drive", "q": "report"})
    assert response.status_code == 200 and response.json()["entries"][0]["path"] == "Docs/nested/Report.TXT"
    response = client.get("/filenames", params={"root": "drive", "q": "report", "path": "Docs/nested"})
    assert response.status_code == 200 and response.json()["entries"][0]["path"] == "Docs/nested/Report.TXT"
    assert client.get("/filenames", params={"root": "drive", "q": "report", "path": "Docs/missing"}).status_code == 404
    assert client.get("/filenames", params={"root": "missing", "q": "x"}).status_code == 404
    assert client.get("/filenames", params={"root": "drive", "q": "x" * 201}).status_code == 422
