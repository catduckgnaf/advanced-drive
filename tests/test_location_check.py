"""Path checks use the same Hermes home protection as drive access."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from advanced_drive import core
from advanced_drive.dashboard import plugin_api


def test_location_check_refuses_hermes_home_and_allows_safe_folder(tmp_path, monkeypatch):
    home = tmp_path / 'hermes'
    home.mkdir()
    folder = tmp_path / 'documents'
    folder.mkdir()
    monkeypatch.setattr(core, 'profile_home', lambda: home)
    monkeypatch.setattr(core, 'root_home', lambda: home)
    app = FastAPI()
    app.include_router(plugin_api.router)
    client = TestClient(app)
    refused = client.post('/locations/check', json={'type': 'files', 'path': str(tmp_path)}).json()
    assert refused['ok'] is False
    assert 'Hermes home' in refused['message']
    accepted = client.post('/locations/check', json={'type': 'files', 'path': str(folder)}).json()
    assert accepted['ok'] is True
