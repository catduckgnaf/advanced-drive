"""Settings API uses the active Hermes config store, never the root home."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from advanced_drive import core
from advanced_drive.dashboard import plugin_api


@pytest.fixture
def store(monkeypatch):
    class Store:
        data = {"plugins": {"entries": {"advanced-drive": {"settings": {"future": 3}}}}, "other": 7}
        def cas_version(self):
            return None
        def read_unbuffered(self):
            return self.data
        def patch_keys(self, *, set_keys, expected_version):
            for key, value in set_keys.items():
                obj = self.data
                parts = key.split(".")
                for part in parts[:-1]:
                    obj = obj.setdefault(part, {})
                obj[parts[-1]] = value
    obj = Store()
    monkeypatch.setattr(core, "_settings_store", lambda: obj)
    monkeypatch.setattr(core, "profile_home", lambda: __import__("pathlib").Path("/profile"))
    monkeypatch.setattr(core, "root_home", lambda: __import__("pathlib").Path("/root"))
    monkeypatch.setattr(core, "_profile_config", lambda: obj.data)
    app = FastAPI()
    app.include_router(plugin_api.router)
    return obj, TestClient(app)


def test_defaults_and_partial_update(store):
    obj, client = store
    body = client.get("/settings").json()
    assert body["settings"]["single_click_files"] is False
    assert body["settings"]["single_click_folders"] is False
    result = client.post("/settings", json={"single_click_files": True}).json()
    assert result["ok"] is True
    assert result["settings"]["single_click_files"] is True
    assert obj.data["other"] == 7
    assert core._entry_settings(obj.data)["future"] == 3


def test_invalid_values_do_not_write(store):
    obj, client = store
    for value in ({"max_entries": 49}, {"trash_days": 366}, {"single_click_files": 1},
                  {"roots": [{"path": "relative"}]}, {"unknown": True}):
        result = client.post("/settings", json=value).json()
        assert result["ok"] is False
        assert result["status"] == 422
    assert core._entry_settings(obj.data) == {"future": 3}


def test_drive_update_preserves_unknown_fields(store):
    obj, client = store
    existing = core._entry_settings(obj.data)
    existing["roots"] = [{"key": "docs", "path": "/srv/docs", "future": {"flag": 1}}]
    obj.data["plugins"]["entries"]["advanced-drive"]["settings"] = existing
    result = client.post("/settings", json={"roots": [{"key": "docs", "path": "/srv/docs", "label": "Docs"}]}).json()
    assert result["ok"] is True
    assert core._entry_settings(obj.data)["roots"][0]["future"] == {"flag": 1}


def test_shared_values_are_read_only_but_local_options_can_change(store, monkeypatch):
    obj, client = store
    obj.data["plugins"]["entries"]["advanced-drive"]["settings"]["shared_settings"] = True
    monkeypatch.setattr(core, "_root_config", lambda: {"plugins": {"entries": {"advanced-drive": {"settings": {"max_entries": 400}}}}})
    assert client.get("/settings").json()["settings"]["max_entries"] == 400
    assert client.post("/settings", json={"max_entries": 500}).json()["status"] == 403
    assert client.post("/settings", json={"single_click_folders": True}).json()["ok"] is True
