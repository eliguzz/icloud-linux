"""Pure helpers: error taxonomy, timezone datetime utilities, and JSON
serialization for calendar events and reminders.

Nothing here touches the network. Timezone isn't hardcoded; anchoring uses a
configurable `ZoneInfo` (system-local by default). All-day reminders carry a
boolean `all_day` flag, and datetimes are emitted as ISO-8601.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------- #
# Error taxonomy
# --------------------------------------------------------------------------- #


class ICloudLinuxError(Exception):
    """Base error with a stable `code` for JSON output."""

    code: str = "error"

    def __init__(self, message: str = "") -> None:
        super().__init__(message)
        self.message = message or self.__class__.__name__


class AuthError(ICloudLinuxError):
    code = "auth"


class NeedsLoginError(ICloudLinuxError):
    """Raised when a saved session is missing or expired (run `icloud-linux login`)."""

    code = "needs_login"


class Legacy2SAError(ICloudLinuxError):
    code = "legacy_2sa"


class NotFoundError(ICloudLinuxError):
    code = "not_found"


class NotesDisabledError(ICloudLinuxError):
    code = "notes_disabled"


class NotesFolderNotAllowedError(ICloudLinuxError):
    code = "notes_folder_forbidden"


class ContactsDisabledError(ICloudLinuxError):
    code = "contacts_disabled"


class ConfigError(ICloudLinuxError):
    code = "config"


class ValidationError(ICloudLinuxError):
    code = "validation"


def to_error_dict(exc: Exception) -> dict[str, Any]:
    """Map any exception to `{"ok": False, "error": {"code", "message"}}`."""
    code = getattr(exc, "code", "error")
    return {"ok": False, "error": {"code": code, "message": str(exc)}}


# --------------------------------------------------------------------------- #
# Timezone-aware datetime helpers
# --------------------------------------------------------------------------- #


def now_local(tz: ZoneInfo) -> _dt.datetime:
    """Return the current time as an aware datetime in `tz`."""
    return _dt.datetime.now(tz)


def _midnight(tz: ZoneInfo) -> _dt.datetime:
    return now_local(tz).replace(hour=0, minute=0, second=0, microsecond=0)


def named_range(name: str, tz: ZoneInfo) -> tuple[_dt.datetime, _dt.datetime]:
    """Half-open `[start, end)` aware range for today/tomorrow/week/month."""
    t0 = _midnight(tz)
    td = _dt.timedelta
    table = {
        "today": (t0, t0 + td(days=1)),
        "tomorrow": (t0 + td(days=1), t0 + td(days=2)),
        "week": (t0, t0 + td(days=7)),
        "month": (t0, t0 + td(days=31)),
    }
    return table.get(name, table["today"])


def today_range(tz: ZoneInfo) -> tuple[_dt.datetime, _dt.datetime]:
    """Half-open range for the current day."""
    return named_range("today", tz)


def parse_dt(s: str, tz: ZoneInfo) -> _dt.datetime:
    """Parse an ISO-8601 string; attach `tz` if naive, else keep its offset."""
    dt = _dt.datetime.fromisoformat(str(s))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def fmt_iso(dt: _dt.datetime | None) -> str | None:
    """ISO-8601 string for an aware datetime, or None."""
    return dt.isoformat() if dt else None


def dt_from_apple_array(v: Any, tz: ZoneInfo) -> _dt.datetime | None:
    """Parse pyicloud's date array `[unix?, y, m, d, H, M, ...]`.

    Reads indices 1..5 (year, month, day, hour, minute); index 0 is ignored.
    Requires `len(v) >= 6`. Returns an aware datetime in `tz`.
    """
    if isinstance(v, list) and len(v) >= 6:
        try:
            return _dt.datetime(v[1], v[2], v[3], v[4], v[5], tzinfo=tz)
        except Exception:
            return None
    return None


def _to_local(raw: str | None, tz: ZoneInfo) -> _dt.datetime | None:
    """Tolerant parse of a stored ISO timestamp converted into `tz`."""
    if not raw:
        return None
    try:
        dt = _dt.datetime.fromisoformat(str(raw))
        if dt.tzinfo is not None:
            dt = dt.astimezone(tz)
        else:
            dt = dt.replace(tzinfo=tz)
        return dt
    except Exception:
        try:
            base = str(raw).split("+")[0].strip()
            return _dt.datetime.fromisoformat(base).replace(tzinfo=tz)
        except Exception:
            return None


def reminder_due(raw: str | None, tz: ZoneInfo, all_day: bool = False) -> dict[str, Any]:
    """Resolve a reminder's raw due timestamp.

    Returns `{"due_iso", "due_local", "all_day"}`. The `all_day` flag is taken
    from the caller (the reminder's own field), never inferred from the hour.
    Apple stores all-day reminders at UTC midnight of the calendar date, so for
    an all-day reminder the stored date is kept verbatim instead of being
    shifted through the session offset (which would move Jan 5 back to Jan 4 in
    a negative-offset zone). Timed reminders are converted into `tz`.
    """
    if not raw:
        return {"due_iso": None, "due_local": None, "all_day": False}
    if all_day:
        try:
            u = _dt.datetime.fromisoformat(str(raw))
        except Exception:
            u = None
        if u is None:
            return {"due_iso": str(raw), "due_local": None, "all_day": True}
        local = u.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        return {"due_iso": str(raw), "due_local": local.isoformat(), "all_day": True}
    local = _to_local(raw, tz)
    if local is None:
        return {"due_iso": None, "due_local": None, "all_day": False}
    return {"due_iso": str(raw), "due_local": fmt_iso(local), "all_day": False}


def is_overdue(
    due_dt: _dt.datetime | None, now: _dt.datetime, all_day: bool
) -> bool:
    """True when a timed task is past due (all-day tasks are never overdue)."""
    if all_day or due_dt is None:
        return False
    return due_dt < now
