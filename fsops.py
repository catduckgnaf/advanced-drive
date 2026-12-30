"""File operations for drives whose effective mode is ``write``: new file, new folder, rename, move, copy, delete
to the drive's trash and restore, upload, and saving text in place.

Every operation is refused unless ``core`` resolves the drive's mode to ``write`` (its own ``mode``, else the
``default_mode`` setting); the page hiding a button is not the guard, this module is. Paths are cleaned like
reads (no ``..``, no NUL), and then walked from the drive's real folder one segment at a time with ``O_NOFOLLOW`` directory descriptors: a write never passes through a symlink,
inside the drive or out of it, and into a filesystem mounted inside the drive only when that drive sets
``allow_mount_writes``. A trash folder is never a source or target of an ordinary operation.

No operation leaves a half-done state:

- Text and uploads go to a temp file in the target folder, are fsynced and then renamed into place.
- A save carries the SHA-256 of the bytes the editor opened; a file that changed since is refused with a diff.
- A new name is claimed first (an empty file or folder made with ``O_EXCL`` / ``mkdir``, which fails if the name
  exists) and the item is then renamed over that claim, so nothing is ever overwritten.
- Delete is one rename into ``.advanced-drive-trash/<id>/`` at the top of the drive, or of the mounted filesystem
  that holds the item. Where that top cannot hold a real folder (some servers show a new one as a link to another
  location), the trash sits in the item's first-level folder. Restore is one rename back. Entries older than
  ``trash_days`` are purged.

Writes need a POSIX gateway (``O_NOFOLLOW`` and ``dir_fd`` support). Without it every write is refused.
"""
from __future__ import annotations

import base64
import difflib
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import stat as stat_mod
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import core
from .core import DriveError, Root

CAN_WRITE = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
             and all(fn in os.supports_dir_fd for fn in (os.open, os.mkdir, os.stat, os.unlink, os.rmdir)))
TMP_PREFIX = ".adr-tmp-"
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_NAME_BYTES = 255
MAX_DIFF_LINES = 4000
BAD_NAME = re.compile(r"[/\\\x00-\x1f\x7f]")
TRASH_ID = re.compile(r"^\d{10}-[0-9a-f]{12}$")
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_lock = threading.RLock()
# Empty files in a trash that sits in a first-level folder: the first tells it from the trash of another drive that
# starts at that folder, the second records that the top was tried and cannot hold one, so it is not tried again.
FIRST_LEVEL, NO_TOP = "first-level", "no-top"
# Folders where a trash could not be made: True when it turned out not to be a real folder, which is recorded on
# disk, False when the server refused it, which is only remembered until the gateway restarts.
_misplaced: dict[tuple[str, int], bool] = {}
_scanned: dict[tuple[str, int], set[str]] = {}       # top folder -> its first-level folders that hold a trash


def _mount_id(fd: int) -> Optional[int]:
    """Linux mount identity for an open descriptor, including same-device bind mounts."""
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii", errors="replace") as info:
            for line in info:
                if line.startswith("mnt_id:"):
                    value = line.partition(":")[2].strip()
                    if value.isdecimal():
                        return int(value)
    except OSError:
        return None
    return None


def _mount_points(root: Root) -> list[list[str]]:
    """Folders below the drive's top that are mount points, as path segments, each once (mounts can be stacked).
    Read from the kernel table, not by statting mounts. Raises ``OSError`` where there is no such table."""
    base = Path(os.path.realpath(root.path))
    points = set()
    with open(core.MOUNTINFO, encoding="utf-8", errors="surrogateescape") as fh:
        for line in fh:
            fields = line.split(" ")
            if len(fields) > 5:
                path = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4]))
                if base in path.parents:
                    points.add(path.relative_to(base).parts)
    return [list(parts) for parts in sorted(points)]


class Conflict(DriveError):
    """The file changed since the editor opened it. Nothing was written; ``diff`` shows what is on disk now
    against the text that was going to be saved."""

    def __init__(self, message: str, diff: str = ""):
        super().__init__(409, message)
        self.diff = diff


# --------------------------------------------------------------------------- walking

def _writable(key: str) -> Root:
    roots, _cap = core.config()
    root = core.find_root(roots, key)
    if not root.writable:
        raise DriveError(403, f"{root.label} is read-only (its mode is read)")
    if not CAN_WRITE:
        raise DriveError(501, "writing needs a gateway host with POSIX file APIs")
    return root


def _parts(root: Root, rel: Any, allow_root: bool = False) -> list[str]:
    rel = core.clean_rel(rel)
    parts = rel.split("/") if rel else []
    if not parts and not allow_root:
        raise DriveError(400, "that is the drive itself")
    if core.in_trash(root, parts):
        raise DriveError(400, "the trash is changed only through delete and restore")
    return parts


def check_name(name: Any) -> str:
    """A single file or folder name a write may create."""
    name = "" if name is None else str(name)
    if name in ("", ".", "..") or BAD_NAME.search(name) or name != name.strip():
        raise DriveError(400, "not a usable name")
    if len(name.encode("utf-8", "replace")) > MAX_NAME_BYTES:
        raise DriveError(400, "that name is too long")
    if name == core.TRASH or name.startswith(TMP_PREFIX):
        raise DriveError(400, "that name is reserved")
    return name


