"""Session, authentication, and the public core facade.

A `Session` binds a `PyiCloudService` to a resolved `ZoneInfo` and a `Config`.
The facade functions all take a `Session` first and return JSON-serializable
dicts/lists (ISO strings, not datetimes), raising `ICloudLinuxError`
subclasses rather than printing.

The password comes from an argument, the OS keyring, or getpass, and is never
written to disk.
"""

from __future__ import annotations

import datetime as _dt
import getpass
from collections.abc import Callable
from typing import Any, Literal
from zoneinfo import ZoneInfo

from . import calendar as _calendar
from . import contacts as _contacts
from . import notes as _notes
from . import reminders as _reminders
from .config import APP_NAME, Config, load_config, resolve_timezone, save_config
from .formatting import (
    AuthError,
    ContactsDisabledError,
    Legacy2SAError,
    NeedsLoginError,
    parse_dt,
)
from .reminders import Cache


class Session:
    """An authenticated iCloud session, holding `api`, `tz`, and `config`."""

    def __init__(self, api: Any, tz: ZoneInfo, config: Config) -> None:
        self.api = api
        self.tz = tz
        self.config = config
        self._cache = Cache()
        self._contacts_cache = _contacts.ContactsCache()

    @property
    def cache(self) -> Cache:
        return self._cache

    @property
    def contacts_cache(self) -> _contacts.ContactsCache:
        return self._contacts_cache


# --------------------------------------------------------------------------- #
# Password sourcing (never persisted to disk)
# --------------------------------------------------------------------------- #


