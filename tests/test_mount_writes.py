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


def fake_device(monkeypatch, folder):
    """``folder`` reports another device number, as the top of another filesystem does."""
    inner, real_fstat = os.stat(folder), os.fstat

    def fstat(fd):
        st = real_fstat(fd)
        if (st.st_ino, st.st_dev) == (inner.st_ino, inner.st_dev):
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1) + tuple(st)[3:])
        return st
    monkeypatch.setattr(fsops.os, "fstat", fstat)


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
    fake_device(monkeypatch, mount)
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


def shared_mount(drives, monkeypatch, name="Share"):
    mount = drives["rw"] / name
    mount.mkdir(parents=True)
    enable_mount_writes(drives)
    fake_mount_id(monkeypatch, **{str(mount): 22})
    return mount


def test_malformed_trash_entries_do_not_hide_valid_ones(drives, monkeypatch):
    mount = shared_mount(drives, monkeypatch)
    (mount / "old.txt").write_text("recover me")
    good = fsops.delete("rw", "Share/old.txt")["id"]
    trash = mount / core.TRASH
    later = int(time.time()) + 100
    (trash / f"{later}-aaaaaaaaaaaa").mkdir()                       # no meta.json
    (trash / f"{later}-bbbbbbbbbbbb").write_text("not a folder")
    bad_date = trash / f"{later}-cccccccccccc"
    bad_date.mkdir()
    (bad_date / "meta.json").write_text('{"path": "x.txt", "deleted": "yesterday"}')
    listed = {e["id"]: e for e in fsops.trash_list("rw")["entries"]}
    assert listed[good]["path"] == "Share/old.txt"
    assert not any(i.endswith(("aaaaaaaaaaaa", "bbbbbbbbbbbb")) for i in listed)


@pytest.mark.parametrize("change", ["delete", "move"])
def test_folder_holding_a_mount_is_not_deleted_or_moved(drives, monkeypatch, change):
    mount = shared_mount(drives, monkeypatch, "Docs/Share")
    (mount / "keep.txt").write_text("keep")
    args = ("Docs",) if change == "delete" else ("Docs", "Renamed")
    assert status(getattr(fsops, change), "rw", *args) == 400
    assert (mount / "keep.txt").read_text() == "keep"


def test_trash_inside_a_mount_is_not_an_ordinary_folder(drives, monkeypatch):
    mount = shared_mount(drives, monkeypatch)
    (mount / "old.txt").write_text("recover me")
    out = fsops.delete("rw", "Share/old.txt")
    trash = f"Share/{core.TRASH}"
    assert status(fsops.move, "rw", trash, "Share/renamed") == 400
    assert status(fsops.delete, "rw", f"{trash}/{out['id']}") == 400
    assert status(fsops.make_folder, "rw", f"{trash}/New") == 400
    assert status(core.list_dir, "rw", trash) == 404
    assert core.TRASH not in [e["name"] for e in core.list_dir("rw", "Share", hidden=True)["entries"]]
    assert (mount / core.TRASH / out["id"] / "item").read_text() == "recover me"


def test_mounts_stacked_on_one_folder_list_each_deleted_item_once(drives, monkeypatch):
    mount = shared_mount(drives, monkeypatch)
    with open(core.MOUNTINFO, "a", encoding="utf-8") as table:
        table.write(f"\n23 1 0:23 / {mount} rw - autofs systemd-1 rw")
    (mount / "old.txt").write_text("recover me")
    out = fsops.delete("rw", "Share/old.txt")
    assert [e["id"] for e in fsops.trash_list("rw")["entries"]] == [out["id"]]


def test_drives_sharing_a_mount_restore_to_the_same_place(drives, monkeypatch):
    mount = shared_mount(drives, monkeypatch)
    settings_of(drives["conf"])["roots"].append({"label": "Inner", "path": str(mount), "mode": "write"})
    item = mount / "old.txt"
    item.write_text("recover me")
    out = fsops.delete("rw", "Share/old.txt")
    assert [e["path"] for e in fsops.trash_list("inner")["entries"]] == ["old.txt"]
    fsops.restore("inner", out["id"])
    assert item.read_text() == "recover me"
    out = fsops.delete("inner", "old.txt")
    assert [e["path"] for e in fsops.trash_list("rw")["entries"]] == ["Share/old.txt"]
    fsops.restore("rw", out["id"])
    assert item.read_text() == "recover me"


def test_separate_volume_without_its_own_mount_is_not_written(drives, monkeypatch):
    """A nested btrfs subvolume has its own device but no mount entry, so its trash could not be found again."""
    volume = drives["rw"] / "Volume"
    volume.mkdir()
    enable_mount_writes(drives)
    fake_device(monkeypatch, volume)
    assert status(fsops.make_folder, "rw", "Volume/New") == 400
    assert not (volume / "New").exists()


def test_same_device_bind_mount_keeps_working_with_setting_off(drives, monkeypatch):
    bind = drives["rw"] / "Bind"
    bind.mkdir()
    fake_mount_id(monkeypatch, **{str(bind): 22})
    fsops.make_folder("rw", "Bind/New")
    out = fsops.delete("rw", "Bind/New")
    assert (drives["rw"] / core.TRASH / out["id"] / "item").is_dir()
    assert not (bind / core.TRASH).exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_existing_writable_trash_is_enough_when_the_top_folder_is_not(drives):
    (drives["rw"] / "Docs").mkdir()
    (drives["rw"] / "Docs" / "a.txt").write_text("a")
    (drives["rw"] / core.TRASH).mkdir()
    os.chmod(drives["rw"], 0o555)
    try:
        assert core.list_dir("rw", "Docs")["trash_reason"] is None
        fsops.delete("rw", "Docs/a.txt")
        assert fsops.trash_list("rw")["writable"] is True
    finally:
        os.chmod(drives["rw"], 0o755)


@pytest.mark.parametrize("kind", ["hermes-config", "hermes-soul"])
def test_hermes_drives_ignore_the_mount_setting(kind):
    (root,) = core.parse_roots([{"label": "H", "path": "/srv/h", "type": kind, "mode": "write",
                                 "allow_mount_writes": True}])
    assert root.allow_mount_writes is False


def test_one_unreadable_mount_does_not_hide_the_others(drives, monkeypatch):
    mount = shared_mount(drives, monkeypatch)
    (mount / "old.txt").write_text("recover me")
    out = fsops.delete("rw", "Share/old.txt")
    real = fsops._trash

    def trash(root, mount_parts, create=True):
        if not mount_parts:
            raise PermissionError(13, "Permission denied")
        return real(root, mount_parts, create)
    monkeypatch.setattr(fsops, "_trash", trash)
    assert [e["id"] for e in fsops.trash_list("rw")["entries"]] == [out["id"]]
    fsops.restore("rw", out["id"])
    assert (mount / "old.txt").read_text() == "recover me"


def test_restore_to_another_mount_is_refused_and_keeps_the_item(drives, monkeypatch):
    mount = shared_mount(drives, monkeypatch)
    (mount / "old.txt").write_text("recover me")
    out = fsops.delete("rw", "Share/old.txt")
    assert status(fsops.restore, "rw", out["id"], "old.txt") == 400
    assert not (drives["rw"] / "old.txt").exists()
    fsops.restore("rw", out["id"])
    assert (mount / "old.txt").read_text() == "recover me"