class Folder:
    """An open directory descriptor for a folder inside a drive, reached without following any symlink and
    without leaving the drive's filesystem unless the drive sets ``allow_mount_writes``. ``mount_id`` is None
    unless mounts may be entered; ``mount_root_parts`` is the top of the filesystem reached, [] for the drive's
    own. Use as a context manager."""

    def __init__(self, root: Root, parts: list[str], create: bool = False):
        self.root = root
        self.real_root = Path(os.path.realpath(root.path))
        self.parts = list(parts)
        self.fd = -1
        self.mount_id: Optional[int] = None
        self.mount_root_parts: list[str] = []
        try:
            if root.kind == "hermes-soul":
                if not CAN_WRITE:
                    raise DriveError(501, "SOUL reading needs POSIX file APIs")
                # Links above the home are followed (/home is one on some systems); the home itself never is,
                # so swapping it for a link after root validation reaches nothing.
                home = Path(os.path.realpath(root.path.parent)) / root.path.name
                fd = os.open(home.anchor, _DIR | _NOFOLLOW)
                try:
                    for component in home.parts[1:]:
                        nxt = os.open(component, _DIR | _NOFOLLOW, dir_fd=fd)
                        os.close(fd)
                        fd = nxt
                except BaseException:
                    os.close(fd)
                    raise
            else:
                fd = os.open(self.real_root, _DIR)
        except OSError:
            raise DriveError(503, "the drive's folder is not reachable")
        try:
            self.dev = os.fstat(fd).st_dev
            if root.allow_mount_writes:
                self.mount_id = _mount_id(fd)   # None off Linux: mounts are then refused as with the setting off
            for depth, name in enumerate(self.parts):
                try:
                    nxt = os.open(name, _DIR | _NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise DriveError(404, "no such folder")
                    os.mkdir(check_name(name), dir_fd=fd)
                    nxt = os.open(name, _DIR | _NOFOLLOW, dir_fd=fd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR, getattr(errno, "EMLINK", -1)):
                        raise DriveError(400, "a folder on that path is a link or not a folder; links are not written through")
                    raise
                os.close(fd)
                fd = nxt
                dev = os.fstat(fd).st_dev
                mount_id = _mount_id(fd) if self.mount_id is not None else None
                if mount_id != self.mount_id and mount_id is not None:
                    self.dev, self.mount_id, self.mount_root_parts = dev, mount_id, self.parts[:depth + 1]
                elif dev != self.dev or mount_id != self.mount_id:
                    # With the setting on, this is a volume without a mount of its own (a btrfs subvolume): no
                    # mount table names it, so a trash in it could not be found again.
                    raise DriveError(400, "another filesystem is on that path; the drive does not write into it"
                                     if root.allow_mount_writes else
                                     "another filesystem is mounted on that path; the drive does not write into it "
                                     "unless writes inside mounted filesystems are allowed for it")
            self.fd = fd
        except BaseException:
            os.close(fd)
            raise

    @property
    def path(self) -> Path:
        """The folder's real path (literal: no symlink lies on it)."""
        return self.real_root.joinpath(*self.parts)

    def lstat(self, name: str) -> Optional[os.stat_result]:
        try:
            return os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def __enter__(self) -> "Folder":
        return self

    def __exit__(self, *exc) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


def _target(root: Root, rel: Any, create_parents: bool = False) -> tuple[Folder, str]:
    parts = _parts(root, rel)
    return Folder(root, parts[:-1], create=create_parents), parts[-1]


def folder_refusal(root: Root, rel: Any = "") -> Optional[str]:
    """Why a write in folder ``rel`` would be refused, or ``None``. It opens the folder the way a write does, so
    the page offers no button for a write that a link, another filesystem or the folder's permissions stop."""
    if not root.writable:
        return f"{root.label} is read-only"
    if not CAN_WRITE:
        return "writing needs a gateway host with POSIX file APIs"
    try:
        with Folder(root, _parts(root, rel, allow_root=True)) as folder:
            if os.access(".", os.W_OK | os.X_OK, dir_fd=folder.fd):
                return None
    except DriveError as exc:
        return exc.message
    except OSError:
        pass
    return "the gateway user cannot write to this folder"


def trash_refusal(root: Root, rel: Any = "") -> Optional[str]:
    """Why Delete would be refused in folder ``rel``, or ``None``. Creates nothing."""
    try:
        with Folder(root, _parts(root, rel, allow_root=True)) as folder:
            mount_parts = folder.mount_root_parts
        _trash_place(root, mount_parts, folder.parts[len(mount_parts):])
        return None
    except DriveError as exc:
        return exc.message
    except OSError:
        return "the gateway user cannot write to this drive's trash folder"


def _key(folder: Folder) -> tuple[str, int]:
    return str(folder.path), folder.dev


def _holder_refusal(folder: Folder) -> Optional[str]:
    """Why ``folder`` cannot hold a trash, as far as can be told without creating one, or ``None``."""
    st = folder.lstat(core.TRASH)
    if st is None:
        lasting = _misplaced.get(_key(folder))
        if lasting is not None:
            return ("the server does not keep a real trash folder there" if lasting else
                    "the server refused to make a trash folder there")
    elif not _is_dir(st) or st.st_dev != folder.dev or _is_mount(folder, core.TRASH):
        return "the trash folder is a link or on another filesystem"
    if (os.access(".", os.W_OK | os.X_OK, dir_fd=folder.fd) if st is None else
            os.access(core.TRASH, os.R_OK | os.W_OK | os.X_OK, dir_fd=folder.fd)):
        return None
    return "the gateway user cannot write to this drive's trash folder"


def _trash_place(root: Root, mount_parts: list[str], inside: list[str]) -> list[str]:
    """The folder whose trash takes an item from folder ``inside`` (relative to the top of its filesystem): that top
    or, where it cannot hold a trash, the first-level folder. Raises when neither can."""
    with Folder(root, mount_parts) as top:
        if top.lstat(core.TRASH) is None:
            _first_level(top)   # may know from an earlier run that the top was tried
        why = _holder_refusal(top)
        if why is None:
            return mount_parts
        if not inside:
            raise DriveError(400, f"items directly in this folder cannot be moved to the trash: {why}")
        if inside[0] in core._mounts_in(top.path):
            raise DriveError(400, "the trash cannot be used: another filesystem is mounted on that path")
        if not os.access(".", os.R_OK, dir_fd=top.fd):
            raise DriveError(403, "the trash cannot be used: the gateway user cannot list the drive's top folder")
    with Folder(root, mount_parts + inside[:1]) as first:
        why = _holder_refusal(first)
    if why is not None:
        raise DriveError(400, f"the trash in {inside[0]} cannot be used: {why}")
    return mount_parts + inside[:1]


def _has(folder: Folder, path: str) -> bool:
    try:
        os.stat(path, dir_fd=folder.fd, follow_symlinks=False)
        return True
    except OSError:
        return False


def _marked(folder: Folder, name: str, mark: str) -> bool:
    """Whether folder ``name`` in ``folder`` holds a real trash folder with the file ``mark`` in it."""
    try:
        st = os.stat(f"{name}/{core.TRASH}", dir_fd=folder.fd, follow_symlinks=False)
    except OSError:
        return False
    return _is_dir(st) and _has(folder, f"{name}/{core.TRASH}/{mark}")


def _first_level(top: Folder, fresh: bool = False) -> set[str]:
    """Names of the folders directly in ``top`` that hold a trash for it. Read once per process unless ``fresh``.
    Mounted folders are skipped: they have their own top, and a dead one could hang."""
    if top.root.kind == "hermes-config":
        return set()   # nothing is deleted there
    key = _key(top)
    known = None if fresh else _scanned.get(key)   # one read: a rename may clear the cache meanwhile
    if known is not None:
        return known
    names = set()
    try:
        mounts = core._mounts_in(top.path)
        with os.scandir(top.fd) as entries:
            for e in entries:
                if e.name == core.TRASH or e.name in mounts or not e.is_dir(follow_symlinks=False):
                    continue
                if _marked(top, e.name, FIRST_LEVEL):
                    names.add(e.name)
                    if _marked(top, e.name, NO_TOP):
                        _misplaced[key] = True
    except OSError:
        return _scanned.get(key, set())
    _scanned[key] = names
    return names


def write_access(root: Root, rel: Any) -> dict:
    """What a listing tells the page about writes in the folder it shows."""
    reason = folder_refusal(root, rel)
    return {"writable": reason is None, "readonly_reason": reason,
            "trash_reason": trash_refusal(root, rel) if reason is None else None}


def _fsync_dir(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError:
        pass  # some network filesystems refuse fsync on a directory


def _tmp_name() -> str:
    return f"{TMP_PREFIX}{secrets.token_hex(8)}"


def _write_tmp(folder: Folder, data: bytes, mode: int = 0o644) -> str:
    tmp = _tmp_name()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | getattr(os, "O_CLOEXEC", 0), mode,
                 dir_fd=folder.fd)
    try:
        with os.fdopen(fd, "wb", closefd=False) as fh:
            fh.write(data)
            fh.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
    except BaseException:
        _unlink_quiet(folder, tmp)
        raise
    finally:
        os.close(fd)
    return tmp


def _unlink_quiet(folder: Folder, name: str) -> None:
    try:
        os.unlink(name, dir_fd=folder.fd)
    except OSError:
        pass


def _claim(folder: Folder, name: str, is_dir: bool) -> None:
    """Take ``name`` in ``folder`` with an empty placeholder; fails if anything already has the name."""
    try:
        if is_dir:
            os.mkdir(name, 0o755, dir_fd=folder.fd)
        else:
            os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=folder.fd))
    except FileExistsError:
        raise DriveError(409, f"something named {name} is already there")