def _keyring_get(apple_id: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(APP_NAME, apple_id)
    except Exception:
        return None


def _keyring_set(apple_id: str, password: str) -> None:
    try:
        import keyring

        keyring.set_password(APP_NAME, apple_id, password)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Auth flows
# --------------------------------------------------------------------------- #


def login(
    apple_id: str | None = None,
    *,
    config: Config | None = None,
    password: str | None = None,
    code_callback: Callable[[], str] | None = None,
    interactive: bool = True,
) -> Session:
    """Interactive login with 2FA. Persists the session, never the password."""
    from pyicloud import PyiCloudService

    cfg = config or load_config()
    aid = apple_id or cfg.apple_id
    if not aid:
        if not interactive:
            raise AuthError("apple_id required")
        aid = input("Apple ID (email): ").strip()

    pw = password
    if pw is None and cfg.keyring:
        pw = _keyring_get(aid)
    if pw is None:
        if not interactive:
            raise AuthError("password required")
        pw = getpass.getpass("Apple password (hidden): ")

    api = PyiCloudService(aid, pw, cookie_directory=cfg.session_dir)

    if api.requires_2fa:
        if code_callback is not None:
            code = code_callback()
        elif interactive:
            code = input("2FA code: ").strip()
        else:
            raise AuthError("2FA code required")
        if not api.validate_2fa_code(code):
            raise AuthError("invalid 2FA code")
        if not api.is_trusted_session:
            try:
                api.trust_session()
            except Exception:
                pass
    elif getattr(api, "requires_2sa", False):
        raise Legacy2SAError(
            "account uses legacy 2SA; enable modern 2FA in Apple ID settings"
        )

    if cfg.keyring and interactive and password is None:
        _keyring_set(aid, pw)

    # Persist the apple_id so later non-interactive `connect()` calls can find
    # the cached session; without this the config stays empty and every tool
    # call fails with "no apple_id configured".
    if cfg.apple_id != aid:
        object.__setattr__(cfg, "apple_id", aid)
        save_config(cfg)

    return Session(api, resolve_timezone(cfg), cfg)


def connect(config: Config) -> Session:
    """Non-interactive connect from the saved session. Raises on expiry."""
    from pyicloud import PyiCloudService

    aid = config.apple_id
    if not aid:
        raise NeedsLoginError("no apple_id configured; run `icloud-linux login`")
    pw = _keyring_get(aid) if config.keyring else None
    try:
        api = PyiCloudService(aid, pw, cookie_directory=config.session_dir)
    except Exception as exc:
        raise NeedsLoginError(
            f"session unavailable ({exc}); run `icloud-linux login`"
        ) from exc
    if api.requires_2fa:
        raise NeedsLoginError("session expired or untrusted; run `icloud-linux login`")
    return Session(api, resolve_timezone(config), config)


def auth_status(config: Config) -> dict[str, Any]:
    """Probe auth status without prompting."""
    sess = connect(config)
    return dict(sess.api.get_auth_status())


def logout(config: Config, *, all_sessions: bool = False) -> dict[str, Any]:
    """Log out, optionally revoking all sessions."""
    sess = connect(config)
    sess.api.logout(all_sessions=all_sessions)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Core facade: Calendar
# --------------------------------------------------------------------------- #


def _resolve_dt(value: Any, tz: ZoneInfo) -> _dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    return parse_dt(str(value), tz)


def list_calendars(session: Session) -> list[dict[str, Any]]:
    """List calendars as `[{"title", "guid"}]`."""
    return _calendar.list_calendars(session.api)


def list_events(
    session: Session,
    *,
    frm: str | _dt.datetime | None = None,
    to: str | _dt.datetime | None = None,
    range_name: str | None = None,
) -> dict[str, Any]:
    """List events in a named range or an explicit `[frm, to)` window."""
    from .formatting import fmt_iso, named_range, now_local

    tz = session.tz
    if range_name:
        f, t = named_range(range_name, tz)
    else:
        f = _resolve_dt(frm, tz) or now_local(tz)
        t = _resolve_dt(to, tz) or (f + _dt.timedelta(days=7))
    events = _calendar.list_events(session.api, f, t, tz)
    return {
        "range": range_name,
        "now": fmt_iso(now_local(tz)),
        "count": len(events),
        "events": events,
    }


def get_agenda(session: Session, *, range_name: str = "today") -> dict[str, Any]:
    """Combined events and due tasks for a named range."""
    return _reminders.get_agenda(
        session.api, range_name=range_name, tz=session.tz, cache=session.cache
    )


def add_event(
    session: Session,
    *,
    calendar: str,
    title: str,
    start: str | _dt.datetime,
    end: str | _dt.datetime | None = None,
    location: str | None = None,
    all_day: bool = False,
    description: str | None = None,
) -> dict[str, Any]:
    """Create a calendar event."""
    tz = session.tz
    created = _calendar.add_event(
        session.api,
        calendar=calendar,
        title=title,
        start=_resolve_dt(start, tz),
        end=_resolve_dt(end, tz),
        location=location,
        tz=tz,
        all_day=all_day,
        description=description,
    )
    return {"ok": True, "created": created}


def delete_event(
    session: Session,
    *,
    guid: str,
    range_name: str | None = None,
    frm: str | _dt.datetime | None = None,
    to: str | _dt.datetime | None = None,
) -> dict[str, Any]:
    """Delete a calendar event located within a window."""
    from .formatting import named_range

    tz = session.tz
    if range_name:
        f, t = named_range(range_name, tz)
    else:
        f = _resolve_dt(frm, tz)
        t = _resolve_dt(to, tz)
    deleted = _calendar.delete_event(session.api, guid=guid, frm=f, to=t, tz=tz)
    return {"ok": True, "deleted": deleted}


# --------------------------------------------------------------------------- #
# Core facade: Reminders
# --------------------------------------------------------------------------- #


def list_reminder_lists(session: Session) -> list[dict[str, Any]]:
    """List reminder lists as `[{"title", "id"}]`."""
    return _reminders.list_reminder_lists(session.api)


def get_reminders(
    session: Session,
    *,
    list_name: str | None = None,
    status: Literal["incomplete", "completed", "all"] = "incomplete",
    limit: int | None = None,
    refresh: bool = False,
    search: str | None = None,
    flagged: bool | None = None,
    due_before: str | _dt.datetime | None = None,
    due_after: str | _dt.datetime | None = None,
) -> dict[str, Any]:
    """Fetch reminders (cached when scanning all lists).

    `search` matches title or notes (case-insensitive substring); `flagged`
    filters by the flagged boolean; `due_after`/`due_before` keep reminders
    whose due date is in the half-open window [due_after, due_before).
    """
    return _reminders.get_reminders(
        session.api,
        list_name=list_name,
        status=status,
        limit=limit,
        tz=session.tz,
        cache=session.cache,
        refresh=refresh,
        search=search,
        flagged=flagged,
        due_before=due_before,
        due_after=due_after,
    )


def add_reminder(
    session: Session,
    *,
    list_name: str,
    title: str,
    due: str | _dt.datetime | None = None,
    notes: str | None = None,
    priority: int = 0,
    flagged: bool = False,
    all_day: bool = False,
    parent_reminder_id: str | None = None,
    alarm: bool = False,
) -> dict[str, Any]:
    """Create a reminder (priority in {0,1,5,9})."""
    return _reminders.add_reminder(
        session.api,
        list_name=list_name,
        title=title,
        due=_resolve_dt(due, session.tz),
        notes=notes,
        priority=priority,
        flagged=flagged,
        all_day=all_day,
        parent_reminder_id=parent_reminder_id,
        alarm=alarm,
        tz=session.tz,
        cache=session.cache,
    )


def update_reminder(
    session: Session,
    *,
    reminder_id: str,
    title: str | None = None,
    notes: str | None = None,
    due: str | _dt.datetime | None = None,
    priority: int | None = None,
    flagged: bool | None = None,
    all_day: bool | None = None,
    completed: bool | None = None,
) -> dict[str, Any]:
    """Patch fields on an existing reminder; `due="none"` clears the due date."""
    from .reminders import _UNSET

    def _pick(value: Any) -> Any:
        return _UNSET if value is None else value

    due_val = due
    if isinstance(due, str) and due.strip().lower() == "none":
        due_val = "none"
    else:
        due_val = _resolve_dt(due, session.tz) if due is not None else _UNSET
    return _reminders.update_reminder(
        session.api,
        reminder_id=reminder_id,
        title=_pick(title),
        notes=_pick(notes),
        due=due_val,
        priority=_pick(priority),
        flagged=_pick(flagged),
        all_day=_pick(all_day),
        completed=_pick(completed),
        tz=session.tz,
        cache=session.cache,
    )


def get_reminder(
    session: Session, *, reminder_id: str, include_completed: bool = False
) -> dict[str, Any]:
    """Fetch one reminder with full detail (tags, recurrence, alarms, subtasks).

    Subtasks come from the parent's own list; open ones by default, or pass
    `include_completed=True`.
    """
    return _reminders.get_reminder(
        session.api,
        reminder_id=reminder_id,
        tz=session.tz,
        include_completed=include_completed,
    )


def list_subtasks(
    session: Session, *, reminder_id: str, include_completed: bool = False
) -> dict[str, Any]:
    """List the direct subtasks of a reminder (open ones by default)."""
    return _reminders.list_subtasks(
        session.api,
        reminder_id=reminder_id,
        tz=session.tz,
        include_completed=include_completed,
    )


def add_recurrence(
    session: Session,
    *,
    reminder_id: str,
    frequency: str = "daily",
    interval: int = 1,
    occurrence_count: int = 0,
    days_of_week: list[str] | None = None,
    days_of_the_month: list[int] | None = None,
    weeks_of_the_year: list[int] | None = None,
    months_of_the_year: list[int] | None = None,
    set_positions: list[int] | None = None,
) -> dict[str, Any]:
    """Attach a recurrence rule to a reminder."""
    return _reminders.add_recurrence(
        session.api,
        reminder_id=reminder_id,
        frequency=frequency,
        interval=interval,
        occurrence_count=occurrence_count,
        days_of_week=days_of_week,
        days_of_the_month=days_of_the_month,
        weeks_of_the_year=weeks_of_the_year,
        months_of_the_year=months_of_the_year,
        set_positions=set_positions,
        tz=session.tz,
        cache=session.cache,
    )


def remove_recurrence(
    session: Session, *, reminder_id: str, rule_id: str
) -> dict[str, Any]:
    """Detach and delete a recurrence rule from a reminder."""
    return _reminders.remove_recurrence(
        session.api, reminder_id=reminder_id, rule_id=rule_id, tz=session.tz,
        cache=session.cache,
    )


def add_tag(session: Session, *, reminder_id: str, name: str) -> dict[str, Any]:
    """Attach a hashtag (tag) to a reminder."""
    return _reminders.add_tag(
        session.api, reminder_id=reminder_id, name=name, tz=session.tz,
        cache=session.cache,
    )


def remove_tag(session: Session, *, reminder_id: str, name: str) -> dict[str, Any]:
    """Remove a hashtag from a reminder, by exact name or id."""
    return _reminders.remove_tag(
        session.api, reminder_id=reminder_id, name=name, tz=session.tz,
        cache=session.cache,
    )


def complete_reminder(session: Session, *, reminder_id: str) -> dict[str, Any]:
    """Mark a reminder complete."""
    return _reminders.complete_reminder(
        session.api, reminder_id=reminder_id, tz=session.tz, cache=session.cache
    )


def delete_reminder(session: Session, *, reminder_id: str) -> dict[str, Any]:
    """Delete a reminder."""
    return _reminders.delete_reminder(
        session.api, reminder_id=reminder_id, cache=session.cache
    )


# --------------------------------------------------------------------------- #
# Core facade: Notes (gated, read-only)
# --------------------------------------------------------------------------- #


def notes_list(
    session: Session, *, folder: str | None = None, limit: int = 50
) -> dict[str, Any]:
    """List notes (gated by config; deny-by-default folder allowlist)."""
    return _notes.notes_list(
        session.api, session.config, folder=folder, limit=limit, tz=session.tz
    )


def notes_get(session: Session, *, note_id: str) -> dict[str, Any]:
    """Read a note's text (gated by config)."""
    return _notes.notes_get(
        session.api, session.config, note_id=note_id, tz=session.tz
    )


# --------------------------------------------------------------------------- #
# Core facade: Contacts (read-only, gated off by default like Notes)
# --------------------------------------------------------------------------- #


def _guard_contacts(session: Session) -> None:
    if not session.config.contacts_enabled:
        raise ContactsDisabledError(
            "contacts are disabled; set [contacts].enabled = true in the config"
        )


def list_contacts(
    session: Session,
    *,
    search: str | None = None,
    limit: int | None = None,
    sort: str = "modified",
) -> dict[str, Any]:
    """List contacts, optionally filtered by a name substring."""
    _guard_contacts(session)
    return _contacts.list_contacts(
        session.api, search=search, limit=limit, sort=sort,
        cache=session.contacts_cache,
    )


def search_contacts(
    session: Session, *, query: str, limit: int = 20
) -> dict[str, Any]:
    """Search contacts by name substring (case-insensitive)."""
    _guard_contacts(session)
    return _contacts.search_contacts(session.api, query=query, limit=limit,
                                     cache=session.contacts_cache)


def get_contact(session: Session, *, id_or_name: str) -> dict[str, Any]:
    """Fetch one contact by contactId or exact name."""
    _guard_contacts(session)
    return _contacts.get_contact(session.api, id_or_name=id_or_name,
                                 cache=session.contacts_cache)


def me_card(session: Session) -> dict[str, Any]:
    """Return the user's own contact card."""
    _guard_contacts(session)
    return _contacts.me_card(session.api)
