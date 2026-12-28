"""FastMCP server for icloud-linux: one MCP tool per core function.

Exposes the public `icloud_linux` core facade (Calendar read/write,
Reminders read/write via CloudKit, and read-only, config-gated Notes) over the
Model Context Protocol on the stdio transport, for clients like Claude
Desktop, Cursor, and Cline.

Design rules (mirrors the CLI 1:1, with auth excluded):

* Tools map 1:1 to the core functions in `icloud_linux.client`. The
  interactive auth flow (`login` / `status` / `logout`) is deliberately
  left out, since interactive 2FA can't run over a stdio transport. When the
  saved session is missing or expired the tools surface the error as JSON with
  code `needs_login` telling the owner to run `icloud-linux login`.
* Each tool returns a JSON string (`json.dumps(core_dict, default=str)`)
  so datetimes-as-ISO and nested dicts pass through cleanly. On any
  `ICloudLinuxError` the tool returns `{"ok": false, "error": {...}}`
  rather than raising, so the model always gets a structured result.
* stdio rule: only the JSON-RPC stream goes to stdout, never anything else.
  All diagnostics go to stderr via `logging`.
* The `mcp` SDK is an optional extra. The import is guarded so this module
  still passes `python3 -m py_compile` (and importing the rest of the
  package keeps working) when `mcp` isn't installed; `main` raises a
  clear, actionable error in that case.

Install the server extra with `pip install "icloud-linux[mcp]"`.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import sys
import threading
import time
from typing import Any

from .config import Config, load_config
from .formatting import NeedsLoginError, to_error_dict

# --------------------------------------------------------------------------- #
# Optional MCP SDK import (guarded so py_compile / import never fails without it)
# --------------------------------------------------------------------------- #

try:  # the `mcp` package is an optional extra: icloud-linux[mcp]
    try:
        from mcp.server.fastmcp import FastMCP  # mcp 1.x
    except ImportError:
        # mcp 2.x renamed FastMCP to MCPServer; the decorator/run API is the same.
        from mcp.server.mcpserver import MCPServer as FastMCP
    _MCP_IMPORT_ERROR: Exception | None = None
except Exception as _exc:  # pragma: no cover - exercised only without the extra
    FastMCP = None  # type: ignore[assignment]
    _MCP_IMPORT_ERROR = _exc


# Logging goes to STDERR only; stdout is reserved for the JSON-RPC stream.
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("icloud-linux-mcp")


# --------------------------------------------------------------------------- #
# Session handling: lazy, non-interactive, cached with a disk fingerprint
# --------------------------------------------------------------------------- #

_SESSION: Any = None
_SESSION_FP: tuple = ()
# RLock: _run holds it across the whole tool call (the underlying
# requests.Session and the contacts cache are not thread-safe), and
# _get_session re-acquires it reentrantly inside that.
_SESSION_LOCK = threading.RLock()


def _session_fingerprint(cfg: Config) -> tuple:
    """(config.toml mtime, newest session-dir file mtime, apple_id).

    The fingerprint covers the config file itself and every file inside the
    session directory, because overwriting an existing cookie file does not
    update the parent directory's mtime. A change to either (e.g. after
    `icloud-linux login` in another process, or editing config.toml) drops
    the cached session and reconnects.
    """
    cfg_mtime = 0.0
    try:
        if cfg.path and os.path.exists(cfg.path):
            cfg_mtime = os.path.getmtime(cfg.path)
    except OSError:
        pass
    newest = 0.0
    try:
        for name in os.listdir(cfg.session_dir):
            try:
                newest = max(
                    newest,
                    os.path.getmtime(os.path.join(cfg.session_dir, name)),
                )
            except OSError:
                pass
    except OSError:
        pass
    return (cfg_mtime, newest, cfg.apple_id)


def _get_session() -> Any:
    """Return the cached session, reconnecting when the config or cookies change.

    Raises `NeedsLoginError` (code `needs_login`) when the session is
    missing or expired; tools translate that into a JSON error telling the
    owner to run `icloud-linux login` (interactive 2FA can't run over stdio).
    """
    global _SESSION, _SESSION_FP
    from . import client as _client

    cfg: Config = load_config()
    fp = _session_fingerprint(cfg)
    with _SESSION_LOCK:
        if _SESSION is not None and _SESSION_FP == fp:
            return _SESSION
        sess = _client.connect(cfg)
        _SESSION = sess
        _SESSION_FP = fp
        return sess


def _invalidate_session() -> bool:
    """Drop the cached session; True when one was dropped."""
    global _SESSION, _SESSION_FP
    with _SESSION_LOCK:
        had = _SESSION is not None
        _SESSION = None
        _SESSION_FP = ()
        return had


def _is_auth_error(exc: Exception) -> bool:
    """True for pyicloud auth failures and HTTP 401/421 responses.

    Reads the exception's status code where one exists (the exception
    itself, or its `.response`), not digits anywhere in the text.
    """
    name = type(exc).__name__.lower()
    if "auth" in name or "login" in name:
        return True
    for obj in (exc, getattr(exc, "response", None)):
        if obj is None:
            continue
        status = getattr(obj, "status_code", None)
        if status is None:
            status = getattr(obj, "status", None)
        if status in (401, 421):
            return True
    return False


# Tools that only read. Only these retry automatically after an auth
# failure; create/change/delete tools drop the session and tell the owner
# to check whether the change went through before trying again.
_READ_ONLY_TOOLS = frozenset({
    "list_calendars", "list_events", "get_agenda", "list_reminder_lists",
    "get_reminders", "get_reminder", "list_subtasks", "notes_list",
    "notes_get", "list_contacts", "search_contacts", "get_contact",
    "me_card", "auth_status",
})


def _record_fingerprint() -> None:
    """Re-record the session fingerprint after a tool call.

    pyicloud saves its session files on every request, so the fingerprint
    would otherwise differ on the next call and force a reconnect every
    time. Callers hold _SESSION_LOCK; record whether the call succeeded
    or failed.
    """
    global _SESSION_FP
    cfg: Config = load_config()
    _SESSION_FP = _session_fingerprint(cfg)


def _emit(payload: Any) -> str:
    """Serialize a core result to a JSON string for the MCP client."""
    return json.dumps(payload, ensure_ascii=False, default=str)


def _run(fn: Any, /, **kwargs: Any) -> str:
    """Connect, invoke a core function, and serialize the result/error.

    Any `ICloudLinuxError` (auth/needs-login, not-found, validation,
    notes-gating, and so on) is returned as a structured JSON error instead of
    being raised, so the model always receives parseable output. Read-only
    tools retry once after an auth failure with a fresh session; create,
    change and delete tools drop the session and return an error saying to
    check whether the change went through before trying again.
    """
    from .formatting import ICloudLinuxError

    read_only = getattr(fn, "__name__", "") in _READ_ONLY_TOOLS
    for attempt in (1, 2):
        try:
            # Hold the lock across the whole call: pyicloud's
            # requests.Session and the contacts cache are not
            # thread-safe, so concurrent HTTP requests must not
            # interleave on one session.
            with _SESSION_LOCK:
                session = _get_session()
                try:
                    result = fn(session, **kwargs)
                finally:
                    # pyicloud rewrites its session files on every
                    # request; re-record so the next call reuses the
                    # session instead of reconnecting.
                    _record_fingerprint()
            return _emit(result)
        except NeedsLoginError as exc:
            if attempt == 1 and read_only and _invalidate_session():
                continue
            return _emit(to_error_dict(exc))
        except ICloudLinuxError as exc:
            if attempt == 1 and _is_auth_error(exc):
                _invalidate_session()
                if read_only:
                    continue
                return _emit({
                    "ok": False,
                    "error": {
                        "code": "auth",
                        "message": (
                            "authentication failed mid-call; the change may or "
                            "may not have gone through — check before trying "
                            f"again ({exc})"
                        ),
                    },
                })
            return _emit(to_error_dict(exc))
        except Exception as exc:  # unexpected failures -> generic JSON error
            if attempt == 1 and _is_auth_error(exc):
                # raw pyicloud 401/421 surfacing as a plain exception
                _invalidate_session()
                if read_only:
                    continue
                return _emit({
                    "ok": False,
                    "error": {
                        "code": "auth",
                        "message": (
                            "authentication failed mid-call; the change may or "
                            "may not have gone through — check before trying "
                            f"again ({exc})"
                        ),
                    },
                })
            logger.exception("tool failed: %s", getattr(fn, "__name__", fn))
            return _emit(to_error_dict(exc))


def _logged(fn: Any) -> Any:
    """Wrap an MCP tool to log its name, duration and success/failure.

    Never logs arguments, results, titles or contact data — only the tool
    name, how long it took, and whether it succeeded. Success/failure is
    derived from the returned JSON's `ok` flag (or an escaping exception).
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        t0 = time.monotonic()
        try:
            result = fn(*args, **kwargs)
        except Exception:
            logger.info(
                "mcp tool %s failed in %.3fs", fn.__name__, time.monotonic() - t0
            )
            raise
        ok = True
        if isinstance(result, str):
            try:
                data = json.loads(result)
                ok = not (isinstance(data, dict) and data.get("ok") is False)
            except Exception:
                ok = True
        logger.info(
            "mcp tool %s %s in %.3fs",
            fn.__name__,
            "ok" if ok else "failed",
            time.monotonic() - t0,
        )
        return result

    return wrapper