def _unclaim(folder: Folder, name: str, is_dir: bool) -> None:
    try:
        if is_dir:
            os.rmdir(name, dir_fd=folder.fd)
        else:
            st = folder.lstat(name)
            if st is not None and stat_mod.S_ISREG(st.st_mode) and st.st_size == 0:
                os.unlink(name, dir_fd=folder.fd)
    except OSError:
        pass


def _place(src: Folder, src_name: str, dst: Folder, dst_name: str, is_dir: bool) -> None:
    """Rename ``src_name`` to ``dst_name`` without overwriting anything: claim the name, rename over the claim."""
    _claim(dst, dst_name, is_dir)
    try:
        os.rename(src_name, dst_name, src_dir_fd=src.fd, dst_dir_fd=dst.fd)
    except OSError as exc:
        _unclaim(dst, dst_name, is_dir)
        if exc.errno == errno.EXDEV:
            raise DriveError(400, "that crosses into another filesystem")
        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
            raise DriveError(409, f"something named {dst_name} appeared meanwhile")
        raise
    _fsync_dir(dst.fd)
    if src.fd != dst.fd:
        _fsync_dir(src.fd)


def _is_dir(st: os.stat_result) -> bool:
    return stat_mod.S_ISDIR(st.st_mode)


def _is_mount(folder: Folder, name: str) -> bool:
    """Whether ``name`` is itself a mount point. Only asked where mounts may be entered; elsewhere the device
    number decides, as it always did."""
    if folder.mount_id is None:
        return False
    fd = os.open(name, os.O_PATH | _NOFOLLOW | os.O_CLOEXEC, dir_fd=folder.fd)   # needs no read permission
    try:
        return _mount_id(fd) != folder.mount_id
    finally:
        os.close(fd)


def _existing(folder: Folder, name: str) -> os.stat_result:
    st = folder.lstat(name)
    if st is None:
        raise DriveError(404, "not found")
    if (_is_dir(st) and st.st_dev != folder.dev) or _is_mount(folder, name):
        raise DriveError(400, "that folder is another filesystem's mount point; the drive does not change it")
    return st


