"""TOML config at the XDG path: load, save, defaults, notes gating, and timezone
resolution (system-local by default via `tzlocal`).

Doesn't store a password, and touches no network or credentials at import time.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

try:  # stdlib on 3.11+
    import tomllib  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 3.10 fallback
    import tomli as tomllib  # type: ignore

from .formatting import ConfigError

APP_NAME = "icloud-linux"


@dataclass(frozen=True)
class Config:
    """Immutable configuration.

    A `timezone` of None or empty means the system-local timezone. Notes are
    off by default, and an empty folder allowlist denies everything. Contacts
    are off by default too. `path` records which file the config was loaded
    from, so a write goes back to that same file rather than the default.
    """

    apple_id: str | None = None
    session_dir: str = ""
    timezone: str | None = None
    keyring: bool = False
    notes_enabled: bool = False
    notes_allowed_folders: list[str] = field(default_factory=list)
    contacts_enabled: bool = False
    path: str | None = None

    def __post_init__(self) -> None:
        if not self.session_dir:
            object.__setattr__(self, "session_dir", default_session_dir())


def _xdg(env: str, *fallback: str) -> str:
    base = os.environ.get(env)
    if base:
        return os.path.join(base, *fallback[1:]) if len(fallback) > 1 else base
    return os.path.expanduser(os.path.join("~", *fallback))


def config_path() -> str:
    """Resolve the config file path honoring the env overrides."""
    explicit = os.environ.get("ICLOUD_LINUX_CONFIG")
    if explicit:
        return explicit
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return os.path.join(xdg, APP_NAME, "config.toml")
    return os.path.expanduser(os.path.join("~", ".config", APP_NAME, "config.toml"))


def default_session_dir() -> str:
    """Resolve the session/cookie directory under the XDG data dir."""
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return os.path.join(xdg, APP_NAME, "session")
    return os.path.expanduser(
        os.path.join("~", ".local", "share", APP_NAME, "session")
    )


def load_config(path: str | None = None) -> Config:
    """Load config from `path` (or the resolved XDG path).

    A missing file yields an all-defaults Config.
    """
    p = path or config_path()
    if not os.path.exists(p):
        return Config(path=p)
    try:
        with open(p, "rb") as fh:
            data = tomllib.load(fh)
    except Exception as exc:  # pragma: no cover - malformed file
        raise ConfigError(f"failed to parse config {p}: {exc}") from exc

    notes = data.get("notes", {}) or {}
    contacts = data.get("contacts", {}) or {}
    tz = data.get("timezone")
    return Config(
        apple_id=data.get("apple_id"),
        session_dir=data.get("session_dir") or default_session_dir(),
        timezone=(tz or None),
        keyring=bool(data.get("keyring", False)),
        notes_enabled=bool(notes.get("enabled", False)),
        notes_allowed_folders=list(notes.get("allowed_folders", []) or []),
        contacts_enabled=bool(contacts.get("enabled", False)),
        path=p,
    )


def _toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _toml_list(items: list[str]) -> str:
    return "[" + ", ".join(_toml_str(i) for i in items) + "]"


def save_config(cfg: Config, path: str | None = None) -> None:
    """Write the config (chmod 0600). Never writes a password field.

    Writes to `path` if given, else the file the config was loaded from
    (`cfg.path`), else the default location — so `--config` round-trips.
    """
    p = path or cfg.path or config_path()
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    lines: list[str] = []
    if cfg.apple_id:
        lines.append(f"apple_id = {_toml_str(cfg.apple_id)}")
    lines.append(f"session_dir = {_toml_str(cfg.session_dir)}")
    lines.append(f"timezone = {_toml_str(cfg.timezone or '')}")
    lines.append(f"keyring = {'true' if cfg.keyring else 'false'}")
    lines.append("")
    lines.append("[notes]")
    lines.append(f"enabled = {'true' if cfg.notes_enabled else 'false'}")
    lines.append(f"allowed_folders = {_toml_list(cfg.notes_allowed_folders)}")
    lines.append("")
    lines.append("[contacts]")
    lines.append(f"enabled = {'true' if cfg.contacts_enabled else 'false'}")
    lines.append("")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.chmod(p, 0o600)


def resolve_timezone(cfg: Config) -> ZoneInfo:
    """Return the configured ZoneInfo, or the system-local one."""
    if cfg.timezone:
        return ZoneInfo(cfg.timezone)
    try:
        from tzlocal import get_localzone_name

        name = get_localzone_name()
        if name:
            return ZoneInfo(name)
    except Exception:
        pass
    return ZoneInfo("UTC")