# --------------------------------------------------------------------------- #
# FastMCP server + tool definitions (1:1 with the core facade)
# --------------------------------------------------------------------------- #

# Guard server construction too, so module import is side-effect-free and safe
# without the optional `mcp` extra installed.
if FastMCP is not None:
    mcp = FastMCP("icloud-linux")

    # ----------------------------- Calendar (R) ---------------------------- #

    @mcp.tool()
    @_logged
    def list_calendars() -> str:
        """List the user's iCloud calendars (read-only).

        Returns a JSON array `[{"title": str, "guid": str}]`. Use the
        `title` of a calendar as the `calendar` argument to `add_event`.
        """
        from . import client as _client

        return _run(_client.list_calendars)

    @mcp.tool()
    @_logged
    def get_agenda(range: str = "today") -> str:
        """Combined view of events and due reminders for a named range (read-only).

        Args:
            range: One of `today` (default), `tomorrow`, `week`, `month`.

        Returns JSON `{"range", "now", "events_count", "events",
        "tasks_due_count", "tasks_due" (each with an `overdue` boolean:
        all-day tasks are overdue once their date has passed, timed tasks
        once past their time), "tasks_from_cache"}`. Times are
        ISO-8601 strings in the configured timezone. Use this to see upcoming
        reminders quickly, since the all-lists reminders scan is slow.
        """
        from . import client as _client

        return _run(_client.get_agenda, range_name=range)

    @mcp.tool()
    @_logged
    def list_events(
        date_from: str | None = None,
        date_to: str | None = None,
        range: str | None = None,
    ) -> str:
        """List calendar events in a window or a named range (read-only).

        Args:
            date_from: ISO-8601 start of the half-open `[from, to)` window.
            date_to: ISO-8601 end of the window. Defaults to `date_from` +7d.
            range: A named range (`today`/`tomorrow`/`week`/`month`)
                that, when given, overrides `date_from`/`date_to`.

        Returns JSON `{"range", "now", "count", "events": [Event]}` where each
        Event is `{"guid", "title", "start", "end", "all_day", "location",
        "description", "calendar", "calendar_name"}` with ISO-8601 datetimes
        in the configured timezone.
        """
        from . import client as _client

        return _run(
            _client.list_events, frm=date_from, to=date_to, range_name=range
        )

    # ----------------------------- Calendar (W) ---------------------------- #

    @mcp.tool()
    @_logged
    def add_event(
        calendar: str,
        title: str,
        start: str,
        end: str | None = None,
        location: str | None = None,
        all_day: bool = False,
        description: str | None = None,
    ) -> str:
        """Create a calendar event (writes via CloudKit).

        Args:
            calendar: Target calendar title (must match an existing calendar;
                see `list_calendars`). Not found -> error code `not_found`.
            title: Event title.
            start: ISO-8601 start datetime, e.g. `2026-06-17T09:00:00`. A
                naive value is interpreted in the configured timezone.
            end: Optional ISO-8601 end datetime. Defaults to `start` + 1 hour,
                or the next day for all-day events.
            location: Optional location string.
            all_day: Create an all-day event; the start is normalized to
                midnight in the event's zone.
            description: Optional event description.

        Returns JSON `{"ok": true, "created": Event}`.
        """
        from . import client as _client

        return _run(
            _client.add_event,
            calendar=calendar,
            title=title,
            start=start,
            end=end,
            location=location,
            all_day=all_day,
            description=description,
        )

    @mcp.tool()
    @_logged
    def delete_event(guid: str, range: str | None = None) -> str:
        """Delete a calendar event by GUID (writes via CloudKit).

        The event is located within a date window so its etag can be recovered;
        the default window is now-7d..now+60d. Provide `range` to widen/shift
        the lookup if the event falls outside the default window.

        Args:
            guid: The event GUID (from `list_events`/`get_agenda`).
            range: Optional named range (`today`/`tomorrow`/`week`/
                `month`) constraining the lookup window.

        Returns JSON `{"ok": true, "deleted": Event}`. Not located ->
        error code `not_found`.
        """
        from . import client as _client

        return _run(_client.delete_event, guid=guid, range_name=range)

    # ----------------------------- Reminders (R) --------------------------- #

    @mcp.tool()
    @_logged
    def list_reminder_lists() -> str:
        """List the user's reminder lists (read-only).

        Returns a JSON array `[{"title": str, "id": str}]`. Use a list
        `title` as the `list_name` argument to `get_reminders` /
        `add_reminder`.
        """
        from . import client as _client

        return _run(_client.list_reminder_lists)

    @mcp.tool()
    @_logged
    def get_reminders(
        list_name: str | None = None,
        status: str = "incomplete",
        limit: int | None = None,
        refresh: bool = False,
        search: str | None = None,
        flagged: bool | None = None,
        due_before: str | None = None,
        due_after: str | None = None,
    ) -> str:
        """Fetch reminders, optionally filtered to one list (read-only).

        Args:
            list_name: Reminder list title; `None` scans all lists. The scan
                skips completed reminders and asset downloads, so it is far
                faster than a full fetch; prefer `get_agenda` for upcoming
                items. Unknown list -> error code `not_found`.
            status: `incomplete` (default), `completed`, or `all`.
            limit: Optional maximum number of reminders to return.
            refresh: When scanning all lists, bypass the disk cache (TTL 1800s,
                `incomplete` scope only) and re-scan.
            search: Case-insensitive substring matched against title or notes.
            flagged: Keep only flagged (`true`) or unflagged (`false`)
                reminders; omit to keep both.
            due_before: ISO datetime; keep reminders due strictly before it.
                Reminders without a due date are excluded when this or
                `due_after` is set.
            due_after: ISO datetime; keep reminders due at or after it. The
                window is half-open: [due_after, due_before).

        Filters apply after caching: the disk cache always holds the complete
        unfiltered scan, and cached results are filtered the same way.

        Returns JSON `{"list", "scope", "count", "cached", "reminders":
        [Reminder]}` where each Reminder is `{"id", "title", "notes",
        "completed", "due_iso", "due_local", "due_time", "all_day", "priority",
        "list"}`.
        """
        from . import client as _client

        return _run(
            _client.get_reminders,
            list_name=list_name,
            status=status,
            limit=limit,
            refresh=refresh,
            search=search,
            flagged=flagged,
            due_before=due_before,
            due_after=due_after,
        )

    # ----------------------------- Reminders (W) --------------------------- #

    @mcp.tool()
    @_logged
    def add_reminder(
        title: str,
        list_name: str,
        due: str | None = None,
        notes: str | None = None,
        priority: int = 0,
        flagged: bool = False,
        all_day: bool = False,
        parent_reminder_id: str | None = None,
        alarm: bool = False,
    ) -> str:
        """Create a reminder (writes via CloudKit).

        Args:
            title: The reminder text.
            list_name: Target reminder list title (see `list_reminder_lists`).
                Unknown list -> error code `not_found`.
            due: Optional ISO-8601 due datetime, e.g. `2026-06-17T09:00:00`.
                Pass a tz-aware/explicit time when the hour matters: a
                naive/midnight value is treated as an all-day due date.
            notes: Optional note/description body.
            priority: One of `0` (none), `1` (high, "!!!"), `5` (medium,
                "!!"), `9` (low, "!").
            flagged: Flag the reminder (shows in the Flagged smart list).
            all_day: Treat the due date as all-day.
            parent_reminder_id: Create as a subtask of this reminder id.
            alarm: Also create a date alarm at the due date so Apple devices
                alert when it is due (requires a timed due date).

        Returns JSON `{"ok": true, "created": Reminder}`.
        """
        from . import client as _client

        return _run(
            _client.add_reminder,
            list_name=list_name,
            title=title,
            due=due,
            notes=notes,
            priority=priority,
            flagged=flagged,
            all_day=all_day,
            parent_reminder_id=parent_reminder_id,
            alarm=alarm,
        )

    @mcp.tool()
    @_logged
    def update_reminder(
        reminder_id: str,
        title: str | None = None,
        notes: str | None = None,
        due: str | None = None,
        priority: int | None = None,
        flagged: bool | None = None,
        all_day: bool | None = None,
        completed: bool | None = None,
    ) -> str:
        """Patch fields on an existing reminder (writes via CloudKit).

        Omitted arguments are left unchanged.

        Args:
            reminder_id: The reminder `id` (from `get_reminders`). Unknown id
                -> error code `not_found`.
            title: New title text.
            notes: New notes body (empty string clears it).
            due: New ISO-8601 due datetime, or the literal string `none` to
                clear the due date. Date alarms follow a timed due date.
            priority: New priority (0/1/5/9).
            flagged: Set or clear the flag.
            all_day: Make the due date all-day or timed.
            completed: Complete or reopen the reminder.

        Returns JSON `{"ok": true, "changed": [fields], "reminder": Reminder}`.
        """
        from . import client as _client

        return _run(
            _client.update_reminder,
            reminder_id=reminder_id,
            title=title,
            notes=notes,
            due=due,
            priority=priority,
            flagged=flagged,
            all_day=all_day,
            completed=completed,
        )

    @mcp.tool()
    @_logged
    def get_reminder(reminder_id: str, include_completed: bool = False) -> str:
        """Fetch one reminder with full detail (read-only).

        Returns the base reminder shape plus `tags`, `recurrence` (rules),
        `alarms` (with triggers), `attachments`, `early_reminders`, `urgent`,
        `created`/`modified`, and its direct `subtasks`. Subtasks are scanned
        from the parent's own list only.

        Args:
            reminder_id: The reminder `id`. Unknown id -> `not_found`.
            include_completed: Include completed subtasks (default false, so
                only open subtasks are returned).
        """
        from . import client as _client

        return _run(
            _client.get_reminder,
            reminder_id=reminder_id,
            include_completed=include_completed,
        )

    @mcp.tool()
    @_logged
    def list_subtasks(reminder_id: str, include_completed: bool = False) -> str:
        """List the direct subtasks of a reminder (read-only).

        Scans the parent's own list only.

        Args:
            reminder_id: The parent reminder `id`. Unknown id -> `not_found`.
            include_completed: Include completed subtasks (default false).

        Returns JSON `{"parent": {"id", "title"}, "count", "subtasks":
        [Reminder]}`.
        """
        from . import client as _client

        return _run(
            _client.list_subtasks,
            reminder_id=reminder_id,
            include_completed=include_completed,
        )

    @mcp.tool()
    @_logged
    def add_recurrence(
        reminder_id: str,
        frequency: str = "daily",
        interval: int = 1,
        occurrence_count: int = 0,
        days_of_week: list[str] | list[int] | None = None,
        days_of_the_month: list[int] | None = None,
        weeks_of_the_year: list[int] | None = None,
        months_of_the_year: list[int] | None = None,
        set_positions: list[int] | None = None,
    ) -> str:
        """Make a reminder repeat by attaching a recurrence rule (writes).

        Args:
            reminder_id: The reminder `id`. Unknown id -> `not_found`.
            frequency: `daily` (default), `weekly`, `monthly`, `yearly`, or
                `hourly`.
            interval: Repeat every N periods (default 1).
            occurrence_count: Stop after N occurrences; `0` (default) means
                open-ended.
            days_of_week: For weekly rules, names (`["mon", "wed", "fri"]`) or
                one-based ints/numeric strings (1 Sunday ... 7 Saturday).
            days_of_the_month: For monthly rules, e.g. `[1, 15]`.
            weeks_of_the_year / months_of_the_year / set_positions: Narrower
                selectors per Apple's rule model.

        Returns JSON `{"ok": true, "rule": {...}}`.
        """
        from . import client as _client

        return _run(
            _client.add_recurrence,
            reminder_id=reminder_id,
            frequency=frequency,
            interval=interval,
            occurrence_count=occurrence_count,
            days_of_week=days_of_week,
            days_of_the_month=days_of_the_month,
            weeks_of_the_year=weeks_of_the_year,
            months_of_the_year=months_of_the_year,
            set_positions=set_positions,
        )

    @mcp.tool()
    @_logged
    def remove_recurrence(reminder_id: str, rule_id: str) -> str:
        """Detach and delete a recurrence rule from a reminder (writes).

        Args:
            reminder_id: The reminder `id`.
            rule_id: The rule `id` (from `get_reminder`). Unknown -> `not_found`.

        Returns JSON `{"ok": true, "removed": rule_id}`.
        """
        from . import client as _client

        return _run(
            _client.remove_recurrence, reminder_id=reminder_id, rule_id=rule_id
        )

    @mcp.tool()
    @_logged
    def add_reminder_tag(reminder_id: str, name: str) -> str:
        """Attach a hashtag (tag) to a reminder (writes).

        Args:
            reminder_id: The reminder `id`.
            name: Tag name without `#` (a leading `#` is stripped).

        Returns JSON `{"ok": true, "tag": {"id", "name"}}`.
        """
        from . import client as _client

        return _run(_client.add_tag, reminder_id=reminder_id, name=name)

    @mcp.tool()
    @_logged
    def remove_reminder_tag(reminder_id: str, name: str) -> str:
        """Remove a hashtag from a reminder, by exact name or id (writes).

        Args:
            reminder_id: The reminder `id`.
            name: Tag name or id (from `get_reminder`). Not found -> `not_found`.

        Returns JSON `{"ok": true, "removed": {"id", "name"}}`.
        """
        from . import client as _client

        return _run(_client.remove_tag, reminder_id=reminder_id, name=name)

    @mcp.tool()
    @_logged
    def complete_reminder(reminder_id: str) -> str:
        """Mark a reminder as completed (writes via CloudKit).

        Args:
            reminder_id: The reminder `id` (from `get_reminders` /
                `get_agenda`). Unknown id -> error code `not_found`.

        Returns JSON `{"ok": true, "completed": {"id", "title"}}`.
        """
        from . import client as _client

        return _run(_client.complete_reminder, reminder_id=reminder_id)

    @mcp.tool()
    @_logged
    def delete_reminder(reminder_id: str) -> str:
        """Delete a reminder (writes via CloudKit).

        Args:
            reminder_id: The reminder `id` (from `get_reminders` /
                `get_agenda`). Unknown id -> error code `not_found`.

        Returns JSON `{"ok": true, "deleted": {"id", "title"}}`.
        """
        from . import client as _client

        return _run(_client.delete_reminder, reminder_id=reminder_id)

    # ------------------------------- Notes (R, gated) ---------------------- #

    @mcp.tool()
    @_logged
    def notes_list(folder: str | None = None, limit: int = 50) -> str:
        """List Apple Notes summaries (read-only, gated by config).

        Gating: Notes access is off by default and uses a folder allowlist that
        denies anything not listed. If Notes are disabled the result is error
        code `notes_disabled`; a folder outside the allowlist yields
        `notes_folder_forbidden`. Only folders the owner explicitly allowed
        are ever returned. Enabling Notes can expose secrets stored in notes.

        Args:
            folder: Optional folder name to restrict to (must be allowed).
            limit: Maximum number of note summaries to return (default 50).

        Returns JSON `{"enabled": true, "count", "notes": [{"id", "title",
        "snippet", "folder", "modified", "locked"}]}`.
        """
        from . import client as _client

        return _run(_client.notes_list, folder=folder, limit=limit)

    @mcp.tool()
    @_logged
    def notes_get(note_id: str) -> str:
        """Read a single note's text (read-only, gated by config).

        Gating: same deny-by-default rules as `notes_list` (error
        `notes_disabled`). Only allowlisted folders are searched, so a note
        outside the allowlist is reported as `not_found`, never as
        forbidden. Locked notes return `{"text": null, "locked": true}`
        rather than raising.

        Args:
            note_id: The note `id` (from `notes_list`). Unknown id ->
                error code `not_found`.

        Returns JSON `{"id", "title", "folder", "text", "locked"}`.
        """
        from . import client as _client

        return _run(_client.notes_get, note_id=note_id)

    # ----------------------------- Contacts (R) ---------------------------- #

    @mcp.tool()
    @_logged
    def list_contacts(
        search: str | None = None,
        limit: int | None = None,
        sort: str = "modified",
    ) -> str:
        """List iCloud contacts, optionally filtered by a name substring (read-only).

        Args:
            search: Case-insensitive substring matched against the contact
                name, company, email addresses, and — when the query is
                phone-like (digits only after stripping + - ( ) . and spaces,
                at least 4 digits) — phone numbers. Omit to list everyone.
            limit: Maximum number of contacts to return.
            sort: `modified` (default — most recently changed first, which
                surfaces active contacts over a decade of dormant ones) or
                `name` (alphabetical).

        Returns JSON `{"total", "matched", "count", "sort", "contacts":
        [Contact]}` where each Contact is `{"id", "name", "phones", "emails",
        "company", "company_name", "modified", "created"}`. Phone numbers may
        appear masked (e.g. `+124****7343`); that masking is applied by the
        calling agent, not iCloud — other apps see the full number.
        """
        from . import client as _client

        return _run(
            _client.list_contacts, search=search, limit=limit, sort=sort
        )

    @mcp.tool()
    @_logged
    def search_contacts(query: str, limit: int = 20) -> str:
        """Search contacts by name substring, case-insensitive (read-only).

        Args:
            query: The name substring to match.
            limit: Maximum results (default 20).

        Returns the same shape as `list_contacts`, sorted by name.
        """
        from . import client as _client

        return _run(_client.search_contacts, query=query, limit=limit)

    @mcp.tool()
    @_logged
    def get_contact(id_or_name: str) -> str:
        """Fetch one contact by contactId or exact name (read-only).

        Args:
            id_or_name: The contact `id` (from `list_contacts`), its exact
                name, its company, an email (exact, or partial when the
                query contains an "@"), a partial name (every word of the
                query must be a whole word of the name), or a phone-like
                query (see `list_contacts`). Several partial matches return
                an error listing the names; not found -> `not_found`.

        Returns JSON `{"ok": true, "contact": Contact}`.
        """
        from . import client as _client

        return _run(_client.get_contact, id_or_name=id_or_name)

    @mcp.tool()
    @_logged
    def me_card() -> str:
        """Return the user's own contact card (read-only).

        Returns JSON `{"first_name", "last_name", "name"}`.
        """
        from . import client as _client

        return _run(_client.me_card)

else:  # pragma: no cover - only when the optional `mcp` extra is missing
    mcp = None


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> None:
    """Run the MCP server over stdio (`icloud-linux-mcp` console script).

    Requires the optional `mcp` extra: `pip install "icloud-linux[mcp]"`.
    """
    if FastMCP is None or mcp is None:
        raise SystemExit(
            "The MCP server requires the optional 'mcp' dependency. "
            "Install it with: pip install \"icloud-linux[mcp]\" "
            f"(import error: {_MCP_IMPORT_ERROR})"
        )
    logger.info("starting icloud-linux MCP server (stdio)")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