def _refuse_holding_mount(folder: Folder, name: str) -> None:
    """Refuse to take away a folder with a mount somewhere inside: the mount would go along, and emptying the
    trash would then delete what the mounted filesystem holds."""
    if folder.mount_id is None:
        return
    try:
        points = _mount_points(folder.root)
    except OSError:
        raise DriveError(503, "cannot check that folder for mounted filesystems")
    parts = folder.parts + [name]
    if any(point[:len(parts)] == parts for point in points):
        raise DriveError(400, "another filesystem is mounted inside that folder; the drive does not move or delete it")


def _refuse_holding_trash(folder: Folder, name: str, st: os.stat_result) -> None:
    """Refuse to take a first-level folder away with deleted items in its trash: they could not be found again."""
    if folder.parts != folder.mount_root_parts or not _is_dir(st) or not _marked(folder, name, FIRST_LEVEL):
        return
    with _trash(folder.root, folder.parts + [name], create=False) as trash:
        if any(TRASH_ID.match(n) for n in os.listdir(trash.fd)):
            raise DriveError(400, "that folder's trash still holds deleted items; restore or remove them first")


def _guard(fn):
    def run(*args, **kwargs):
        with _lock:
            try:
                return fn(*args, **kwargs)
            except DriveError:
                raise
            except PermissionError:
                raise DriveError(403, "permission denied on the gateway host")
            except OSError as exc:
                raise DriveError(500, f"the operation failed: {exc.strerror or exc}")
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


def _config_drive_refuses(root: Root, what: str) -> None:
    if root.kind == "hermes-config":
        raise DriveError(403, f"the Hermes config drive only edits files in place; it does not {what}")


# --------------------------------------------------------------------------- text

def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def diff(old: str, new: str, name: str) -> str:
    lines = list(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                      fromfile=f"{name} (on disk)", tofile=f"{name} (yours)"))
    if len(lines) > MAX_DIFF_LINES:
        lines = lines[:MAX_DIFF_LINES] + [f"... {len(lines) - MAX_DIFF_LINES} more lines\n"]
    return "".join(l if l.endswith("\n") else l + "\n" for l in lines)


def _decode(raw: bytes) -> tuple[str, bool]:
    try:
        return raw.decode("utf-8"), True
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), False


def _real_rel(root: Root, target: Path) -> str:
    """``target`` (already resolved and confined) as a path inside the drive's real folder."""
    real_root = Path(os.path.realpath(root.path))
    return "" if target == real_root else target.relative_to(real_root).as_posix()


def read_text(key: str, rel: Any) -> dict:
    """A text file to show or edit: its text (masked on the config drive), the SHA-256 of its bytes (the
    conflict check's base) and whether this drive lets it be saved, with the reason when not."""
    root, target, rel = core.locate(key, rel)
    try:
        st = target.stat()
    except OSError:
        raise DriveError(404, "file not found")
    if not stat_mod.S_ISREG(st.st_mode):
        raise DriveError(404, "not a file")
    if st.st_size > MAX_TEXT_BYTES:
        raise DriveError(413, "file exceeds the 2 MiB text limit")
    if root.kind == "hermes-soul":
        if not CAN_WRITE:  # O_NOFOLLOW and directory descriptors are required for a safe read too.
            raise DriveError(501, "SOUL reading needs POSIX file APIs")
        with Folder(root, []) as folder:
            found = _read_leaf(folder, "SOUL.md")
        if found is None:
            raise DriveError(404, "file not found")
        raw, st = found
    else:
        try:
            with open(target, "rb") as fh:
                raw = fh.read(MAX_TEXT_BYTES + 1)
        except PermissionError:
            raise DriveError(403, "permission denied")
    if b"\x00" in raw[:8192]:
        raise DriveError(415, "not a text file")
    text, clean = _decode(raw)
    reason = None
    if not root.writable:
        reason = f"{root.label} is read-only"
    elif not CAN_WRITE:
        reason = "writing needs a gateway host with POSIX file APIs"
    elif not clean:
        reason = "not valid UTF-8, so it is not edited here"
    elif str(target) != str(Path(os.path.realpath(root.path)).joinpath(*rel.split("/"))):
        reason = "reached through a link; links are not written through"
    else:
        reason = folder_refusal(root, rel.rpartition("/")[0])
    hidden = 0
    if root.kind == "hermes-config":
        from . import configdrive
        # A link to a generated file names that file's source, which says more than "a link".
        reason = configdrive.generated_note(_real_rel(root, target)) or reason or configdrive.generated_note(rel)
        # SOUL.md is prose, not settings. A name that is, or leads to, a settings file is always masked.
        if any(name.lower().endswith(configdrive.CONFIG_EXT) for name in (rel, _real_rel(root, target))):
            text, hidden = configdrive.mask(text, rel)
    return {"root": root.key, "path": rel, "text": text, "sha256": sha256(raw), "size": st.st_size,
            "mtime": st.st_mtime, "editable": reason is None, "readonly_reason": reason, "hidden": hidden,
            "type": root.kind}


def _read_leaf(folder: Folder, name: str) -> Optional[tuple[bytes, os.stat_result]]:
    try:
        fd = os.open(name, os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0),
                     dir_fd=folder.fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise DriveError(400, "that file is a link; links are not written through")
        raise
    try:
        st = os.fstat(fd)
        if not stat_mod.S_ISREG(st.st_mode) or (folder.root.kind == "hermes-soul" and st.st_nlink != 1):
            raise DriveError(400, "not a private regular file")
        if st.st_size > MAX_TEXT_BYTES:
            raise DriveError(413, "file exceeds the 2 MiB text limit")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw = fh.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES:
            raise DriveError(413, "file exceeds the 2 MiB text limit")
        return raw, st
    finally:
        os.close(fd)


def _conflict(root: Root, rel: str, current: Optional[bytes], text: str, message: str) -> Conflict:
    """A Conflict whose diff is the file on disk now (masked on the config drive) against the editor's text."""
    now = _decode(current)[0] if current is not None else ""
    if root.kind == "hermes-config":
        from . import configdrive
        now, _n = configdrive.mask(now, rel)
    return Conflict(message, diff(now, text, rel))


