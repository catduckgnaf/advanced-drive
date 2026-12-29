"""advanced-drive core: settings, drives and the read side (listings and previews).

A drive is a folder on the gateway host (a Google Drive mirror, an SMB or sshfs mount, any local folder)
named in the active profile's ``plugins.entries.advanced-drive.settings.roots``. Requests name a drive by
key and a path inside it; every path is resolved and confined to that drive's real folder, so ``..``,
absolute paths and symlinks that lead elsewhere never escape it. Nothing in this module writes: writes live in
``fsops`` and are refused unless the drive's effective mode, resolved here by ``_mode``, is ``write``.

A drive has a ``type``: ``files`` (the default), ``vault`` (an Obsidian vault, rendered by ``vault``) or
``hermes-config`` (the active profile's own YAML and JSON files, filtered and masked by ``configdrive``).

Settings are per profile, read on every call through ``get_hermes_home()`` / ``load_config_readonly``.
``shared_settings: true`` in a profile opts it into the root home's drive list and default access instead
(read-only).
"""
from __future__ import annotations

import base64
import contextlib
import contextvars
import logging
import os
import re
import stat as stat_mod
import threading
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, Optional

PLUGIN = "advanced-drive"
LOCAL_OSES = ("windows", "macos", "linux")
MAX_ROOTS = 12
DEFAULT_MAX_ENTRIES = 2000
MAX_PATH = 4096
MAX_PREVIEW_BYTES = 20 * 1024 * 1024
PREVIEW_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
DEFAULT_TRASH_DAYS = 30
DEFAULTS: dict[str, Any] = {"roots": [], "max_entries": DEFAULT_MAX_ENTRIES, "shared_settings": False,
                            "trash_days": DEFAULT_TRASH_DAYS, "generated_files": {}, "default_mode": "read",
                            "sidebar_name": "", "hide_hermes_files": False,
                            "single_click_files": False, "single_click_folders": False,
                            "browser_layout": "stacked", "viewer_layout": "beside",
                            "viewer_appearance": "theme", "viewer_font_size": 100, "list_font_size": 100}
MODES = ("read", "write")
MAX_NAME = 40   # the sidebar name
# Taken from the root home under ``shared_settings``, and not editable from a profile that shares them.
SHARED_KEYS = ("roots", "max_entries", "trash_days", "default_mode")
MOUNTINFO = "/proc/self/mountinfo"
TYPES = ("files", "vault", "hermes-config", "hermes-soul")
TYPE_ALIASES = {"": "files", "folder": "files", "obsidian": "vault", "config": "hermes-config",
                "hermes_config": "hermes-config"}
TRASH = ".advanced-drive-trash"
WIKI_ENV = "WIKI_PATH"

logger = logging.getLogger(__name__)


class DriveError(Exception):
    """A request the drive cannot answer; ``status`` is the HTTP status the transport should use."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Root(NamedTuple):
    key: str
    label: str
    path: Path
    local: dict[str, dict[str, str]]
    mode: str = "read"          # the effective mode: the drive's own, else the default (see _mode)
    kind: str = "files"         # files | vault | hermes-config
    ignore: tuple = ()          # vault drives: fnmatch patterns left out
    allow_mount_writes: bool = False  # filesystems mounted beneath this drive

    @property
    def writable(self) -> bool:
        return self.mode == "write"


# --------------------------------------------------------------------------- settings

def profile_home() -> Path:
    """The active profile's home, resolved on every call."""
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home()).expanduser()


def root_home() -> Path:
    """The Hermes root home, derived from the active profile's home."""
    from hermes_constants import get_default_hermes_root
    return Path(get_default_hermes_root(home=profile_home())).expanduser()


def _entry_settings(config: Any) -> dict:
    plugins = config.get("plugins") if isinstance(config, dict) else None
    entries = plugins.get("entries") if isinstance(plugins, dict) else None
    entry = entries.get(PLUGIN) if isinstance(entries, dict) else None
    given = entry.get("settings") if isinstance(entry, dict) else None
    return dict(given) if isinstance(given, dict) else {}


def _profile_config() -> dict:
    """The active profile's config (Hermes' read-only, profile-scoped loader)."""
    from hermes_cli.config import load_config_readonly
    return load_config_readonly() or {}


def yaml_load(path: Path) -> dict:
    """A YAML mapping from ``path``, read-only; ``{}`` when the file is missing or not a mapping. Uses
    the loader Hermes reads its own config with (Hermes 1.0 ships without PyYAML)."""
    try:
        import hermes_yaml as yaml
    except ImportError:
        import yaml
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


def _root_config() -> dict:
    """The root home's config.yaml. Only read for a profile that opts in with ``shared_settings``."""
    return yaml_load(root_home() / "config.yaml")


def clean_name(raw: Any) -> str:
    """The sidebar name as one short line of plain text; ``""`` means the built-in name."""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]", " ", raw) if isinstance(raw, str) else ""
    return " ".join(text.split())[:MAX_NAME].strip()


def settings() -> dict:
    """This plugin's settings for the active profile, over the defaults. With ``shared_settings: true``
    ``SHARED_KEYS`` come from the root home's settings instead."""
    out = dict(DEFAULTS)
    try:
        mine = _entry_settings(_profile_config())
    except Exception as exc:  # no config access: the defaults still answer
        logger.debug("advanced-drive: cannot read settings: %s", exc)
        mine = {}
    out.update({k: v for k, v in mine.items() if k in DEFAULTS and v is not None})
    if mine.get("shared_settings") is True:
        try:
            shared = _entry_settings(_root_config())
        except Exception as exc:
            logger.warning("advanced-drive: cannot read the root home's settings: %s", exc)
            shared = {}
        for k in SHARED_KEYS:
            if shared.get(k) is not None:
                out[k] = shared[k]
        # Never this profile's own default on the root home's drives.
        out["default_mode"] = shared.get("default_mode")
    out["default_mode"] = "write" if str(out["default_mode"]).strip().lower() == "write" else "read"
    out["sidebar_name"] = clean_name(out["sidebar_name"])
    return out


