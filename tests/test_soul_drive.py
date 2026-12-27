"""SOUL locations never expose the rest of a profile or allow writes."""
import sys
import types

import pytest

from advanced_drive import core, fsops


def setup_profiles(tmp_path, monkeypatch):
    active, other = tmp_path / 'active', tmp_path / 'other'
    for home in (active, other):
        home.mkdir()
        (home / 'SOUL.md').write_text('personality')
        (home / 'auth.json').write_text('secret')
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
    return active, other


def test_soul_suggestions_are_filtered_and_read_only(tmp_path, monkeypatch):
    active, other = setup_profiles(tmp_path, monkeypatch)
    suggestions = core.location_suggestions()['suggestions']
    souls = [s for s in suggestions if s['type'] == 'hermes-soul']
    assert {s['path'] for s in souls} == {str(active), str(other)}
    assert all(s['mode'] == 'read' for s in souls)
    monkeypatch.setattr(core, 'settings', lambda: {'roots': [dict(souls[1], mode='write')]})
    root = core.config()[0][0]
    assert not root.writable
    assert [e['name'] for e in core.list_dir(root.key, '', True)['entries']] == ['SOUL.md']
    assert fsops.read_text(root.key, 'SOUL.md')['text'] == 'personality'
    for path in ('auth.json', '.env', 'SOUL.md/../auth.json'):
        with pytest.raises(core.DriveError):
            fsops.read_text(root.key, path)
    with pytest.raises(core.DriveError):
        fsops.save_text(root.key, 'SOUL.md', 'changed', create=True)


def test_soul_symlinks_and_unlisted_homes_are_refused(tmp_path, monkeypatch):
    active, other = setup_profiles(tmp_path, monkeypatch)
    (other / 'SOUL.md').unlink()
    (other / 'SOUL.md').symlink_to(other / 'auth.json')
    souls = [s for s in core.location_suggestions()['suggestions'] if s['type'] == 'hermes-soul']
    assert [s['path'] for s in souls] == [str(active)]
    monkeypatch.setattr(core, 'settings', lambda: {'roots': [{'type': 'hermes-soul', 'path': str(other)}]})
    root = core.config()[0][0]
    with pytest.raises(core.DriveError):
        fsops.read_text(root.key, 'SOUL.md')
    monkeypatch.setattr(core, 'settings', lambda: {'roots': [{'type': 'hermes-soul', 'path': str(tmp_path)}]})
    roots, _ = core.config()
    with pytest.raises(core.DriveError):
        core.find_root(roots, roots[0].key)


def test_soul_trash_does_not_reveal_profile_metadata(tmp_path, monkeypatch):
    active, _ = setup_profiles(tmp_path, monkeypatch)
    entry = active / core.TRASH / '1234567890-abcdef123456'
    entry.mkdir(parents=True)
    (entry / 'meta.json').write_text('{"path":"auth.json","size":123}')
    monkeypatch.setattr(core, 'settings', lambda: {'roots': [{'type': 'hermes-soul', 'path': str(active)}]})
    root = core.config()[0][0]
    assert fsops.trash_list(root.key)['entries'] == []
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from advanced_drive.dashboard import plugin_api
    app = FastAPI()
    app.include_router(plugin_api.router, prefix='/api/plugins/advanced-drive')
    response = TestClient(app).get('/api/plugins/advanced-drive/trash', params={'root': root.key})
    assert response.status_code == 200
    assert response.json()['entries'] == []


def test_soul_refuses_hardlinks_and_profile_symlinks(tmp_path, monkeypatch):
    import os
    active, other = setup_profiles(tmp_path, monkeypatch)
    monkeypatch.setattr(core, 'settings', lambda: {'roots': [{'type': 'hermes-soul', 'path': str(active)}]})
    root = core.config()[0][0]
    (active / 'SOUL.md').unlink()
    os.link(active / 'auth.json', active / 'SOUL.md')
    assert core.list_dir(root.key)['entries'] == []
    with pytest.raises(core.DriveError):
        fsops.read_text(root.key, 'SOUL.md')
    (active / 'SOUL.md').unlink()
    active.rename(tmp_path / 'moved')
    active.symlink_to(other, target_is_directory=True)
    with pytest.raises(core.DriveError):
        fsops.read_text(root.key, 'SOUL.md')
    with pytest.raises(core.DriveError):
        core.list_dir(root.key)


def test_soul_drive_reads_a_home_below_a_linked_folder(tmp_path, monkeypatch):
    real = tmp_path / 'real'
    real.mkdir()
    (tmp_path / 'link').symlink_to(real, target_is_directory=True)
    active, _ = setup_profiles(tmp_path / 'link', monkeypatch)
    monkeypatch.setattr(core, 'settings', lambda: {'roots': [{'type': 'hermes-soul', 'path': str(active)}]})
    root = core.config()[0][0]
    assert [e['name'] for e in core.list_dir(root.key)['entries']] == ['SOUL.md']
    assert fsops.read_text(root.key, 'SOUL.md')['text'] == 'personality'


def test_soul_location_on_a_linked_home_is_refused_up_front(tmp_path, monkeypatch):
    active, _ = setup_profiles(tmp_path, monkeypatch)
    active.rename(tmp_path / 'moved')
    active.symlink_to(tmp_path / 'moved', target_is_directory=True)
    with pytest.raises(core.DriveError, match='is a link'):
        core.check_location({'type': 'hermes-soul', 'path': str(active)})
    souls = [s['path'] for s in core.location_suggestions()['suggestions'] if s['type'] == 'hermes-soul']
    assert str(active) not in souls
