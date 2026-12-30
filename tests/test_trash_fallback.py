"""Delete where the top of the filesystem cannot hold a trash folder: some servers show a new top-level folder as a
link to another location. The trash then sits in the item's first-level folder."""
from __future__ import annotations

import errno
import os
import sys
import time
from pathlib import Path

import pytest

pkg = sys.modules["advanced_drive"]
core, fsops = pkg.core, pkg.fsops

pytestmark = pytest.mark.skipif(not fsops.CAN_WRITE or not os.path.isdir("/proc/self/fd"),
                                reason="needs a Linux gateway")


@pytest.fixture
def rw(tmp_path, monkeypatch):
    rw = tmp_path / "rw"
    for name in ("Docs/Inner", "Media"):
        (rw / name).mkdir(parents=True)
    (rw / "Docs" / "a.txt").write_text("a")
    (rw / "Docs" / "Inner" / "b.txt").write_text("b")
    (rw / "Media" / "c.txt").write_text("c")
    (rw / "top.txt").write_text("top")
    conf = {"plugins": {"entries": {"advanced-drive": {"settings": {
        "trash_days": 30, "roots": [{"label": "RW", "path": str(rw), "mode": "write"}]}}}}}
    monkeypatch.setattr(core, "_profile_config", lambda: conf)
    monkeypatch.setattr(core, "_root_config", lambda: {})
    return rw


def settings():
    return core._profile_config()["plugins"]["entries"]["advanced-drive"]["settings"]


def linking_top(monkeypatch, *tops, error=False):
    """A new trash folder directly in one of ``tops`` turns into a link to a folder elsewhere. With ``error`` mkdir
    also fails, as FUSE does when the new folder is not a folder. Returns the list of attempts."""
    real, attempts = os.mkdir, []

    def mkdir(name, mode=0o777, *, dir_fd=None):
        parent = Path(os.readlink(f"/proc/self/fd/{dir_fd}")) if dir_fd is not None else None
        if name != core.TRASH or parent not in tops:
            return real(name, mode, dir_fd=dir_fd)
        attempts.append(parent)
        elsewhere = tops[0].parent / f"elsewhere-{len(attempts)}"
        real(elsewhere)
        os.symlink(elsewhere, name, dir_fd=dir_fd)
        if error:
            raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(fsops.os, "mkdir", mkdir)
    return attempts


def refused(fn, *args):
    with pytest.raises(core.DriveError) as err:
        fn(*args)
    return err.value


def paths():
    return sorted(e["path"] for e in fsops.trash_list("rw")["entries"])


def restart():
    """What a new gateway process knows: nothing from memory."""
    fsops._misplaced.clear()
    fsops._scanned.clear()


@pytest.mark.parametrize("error", [False, True])
def test_delete_uses_the_first_level_folder_and_cleans_up_the_top(rw, monkeypatch, error):
    attempts = linking_top(monkeypatch, rw, error=error)
    out = fsops.delete("rw", "Docs/Inner/b.txt")
    assert (rw / "Docs" / core.TRASH / out["id"] / "item").read_text() == "b"
    assert not (rw / "Docs" / "Inner" / "b.txt").exists()
    assert not os.path.lexists(rw / core.TRASH)
    assert len(attempts) == 1
    assert list((rw.parent / "elsewhere-1").iterdir()) == []


def test_entries_in_every_folder_are_listed_restored_and_purged(rw, monkeypatch):
    linking_top(monkeypatch, rw)
    a, b, c = (fsops.delete("rw", p)["id"] for p in ("Docs/a.txt", "Docs/Inner/b.txt", "Media/c.txt"))
    listed = fsops.trash_list("rw")
    assert listed["writable"] is True
    assert paths() == ["Docs/Inner/b.txt", "Docs/a.txt", "Media/c.txt"]
    fsops.restore("rw", c)
    assert (rw / "Media" / "c.txt").read_text() == "c"
    fsops.restore("rw", b)
    assert (rw / "Docs" / "Inner" / "b.txt").read_text() == "b"
    fsops.purge("rw", a)
    assert paths() == []
    assert not (rw / "Docs" / core.TRASH / a).exists()


def age(trash, entry_id):
    old = f"{int(time.time()) - 40 * 86400:010d}-{entry_id[-12:]}"
    (trash / entry_id).rename(trash / old)
    return trash / old