def _shared_readonly(current: dict) -> bool:
    return current.get("shared_settings") is True and profile_home() != root_home()


def settings_payload() -> dict:
    current = settings()
    shared = _shared_readonly(current)
    raw_roots = current.get("roots")
    raw_roots = raw_roots if isinstance(raw_roots, list) else []
    keys, modes = [], []
    previous = 0
    for index in range(len(raw_roots)):
        parsed = parse_roots(raw_roots[:index + 1], current.get("default_mode"))
        found = len(parsed) > previous
        keys.append(parsed[-1].key if found else None)
        modes.append(parsed[-1].mode if found else None)
        previous = len(parsed)
    return {"settings": current, "root_keys": keys, "root_modes": modes, "shared_readonly": shared,
            "source": "Shared root profile" if shared else "Active profile"}


def _config_edit(config_mod: Any):
    """The active profile's raw config, held for one read-modify-write. Hermes 1.1 locks the file against its
    other writers (``user_config_edit``); 1.0 has no public lock, so there only this plugin's own lock applies."""
    path = config_mod.get_config_path()
    edit = getattr(config_mod, "user_config_edit", None)
    return edit(path) if edit else contextlib.nullcontext(config_mod.require_writable_config(path))


def save_settings(changes: Any, expected_roots: Any = None) -> dict:
    """Apply a validated partial update to the active profile in one Hermes config transaction."""
    allowed = {"roots", "max_entries", "trash_days", "shared_settings", "single_click_files", "single_click_folders", "hide_hermes_files", "generated_files", "browser_layout", "viewer_layout",
               "viewer_appearance", "viewer_font_size", "list_font_size", "default_mode", "sidebar_name"}
    if not isinstance(changes, dict) or not changes or set(changes) - allowed:
        raise DriveError(422, "expected a non-empty settings object with known fields")
    for key in ("shared_settings", "single_click_files", "single_click_folders", "hide_hermes_files"):
        if key in changes and type(changes[key]) is not bool:
            raise DriveError(422, f"{key} must be a boolean")
    if "default_mode" in changes and changes["default_mode"] not in MODES:
        raise DriveError(422, "default_mode must be read or write")
    if "sidebar_name" in changes:
        if not isinstance(changes["sidebar_name"], str):
            raise DriveError(422, "sidebar_name must be a string")
        changes = {**changes, "sidebar_name": clean_name(changes["sidebar_name"])}
    for key, values in (("browser_layout", ("stacked", "side-by-side")),
                        ("viewer_layout", ("beside", "below")),
                        ("viewer_appearance", ("theme", "light", "dark", "default"))):
        if key in changes and changes[key] not in values:
            raise DriveError(422, f"{key} must be one of: {', '.join(values)}")
    for key, low, high in (("max_entries", 50, 20000), ("trash_days", 1, 365),
                           ("viewer_font_size", 50, 300), ("list_font_size", 80, 200)):
        if key in changes and (type(changes[key]) is not int or not low <= changes[key] <= high):
            raise DriveError(422, f"{key} must be an integer from {low} to {high}")
    if "generated_files" in changes and (not isinstance(changes["generated_files"], dict) or
            any(not isinstance(k, str) or not isinstance(v, str) for k, v in changes["generated_files"].items())):
        raise DriveError(422, "generated_files must be a string-to-string mapping")
    try:
        from hermes_cli import config as config_mod
        from . import fsops
        # Serialize with this plugin's config editor and, through Hermes' own edit lock, its config writers.
        with fsops._lock, _config_edit(config_mod) as raw:
            if Path(config_mod.get_config_path()).resolve() != (profile_home() / "config.yaml").resolve():
                raise DriveError(503, "active profile config path changed")
            if config_mod.is_managed():
                raise DriveError(403, "configuration is managed and cannot be edited")
            local = _entry_settings(raw)
            sharing = changes.get("shared_settings", local.get("shared_settings") is True)
            if sharing and profile_home() != root_home() and set(changes) & set(SHARED_KEYS):
                raise DriveError(403, "shared settings are read-only in a profile; disable sharing or edit the root profile")
            if "roots" in changes:
                if expected_roots is not None and local.get("roots", []) != expected_roots:
                    raise DriveError(409, "locations changed in another session; reload and try again")
                roots = changes["roots"]
                if not isinstance(roots, list) or len(roots) > MAX_ROOTS:
                    raise DriveError(422, f"roots must be a list of at most {MAX_ROOTS} drives")
                for item in roots:
                    if not isinstance(item, (dict, str)):
                        raise DriveError(422, "each drive must be a mapping or path string")
                    if isinstance(item, dict):
                        if _kind(item.get("type")) is None or item.get("mode", "read") not in MODES:
                            raise DriveError(422, "invalid drive type or mode")
                        for name in ("key", "label", "path"):
                            if name in item and not isinstance(item[name], str):
                                raise DriveError(422, f"drive {name} must be a string")
                        if "ignore" in item and not isinstance(item["ignore"], (str, list)):
                            raise DriveError(422, "drive ignore must be a string or list")
                        if "local" in item and not isinstance(item["local"], (str, dict)):
                            raise DriveError(422, "drive local must be a string or mapping")
                if len(parse_roots(roots)) != len(roots):
                    raise DriveError(422, "each drive needs a valid absolute path")
                # Keep unrecognised fields on existing drives identified by stable key or path.
                old = local.get("roots", [])
                old = old if isinstance(old, list) else []
                merged = []
                for item in roots:
                    if isinstance(item, dict):
                        key, path = item.get("key"), item.get("path")
                        matches = [r for r in old if isinstance(r, dict) and
                                   ((key and r.get("key") == key) or
                                    (path and r.get("path") == path))]
                        if len(matches) > 1:
                            raise DriveError(422, "ambiguous drive identity")
                        item = {**(matches[0] if matches else {}), **item}
                    merged.append(item)
                changes = {**changes, "roots": merged}
            node = raw
            for key in ("plugins", "entries", PLUGIN, "settings"):
                if key not in node:
                    node[key] = {}
                if not isinstance(node[key], dict):
                    raise DriveError(422, f"configuration field {key} must be a mapping")
                node = node[key]
            node.update(changes)
            config_mod.atomic_config_replace(config_mod.get_config_path(), raw)
    except DriveError:
        raise
    except Exception as exc:
        logger.warning("advanced-drive: cannot save settings: %s", exc)
        raise DriveError(503, "cannot save settings; check the active configuration") from exc
    return {"ok": True, **settings_payload()}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "drive"


