"""Settings contracts against real, isolated profile configuration files."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from advanced_drive import core
from advanced_drive.dashboard import plugin_api


def config(settings, **other):
    return {**other, "plugins": {"entries": {"advanced-drive": {"settings": settings}}}}


def write_config(path, data):
    # JSON is valid YAML, and lets these fixtures avoid any mocked config store.
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "hermes"
    profile = root / "profiles" / "work"
    root_config = root / "config.yaml"
    profile_config = profile / "config.yaml"
    write_config(root_config, config({"max_entries": 400, "trash_days": 45,
                                      "roots": [{"key": "shared", "path": "/srv/shared"}]}))
    write_config(profile_config, config({"future": {"keep": True}}, other={"keep": 7}))
    monkeypatch.setenv("HERMES_HOME", str(profile))
    monkeypatch.setattr(core, "profile_home", lambda: profile)
    monkeypatch.setattr(core, "root_home", lambda: root)
    monkeypatch.setattr(core, "_profile_config", lambda: core.yaml_load(profile_config))
    app = FastAPI()
    app.include_router(plugin_api.router)
    return root_config, profile_config, TestClient(app)


def post(client, patch):
    return client.post("/settings", json={"settings": patch}).json()


def test_profile_save_without_config_store_preserves_other_data(env, monkeypatch):
    root, profile, client = env
    # Hermes 1.0 has no hermes_cli.config_store; an accidental import must fail.
    monkeypatch.setitem(__import__("sys").modules, "hermes_cli.config_store", None)
    original_root = root.read_bytes()
    body = client.get("/settings").json()
    assert body["settings"]["single_click_files"] is False
    assert isinstance(body["source"], str) and body["source"].strip()
    result = post(client, {"single_click_files": True})
    assert result["ok"] is True
    assert result["settings"]["single_click_files"] is True
    saved = core.yaml_load(profile)
    assert saved["other"] == {"keep": 7}
    assert core._entry_settings(saved)["future"] == {"keep": True}
    assert root.read_bytes() == original_root


@pytest.mark.parametrize("patch", [
    {"max_entries": 49}, {"trash_days": 366}, {"single_click_files": 1},
    {"roots": [{"path": "relative"}]}, {"unknown": True},
    {"generated_files": []}, {"generated_files": {"SOUL.md": 1}},
    {"generated_files": {"SOUL.md": None}},
    {"browser_layout": "below"}, {"viewer_layout": "stacked"},
    {"browser_layout": None}, {"viewer_layout": []},
    {"browser_layout": True}, {"viewer_layout": 1},
    {"viewer_appearance": "neon"}, {"viewer_appearance": None}, {"viewer_font_size": 49}, {"viewer_font_size": 301},
    {"viewer_font_size": "100"}, {"list_font_size": 79}, {"list_font_size": 201}, {"list_font_size": True},
    {"default_mode": "rw"}, {"default_mode": None}, {"default_mode": True}, {"default_mode": []},
    {"sidebar_name": 5}, {"sidebar_name": None},
])
def test_invalid_values_do_not_write(env, patch):
    root, profile, client = env
    before = (root.read_bytes(), profile.read_bytes())
    result = post(client, patch)
    assert result["ok"] is False
    assert result["status"] == 422
    assert (root.read_bytes(), profile.read_bytes()) == before


def test_layout_defaults_and_partial_updates_round_trip(env):
    _, profile, client = env
    current = client.get("/settings").json()["settings"]
    assert current["browser_layout"] == "stacked"
    assert current["viewer_layout"] == "beside"
    for patch in ({"browser_layout": "side-by-side"}, {"viewer_layout": "below"},
                  {"single_click_files": True}):
        assert post(client, patch)["ok"] is True
    expected = {"browser_layout": "side-by-side", "viewer_layout": "below"}
    for key, value in expected.items():
        assert core._entry_settings(core.yaml_load(profile))[key] == value
        assert client.get("/settings").json()["settings"][key] == value
    result = post(client, {"browser_layout": "stacked", "viewer_layout": "beside"})
    assert result["ok"] is True
    assert result["settings"]["browser_layout"] == "stacked"
    assert result["settings"]["viewer_layout"] == "beside"


def test_shared_profile_layout_is_local_and_writable(env):
    root, profile, client = env
    write_config(root, config({"browser_layout": "stacked", "viewer_layout": "beside"}))
    write_config(profile, config({"shared_settings": True}))
    before = root.read_bytes()
    result = post(client, {"browser_layout": "side-by-side", "viewer_layout": "below"})
    assert result["ok"] is True
    assert client.get("/settings").json()["settings"]["browser_layout"] == "side-by-side"
    assert client.get("/settings").json()["settings"]["viewer_layout"] == "below"
    assert root.read_bytes() == before


def test_settings_exposes_existing_effective_location_keys(env):
    _, profile, client = env
    write_config(profile, config({"roots": ["/srv/docs", {"path": "/srv/other", "label": "docs"}]}))
    body = client.get("/settings").json()
    assert body["root_keys"] == ["docs", "docs-2"]
    assert body["settings"]["roots"][0] == "/srv/docs"


def test_location_keys_keep_positions_for_invalid_entries(env):
    _, profile, client = env
    write_config(profile, config({"roots": ["/srv/docs", "relative", {"path": "/srv/other", "label": "docs"}]}))
    assert client.get("/settings").json()["root_keys"] == ["docs", None, "docs-2"]


def test_stale_location_edit_does_not_overwrite_other_session(env):
    _, profile, client = env
    original = [{"path": "/srv/docs", "mode": "write"}]
    write_config(profile, config({"roots": original}))
    assert client.post("/settings", json={"settings": {"roots": [{"path": "/srv/docs", "mode": "read"}]}, "expected_roots": original}).json()["ok"]
    stale = client.post("/settings", json={"settings": {"roots": []}, "expected_roots": original}).json()
    assert stale["status"] == 409
    assert core._entry_settings(core.yaml_load(profile))["roots"][0]["mode"] == "read"


def test_generated_files_string_map_round_trip(env):
    _, profile, client = env
    value = {"generated.yaml": "source.yaml", "SOUL.md": "personality sources"}
    result = post(client, {"generated_files": value})
    assert result["ok"] is True
    assert result["settings"]["generated_files"] == value
    assert core._entry_settings(core.yaml_load(profile))["generated_files"] == value
    assert client.get("/settings").json()["settings"]["generated_files"] == value


def test_unrelated_legacy_config_is_not_normalized(env):
    _, profile, client = env
    write_config(profile, config({"future": 3}, max_turns=27, model="example"))
    before = core.yaml_load(profile)
    assert post(client, {"single_click_files": True})["ok"] is True
    after = core.yaml_load(profile)
    assert after["max_turns"] == before["max_turns"]
    assert after["model"] == before["model"]


def test_drive_update_preserves_unknown_fields(env):
    _, profile, client = env
    write_config(profile, config({"future": 3, "roots": [
        {"key": "docs", "path": "/srv/docs", "future": {"flag": 1}}]}))
    result = post(client, {"roots": [{"key": "docs", "path": "/srv/docs", "label": "Docs"}]})
    assert result["ok"] is True
    saved = core._entry_settings(core.yaml_load(profile))
    assert saved["future"] == 3
    assert saved["roots"][0]["future"] == {"flag": 1}


@pytest.mark.parametrize("stored, updated", [
    ({"key": "docs", "path": "/srv/docs"}, {"path": "/srv/docs"}),
    ({"path": "/srv/docs"}, {"key": "docs", "path": "/srv/docs"}),
])
def test_drive_update_matches_path_when_keys_differ(env, stored, updated):
    _, profile, client = env
    write_config(profile, config({"roots": [{**stored, "future": {"flag": 1}}]}))
    assert post(client, {"roots": [{**updated, "label": "Docs"}]})["ok"] is True
    saved = core._entry_settings(core.yaml_load(profile))["roots"][0]
    assert saved["future"] == {"flag": 1}


def test_drive_update_rejects_conflicting_key_and_path_matches(env):
    _, profile, client = env
    write_config(profile, config({"roots": [
        {"key": "one", "path": "/srv/one", "future": 1},
        {"key": "two", "path": "/srv/two", "future": 2},
    ]}))
    before = profile.read_bytes()
    result = post(client, {"roots": [{"key": "one", "path": "/srv/two"}]})
    assert result["ok"] is False and result["status"] == 422
    assert profile.read_bytes() == before


def test_named_profile_shared_settings_are_readonly(env):
    root, profile, client = env
    write_config(profile, config({"shared_settings": True, "max_entries": 100,
                                  "trash_days": 10, "roots": [{"path": "/srv/local"}]}))
    before_root = root.read_bytes()
    body = client.get("/settings").json()
    assert body["shared_readonly"] is True
    assert isinstance(body["source"], str) and body["source"].strip()
    assert body["settings"]["roots"] == [{"key": "shared", "path": "/srv/shared"}]
    assert body["settings"]["max_entries"] == 400
    assert body["settings"]["trash_days"] == 45
    before_profile = profile.read_bytes()
    for patch in ({"roots": []}, {"max_entries": 500}, {"trash_days": 20}):
        result = post(client, patch)
        assert result["ok"] is False and result["status"] == 403
        assert profile.read_bytes() == before_profile
    assert post(client, {"single_click_folders": True})["ok"] is True
    assert root.read_bytes() == before_root


def test_simultaneous_patches_do_not_silently_lose_updates(env):
    _, profile, client = env
    barrier = Barrier(2)
    def update(patch):
        barrier.wait(timeout=10)
        return post(client, patch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(update, {"single_click_files": True}),
                   pool.submit(update, {"single_click_folders": True})]
        results = [future.result(timeout=20) for future in futures]
    saved = core._entry_settings(core.yaml_load(profile))
    for result, key in zip(results, ("single_click_files", "single_click_folders")):
        if result["ok"]:
            assert saved[key] is True
        else:
            assert result["status"] in (409, 503)
    assert any(result["ok"] for result in results)
    assert saved["future"] == {"keep": True}


def test_viewer_settings_default_to_todays_look_and_stay_local_under_sharing(env):
    root, profile, client = env
    current = client.get("/settings").json()["settings"]
    assert current["viewer_appearance"] == "theme"
    assert current["viewer_font_size"] == 100
    assert current["list_font_size"] == 100
    write_config(profile, config({"shared_settings": True}))
    before = root.read_bytes()
    patch = {"viewer_appearance": "dark", "viewer_font_size": 150, "list_font_size": 125}
    assert post(client, patch)["ok"] is True
    saved = client.get("/settings").json()["settings"]
    assert {key: saved[key] for key in patch} == patch
    assert root.read_bytes() == before


def test_default_access_ships_read_only_and_a_drive_switched_to_read_stays_read(env, tmp_path):
    _, profile, client = env
    docs = tmp_path / "docs"
    docs.mkdir()
    write_config(profile, config({"roots": [{"key": "docs", "path": str(docs)}]}))
    make = lambda name: client.post("/mkdir", json={"root": "docs", "path": name}).json()
    body = client.get("/settings").json()
    assert body["settings"]["default_mode"] == "read" and body["root_modes"] == ["read"]
    assert make("one")["status"] == 403

    assert post(client, {"default_mode": "write"})["root_modes"] == ["write"]
    assert "mode" not in core._entry_settings(core.yaml_load(profile))["roots"][0]
    assert client.get("/roots").json()["roots"][0]["mode"] == "write"
    assert make("two")["ok"] is True

    switched = client.post("/settings", json={
        "settings": {"roots": [{"key": "docs", "path": str(docs), "mode": "read"}]},
        "expected_roots": [{"key": "docs", "path": str(docs)}]}).json()
    assert switched["root_modes"] == ["read"]
    assert core._entry_settings(core.yaml_load(profile))["roots"][0]["mode"] == "read"
    refused = make("three")
    assert refused["ok"] is False and refused["status"] == 403
    assert sorted(p.name for p in docs.iterdir()) == ["two"]


def test_default_access_follows_the_root_profile_under_sharing(env):
    root, profile, client = env
    shared = {"roots": [{"key": "shared", "path": "/srv/shared"}]}
    # This profile's own default never opens the root profile's drives.
    write_config(root, config(shared))
    write_config(profile, config({"shared_settings": True, "default_mode": "write"}))
    assert client.get("/settings").json()["root_modes"] == ["read"]
    write_config(root, config({**shared, "default_mode": "write"}))
    write_config(profile, config({"shared_settings": True, "default_mode": "read"}))
    assert client.get("/settings").json()["root_modes"] == ["write"]
    listed = client.get("/roots").json()
    assert listed["roots"][0]["mode"] == "write" and listed["shared_readonly"] is True
    before = (root.read_bytes(), profile.read_bytes())
    refused = post(client, {"default_mode": "read"})
    assert refused["ok"] is False and refused["status"] == 403
    assert (root.read_bytes(), profile.read_bytes()) == before


def test_sidebar_name_is_trimmed_limited_and_local(env):
    root, profile, client = env
    assert client.get("/roots").json()["sidebar_name"] == ""
    assert post(client, {"sidebar_name": "  My\n\tfiles \u202e "})["settings"]["sidebar_name"] == "My files"
    assert client.get("/roots").json()["sidebar_name"] == "My files"
    assert post(client, {"sidebar_name": "x" * 500})["settings"]["sidebar_name"] == "x" * core.MAX_NAME
    assert post(client, {"sidebar_name": "   "})["settings"]["sidebar_name"] == ""
    # A hand-edited value is cleaned on the way out too, and sharing leaves the name with the profile.
    write_config(root, config({"sidebar_name": "Root name"}))
    write_config(profile, config({"shared_settings": True, "sidebar_name": " Mine " + "y" * 90}))
    assert client.get("/roots").json()["sidebar_name"] == ("Mine " + "y" * 90)[:core.MAX_NAME]
    assert post(client, {"sidebar_name": "Files"})["ok"] is True
    write_config(profile, config({"sidebar_name": 7}))
    assert client.get("/roots").json()["sidebar_name"] == ""


def test_save_uses_only_public_config_functions():
    """Catalog rule 9: no private names of Hermes' config module, and never a write into its caches."""
    import inspect
    import re
    source = inspect.getsource(core)
    assert not re.search(r"config_mod\._|_RAW_CONFIG_CACHE|_CONFIG_LOCK", source)


def test_hermes_reads_a_saved_setting_at_once(env):
    from hermes_cli.config import load_config_readonly
    _, profile, client = env
    for value in (100, 200, 300):
        assert post(client, {"max_entries": value})["ok"] is True
        assert core._entry_settings(load_config_readonly())["max_entries"] == value


def test_save_holds_hermes_own_edit_lock_when_it_has_one(env, monkeypatch):
    from hermes_cli import config as config_mod
    real = getattr(config_mod, "user_config_edit", None)
    if real is None:
        pytest.skip("Hermes 1.0 has no public config edit lock")
    used = []
    monkeypatch.setattr(config_mod, "user_config_edit", lambda path: used.append(path) or real(path))
    _, profile, client = env
    assert post(client, {"trash_days": 9})["ok"] is True
    assert [str(p) for p in used] == [str(profile)]