def _prepare(root: Root, rel: str, text: Any, base: Optional[str], current: Optional[bytes]) -> bytes:
    """The bytes to write, after the conflict check and (on the config drive) unmasking and validation."""
    if not isinstance(text, str) or "\x00" in text:
        raise DriveError(400, "not text")
    if base is not None:
        if current is None:
            raise Conflict("the file was moved or removed since you opened it")
        if sha256(current) != base:
            raise _conflict(root, rel, current, text, "the file changed on disk since you opened it; nothing was saved")
    if root.kind == "hermes-config":
        from . import configdrive
        text = configdrive.check_write(rel, None if current is None else _decode(current)[0], text)
    if current is not None:
        old, clean = _decode(current)
        if not clean:
            raise DriveError(415, "the file is not valid UTF-8, so it is not edited here")
        if b"\r\n" in current and "\r\n" not in text:
            text = text.replace("\n", "\r\n")  # keep a Windows-style file Windows-style
    data = text.encode("utf-8")
    if len(data) > MAX_TEXT_BYTES:
        raise DriveError(413, "the text exceeds the 2 MiB limit")
    return data


@_guard
def save_text(key: str, rel: Any, text: Any, base: Optional[str] = None, create: bool = False) -> dict:
    """Write ``text`` to ``rel``. ``create=True`` makes a new file and refuses an existing name. Otherwise
    ``base`` (the ``sha256`` ``read_text`` returned) must still match the file, or ``Conflict`` is raised and
    nothing is written. Temp file in the same folder, fsync, rename."""
    root = _writable(key)
    if create:
        _config_drive_refuses(root, "create files")
    elif not (isinstance(base, str) and re.fullmatch(r"[0-9a-f]{64}", base)):
        raise DriveError(400, "missing the file's version; reload it first")
    rel = core.clean_rel(rel)
    if root.kind == "hermes-config":
        from . import configdrive
        if not rel or not configdrive.visible(rel, False):
            raise DriveError(404, "not found")
        if not create:
            _r, target, _rel = core.locate(key, rel)   # what a link reaches: a generated file stays read-only
            note = configdrive.generated_note(_real_rel(root, target))
            if note:
                raise DriveError(403, note)
    folder, name = _target(root, rel)
    check_name(name)
    with folder:
        if create:
            if folder.lstat(name) is not None:
                raise DriveError(409, f"something named {name} is already there")
            current, before = None, None
        else:
            found = _read_leaf(folder, name)
            current, before = found if found else (None, None)
        data = _prepare(root, rel, text, None if create else base, current)
        mode = stat_mod.S_IMODE(before.st_mode) if before is not None else 0o644
        tmp = _write_tmp(folder, data, mode)
        try:
            if create:
                _place(folder, tmp, folder, name, False)
            else:
                again = _read_leaf(folder, name)   # last look, right before the swap
                if again is None or sha256(again[0]) != base:
                    raise _conflict(root, rel, again[0] if again else None, text,
                                    "the file changed on disk while saving; nothing was saved")
                os.replace(tmp, name, src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
                _fsync_dir(folder.fd)
        finally:
            _unlink_quiet(folder, tmp)
        st = folder.lstat(name)
    out = {"ok": True, "path": rel, "sha256": sha256(data), "size": len(data), "mtime": st.st_mtime if st else None}
    if root.kind == "hermes-config" and not create:
        # The saved file numbers its hidden values afresh: the editor has to continue from this text, or its old
        # numbers would put another secret's value back on the next save.
        from . import configdrive
        out["text"], out["hidden"] = configdrive.mask(data.decode("utf-8"), rel)
    return out


def check_text(key: str, rel: Any, text: Any, base: Optional[str] = None) -> dict:
    """What a save would do, without writing: the diff against the file on disk (masked on the config drive),
    whether the text parses (YAML and JSON), and whether the file changed since ``base``."""
    root, target, rel = core.locate(key, rel)
    if root.kind == "hermes-soul":
        raise DriveError(403, "SOUL drives are read-only")
    if not isinstance(text, str):
        raise DriveError(400, "not text")
    try:
        with open(target, "rb") as fh:
            raw = fh.read(MAX_TEXT_BYTES + 1)
    except FileNotFoundError:
        raw = None
    except OSError:
        raise DriveError(404, "file not readable")
    from . import configdrive
    now = _decode(raw)[0] if raw is not None else ""
    error = None
    if root.kind == "hermes-config":
        now, _n = configdrive.mask(now, rel)
        try:
            configdrive.check_write(rel, _decode(raw)[0] if raw is not None else None, text)
        except DriveError as exc:
            error = exc.message
    else:
        error = configdrive.parse_error(text, rel)
    return {"ok": True, "path": rel, "diff": diff(now, text, rel), "valid": error is None, "error": error,
            "changed": raw is not None and base is not None and sha256(raw) != base,
            "blocking": root.kind == "hermes-config" and error is not None}


# --------------------------------------------------------------------------- folders, names, copies

@_guard
def make_folder(key: str, rel: Any) -> dict:
    root = _writable(key)
    _config_drive_refuses(root, "make folders")
    folder, name = _target(root, rel)
    check_name(name)
    with folder:
        try:
            os.mkdir(name, 0o755, dir_fd=folder.fd)
        except FileExistsError:
            raise DriveError(409, f"something named {name} is already there")
        _fsync_dir(folder.fd)
    return {"ok": True, "path": core.clean_rel(rel)}


@_guard
def move(key: str, rel: Any, to: Any) -> dict:
    """Move or rename ``rel`` to the full path ``to``. Refuses an existing target and a folder moved into
    itself, and a move from one filesystem to another."""
    root = _writable(key)
    _config_drive_refuses(root, "move or rename files")
    src_parts, dst_parts = _parts(root, rel), _parts(root, to)
    check_name(dst_parts[-1])
    if dst_parts[:len(src_parts)] == src_parts:
        raise DriveError(400, "a folder cannot go inside itself")
    with Folder(root, src_parts[:-1]) as src:
        st = _existing(src, src_parts[-1])
        _refuse_holding_mount(src, src_parts[-1])
        with Folder(root, dst_parts[:-1]) as dst:
            if src.mount_id != dst.mount_id:
                raise DriveError(400, "moving between filesystems is not supported; copy the item, then move it to trash")
            if dst.parts != dst.mount_root_parts:
                _refuse_holding_trash(src, src_parts[-1], st)
            _place(src, src_parts[-1], dst, dst_parts[-1], _is_dir(st))
            _scanned.clear()   # a first-level folder may have a new name
    return {"ok": True, "path": "/".join(dst_parts)}


def _copy_ignore(dev: int):
    def ignore(folder: str, names: list[str]) -> set[str]:
        skip = set()
        for n in names:
            p = os.path.join(folder, n)
            try:
                st = os.lstat(p)
            except OSError:
                skip.add(n)
                continue
            if stat_mod.S_ISLNK(st.st_mode) or st.st_dev != dev or n == core.TRASH or n.startswith(TMP_PREFIX):
                skip.add(n)   # links and other filesystems are not copied
        return skip
    return ignore


@_guard
def copy(key: str, rel: Any, to: Any) -> dict:
    """Copy ``rel`` to the full path ``to``. A folder is copied whole, leaving out links and anything on another
    filesystem, into a temp folder first and then renamed into place."""
    root = _writable(key)
    _config_drive_refuses(root, "copy files")
    src_parts, dst_parts = _parts(root, rel), _parts(root, to)
    check_name(dst_parts[-1])
    if dst_parts[:len(src_parts)] == src_parts:
        raise DriveError(400, "a folder cannot be copied into itself")
    with Folder(root, src_parts[:-1]) as src, Folder(root, dst_parts[:-1]) as dst:
        st = _existing(src, src_parts[-1])
        if stat_mod.S_ISLNK(st.st_mode):
            raise DriveError(400, "links are not copied")
        tmp = _tmp_name()
        if _is_dir(st):
            try:
                shutil.copytree(src.path / src_parts[-1], dst.path / tmp, symlinks=True,
                                ignore=_copy_ignore(src.dev))
                _place(dst, tmp, dst, dst_parts[-1], True)
            finally:
                if (dst.path / tmp).exists():
                    shutil.rmtree(dst.path / tmp, ignore_errors=True)
        else:
            fd = os.open(src_parts[-1], os.O_RDONLY | _NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=src.fd)
            try:
                out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, stat_mod.S_IMODE(st.st_mode),
                              dir_fd=dst.fd)
                try:
                    with os.fdopen(fd, "rb", closefd=False) as fin, os.fdopen(out, "wb", closefd=False) as fout:
                        shutil.copyfileobj(fin, fout, 1024 * 1024)
                        fout.flush()
                        os.fsync(out)
                finally:
                    os.close(out)
            finally:
                os.close(fd)
            try:
                _place(dst, tmp, dst, dst_parts[-1], False)
            finally:
                _unlink_quiet(dst, tmp)
    return {"ok": True, "path": "/".join(dst_parts)}


