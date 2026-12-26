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


def test_config_check_rejects_misleading_path(tmp_path, monkeypatch):
    home = tmp_path / 'hermes'
    home.mkdir()
    monkeypatch.setattr(core, 'profile_home', lambda: home)
    app = FastAPI()
    app.include_router(plugin_api.router)
    with TestClient(app) as client:
        for path in ('', str(home)):
            assert client.post('/locations/check', json={'type': 'hermes-config', 'path': path}).json()['ok'] is True
        for path in (str(tmp_path), str(tmp_path / 'missing')):
            result = client.post('/locations/check', json={'type': 'hermes-config', 'path': path}).json()
            assert result['ok'] is False
            assert 'active profile home' in result['message']

