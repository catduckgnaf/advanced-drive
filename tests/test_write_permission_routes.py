"""Write-access changes take effect on real settings and file routes."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from advanced_drive import core, fsops
from advanced_drive.dashboard import plugin_api


@pytest.mark.skipif(not fsops.CAN_WRITE, reason="writes need POSIX dir_fd and O_NOFOLLOW")
def test_location_write_toggle_controls_saves_without_restart(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    home.mkdir()
    drive = tmp_path / "documents"
    drive.mkdir()
    target = drive / "notes.txt"
    target.write_text("original\n", encoding="utf-8")
    readonly = {"key": "docs", "label": "Documents", "path": str(drive), "mode": "read"}
    writable = {**readonly, "mode": "write"}
    config = home / "config.yaml"
    config.write_text(json.dumps({"plugins": {"entries": {"advanced-drive": {
        "settings": {"roots": [readonly]}
    }}}}), encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(core, "profile_home", lambda: home)
    monkeypatch.setattr(core, "root_home", lambda: home)
    monkeypatch.setattr(core, "_profile_config", lambda: core.yaml_load(config))
    monkeypatch.setattr(core, "_root_config", lambda: core.yaml_load(config))

    app = FastAPI()
    app.include_router(plugin_api.router, prefix="/api/plugins/advanced-drive")
    with TestClient(app) as client:
        url = "/api/plugins/advanced-drive"

        def open_file():
            response = client.get(f"{url}/text", params={"root": "docs", "path": "notes.txt"})
            assert response.status_code == 200
            return response.json()

        def save(content, base):
            response = client.post(f"{url}/save", json={
                "root": "docs", "path": "notes.txt", "content": content, "base": base,
            })
            assert response.status_code == 200
            return response.json()

        def set_root(old, new):
            response = client.post(f"{url}/settings", json={
                "settings": {"roots": [new]}, "expected_roots": [old],
            })
            assert response.status_code == 200
            assert response.json()["ok"] is True
            assert client.get(f"{url}/settings").json()["settings"]["roots"] == [new]

        opened = open_file()
        assert opened["editable"] is False
        denied = save("not allowed\n", opened["sha256"])
        assert denied["ok"] is False and denied["status"] == 403
        assert target.read_text(encoding="utf-8") == "original\n"

        set_root(readonly, writable)
        opened = open_file()
        assert opened["editable"] is True
        saved = save("saved through route\n", opened["sha256"])
        assert saved["ok"] is True
        assert target.read_text(encoding="utf-8") == "saved through route\n"
        assert open_file()["text"] == "saved through route\n"

        set_root(writable, readonly)
        opened = open_file()
        assert opened["editable"] is False
        denied = save("must not overwrite\n", opened["sha256"])
        assert denied["ok"] is False and denied["status"] == 403
        assert target.read_text(encoding="utf-8") == "saved through route\n"

        response = client.post(f"{url}/save", json={
            "root": "docs", "path": "new.txt", "content": "not created", "create": True,
        })
        assert response.status_code == 200
        assert response.json()["ok"] is False and response.json()["status"] == 403
        assert not (drive / "new.txt").exists()