def _parse_local(raw: Any, i: int) -> dict[str, dict[str, str]]:
    """``{os: {prefix: local path}}``. A string maps the whole drive on every OS; an OS value may itself be
    a string (the whole drive)."""
    if raw in (None, "", {}):
        return {}
    if isinstance(raw, str):
        raw = {os_name: raw for os_name in LOCAL_OSES}
    if not isinstance(raw, dict):
        logger.warning("advanced-drive: roots[%d] local is not a mapping or string; ignored", i)
        return {}
    out: dict[str, dict[str, str]] = {}
    for os_name, value in raw.items():
        os_name = str(os_name).lower()
        if os_name not in LOCAL_OSES:
            continue
        if isinstance(value, str):
            value = {"": value}
        if not isinstance(value, dict):
            continue
        prefixes = {}
        for k, v in value.items():
            prefix = str(k).strip("/")
            if ".." in prefix.split("/") or not str(v).strip():
                continue
            prefixes[prefix] = str(v)
        if prefixes:
            out[os_name] = prefixes
    return out


def _kind(raw: Any) -> Optional[str]:
    kind = str(raw or "").strip().lower()
    kind = TYPE_ALIASES.get(kind, kind)
    return kind if kind in TYPES else None


def active_wiki_path() -> str:
    """``WIKI_PATH`` for the active profile, through Hermes' scoped secret lookup (as Advanced Vault reads it)."""
    try:
        from agent.secret_scope import get_secret
        return (get_secret(WIKI_ENV) or "").strip()
    except Exception:
        return ""


def _mode(item: dict, kind: str, default_mode: Any) -> str:
    """The access a drive really has. Its own ``mode`` always wins, and anything but ``write``, an empty value
    included, is ``read``. Only a drive without the key takes the default, and never the two kinds that show a
    profile's own files: ``hermes-config`` needs its own ``mode: write`` and ``hermes-soul`` is always read-only."""
    if kind == "hermes-soul":
        return "read"
    own = item.get("mode", "read" if kind == "hermes-config" else default_mode)
    return "write" if str(own).strip().lower() == "write" else "read"


def parse_roots(raw: Any, default_mode: Any = "read") -> list[Root]:
    """Validated drives from the ``roots`` setting, with their effective mode (``_mode``). Invalid entries are
    skipped and logged. A ``hermes-config`` drive needs no path (it is always the active profile's home); a
    ``vault`` drive without one uses the profile's ``WIKI_PATH``."""
    if not isinstance(raw, list):
        return []
    roots: list[Root] = []
    seen: set[str] = set()
    for i, item in enumerate(raw[:MAX_ROOTS]):
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict):
            logger.warning("advanced-drive: roots[%d] is not a mapping; skipped", i)
            continue
        kind = _kind(item.get("type"))
        if kind is None:
            logger.warning("advanced-drive: roots[%d] type %r is not one of %s; skipped", i, item.get("type"), TYPES)
            continue
        path = str(item.get("path") or "").strip()
        if kind == "hermes-config":
            path = profile_home().as_posix()
        elif kind == "vault" and not path:
            path = active_wiki_path()
        if not path.startswith("/") or "\x00" in path or ".." in PurePosixPath(path).parts:
            logger.warning("advanced-drive: roots[%d] path %r is not a plain absolute path; skipped", i, path)
            continue
        default_label = "Hermes config" if kind == "hermes-config" else (PurePosixPath(path).name or path)
        label = str(item.get("label") or default_label).strip()[:80]
        explicit_key = item.get("key")
        slug = _slug(str(explicit_key or label))
        # A collision suffix is appended after truncation. Preserve this exact
        # canonical form when the manager freezes a backend-generated identity.
        canonical_collision = isinstance(explicit_key, str) and re.fullmatch(
            r"[a-z0-9][a-z0-9-]{39}-(?:[2-9]|[1-9][0-9]+)", explicit_key
        )
        key = explicit_key if canonical_collision else slug[:40]
        base, n = key, 2
        while key in seen:
            key, n = f"{base}-{n}", n + 1
        seen.add(key)
        mode = _mode(item, kind, default_mode)
        ignore = item.get("ignore") or []
        if isinstance(ignore, str):
            ignore = re.split(r"[\n;]", ignore)
        ignore = tuple(str(p).strip().strip("/") for p in ignore if isinstance(p, (str, int)) and str(p).strip().strip("/"))
        roots.append(Root(key, label, Path(path), _parse_local(item.get("local"), i), mode, kind, ignore,
                          item.get("allow_mount_writes") is True and kind in ("files", "vault")))
    return roots