@_guard
def upload(key: str, folder_rel: Any, name: Any, content_b64: Any) -> dict:
    """Store an uploaded file (base64) as ``folder_rel/name``. Refuses an existing name."""
    root = _writable(key)
    _config_drive_refuses(root, "take uploads")
    name = check_name(name)
    if not isinstance(content_b64, str) or len(content_b64) > (MAX_UPLOAD_BYTES * 4) // 3 + 8:
        raise DriveError(413, "uploads are limited to 25 MiB")
    try:
        data = base64.b64decode(content_b64, validate=True)
    except ValueError:
        raise DriveError(400, "the upload is not valid base64")
    if len(data) > MAX_UPLOAD_BYTES:
        raise DriveError(413, "uploads are limited to 25 MiB")
    parts = _parts(root, folder_rel, allow_root=True)
    with Folder(root, parts) as folder:
        tmp = _write_tmp(folder, data)
        try:
            _place(folder, tmp, folder, name, False)
        finally:
            _unlink_quiet(folder, tmp)
    return {"ok": True, "path": "/".join(parts + [name]), "size": len(data)}


# --------------------------------------------------------------------------- trash

class _Unusable(DriveError):
    """A folder that cannot hold a trash, as opposed to an error that may pass. ``lasting`` is False when the
    server refused it, which a change of permissions can fix."""

    lasting = True


def _make_trash(folder: Folder) -> bool:
    """Make the trash folder in ``folder`` if nothing has that name; whether this call made it."""
    if folder.lstat(core.TRASH) is not None:
        return False
    try:
        os.mkdir(core.TRASH, 0o700, dir_fd=folder.fd)
    except FileExistsError:
        return False
    except OSError:
        # FUSE reports an error for a folder that was made but shows up as something else.
        if folder.lstat(core.TRASH) is None:
            raise
    return True


def _unmake_trash(folder: Folder) -> None:
    """Take back what ``_make_trash`` just made: an empty folder, or the link it turned into (never its target)."""
    try:
        st = folder.lstat(core.TRASH)
        if st is not None and stat_mod.S_ISLNK(st.st_mode):
            try:
                os.unlink(core.TRASH, dir_fd=folder.fd)
                return
            except OSError:
                pass   # the server may only take it away as the folder it was made as
        os.rmdir(core.TRASH, dir_fd=folder.fd)   # never follows a link, and only an empty folder goes
    except OSError:
        pass   # what stays is seen by the next delete, which does not try again


