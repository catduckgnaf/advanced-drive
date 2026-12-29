"""The Hermes files reader exposes only fixed regular files in Hermes-listed homes."""
import sys
import types

import pytest

from advanced_drive import core


def profiles(tmp_path, monkeypatch):
    active, other = tmp_path / "active", tmp_path / "other"
    active.mkdir(); other.mkdir()
    for home in (active, other):
        (home / "SOUL.md").write_text("soul")
        (home / "AGENTS.md").write_text("agents")
        (home / "memories").mkdir()
        (home / "memories" / "MEMORY.md").write_text("memory")
        (home / "memories" / "USER.md").write_text("user")
        (home / "auth.json").write_text("secret")
        (home / ".env").write_text("secret")
    module = types.ModuleType("hermes_cli.profiles")
    module.current_profile_name = lambda default=None: "active"
    module.list_profiles = lambda **kwargs: [types.SimpleNamespace(name="other")]
    module.get_profile_dir = lambda name: other if name == "other" else active
    monkeypatch.setitem(sys.modules, "hermes_cli.profiles", module)
    monkeypatch.setattr(core, "profile_home", lambda: active)
    return active, other


def test_lists_and_reads_only_the_fixed_profile_files(tmp_path, monkeypatch):
    profiles(tmp_path, monkeypatch)
    result = core.hermes_files()
    assert [p["name"] for p in result["profiles"]] == ["active", "other"]
    assert result["profiles"][0]["files"] == ["SOUL.md", "AGENTS.md", "memories/MEMORY.md", "memories/USER.md"]
    assert result["profiles"][1]["files"] == result["profiles"][0]["files"]
    for filename, content in zip(result["profiles"][0]["files"], ("soul", "agents", "memory", "user")):
        assert core.read_hermes_file("active", filename) == {"text": content, "name": filename}
    for forbidden in ("auth.json", ".env", "../auth.json", "memories/../../auth.json"):
        with pytest.raises(core.DriveError):
            core.read_hermes_file("other", forbidden)
    with pytest.raises(core.DriveError):
        core.read_hermes_file("unknown", "SOUL.md")


def test_omits_missing_and_symlinked_files(tmp_path, monkeypatch):
    _, other = profiles(tmp_path, monkeypatch)
    (other / "AGENTS.md").unlink()
    (other / "SOUL.md").unlink()
    (other / "SOUL.md").symlink_to(other / "auth.json")
    files = next(p["files"] for p in core.hermes_files()["profiles"] if p["name"] == "other")
    assert files == ["memories/MEMORY.md", "memories/USER.md"]
    with pytest.raises(core.DriveError):
        core.read_hermes_file("other", "SOUL.md")