def trash_days() -> int:
    try:
        days = int(settings().get("trash_days") or DEFAULT_TRASH_DAYS)
    except (TypeError, ValueError):
        days = DEFAULT_TRASH_DAYS
    return max(1, min(days, 365))


def config() -> tuple[list[Root], int]:
    conf = settings()
    try:
        cap = int(conf.get("max_entries") or DEFAULT_MAX_ENTRIES)
    except (TypeError, ValueError):
        cap = DEFAULT_MAX_ENTRIES
    return parse_roots(conf.get("roots"), conf.get("default_mode")), max(50, min(cap, 20000))


# --------------------------------------------------------------------------- paths

def _holds_hermes_home(root: Root) -> bool:
    """Whether a drive's real folder is, or contains, the Hermes home or any profile's home."""
    real = Path(os.path.realpath(root.path))
    top = root_home()
    homes = [top, profile_home()]
    try:
        homes += [p for p in (top / "profiles").iterdir() if p.is_dir()]
    except OSError:
        pass   # no profiles folder
    return any(_inside(real, Path(os.path.realpath(h))) for h in homes)


def _profile_homes() -> list[tuple[str, Path]]:
    """Only homes resolved by Hermes are eligible for filtered SOUL drives."""
    active = profile_home()
    try:
        from hermes_cli.profiles import current_profile_name
        name = current_profile_name(default="active") or "active"
    except (ImportError, AttributeError, TypeError):
        name = "active"
    homes = [(name, active)]
    try:
        from hermes_cli.profiles import get_profile_dir, list_profiles
        for profile in list_profiles(lazy_skill_count=True):
            home = Path(get_profile_dir(profile.name))
            if home.resolve() != active.resolve():
                homes.append((profile.name, home))
    except (OSError, ValueError, TypeError, ImportError):
        logger.warning("advanced-drive: could not enumerate other Hermes profiles", exc_info=True)
    return homes


HERMES_FILE_NAMES = ("SOUL.md", "AGENTS.md", "memories/MEMORY.md", "memories/USER.md")
HERMES_FILE_MAX_BYTES = 2 * 1024 * 1024


def _hermes_file_path(profile: str, name: str) -> tuple[Path, str]:
    """Resolve a fixed Hermes file in a home returned by Hermes, without following links."""
    if name not in HERMES_FILE_NAMES:
        raise DriveError(404, "not found")
    homes = dict(_profile_homes())
    if profile not in homes:
        raise DriveError(404, "not found")
    home = homes[profile]
    if home.is_symlink():
        raise DriveError(404, "not found")
    path = home.joinpath(*name.split("/"))
    try:
        cursor = home
        parts = name.split("/")
        for index, component in enumerate(parts):
            cursor = cursor / component
            mode = cursor.lstat().st_mode
            if stat_mod.S_ISLNK(mode):
                raise DriveError(404, "not found")
            if index < len(parts) - 1 and not stat_mod.S_ISDIR(mode):
                raise DriveError(404, "not found")
        if not stat_mod.S_ISREG(mode):
            raise DriveError(404, "not found")
        real_home = home.resolve(strict=True)
        real_path = path.resolve(strict=True)
        if not _inside(real_home, real_path):
            raise DriveError(404, "not found")
    except (OSError, RuntimeError):
        raise DriveError(404, "not found")
    return path, name


def hermes_files() -> dict:
    """List existing regular files from Hermes-resolved profile homes only."""
    profiles = []
    for profile, _home in _profile_homes():
        files = []
        for name in HERMES_FILE_NAMES:
            try:
                _hermes_file_path(profile, name)
                files.append(name)
            except DriveError:
                continue
        profiles.append({"name": profile, "files": files})
    return {"profiles": profiles}


def read_hermes_file(profile: str, name: str) -> dict:
    """Read one allowlisted regular file without following any component symlink."""
    path, clean_name = _hermes_file_path(profile, name)
    homes = dict(_profile_homes())
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    home_fd = current_fd = None
    try:
        home_fd = os.open(homes[profile], flags | directory)
        current_fd = home_fd
        parts = clean_name.split("/")
        for component in parts[:-1]:
            next_fd = os.open(component, flags | directory, dir_fd=current_fd)
            if current_fd != home_fd:
                os.close(current_fd)
            current_fd = next_fd
        fd = os.open(parts[-1], flags, dir_fd=current_fd)
        try:
            st = os.fstat(fd)
            if not stat_mod.S_ISREG(st.st_mode) or st.st_size > HERMES_FILE_MAX_BYTES:
                raise DriveError(404, "not found")
            with os.fdopen(fd, "rb", closefd=False) as handle:
                content = handle.read(HERMES_FILE_MAX_BYTES + 1)
            if len(content) > HERMES_FILE_MAX_BYTES:
                raise DriveError(404, "not found")
            return {"text": content.decode("utf-8", errors="replace"), "name": clean_name}
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        raise DriveError(404, "not found")
    finally:
        if current_fd is not None and current_fd != home_fd:
            os.close(current_fd)
        if home_fd is not None:
            os.close(home_fd)


def location_suggestions() -> dict:
    """Offer existing Hermes profile folders without changing configuration.

    The active home is context-scoped. Other homes come from Hermes' profile
    resolver, not a guessed profiles directory. Every candidate goes through
    the ordinary location guard, including after symlinks are resolved.
    """
    from hermes_constants import get_skills_dir
    active_home = profile_home()
    homes = [(name, home, Path(get_skills_dir()) if home == active_home else home / "skills")
             for name, home in _profile_homes()]

    suggestions = []
    seen = set()
    for name, home, skills in homes:
        for kind, path in (("Skills", skills), ("Memories", home / "memories")):
            item = {"label": f"{name} {kind}", "path": str(path), "type": "files", "mode": "read"}
            try:
                check_location(item)
                real = path.resolve(strict=True)
            except (DriveError, OSError, RuntimeError):
                continue
            if real not in seen:
                seen.add(real)
                suggestions.append(item)
        soul = home / "SOUL.md"
        try:
            st = soul.lstat()
            if stat_mod.S_ISREG(st.st_mode):
                item = {"label": f"{name} SOUL", "path": str(home), "type": "hermes-soul", "mode": "read"}
                check_location(item)
                suggestions.append(item)
        except (DriveError, OSError, RuntimeError):
            pass
    return {"suggestions": suggestions}


