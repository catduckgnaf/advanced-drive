"""The path checker must apply the same safety rules as a real drive."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from advanced_drive import core
from advanced_drive.dashboard import plugin_api


@pytest.mark.parametrize('kind', ['files', 'vault'])
def test_location_check_rejects_symlink_to_hermes_home(tmp_path, monkeypatch, kind):
    home = tmp_path / 'hermes'
    home.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setattr(core, 'profile_home', lambda: home)
    monkeypatch.setattr(core, 'root_home', lambda: home)
    app = FastAPI()
    app.include_router(plugin_api.router)
    result = TestClient(app).post('/locations/check', json={'type': kind, 'path': str(alias)}).json()
    assert result['ok'] is False
    assert result['status'] == 403


def test_location_check_rejects_missing_and_non_absolute_paths(tmp_path, monkeypatch):
    home = tmp_path / 'hermes'
    home.mkdir()
    monkeypatch.setattr(core, 'profile_home', lambda: home)
    monkeypatch.setattr(core, 'root_home', lambda: home)
    app = FastAPI()
    app.include_router(plugin_api.router)
    client = TestClient(app)
    for path in ('relative/path', str(tmp_path / 'missing'), str(tmp_path / 'x' / '..')):
        result = client.post('/locations/check', json={'type': 'files', 'path': path}).json()
        assert result['ok'] is False
        assert result['status'] == 422