@pytest.mark.parametrize("trigger", ["list", "delete"])
def test_expiry_reaches_every_folder(rw, monkeypatch, trigger):
    linking_top(monkeypatch, rw)
    old = [age(rw / "Docs" / core.TRASH, fsops.delete("rw", "Docs/a.txt")["id"]),
           age(rw / "Media" / core.TRASH, fsops.delete("rw", "Media/c.txt")["id"])]
    if trigger == "list":
        assert paths() == []
    else:
        fsops.delete("rw", "Docs/Inner/b.txt")
    assert not any(p.exists() for p in old)


def test_the_top_is_tried_once_even_after_a_restart(rw, monkeypatch):
    attempts = linking_top(monkeypatch, rw)
    fsops.delete("rw", "Docs/a.txt")
    fsops.delete("rw", "Media/c.txt")
    restart()
    (rw / "Media" / "d.txt").write_text("d")
    assert core.list_dir("rw")["trash_reason"]
    fsops.delete("rw", "Media/d.txt")
    assert len(attempts) == 1


def test_top_level_items_are_refused_and_the_listing_says_so(rw, monkeypatch):
    attempts = linking_top(monkeypatch, rw)
    for item in ("top.txt", "Media"):
        exc = refused(fsops.delete, "rw", item)
        assert exc.status == 400 and "directly in" in exc.message
    assert (rw / "top.txt").read_text() == "top" and (rw / "Media" / "c.txt").exists()
    assert "directly in" in core.list_dir("rw")["trash_reason"]
    assert core.list_dir("rw", "Docs")["trash_reason"] is None
    assert len(attempts) == 1 and not os.path.lexists(rw / core.TRASH)


def test_a_link_left_at_the_top_is_neither_followed_nor_removed(rw, monkeypatch):
    attempts = linking_top(monkeypatch, rw)
    elsewhere = rw.parent / "left"
    elsewhere.mkdir()
    (rw / core.TRASH).symlink_to(elsewhere)
    assert "directly in" in core.list_dir("rw")["trash_reason"]   # known before any delete
    assert core.list_dir("rw", "Docs")["trash_reason"] is None
    fsops.delete("rw", "Docs/a.txt")
    assert paths() == ["Docs/a.txt"]
    assert (rw / core.TRASH).is_symlink() and list(elsewhere.iterdir()) == [] and attempts == []


def test_no_safe_place_refuses_and_the_listing_says_so(rw, monkeypatch):
    attempts = linking_top(monkeypatch, rw, rw / "Docs")
    refused(fsops.delete, "rw", "Docs/a.txt")
    assert (rw / "Docs" / "a.txt").read_text() == "a"
    assert "trash" in core.list_dir("rw", "Docs")["trash_reason"]
    refused(fsops.delete, "rw", "Docs/a.txt")
    assert attempts == [rw, rw / "Docs"]
    assert not os.path.lexists(rw / "Docs" / core.TRASH)


def test_a_passing_error_does_not_move_the_trash(rw, monkeypatch):
    real = os.mkdir

    def mkdir(name, mode=0o777, *, dir_fd=None):
        if name == core.TRASH:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(name, mode, dir_fd=dir_fd)
    monkeypatch.setattr(fsops.os, "mkdir", mkdir)
    refused(fsops.delete, "rw", "Docs/a.txt")
    monkeypatch.setattr(fsops.os, "mkdir", real)
    out = fsops.delete("rw", "Docs/a.txt")
    assert (rw / core.TRASH / out["id"] / "item").exists()


def test_a_passing_error_right_after_mkdir_does_not_move_the_trash(rw, monkeypatch):
    real = os.open

    def busy(name, flags, mode=0o777, *, dir_fd=None):
        if name == core.TRASH:
            raise OSError(errno.EMFILE, "Too many open files")
        return real(name, flags, mode, dir_fd=dir_fd)
    monkeypatch.setattr(fsops.os, "open", busy)
    refused(fsops.delete, "rw", "Docs/a.txt")
    monkeypatch.setattr(fsops.os, "open", real)
    assert not (rw / core.TRASH).exists() and not (rw / "Docs" / core.TRASH).exists()
    out = fsops.delete("rw", "Docs/a.txt")
    assert (rw / core.TRASH / out["id"] / "item").exists()


