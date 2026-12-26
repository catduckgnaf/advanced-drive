"""Suggestions use Hermes profile resolution and the normal home guard."""
import sys
import types

from fastapi import FastAPI
from fastapi.testclient import TestClient
from advanced_drive import core
from advanced_drive.dashboard import plugin_api


def test_suggestions_are_read_only_scoped_and_never_added(tmp_path, monkeypatch):
    active = tmp_path / 'active'
    other = tmp_path / 'unusual-profile-location'
    for home in (active, other):
        (home / 'skills').mkdir(parents=True)
        (home / 'memories').mkdir()
    # An unsafe symlink must not become a suggested drive.
    (other / 'skills').rmdir()
    (other / 'skills').symlink_to(active, target_is_directory=True)
    constants = types.ModuleType('hermes_constants')
    constants.get_skills_dir = lambda: active / 'skills'
    profiles = types.ModuleType('hermes_cli.profiles')
    profiles.current_profile_name = lambda default=None: 'active'
    profiles.list_profiles = lambda **kwargs: [types.SimpleNamespace(name='other')]
    profiles.get_profile_dir = lambda name: other
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    monkeypatch.setitem(sys.modules, 'hermes_cli.profiles', profiles)
    monkeypatch.setattr(core, 'profile_home', lambda: active)
    monkeypatch.setattr(core, 'root_home', lambda: active)
    app = FastAPI()
    app.include_router(plugin_api.router)
    result = TestClient(app).get('/locations/suggestions').json()['suggestions']
    assert {entry['path'] for entry in result} == {
        str(active / 'skills'), str(active / 'memories'), str(other / 'memories')}
    assert all(entry['mode'] == 'read' and entry['type'] == 'files' for entry in result)


def test_active_suggestions_survive_missing_profile_api(tmp_path, monkeypatch):
    active = tmp_path / 'active'
    (active / 'skills').mkdir(parents=True)
    (active / 'memories').mkdir()
    constants = types.ModuleType('hermes_constants')
    constants.get_skills_dir = lambda: active / 'skills'
    # Older Hermes versions may not offer profile enumeration or naming APIs.
    profiles = types.ModuleType('hermes_cli.profiles')
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    monkeypatch.setitem(sys.modules, 'hermes_cli.profiles', profiles)
    monkeypatch.setattr(core, 'profile_home', lambda: active)
    monkeypatch.setattr(core, 'root_home', lambda: active)
    app = FastAPI()
    app.include_router(plugin_api.router)
    response = TestClient(app).get('/locations/suggestions')
    assert response.status_code == 200
    assert {entry['path'] for entry in response.json()['suggestions']} == {
        str(active / 'skills'), str(active / 'memories')}
    assert all(entry['mode'] == 'read' for entry in response.json()['suggestions'])