def _trash(root: Root, parts: list[str], create: bool = True) -> Folder:
    """The trash in folder ``parts``: the top of the drive (``[]``) or of a filesystem mounted inside it, or a
    first-level folder. Without ``create`` a missing one is a 404."""
    folder = Folder(root, parts)
    made, fd = False, -1
    try:
        try:
            made = create and _make_trash(folder)
            fd = os.open(core.TRASH, _DIR | _NOFOLLOW, dir_fd=folder.fd)
        except OSError as exc:
            wrong = exc.errno in (errno.ELOOP, errno.ENOTDIR, getattr(errno, "EMLINK", -1))
            if not create and (wrong or exc.errno == errno.ENOENT):
                raise DriveError(404, "that entry is no longer in the trash")
            denied = exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS)
            if create and (wrong or denied or (made and exc.errno == errno.ENOENT)):
                unusable = _Unusable(500, "the trash folder could not be opened")
                unusable.lasting = not denied
                raise unusable
            raise DriveError(500, "the trash folder could not be opened")
        if os.fstat(fd).st_dev != folder.dev or (folder.mount_id is not None and _mount_id(fd) != folder.mount_id):
            raise _Unusable(400, "the trash folder is on another filesystem")
    except BaseException as exc:
        if fd >= 0:
            os.close(fd)
        if made:
            _unmake_trash(folder)
        if create and isinstance(exc, _Unusable):
            _misplaced[_key(folder)] = exc.lasting
        folder.__exit__()
        raise
    os.close(folder.fd)
    folder.fd, folder.parts = fd, parts + [core.TRASH]
    return folder


def _trash_for(root: Root, mount_parts: list[str], inside: list[str]) -> Folder:
    """The trash that takes an item from folder ``inside`` of the filesystem at ``mount_parts``, made if missing."""
    for _attempt in range(3):   # the top, then the first-level folder, then the reason neither works
        place = _trash_place(root, mount_parts, inside)
        try:
            trash = _trash(root, place)
        except _Unusable:
            continue
        if place != mount_parts:
            try:
                _mark(root, mount_parts, trash)
            except BaseException:
                trash.__exit__()
                with Folder(root, place) as folder:
                    _unmake_trash(folder)   # only succeeds while it is empty
                raise
        return trash
    raise DriveError(500, "the trash folder could not be opened")


def _mark(root: Root, mount_parts: list[str], trash: Folder) -> None:
    """Record in a first-level folder's trash what it is, before anything goes into it."""
    with Folder(root, mount_parts) as top:
        marks = [FIRST_LEVEL] + ([NO_TOP] if _misplaced.get(_key(top)) else [])
        for name in marks:
            try:
                os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=trash.fd))
            except FileExistsError:
                pass
        _scanned[_key(top)] = _first_level(top) | {trash.parts[-2]}


def _trash_roots(root: Root) -> list[list[str]]:
    """The tops of the filesystems this drive writes to: its own and, with ``allow_mount_writes``, each mount."""
    if not root.allow_mount_writes:
        return [[]]
    try:
        return [[], *_mount_points(root)]
    except OSError:
        return [[]]


def _trash_places(root: Root, mount_parts: list[str], fresh: bool = True) -> list[list[str]]:
    """Every folder that can hold a trash for the filesystem at ``mount_parts``: its top, then first-level ones."""
    try:
        with Folder(root, mount_parts) as top:
            return [mount_parts] + [mount_parts + [name] for name in sorted(_first_level(top, fresh))]
    except (DriveError, OSError):
        return [mount_parts]


def _find_trash(root: Root, entry_id: Any) -> Folder:
    """The trash folder that holds ``entry_id``."""
    if not isinstance(entry_id, str) or not TRASH_ID.match(entry_id):
        raise DriveError(400, "not a trash entry")
    failed: Optional[DriveError] = None
    for mount_parts in _trash_roots(root):
        for place in _trash_places(root, mount_parts):
            try:
                trash = _trash(root, place, create=False)
            except (DriveError, OSError) as exc:
                if isinstance(exc, DriveError) and exc.status != 404 and not root.allow_mount_writes:
                    failed = failed or exc
                continue   # one unreadable place must not hide the others
            if _has(trash, entry_id):
                return trash
            trash.__exit__()
    raise failed or DriveError(404, "that entry is no longer in the trash")


def _entry(trash: Folder, entry_id: Any) -> tuple[Folder, dict]:
    if not isinstance(entry_id, str) or not TRASH_ID.match(entry_id):
        raise DriveError(400, "not a trash entry")
    try:
        fd = os.open(entry_id, _DIR | _NOFOLLOW, dir_fd=trash.fd)
    except FileNotFoundError:
        raise DriveError(404, "that entry is no longer in the trash")
    entry = Folder.__new__(Folder)
    entry.root, entry.real_root, entry.parts, entry.fd, entry.dev = (
        trash.root, trash.real_root, trash.parts + [entry_id], fd, trash.dev)
    meta = _read_meta(entry)
    if meta is None:
        entry.__exit__()
        raise DriveError(404, "that trash entry is incomplete")
    # Stored relative to the folder that holds the trash, so another drive on the same mount reads it correctly.
    meta["path"] = "/".join(trash.parts[:-1] + [meta["path"]])
    return entry, meta


