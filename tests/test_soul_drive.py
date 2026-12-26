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