def test_a_refused_permission_is_not_remembered_across_restarts(rw, monkeypatch):
    real = os.mkdir

    def mkdir(name, mode=0o777, *, dir_fd=None):
        if name == core.TRASH and Path(os.readlink(f"/proc/self/fd/{dir_fd}")) == rw:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(name, mode, dir_fd=dir_fd)
    monkeypatch.setattr(fsops.os, "mkdir", mkdir)
    first = fsops.delete("rw", "Docs/a.txt")
    assert (rw / "Docs" / core.TRASH / first["id"]).is_dir()
    monkeypatch.setattr(fsops.os, "mkdir", real)
    restart()
    fsops.delete("rw", "top.txt")
    assert (rw / core.TRASH).is_dir()
    assert paths() == ["Docs/a.txt", "top.txt"]


def test_first_level_trash_is_hidden_and_not_an_ordinary_folder(rw, monkeypatch):
    linking_top(monkeypatch, rw)
    out = fsops.delete("rw", "Docs/a.txt")
    trash = f"Docs/{core.TRASH}"
    assert core.TRASH not in [e["name"] for e in core.list_dir("rw", "Docs", hidden=True)["entries"]]
    assert refused(core.list_dir, "rw", trash).status == 404
    assert refused(fsops.delete, "rw", f"{trash}/{out['id']}").status == 400
    assert refused(fsops.move, "rw", trash, "Docs/x").status == 400


def test_a_folder_with_deleted_items_can_be_renamed_but_not_buried(rw, monkeypatch):
    linking_top(monkeypatch, rw)
    out = fsops.delete("rw", "Docs/a.txt")
    assert refused(fsops.move, "rw", "Docs", "Media/Docs").status == 400
    fsops.move("rw", "Docs", "Papers")
    assert paths() == ["Papers/a.txt"]
    fsops.restore("rw", out["id"])
    assert (rw / "Papers" / "a.txt").read_text() == "a"
    fsops.move("rw", "Papers", "Media/Papers")


def test_normal_drive_keeps_its_trash_at_the_top(rw):
    out = fsops.delete("rw", "Docs/Inner/b.txt")
    assert [p.name for p in (rw / core.TRASH).iterdir()] == [out["id"]]
    assert not (rw / "Docs" / core.TRASH).exists()
    assert core.list_dir("rw")["trash_reason"] is None
    fsops.delete("rw", "top.txt")
    assert paths() == ["Docs/Inner/b.txt", "top.txt"]


def test_a_nested_drives_own_trash_stays_its_own(rw):
    settings()["roots"].append({"label": "Inner", "path": str(rw / "Docs"), "mode": "write"})
    fsops.delete("inner", "a.txt")
    assert paths() == []
    fsops.delete("rw", "top.txt")
    assert paths() == ["top.txt"]
    assert (rw / core.TRASH).is_dir()


def test_inside_a_mount_the_first_level_folder_of_that_mount_is_used(rw, monkeypatch):
    settings()["roots"][0]["allow_mount_writes"] = True
    mount = rw / "Media"
    (mount / "Films").mkdir()
    (mount / "Films" / "f.txt").write_text("f")
    table = rw.parent / "mountinfo"
    table.write_text(f"22 1 0:22 / {mount} rw - fuse.sshfs share rw\n")
    monkeypatch.setattr(core, "MOUNTINFO", str(table))

    def mount_id(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        return 22 if path == mount or mount in path.parents else 1
    monkeypatch.setattr(fsops, "_mount_id", mount_id)
    linking_top(monkeypatch, mount)
    out = fsops.delete("rw", "Media/Films/f.txt")
    assert (mount / "Films" / core.TRASH / out["id"] / "item").read_text() == "f"
    assert refused(fsops.delete, "rw", "Media/c.txt").status == 400
    fsops.delete("rw", "Docs/a.txt")   # the drive's own filesystem still uses its top
    assert (rw / core.TRASH).is_dir()
    assert paths() == ["Docs/a.txt", "Media/Films/f.txt"]
    fsops.restore("rw", out["id"])
    assert (mount / "Films" / "f.txt").read_text() == "f"