def _read_meta(entry: Folder) -> Optional[dict]:
    try:
        fd = os.open("meta.json", os.O_RDONLY | _NOFOLLOW, dir_fd=entry.fd)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            meta = json.loads(fh.read(65536).decode("utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return meta if isinstance(meta, dict) and isinstance(meta.get("path"), str) else None


def _purge_expired(trash: Folder, days: int, now: float) -> None:
    limit = now - days * 86400
    for entry_id in os.listdir(trash.fd):
        m = TRASH_ID.match(entry_id)
        if m and int(entry_id[:10]) < limit:
            shutil.rmtree(entry_id, dir_fd=trash.fd, ignore_errors=True)


def _purge_expired_elsewhere(root: Root, mount_parts: list[str], done: list[str], days: int, now: float) -> None:
    """The same for the other places on this filesystem that are known to hold a trash."""
    for place in _trash_places(root, mount_parts, fresh=False):
        if place != done:
            try:
                with _trash(root, place, create=False) as trash:
                    _purge_expired(trash, days, now)
            except (DriveError, OSError):
                pass   # the item is already in the trash; an old one there waits for the next time


@_guard
def delete(key: str, rel: Any) -> dict:
    """Move ``rel`` into the trash on its own filesystem (one rename); returns the trash entry's id."""
    root = _writable(key)
    _config_drive_refuses(root, "delete files")
    parts = _parts(root, rel)
    now = time.time()
    with Folder(root, parts[:-1]) as parent:
        st = _existing(parent, parts[-1])
        _refuse_holding_mount(parent, parts[-1])
        mount_parts = parent.mount_root_parts
        with _trash_for(root, mount_parts, parent.parts[len(mount_parts):]) as trash:
            _refuse_holding_trash(parent, parts[-1], st)
            place = trash.parts[:-1]
            entry_id = f"{int(now):010d}-{secrets.token_hex(6)}"
            os.mkdir(entry_id, 0o700, dir_fd=trash.fd)
            efd = os.open(entry_id, _DIR | _NOFOLLOW, dir_fd=trash.fd)
            try:
                meta = {"path": "/".join(parts[len(place):]), "deleted": now, "dir": _is_dir(st),
                        "size": None if _is_dir(st) else st.st_size}
                mfd = os.open("meta.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=efd)
                with os.fdopen(mfd, "w", encoding="utf-8") as fh:
                    json.dump(meta, fh)
                    fh.flush()
                    os.fsync(fh.fileno())
                try:
                    os.rename(parts[-1], "item", src_dir_fd=parent.fd, dst_dir_fd=efd)
                except OSError:
                    shutil.rmtree(entry_id, dir_fd=trash.fd, ignore_errors=True)
                    raise
                _fsync_dir(efd)
                _fsync_dir(parent.fd)
            finally:
                os.close(efd)
            _purge_expired(trash, core.trash_days(), now)
        _purge_expired_elsewhere(root, mount_parts, place, core.trash_days(), now)
    return {"ok": True, "id": entry_id, "path": "/".join(parts)}


@_guard
def trash_list(key: str) -> dict:
    """What is in the drive's trash, newest first, with when each entry is purged."""
    roots, _cap = core.config()
    root = core.find_root(roots, key)
    days = core.trash_days()
    if root.kind == "hermes-soul" or not CAN_WRITE:
        return {"ok": True, "entries": [], "days": days, "writable": False}
    out: list[dict] = []
    writable = False
    places = [place for mount_parts in _trash_roots(root) for place in _trash_places(root, mount_parts)]
    for place in places:
        try:
            if root.writable and not writable:
                with Folder(root, place) as holder:
                    writable = _holder_refusal(holder) is None
            with _trash(root, place, create=False) as trash:
                if root.writable:
                    _purge_expired(trash, days, time.time())
                for entry_id in os.listdir(trash.fd):
                    if not TRASH_ID.match(entry_id):
                        continue
                    try:
                        entry, meta = _entry(trash, entry_id)
                        entry.__exit__()
                        deleted = float(meta.get("deleted") or int(entry_id[:10]))
                    except (DriveError, OSError, TypeError, ValueError):
                        continue   # a damaged entry must not hide the others
                    out.append({"id": entry_id, "path": meta["path"], "name": meta["path"].rsplit("/", 1)[-1],
                                "dir": bool(meta.get("dir")), "size": meta.get("size"), "deleted": deleted,
                                "expires": int(entry_id[:10]) + days * 86400})
        except (DriveError, OSError) as exc:
            # No trash there, or a place that cannot be read, which must not hide the others.
            if len(places) == 1 and not root.allow_mount_writes and getattr(exc, "status", None) not in (404, 503):
                raise
    out.sort(key=lambda entry: entry["id"], reverse=True)
    return {"ok": True, "entries": out, "days": days, "writable": writable}


@_guard
def restore(key: str, entry_id: Any, to: Any = None) -> dict:
    """Put a trash entry back where it was (or at ``to``), making missing folders on the way. Refuses when
    something already has that name, so nothing is overwritten."""
    root = _writable(key)
    with _find_trash(root, entry_id) as trash:
        entry, meta = _entry(trash, entry_id)
        with entry:
            st = entry.lstat("item")
            if st is None:
                raise DriveError(404, "that trash entry is empty")
            dest = _parts(root, to if to else meta["path"])
            check_name(dest[-1])
            with Folder(root, dest[:-1], create=True) as parent:
                if parent.mount_id != trash.mount_id:
                    raise DriveError(400, "that is on another filesystem; restore the item on its own, then copy it")
                _place(entry, "item", parent, dest[-1], _is_dir(st))
            _unlink_quiet(entry, "meta.json")
        try:
            os.rmdir(entry_id, dir_fd=trash.fd)
        except OSError:
            pass
    return {"ok": True, "path": "/".join(dest)}


@_guard
def purge(key: str, entry_id: Any) -> dict:
    """Delete one trash entry for good."""
    root = _writable(key)
    with _find_trash(root, entry_id) as trash:
        entry, _meta = _entry(trash, entry_id)
        entry.__exit__()
        shutil.rmtree(entry_id, dir_fd=trash.fd)
    return {"ok": True, "id": entry_id}