def check_location(item: Any) -> dict:
    """Check a proposed location using the same home guard as drive access."""
    if not isinstance(item, dict) or _kind(item.get("type")) is None:
        raise DriveError(422, "invalid location type")
    if _kind(item.get("type")) == "hermes-config":
        submitted = str(item.get("path") or "").strip()
        if submitted and submitted != str(profile_home()):
            raise DriveError(422, "Hermes config uses the active profile home; leave the path blank or enter that exact path")
    roots = parse_roots([item])
    if len(roots) != 1:
        raise DriveError(422, "enter a valid absolute gateway folder path without ..")
    root = find_root(roots, roots[0].key)
    if not root.path.is_dir():
        raise DriveError(422, "the gateway path does not exist or is not a folder")
    if root.kind == "hermes-soul" and root.path.is_symlink():
        raise DriveError(422, "this profile's home is a link; a SOUL location does not follow it")
    return {"ok": True}


def find_root(roots: list[Root], key: str) -> Root:
    """The drive named ``key``. Every request goes through here, so a files or vault drive that would show a
    Hermes home (``.env``, ``auth.json``) is refused here; the Hermes config drive is the way to those files."""
    for r in roots:
        if r.key == key:
            if r.kind == "hermes-soul":
                # Exact resolver paths only, never an arbitrary directory or alias.
                if not any(r.path == home for _name, home in _profile_homes()):
                    raise DriveError(403, "not a Hermes profile home")
            elif r.kind != "hermes-config" and _holds_hermes_home(r):
                raise DriveError(403, "this drive contains the Hermes home folder, which holds credentials; "
                                      "choose a folder without it, or use a Hermes config drive")
            return r
    raise DriveError(404, "unknown drive")


def clean_rel(rel: Any) -> str:
    """A path inside a drive as ``a/b/c``: no ``..``, no NUL, leading slashes and ``.`` dropped."""
    rel = "" if rel is None else str(rel)
    if len(rel) > MAX_PATH or "\x00" in rel:
        raise DriveError(400, "bad path")
    parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts:
        raise DriveError(400, "outside the drive")
    return "/".join(parts)


def _inside(real_root: Path, target: Path) -> bool:
    return target == real_root or real_root in target.parents


def in_trash(root: Root, parts) -> bool:
    """Whether a path (as segments from the drive's top) is a trash folder or inside one. A drive that writes
    inside mounts also has a trash at the top of each."""
    return bool(parts) and (parts[0] == TRASH or (root.allow_mount_writes and TRASH in parts))


def resolve(root: Root, rel: str) -> tuple[Path, str]:
    """The real folder for ``rel`` inside ``root``, and the cleaned ``rel``. Symlinks are followed and the
    result must still be inside the drive's real folder. The drive's trash and, on the Hermes config drive,
    anything that is not a listed config file are refused as if they were not there."""
    rel = clean_rel(rel)
    if in_trash(root, rel.split("/")):
        raise DriveError(404, "not found")
    if root.kind == "hermes-soul" and rel:
        if rel != "SOUL.md":
            raise DriveError(404, "not found")
        try:
            if not stat_mod.S_ISREG((root.path / rel).lstat().st_mode):
                raise DriveError(404, "not found")
        except OSError:
            raise DriveError(404, "not found")
    if root.kind == "hermes-config":
        from . import configdrive
        if rel and not configdrive.visible_path(rel):
            raise DriveError(404, "not found")
    real_root = Path(os.path.realpath(root.path))
    target = Path(os.path.realpath(real_root / rel)) if rel else real_root
    if not _inside(real_root, target):
        raise DriveError(400, "outside the drive")
    if in_trash(root, target.relative_to(real_root).parts):
        raise DriveError(404, "not found")   # nor through a link into the trash
    if root.kind == "hermes-config" and target != real_root and not _config_target_ok(real_root, target):
        # A visible name (config.yaml) may be a link to a hidden file (.env) inside the profile home.
        raise DriveError(404, "not found")
    return target, rel


def _config_target_ok(real_root: Path, target: Path) -> bool:
    """On the Hermes config drive, whether the real file a request reaches is itself one the drive lists."""
    from . import configdrive
    try:
        is_dir = target.is_dir()
    except OSError:
        is_dir = False
    return configdrive.visible(target.relative_to(real_root).as_posix(), is_dir)


def locate(key: str, rel: Any) -> tuple[Root, Path, str]:
    """``(drive, real path, cleaned rel)`` for a request naming drive ``key``."""
    roots, _cap = config()
    root = find_root(roots, key)
    target, rel = resolve(root, rel)
    return root, target, rel


def _shown(root: Root, rel: str, name: str, is_dir: bool) -> bool:
    """Whether a listing shows ``name`` in folder ``rel``: never the trash, on a vault drive nothing its
    ``ignore`` patterns name, on the Hermes config drive only config files and the folders that hold them."""
    child = f"{rel}/{name}" if rel else name
    if in_trash(root, child.split("/")):
        return False
    if root.kind == "hermes-soul":
        return not rel and name == "SOUL.md" and not is_dir
    if root.kind == "vault" and root.ignore:
        import fnmatch
        if any(fnmatch.fnmatch(child, p) or fnmatch.fnmatch(name, p) for p in root.ignore):
            return False
    if root.kind == "hermes-config":
        from . import configdrive
        return configdrive.visible(child, is_dir)
    return True


