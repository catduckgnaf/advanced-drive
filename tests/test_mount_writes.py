"""Opt-in writes under nested filesystems preserve confinement and same-filesystem trash."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

pkg = sys.modules["advanced_drive"]
core, fsops = pkg.core, pkg.fsops

pytestmark = pytest.mark.skipif(not fsops.CAN_WRITE, reason="writes need POSIX dir_fd and O_NOFOLLOW")


def settings_of(conf):
    return conf["plugins"]["entries"]["advanced-drive"]["settings"]


@pytest.fixture
def drives(tmp_path, monkeypatch):
    rw = tmp_path / "rw"
    rw.mkdir()
    ro = tmp_path / "ro"
    ro.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    conf = {"plugins": {"entries": {"advanced-drive": {"settings": {"roots": [
        {"label": "RW", "path": str(rw), "mode": "write"},
        {"label": "RO", "path": str(ro), "mode": "read"},
    ]}}}}}
    monkeypatch.setattr(core, "_profile_config", lambda: conf)
    monkeypatch.setattr(core, "_root_config", lambda: {})
    return {"rw": rw, "ro": ro, "outside": outside, "conf": conf}


def status(fn, *args):
    with pytest.raises(core.DriveError) as err:
        fn(*args)
    return err.value.status


def enable_mount_writes(drives):
    settings_of(drives["conf"])["roots"][0]["allow_mount_writes"] = True


def fake_mount_id(monkeypatch, **mounts):
    paths = [(Path(path), mount_id) for path, mount_id in mounts.items()]
    real = fsops._mount_id
    def mount_id_for(fd):
        current = Path(os.readlink(f"/proc/self/fd/{fd}"))
        matches = [(path, mount_id) for path, mount_id in paths if current == path or path in current.parents]
        return max(matches, key=lambda match: len(match[0].parts))[1] if matches else real(fd)
    table = Path(next(iter(mounts))).parent / "mountinfo"
    rows = []
    for path, mount_id in mounts.items():
        escaped = path.replace(" ", chr(92) + "040")
        rows.append(f"{mount_id} 1 0:{mount_id} / {escaped} rw - cifs share rw")
    table.write_text("\n".join(rows))
    monkeypatch.setattr(core, "MOUNTINFO", str(table))
    monkeypatch.setattr(fsops, "_mount_id", mount_id_for)


def test_mount_write_setting_is_off_by_default_and_only_applies_to_its_drive(drives):
    root = core.config()[0][0]
    assert root.allow_mount_writes is False
    settings_of(drives["conf"])["roots"][0]["allow_mount_writes"] = True
    roots, _ = core.config()
    assert roots[0].allow_mount_writes is True
    assert roots[1].allow_mount_writes is False


def test_opt_in_allows_file_writes_beneath_mount_without_following_links(drives, monkeypatch):
    mount = drives["rw"] / "Share"
    mount.mkdir()
    (mount / "inside.txt").write_text("before")
    outside = drives["outside"] / "secret.txt"
    outside.write_text("outside")
    (mount / "escape").symlink_to(outside)
    enable_mount_writes(drives)
    fake_mount_id(monkeypatch, **{str(mount): 22})
    opened = fsops.read_text("rw", "Share/inside.txt")
    fsops.save_text("rw", "Share/inside.txt", "after", opened["sha256"])
    assert (mount / "inside.txt").read_text() == "after"
    assert status(fsops.save_text, "rw", "Share/escape", "bad", fsops.sha256(b"outside")) == 400
    assert status(fsops.make_folder, "ro", "Share/New") == 403
    assert outside.read_text() == "outside"


def test_mounted_folder_remains_read_only_when_setting_is_off(drives, monkeypatch):
    mount = drives["rw"] / "Share"
    mount.mkdir()
    (mount / "item.txt").write_text("keep")
    fake_mount_id(monkeypatch, **{str(mount): 22})
    assert status(fsops.make_folder, "rw", "Share/New") == 400
    assert (mount / "item.txt").read_text() == "keep"


def test_top_folder_without_write_permission_stays_hidden_while_mount_folder_is_writable(drives, monkeypatch):
    mount = drives["rw"] / "Share"
    mount.mkdir()
    (mount / "inside.txt").write_text("before")
    enable_mount_writes(drives)
    fake_mount_id(monkeypatch, **{str(mount): 22})
    os.chmod(drives["rw"], 0o555)
    try:
        top = core.list_dir("rw")
        inside = core.list_dir("rw", "Share")
        assert top["writable"] is False
        assert inside["writable"] is True and inside["trash_reason"] is None
        opened = fsops.read_text("rw", "Share/inside.txt")
        fsops.save_text("rw", "Share/inside.txt", "after", opened["sha256"])
        assert (mount / "inside.txt").read_text() == "after"
    finally:
        os.chmod(drives["rw"], 0o755)


def test_opt_in_trash_and_restore_stay_on_the_item_filesystem(drives, monkeypatch):
    mount = drives["rw"] / "Share"
    mount.mkdir()
    item = mount / "old.txt"
    item.write_text("recover me")
    enable_mount_writes(drives)
    fake_mount_id(monkeypatch, **{str(mount): 22})
    out = fsops.delete("rw", "Share/old.txt")
    local_trash = mount / core.TRASH
    assert not item.exists()
    assert (local_trash / out["id"] / "item").read_text() == "recover me"
    assert fsops.trash_list("rw")["entries"][0]["id"] == out["id"]
    fsops.restore("rw", out["id"])
    assert item.read_text() == "recover me"
    assert not (local_trash / out["id"]).exists()


def test_mount_trash_obeys_trash_days(drives, monkeypatch):
    mount = drives["rw"] / "Share"
    mount.mkdir()
    item = mount / "old.txt"
    item.write_text("expired")
    enable_mount_writes(drives)
    fake_mount_id(monkeypatch, **{str(mount): 22})
    deleted = fsops.delete("rw", "Share/old.txt")
    stale_id = f"{int(time.time()) - 2 * 86400:010d}-{deleted['id'][-12:]}"
    (mount / core.TRASH / deleted["id"]).rename(mount / core.TRASH / stale_id)
    settings_of(drives["conf"])["trash_days"] = 1
    assert fsops.trash_list("rw")["entries"] == []
    assert not (mount / core.TRASH / stale_id).exists()


def test_mount_root_cannot_be_renamed_moved_copied_or_deleted(drives, monkeypatch):
    mount = drives["rw"] / "Share"
    mount.mkdir()
    enable_mount_writes(drives)
    fake_mount_id(monkeypatch, **{str(mount): 22})
    assert status(fsops.move, "rw", "Share", "Renamed") == 400
    assert status(fsops.move, "rw", "Share", "Docs/Share") == 400
    assert status(fsops.copy, "rw", "Share", "Share copy") == 400
    assert status(fsops.delete, "rw", "Share") == 400
    assert mount.is_dir()


def test_move_between_mounts_is_refused_without_changing_source_or_target(drives, monkeypatch):
    first, second = drives["rw"] / "One", drives["rw"] / "Two"
    first.mkdir(); second.mkdir()
    item = first / "move.txt"
    item.write_text("keep")
    enable_mount_writes(drives)
    fake_mount_id(monkeypatch, **{str(first): 22, str(second): 33})
    assert status(fsops.move, "rw", "One/move.txt", "Two/move.txt") == 400
    assert item.read_text() == "keep"
    assert not (second / "move.txt").exists()