# --------------------------------------------------------------------------- answers

def roots_payload() -> dict:
    """The drives and their effective modes, from settings alone: one dead network mount must not hold up the
    list. Whether a folder really takes writes comes per drive and per folder, from ``root_status`` and
    ``list_dir``."""
    current = settings()
    roots, _cap = config()
    from . import fsops
    return {"roots": [{"key": r.key, "label": r.label, "root": r.path.as_posix(), "local": r.local,
                       "type": r.kind, "mode": r.mode, "writable": r.writable and fsops.CAN_WRITE} for r in roots],
            "trash_days": trash_days(), "can_write": fsops.CAN_WRITE,
            "sidebar_name": current.get("sidebar_name") or "", "shared_readonly": _shared_readonly(current)}


def root_status(key: str) -> dict:
    """Whether a drive's folder is there right now (a dead network mount says no), and whether its top folder
    takes writes, with the reason when not."""
    from . import fsops
    roots, _cap = config()
    r = find_root(roots, key)
    try:
        ok = r.path.is_dir() and os.access(r.path, os.R_OK | os.X_OK)
    except OSError:
        ok = False
    reason = fsops.folder_refusal(r)
    return {"key": r.key, "root": r.path.as_posix(), "exists": ok, "writable": reason is None,
            "readonly_reason": reason}


def _mounts_in(folder: Path) -> set[str]:
    """Names directly in ``folder`` that are mount points, from the kernel's own table: a stat of each entry
    could hang on a dead mount. Empty where there is no such table; the write itself is still refused."""
    try:
        with open(MOUNTINFO, encoding="utf-8", errors="surrogateescape") as fh:
            points = [line.split(" ")[4] for line in fh if line.count(" ") > 4]
    except OSError:
        return set()
    paths = [Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), p)) for p in points]
    return {p.name for p in paths if p.parent == folder and p != folder}


# Filename search is deliberately independent of the vault's content search.
SEARCH_MAX_RESULTS = 200
SEARCH_MAX_ENTRIES = 10000
SEARCH_MAX_DEPTH = 20
SEARCH_MAX_START_DEPTH = 256
SEARCH_MAX_SECONDS = 2.0
SEARCH_GRACE_SECONDS = 0.5   # lets a walk that noticed its deadline hand back its own answer
SEARCH_MAX_ACTIVE = 4        # search threads alive at once, stuck ones included
SEARCH_MAX_PER_DRIVE = 2
_search_lock = threading.Lock()
_search_active: dict[str, int] = {}


def _search_mount_id(fd: int) -> int:
    """Linux mount identity of an open descriptor, including bind mounts.

    Fail closed if procfs or its mnt_id field is unavailable. Mount IDs are
    compared only while the root and candidate descriptors remain open.
    """
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii", errors="replace") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                value = line.partition(":")[2].strip()
                if value.isascii() and value.isdecimal():
                    return int(value)
                break
    raise OSError("mount identity unavailable")


def _search_release(key: str) -> None:
    with _search_lock:
        _search_active[key] -= 1
        if not _search_active[key]:
            del _search_active[key]


def search_filenames(key: str, query: str = "", path: str = "") -> dict:
    """Search visible names only. A filesystem call on a dead network mount may never return, so the walk runs
    on its own thread and the answer comes back on time as ``partial``. A stuck walk keeps its slot until the
    call returns, so hung mounts cannot pile up threads."""
    with _search_lock:
        if sum(_search_active.values()) >= SEARCH_MAX_ACTIVE or _search_active.get(key, 0) >= SEARCH_MAX_PER_DRIVE:
            raise DriveError(429, "filename search is busy; try again shortly")
        _search_active[key] = _search_active.get(key, 0) + 1
    result = {"root": key, "query": str(query or "").strip(), "entries": [], "partial": False}
    done, cancel, failure = threading.Event(), threading.Event(), []
    context = contextvars.copy_context()   # the request's profile (HERMES_HOME) follows the walk

    def work() -> None:
        try:
            context.run(_walk_filenames, key, path, result, cancel)
        except BaseException as exc:
            failure.append(exc)
        finally:
            _search_release(key)
            done.set()

    try:
        threading.Thread(target=work, daemon=True, name="advanced-drive-search").start()
    except RuntimeError:
        _search_release(key)
        raise DriveError(503, "cannot start a filename search")
    if not done.wait(SEARCH_MAX_SECONDS + SEARCH_GRACE_SECONDS):
        cancel.set()
        return {**result, "entries": list(result["entries"]), "partial": True}
    if failure:
        raise failure[0]
    return result


def _walk_filenames(key: str, path: str, result: dict, cancel: threading.Event) -> None:
    """Fill ``result``. Limits here are checked between filesystem calls."""
    import time
    from . import configdrive, fsops

    deadline = time.monotonic() + SEARCH_MAX_SECONDS
    roots, _cap = config()
    root = find_root(roots, key)
    query = result["query"]
    if len(query) > 200:
        raise DriveError(400, "search query too long")
    path = clean_rel(path)
    start = path.split("/") if path else []
    # Bound path resolution independently from recursion below the open folder.
    if len(start) > SEARCH_MAX_START_DEPTH:
        raise DriveError(400, "search start path too deep")
    if in_trash(root, start):
        raise DriveError(404, "not found")
    for i, name in enumerate(start):
        if not configdrive._name_ok(name):
            raise DriveError(404, "search leaves out hidden and credential-named folders")
        if not _shown(root, "/".join(start[:i]), name, True):
            raise DriveError(404, "not found")
    import sys
    if (not fsops.CAN_WRITE or os.scandir not in os.supports_fd
            or sys.platform != "linux" or not hasattr(os, "O_PATH")):
        raise DriveError(501, "filename search needs Linux directory and mount APIs")
    if time.monotonic() >= deadline:
        result["partial"] = True
        return

    # Pin the root before validating it again. Never reopen its pathname during
    # traversal: it may be replaced with a symlink after the initial guard.
    with fsops.Folder(root, []) as pinned:
        try:
            root_mount = _search_mount_id(pinned.fd)
        except (OSError, ValueError, UnicodeError):
            raise DriveError(503, "cannot validate the drive mount")
        if root.kind not in ("hermes-config", "hermes-soul"):
            fd_path = Path(f"/proc/self/fd/{pinned.fd}")
            try:
                if not os.path.samefile(fd_path, root.path):
                    raise DriveError(503, "the drive changed during search")
                if _holds_hermes_home(root._replace(path=fd_path)):
                    raise DriveError(403, "this drive contains the Hermes home folder")
                if not os.path.samefile(fd_path, root.path):
                    raise DriveError(503, "the drive changed during search")
            except OSError:
                raise DriveError(503, "cannot validate the drive folder")

        def open_parts(parts):
            fd = os.dup(pinned.fd)
            try:
                for name in parts:
                    if cancel.is_set() or time.monotonic() >= deadline:
                        raise TimeoutError
                    nxt = os.open(name, fsops._DIR | fsops._NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = nxt
                    if os.fstat(fd).st_dev != pinned.dev or _search_mount_id(fd) != root_mount:
                        raise OSError("another filesystem or mount is on that path")
                return fd
            except BaseException:
                os.close(fd)
                raise

        try:
            start_fd = open_parts(start)
            os.close(start_fd)
        except TimeoutError:
            result["partial"] = True
            return
        except FileNotFoundError:
            raise DriveError(404, "no such folder")
        except OSError:
            raise DriveError(503, "cannot read the folder")
        if not query:
            return

        pending = [start]
        seen = 0
        full = False   # set only when a cap made us drop an entry or a match
        needle = query.casefold()
        while pending and not full:
            if cancel.is_set() or time.monotonic() >= deadline:
                result["partial"] = True
                break
            parts = pending.pop()
            rel = "/".join(parts)
            try:
                fd = open_parts(parts)
                try:
                    with os.scandir(fd) as entries:
                        for entry in entries:
                            if seen >= SEARCH_MAX_ENTRIES or cancel.is_set() or time.monotonic() >= deadline:
                                result["partial"] = full = True
                                break
                            seen += 1
                            name = entry.name
                            if not configdrive._name_ok(name):
                                continue
                            try:
                                # O_PATH avoids opening file contents or triggering special
                                # files; the descriptor pins the mount being checked.
                                child_fd = os.open(name, os.O_PATH | fsops._NOFOLLOW, dir_fd=fd)
                                try:
                                    st = os.fstat(child_fd)
                                    same_mount = _search_mount_id(child_fd) == root_mount
                                finally:
                                    os.close(child_fd)
                            except OSError:
                                result["partial"] = True
                                continue
                            if not same_mount:
                                result["partial"] = True
                                continue
                            if stat_mod.S_ISLNK(st.st_mode):
                                continue
                            is_dir = stat_mod.S_ISDIR(st.st_mode)
                            if not is_dir and not stat_mod.S_ISREG(st.st_mode):
                                continue
                            if root.kind == "hermes-soul" and st.st_nlink != 1:
                                continue
                            if not _shown(root, rel, name, is_dir):
                                continue
                            if is_dir and st.st_dev != pinned.dev:
                                result["partial"] = True
                                continue
                            child = f"{rel}/{name}" if rel else name
                            if needle in name.casefold():
                                if len(result["entries"]) >= SEARCH_MAX_RESULTS:
                                    result["partial"] = full = True
                                    break
                                result["entries"].append({"name": name, "path": child, "dir": is_dir})
                            if is_dir:
                                if len(parts) - len(start) >= SEARCH_MAX_DEPTH:
                                    result["partial"] = True
                                else:
                                    pending.append(parts + [name])
                finally:
                    os.close(fd)
            except TimeoutError:
                result["partial"] = True
                break
            except (OSError, DriveError):
                if parts == start:
                    raise DriveError(503, "the search folder is not reachable")
                result["partial"] = True


def list_dir(key: str, rel: str = "", hidden: bool = False) -> dict:
    """One folder of a drive: folders first, then files, capped at ``max_entries`` (only files are cut).
    Symlinks whose target is missing are ``link: broken``; ones leading outside the drive are
    ``link: outside`` and carry no size or type, so the page shows them dimmed and never opens them.
    ``writable`` and ``readonly_reason`` say whether a write in this folder would be taken."""
    roots, cap = config()
    root = find_root(roots, key)
    if root.kind == "hermes-soul":
        if clean_rel(rel):
            raise DriveError(404, "not a folder")
        from . import fsops
        with fsops.Folder(root, []) as folder:
            st = folder.lstat("SOUL.md")
        entries = []
        if st is not None and stat_mod.S_ISREG(st.st_mode) and st.st_nlink == 1:
            entries.append({"name": "SOUL.md", "dir": False, "size": st.st_size, "mtime": st.st_mtime})
        return {"root": root.key, "path": "", "abs": root.path.as_posix().rstrip("/") or "/",
                "entries": entries[:cap], "truncated": len(entries) > cap,
                "type": root.kind, "mode": root.mode, **fsops.write_access(root, "")}
    target, rel = resolve(root, rel)
    if root.kind == "hermes-config":
        hidden = False   # never dotfiles (.env) on the config drive
    if not target.is_dir():
        raise DriveError(404, "not a folder")
    real_root = Path(os.path.realpath(root.path))
    dirs: list[dict] = []
    files: list[tuple[os.DirEntry, Optional[str]]] = []
    try:
        with os.scandir(target) as it:
            for e in it:
                if not hidden and e.name.startswith("."):
                    continue
                if in_trash(root, [*rel.split("/"), e.name] if rel else [e.name]):
                    continue
                link = None
                try:
                    if e.is_symlink():
                        if root.kind == "hermes-soul":
                            continue
                        dest = os.path.realpath(e.path)
                        if not os.path.exists(dest):
                            link = "broken"
                        elif not _inside(real_root, Path(dest)):
                            link = "outside"
                        elif in_trash(root, Path(dest).relative_to(real_root).parts):
                            continue   # nor a link into the trash
                        elif root.kind == "hermes-config" and not _config_target_ok(real_root, Path(dest)):
                            continue   # a listed-looking name that leads to a hidden file is not shown
                except OSError:
                    link = "broken"
                if link:
                    if root.kind != "hermes-config":
                        files.append((e, link))
                    continue
                try:
                    is_dir = e.is_dir()
                except OSError:
                    is_dir = False
                if not _shown(root, rel, e.name, is_dir):
                    continue
                if is_dir:
                    dirs.append({"name": e.name, "dir": True, "size": None, "mtime": None})
                else:
                    files.append((e, None))
    except PermissionError:
        raise DriveError(403, "permission denied")
    except OSError as exc:
        raise DriveError(503, f"cannot read the folder: {exc.strerror or exc}")

    dirs.sort(key=lambda d: d["name"].lower())
    files.sort(key=lambda f: f[0].name.lower())
    truncated = len(dirs) + len(files) > cap
    entries = dirs[:cap]
    from . import fsops
    access = fsops.write_access(root, rel)
    if access["writable"]:
        mounts = _mounts_in(target)
        for d in entries:
            if d["name"] in mounts:
                d["mount"] = True   # not renamed, moved, copied or deleted by a write
    for e, link in files[:max(cap - len(entries), 0)]:
        if link:
            entries.append({"name": e.name, "dir": False, "size": None, "mtime": None, "link": link})
            continue
        try:
            st = e.stat()
            size = st.st_size if stat_mod.S_ISREG(st.st_mode) else None
            mtime = st.st_mtime
        except OSError:
            size = mtime = None
        entries.append({"name": e.name, "dir": False, "size": size, "mtime": mtime})

    base = root.path.as_posix().rstrip("/") or "/"
    return {
        "root": root.key,
        "path": rel,
        # Built from the configured folder, not the resolved one, so paths stay under the mount point.
        "abs": f"{base.rstrip('/')}/{rel}" if rel else base,
        "entries": entries,
        "truncated": truncated,
        "type": root.kind,
        "mode": root.mode,
        **access,
    }



def preview(key: str, rel: str) -> dict:
    """The original bytes of one .pdf, .docx or .xlsx file inside a drive, base64, for the page's preview.
    Resolved and confined like a listing (a symlink leading outside the drive is refused), at most
    ``MAX_PREVIEW_BYTES``. Read only."""
    rel = clean_rel(rel)
    suffix = PurePosixPath(rel).suffix.lower()
    if not rel or suffix not in PREVIEW_TYPES:
        raise DriveError(415, "only .pdf, .docx and .xlsx files preview")
    _root, target, rel = locate(key, rel)
    try:
        info = target.stat()
    except OSError:
        raise DriveError(404, "file not found")
    if not stat_mod.S_ISREG(info.st_mode):
        raise DriveError(404, "not a file")
    if info.st_size > MAX_PREVIEW_BYTES:
        raise DriveError(413, "file exceeds the 20 MiB preview limit")
    try:
        with open(target, "rb") as fh:
            content = fh.read(MAX_PREVIEW_BYTES + 1)
    except PermissionError:
        raise DriveError(403, "permission denied")
    except OSError:
        raise DriveError(404, "file not readable")
    if len(content) > MAX_PREVIEW_BYTES:
        raise DriveError(413, "file exceeds the 20 MiB preview limit")
    return {"content": base64.b64encode(content).decode("ascii"), "media_type": PREVIEW_TYPES[suffix]}


# --------------------------------------------------------------------------- vault drives

def open_vault(key: str):
    """The ``vault.Vault`` for a drive with ``type: vault``."""
    from . import vault
    roots, _cap = config()
    root = find_root(roots, key)
    if root.kind != "vault":
        raise DriveError(415, "notes render on vault drives only")
    try:
        return vault.Vault(str(root.path), ignore=list(root.ignore), vault_id=root.key)
    except vault.VaultError as exc:
        raise DriveError(404, str(exc))


def _vault_call(key: str, fn) -> dict:
    from . import vault
    v = open_vault(key)
    try:
        return {"root": key, **fn(v)}
    except vault.VaultError as exc:
        raise DriveError(400, str(exc))


def note(key: str, rel: str) -> dict:
    """A rendered note: properties, blocks (wikilinks resolved), backlinks, an Open in Obsidian link, and
    whether its folder takes a save."""
    from . import fsops
    out = _vault_call(key, lambda v: v.note(rel))
    roots, _cap = config()
    refusal = fsops.folder_refusal(find_root(roots, key), clean_rel(rel).rpartition("/")[0])
    return {**out, "editable": refusal is None}


def image(key: str, rel: str) -> dict:
    return _vault_call(key, lambda v: v.image(rel))


def search(key: str, query: str) -> dict:
    return _vault_call(key, lambda v: v.search(query))


def resolve_link(key: str, target: str, source: str = "") -> dict:
    return _vault_call(key, lambda v: {"path": v.link_target(target, source)})
