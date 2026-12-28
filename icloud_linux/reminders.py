"""Reminders read/write via CloudKit plus the agenda view.

Keeps the quirks that work: `deleted` filtering, completion via
`completed=True` + `update` (pyicloud has no `complete()`), the slow all-lists
scan backed by an on-disk cache (TTL 1800s, scope `all_incomplete`), and the
agenda gating that flags overdue tasks (all-day tasks are overdue once their
date has passed).
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import tempfile
import threading
import time
from typing import Any, Literal
from zoneinfo import ZoneInfo

from . import calendar as _calendar
from .formatting import (
    NotFoundError,
    ValidationError,
    fmt_iso,
    now_local,
    parse_dt,
    reminder_due,
)

APP_NAME = "icloud-linux"
CACHE_TTL = 1800
CACHE_SCOPE = "all_incomplete"

logger = logging.getLogger(__name__)


class Cache:
    """JSON disk cache for the all-lists incomplete scan.

    Writes are atomic (temp file + `os.replace`) and serialized with a lock,
    so concurrent tool calls under serve_http.py cannot tear the file or lose
    a read-modify-write update from `upsert`/`drop`.
    """

    def __init__(self, path: str | None = None) -> None:
        self.path = path or _default_cache_path()
        self._lock = threading.RLock()

    def fresh(self) -> bool:
        """True when a cached scan exists and is younger than the TTL.

        Age is measured from the stored `scanned_at` timestamp, not the file
        mtime, so upsert/drop (which rewrite the file) do not reset the age.
        """
        c = self.read()
        if not c:
            return False
        scanned_at = c.get("scanned_at")
        if scanned_at is None:
            return False
        try:
            return (time.time() - float(scanned_at)) < CACHE_TTL
        except (TypeError, ValueError):
            return False

    def read(self) -> dict[str, Any] | None:
        if not os.path.exists(self.path):
            return None
        try:
            with open(self.path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def write(self, data: dict[str, Any]) -> None:
        with self._lock:
            try:
                directory = os.path.dirname(self.path) or "."
                os.makedirs(directory, exist_ok=True)
                tmp = tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=directory,
                    prefix=".reminders-", suffix=".tmp", delete=False,
                )
                try:
                    with tmp:
                        json.dump(data, tmp, ensure_ascii=False, default=str)
                        tmp.flush()
                        os.fsync(tmp.fileno())
                    os.replace(tmp.name, self.path)
                except BaseException:
                    try:
                        os.unlink(tmp.name)
                    except OSError:
                        pass
                    raise
            except Exception:
                pass

    def drop(self, reminder_id: str) -> None:
        """Remove a single id from the cache and decrement count."""
        with self._lock:
            c = self.read()
            if c and c.get("reminders") is not None:
                c["reminders"] = [
                    r for r in c["reminders"] if r.get("id") != reminder_id
                ]
                c["count"] = len(c["reminders"])
                self.write(c)

    def upsert(self, reminder: dict[str, Any]) -> None:
        """Replace (or append) one reminder entry in the cached scan.

        Used after an edit that leaves the reminder in the incomplete scope,
        so the agenda keeps showing it with its updated fields instead of it
        vanishing until a full refresh. No-op when no cache exists yet — the
        next full scan will pick the reminder up anyway.
        """
        with self._lock:
            c = self.read()
            if c is None or c.get("reminders") is None:
                return
            rid = reminder.get("id")
            items = [r for r in c["reminders"] if r.get("id") != rid]
            items.append(reminder)
            c["reminders"] = items
            c["count"] = len(items)
            self.write(c)


def _default_cache_path() -> str:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = xdg or os.path.expanduser(os.path.join("~", ".cache"))
    return os.path.join(base, APP_NAME, "reminders.json")


def _name_map(api: Any) -> dict[str, str]:
    return {lst.id: lst.title for lst in api.reminders.lists()}


def _list_id_by_name(api: Any, name: str) -> str | None:
    for lst in api.reminders.lists():
        if lst.title == name:
            return lst.id
    return None


def _scan_reminders(
    api: Any, list_id: str | None = None, include_completed: bool = False
) -> list[Any]:
    """Scan reminders via `list_reminders` without downloading assets.

    `api.reminders.reminders()` is slow on large accounts: it loads every
    completed reminder and downloads attachments one by one. This helper uses
    `list_reminders` with `download_assets=False` instead. `results_limit` is
    the CloudKit page size, not a ceiling: pyicloud fetches every page, so
    lists longer than 200 are returned in full. With `list_id` None it scans
    every list; otherwise just that one list. Deleted reminders are left in
    for the caller to filter.
    """
    list_ids = (
        [list_id] if list_id is not None else [lst.id for lst in api.reminders.lists()]
    )
    out: list[Any] = []
    for lid in list_ids:
        res = api.reminders.list_reminders(
            lid,
            include_completed=include_completed,
            results_limit=200,
            download_assets=False,
        )
        out.extend(res.reminders)
    return out


def _refresh_cache(cache: Cache | None, api: Any, r: Any, tz: ZoneInfo) -> None:
    """Keep the cached all-incomplete scan in sync after an edit.

    A reminder that is still incomplete gets its updated entry upserted back
    into the cache, so the agenda keeps showing it with the new fields instead
    of it vanishing until a full refresh. One that has been completed is
    dropped from the incomplete scope.

    Best-effort: the iCloud write has already succeeded by the time this runs,
    so any failure here is logged and swallowed rather than raised — the caller
    still returns success.
    """
    if not cache:
        return
    try:
        if getattr(r, "completed", False):
            cache.drop(r.id)
        else:
            names = _name_map(api)
            cache.upsert(serialize_reminder(r, tz, names.get(r.list_id)))
    except Exception as exc:
        logger.warning("cache refresh failed after iCloud write: %s", exc)


# Apple wire values for recurrence frequency and one-based weekday numbering
# (1 Sunday ... 7 Saturday). MCP/CLI surfaces accept the friendly names.
_FREQ_TO_WIRE = {"daily": 0, "weekly": 1, "monthly": 2, "yearly": 3, "hourly": 4}
_WIRE_TO_FREQ = {v: k for k, v in _FREQ_TO_WIRE.items()}
_DOW_TO_WIRE = {"sun": 1, "mon": 2, "tue": 3, "wed": 4, "thu": 5, "fri": 6, "sat": 7}
_WIRE_TO_DOW = {v: k for k, v in _DOW_TO_WIRE.items()}


def _frequency_name(value: Any) -> str:
    try:
        return _WIRE_TO_FREQ.get(int(value), str(value))
    except Exception:
        return str(value)


def _serialize_recurrence_rule(rule: Any) -> dict[str, Any]:
    return {
        "id": rule.id,
        "frequency": _frequency_name(rule.frequency),
        "interval": rule.interval,
        "occurrence_count": rule.occurrence_count,
        "first_day_of_week": rule.first_day_of_week,
        "days_of_the_week": [
            {
                "day": _WIRE_TO_DOW.get(d.day_of_the_week, d.day_of_the_week),
                "week_number": d.week_number,
            }
            for d in (rule.days_of_the_week or [])
        ],
        "days_of_the_month": list(rule.days_of_the_month or []),
        "months_of_the_year": list(rule.months_of_the_year or []),
        "weeks_of_the_year": list(rule.weeks_of_the_year or []),
        "set_positions": list(rule.set_positions or []),
    }


def _serialize_trigger(trigger: Any) -> dict[str, Any]:
    if trigger is None:
        return {"type": "none"}
    tname = type(trigger).__name__
    if tname == "DateTrigger":
        dc = trigger.date_components
        comps = None
        if dc is not None:
            comps = {
                k: getattr(dc, k)
                for k in (
                    "year", "month", "day", "hour", "minute", "second",
                    "weekday", "week_of_month", "week_of_year",
                )
                if getattr(dc, k, None) is not None
            }
        return {"type": "date", "components": comps}
    if tname == "LocationTrigger":
        return {
            "type": "location",
            "title": trigger.title,
            "address": trigger.address,
            "latitude": trigger.latitude,
            "longitude": trigger.longitude,
            "radius": trigger.radius,
            "proximity": str(trigger.proximity),
        }
    if tname == "VehicleTrigger":
        return {"type": "vehicle", "event": trigger.event}
    return {"type": tname.lower()}


def _serialize_alarm(alarm: Any) -> dict[str, Any]:
    """Serialize an `AlarmWithTrigger` pair (or a bare Alarm) to JSON."""
    inner = getattr(alarm, "alarm", alarm)
    return {
        "id": inner.id,
        "trigger": _serialize_trigger(getattr(alarm, "trigger", None)),
    }


def list_reminder_lists(api: Any) -> list[dict[str, Any]]:
    """Return `[{"title", "id"}]` for every reminders list."""
    return [{"title": lst.title, "id": lst.id} for lst in api.reminders.lists()]


def serialize_reminder(
    r: Any,
    tz: ZoneInfo,
    list_name: str | None,
    detail: bool = False,
    svc: Any = None,
) -> dict[str, Any]:
    """Serialize a Reminder to the canonical JSON shape.

    Base shape is cheap (model fields only). With `detail=True` the service
    helpers are consulted (via `svc`, the `api.reminders` service) for tags,
    recurrence rules, alarms and attachments; use that for a single reminder,
    never inside an all-lists scan.
    """
    raw = str(r.due_date) if r.due_date else None
    all_day = bool(getattr(r, "all_day", False))
    due = reminder_due(raw, tz, all_day)
    due_time: str | None = None
    if due["due_local"] and not all_day:
        local = parse_dt(due["due_local"], tz)
        due_time = local.strftime("%H:%M")
    out: dict[str, Any] = {
        "id": r.id,
        "title": r.title,
        "notes": (getattr(r, "desc", None) or None),
        "completed": bool(r.completed),
        "due_iso": due["due_iso"],
        "due_local": due["due_local"],
        "due_time": due_time,
        "all_day": all_day,
        "priority": getattr(r, "priority", 0),
        "flagged": bool(getattr(r, "flagged", False)),
        "parent_reminder_id": getattr(r, "parent_reminder_id", None),
        "list": list_name,
    }
    if detail:
        if svc is None:
            raise ValueError("detail serialization requires the reminders service")
        out["tags"] = [h.name for h in svc.tags_for(r)]
        out["recurrence"] = [
            _serialize_recurrence_rule(x) for x in svc.recurrence_rules_for(r)
        ]
        out["alarms"] = [
            _serialize_alarm(a) for a in svc.alarms_for(r)
        ]
        out["attachments"] = [
            {"id": a.id, "type": type(a).__name__, "url": getattr(a, "url", None),
             "filename": getattr(a, "filename", None)}
            for a in svc.attachments_for(r)
        ]
        out["early_reminders"] = [
            {"count": e.count, "unit": str(e.unit)}
            for e in (getattr(r, "early_reminders", ()) or ())
        ]
        out["urgent"] = bool(getattr(getattr(r, "urgent", None), "enabled", False))
        out["created"] = fmt_iso(getattr(r, "created", None))
        out["modified"] = fmt_iso(getattr(r, "modified", None))
    return out


def _filter_dt(value: Any, tz: ZoneInfo) -> _dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        return parse_dt(value, tz)
    return value if value.tzinfo else value.replace(tzinfo=tz)


def _filter_rows(
    rows: list[dict[str, Any]],
    *,
    search: str | None,
    flagged: bool | None,
    due_before: Any,
    due_after: Any,
    limit: int | None,
    tz: ZoneInfo,
) -> list[dict[str, Any]]:
    """Apply the query filters and limit to serialized reminders.

    `search` matches title or notes (case-insensitive substring); `flagged`
    matches the flagged boolean exactly; `due_after`/`due_before` keep rows
    whose due_local is in the half-open window [due_after, due_before) and
    drop rows without a due date. The same pipeline runs on fresh scans and
    cache hits, so filtered queries never change what gets cached.
    """
    if search:
        q = search.casefold()
        rows = [
            r for r in rows
            if q in (r.get("title") or "").casefold()
            or q in (r.get("notes") or "").casefold()
        ]
    if flagged is not None:
        rows = [r for r in rows if bool(r.get("flagged")) == flagged]
    if due_before is not None or due_after is not None:
        da = _filter_dt(due_after, tz)
        db = _filter_dt(due_before, tz)
        kept = []
        for r in rows:
            dl = r.get("due_local")
            if not dl:
                continue
            local = parse_dt(dl, tz)
            if da is not None and local < da:
                continue
            if db is not None and local >= db:
                continue
            kept.append(r)
        rows = kept
    if limit:
        rows = rows[:limit]
    return rows


def get_reminders(
    api: Any,
    *,
    list_name: str | None = None,
    status: Literal["incomplete", "completed", "all"] = "incomplete",
    limit: int | None = None,
    tz: ZoneInfo,
    cache: Cache | None = None,
    refresh: bool = False,
    search: str | None = None,
    flagged: bool | None = None,
    due_before: Any = None,
    due_after: Any = None,
) -> dict[str, Any]:
    """Fetch reminders, optionally for one list, with status filtering.

    When `list_name` is None the slow all-lists scan is served from the cache
    unless `refresh` is set. `search`, `flagged`, `due_before` and
    `due_after` filter the result after caching: the disk cache always holds
    the complete unfiltered scan, and cache hits apply the same filter and
    limit pipeline.
    """
    filters = dict(
        search=search, flagged=flagged, due_before=due_before,
        due_after=due_after, limit=limit, tz=tz,
    )
    if list_name is not None:
        lid = _list_id_by_name(api, list_name)
        if not lid:
            raise NotFoundError(f"list not found: {list_name}")
        names = _name_map(api)
        items = [
            r
            for r in _scan_reminders(
                api, list_id=lid, include_completed=(status != "incomplete")
            )
            if not getattr(r, "deleted", False)
        ]
        items = _status_filter(items, status)
        rows = _filter_rows(
            [serialize_reminder(r, tz, names.get(r.list_id)) for r in items],
            **filters,
        )
        return {
            "list": list_name,
            "scope": "list",
            "count": len(rows),
            "cached": False,
            "reminders": rows,
        }

    # Slow all-lists scan; we only cache the incomplete scope.
    if cache and status == "incomplete" and not refresh and cache.fresh():
        data = cache.read()
        if data is not None:
            rows = _filter_rows(data.get("reminders", []), **filters)
            return {
                "list": None,
                "scope": CACHE_SCOPE,
                "count": len(rows),
                "cached": True,
                "reminders": rows,
            }

    names = _name_map(api)
    items = [
        r
        for r in _scan_reminders(api, include_completed=(status != "incomplete"))
        if not getattr(r, "deleted", False)
    ]
    items = _status_filter(items, status)
    serialized = [serialize_reminder(r, tz, names.get(r.list_id)) for r in items]
    if cache and status == "incomplete":
        # Always cache the complete unfiltered scan, whatever filters or
        # limit the caller asked for, so filtered queries never poison it.
        cache.write(
            {
                "scope": CACHE_SCOPE,
                "count": len(serialized),
                "reminders": serialized,
                "scanned_at": time.time(),
            }
        )
    rows = _filter_rows(serialized, **filters)
    return {
        "list": None,
        "scope": CACHE_SCOPE if status == "incomplete" else status,
        "count": len(rows),
        "cached": False,
        "reminders": rows,
    }


def _status_filter(items: list[Any], status: str) -> list[Any]:
    if status == "incomplete":
        return [r for r in items if not r.completed]
    if status == "completed":
        return [r for r in items if r.completed]
    return items


def add_reminder(
    api: Any,
    *,
    list_name: str,
    title: str,
    due: _dt.datetime | None,
    notes: str | None,
    priority: int = 0,
    flagged: bool = False,
    all_day: bool = False,
    parent_reminder_id: str | None = None,
    alarm: bool = False,
    tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Create a reminder. Note that pyicloud treats a naive `due` as UTC.

    `alarm=True` also creates a date alarm at the due date so Apple devices
    alert when the reminder is due (requires a timed due date). The IANA time
    zone for the due date is taken from the resolved datetime's zone, never
    hardcoded.
    """
    lid = _list_id_by_name(api, list_name)
    if not lid:
        raise NotFoundError(f"list not found: {list_name}")
    # Convert a fixed-offset or UTC due into the session IANA zone so the
    # stored time and its time_zone agree, and so alarm=True works with an
    # offset string like "2027-01-05T10:00:00-05:00".
    time_zone = None
    if due is not None:
        if due.tzinfo is None:
            due = due.replace(tzinfo=tz)
        due = due.astimezone(tz)
        if all_day:
            # drop the time of day so the stored date never shifts
            due = due.replace(hour=0, minute=0, second=0, microsecond=0)
        time_zone = getattr(due.tzinfo, "key", None) or None
    r = api.reminders.create(
        list_id=lid,
        title=title,
        desc=notes or "",
        due_date=due,
        priority=priority,
        flagged=flagged,
        all_day=all_day,
        parent_reminder_id=parent_reminder_id,
        time_zone=time_zone,
        alarm=alarm,
    )
    _refresh_cache(cache, api, r, tz)
    return {"ok": True, "created": serialize_reminder(r, tz, list_name)}


def complete_reminder(
    api: Any, *, reminder_id: str, tz: ZoneInfo, cache: Cache | None = None
) -> dict[str, Any]:
    """Mark a reminder complete via `completed=True` + `update`."""
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    r.completed = True
    api.reminders.update(r)
    if cache:
        cache.drop(reminder_id)
    return {"ok": True, "completed": {"id": reminder_id, "title": r.title}}


def delete_reminder(
    api: Any, *, reminder_id: str, cache: Cache | None = None
) -> dict[str, Any]:
    """Soft-delete a reminder."""
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    title = r.title
    api.reminders.delete(r)
    if cache:
        cache.drop(reminder_id)
    return {"ok": True, "deleted": {"id": reminder_id, "title": title}}


_UNSET = object()


def update_reminder(
    api: Any,
    *,
    reminder_id: str,
    title: Any = _UNSET,
    notes: Any = _UNSET,
    due: Any = _UNSET,
    priority: Any = _UNSET,
    flagged: Any = _UNSET,
    all_day: Any = _UNSET,
    completed: Any = _UNSET,
    tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Patch fields on an existing reminder.

    Omitted arguments are left unchanged. `due` accepts an ISO-8601 string or
    datetime to set a new due date, or the literal string `"none"` to clear
    it. Date alarms follow a timed due date automatically (they move with it
    and are removed when the due date is cleared or made all-day).
    """
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    changed: list[str] = []
    eff_all_day = bool(r.all_day) if all_day is _UNSET else bool(all_day)
    if title is not _UNSET:
        r.title = title
        changed.append("title")
    if notes is not _UNSET:
        r.desc = notes or ""
        changed.append("notes")
    if due is not _UNSET:
        if isinstance(due, str) and due.strip().lower() == "none":
            r.due_date = None
            r.time_zone = None
        else:
            d = due if isinstance(due, _dt.datetime) else parse_dt(due, tz)
            if d.tzinfo is None:
                d = d.replace(tzinfo=tz)
            # convert into the session IANA zone and record it, so the stored
            # time and time_zone agree (and alarms follow the timed due date)
            r.due_date = d.astimezone(tz)
            if eff_all_day:
                # drop the time of day so the stored date never shifts
                r.due_date = r.due_date.replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
            r.time_zone = getattr(r.due_date.tzinfo, "key", None)
        changed.append("due")
    if priority is not _UNSET:
        r.priority = int(priority)
        changed.append("priority")
    if flagged is not _UNSET:
        r.flagged = bool(flagged)
        changed.append("flagged")
    if all_day is not _UNSET:
        r.all_day = bool(all_day)
        changed.append("all_day")
        if r.all_day and due is _UNSET and r.due_date is not None:
            # Toggling to all-day without a new due date: strip the time of
            # day so the stored date never shifts. Convert into the session
            # zone first so a UTC evening timestamp keeps its local date.
            d = r.due_date
            d = d.replace(tzinfo=tz) if d.tzinfo is None else d.astimezone(tz)
            r.due_date = d.replace(hour=0, minute=0, second=0, microsecond=0)
            r.time_zone = getattr(r.due_date.tzinfo, "key", None)
            changed.append("due")
    if completed is not _UNSET:
        r.completed = bool(completed)
        changed.append("completed")
    if not changed:
        raise ValidationError("no fields to update")
    api.reminders.update(r)
    _refresh_cache(cache, api, r, tz)
    # The write has succeeded; a failure looking up the list name afterwards
    # must not turn it into an error. Fall back to no list name.
    try:
        list_name = _name_map(api).get(r.list_id)
    except Exception:
        list_name = None
    return {
        "ok": True,
        "changed": changed,
        "reminder": serialize_reminder(r, tz, list_name),
    }


def get_reminder(
    api: Any, *, reminder_id: str, tz: ZoneInfo, include_completed: bool = False
) -> dict[str, Any]:
    """Fetch one reminder with full detail: tags, recurrence, alarms,
    attachments, early reminders, urgent state, and its subtasks.

    Subtasks are scanned from the parent's own list only (not every list).
    Open subtasks are returned by default; pass `include_completed=True` to
    also include completed ones.
    """
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    names = _name_map(api)
    out = serialize_reminder(
        r, tz, names.get(r.list_id), detail=True, svc=api.reminders
    )
    out["subtasks"] = [
        serialize_reminder(s, tz, names.get(s.list_id))
        for s in _scan_reminders(
            api, list_id=r.list_id, include_completed=include_completed
        )
        if getattr(s, "parent_reminder_id", None) == reminder_id
        and not getattr(s, "deleted", False)
        and (include_completed or not s.completed)
    ]
    return {"ok": True, "reminder": out}


def list_subtasks(
    api: Any, *, reminder_id: str, tz: ZoneInfo, include_completed: bool = False
) -> dict[str, Any]:
    """List the direct subtasks of a reminder.

    Scans the parent's own list only. Open subtasks are returned by default;
    pass `include_completed=True` to also include completed ones.
    """
    parent = api.reminders.get(reminder_id)
    if not parent:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    names = _name_map(api)
    items = [
        s
        for s in _scan_reminders(
            api, list_id=parent.list_id, include_completed=include_completed
        )
        if getattr(s, "parent_reminder_id", None) == reminder_id
        and not getattr(s, "deleted", False)
        and (include_completed or not s.completed)
    ]
    return {
        "parent": {"id": reminder_id, "title": parent.title},
        "count": len(items),
        "subtasks": [serialize_reminder(s, tz, names.get(s.list_id)) for s in items],
    }


def add_recurrence(
    api: Any,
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
    tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Attach a recurrence rule to a reminder.

    `frequency` is one of daily/weekly/monthly/yearly/hourly. `days_of_week`
    accepts names (sun..sat) or one-based ints (1 Sunday ... 7 Saturday).
    `occurrence_count=0` means open-ended.
    """
    from pyicloud.services.reminders.models.domain import (
        RecurrenceDayOfWeek,
        RecurrenceFrequency,
    )

    freq_key = str(frequency).strip().lower()
    if freq_key not in _FREQ_TO_WIRE:
        raise ValidationError(
            f"frequency must be one of {sorted(_FREQ_TO_WIRE)}, got {frequency!r}"
        )
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    dow: list[RecurrenceDayOfWeek] | None = None
    if days_of_week:
        dow = []
        for d in days_of_week:
            if isinstance(d, str):
                key = d.strip().lower()[:3]
                n = _DOW_TO_WIRE.get(key)
                if n is None:
                    # accept numeric strings too ("1".."7"), not just names
                    try:
                        n = int(d.strip())
                    except ValueError:
                        raise ValidationError(f"unknown weekday {d!r}") from None
            else:
                n = int(d)
            dow.append(RecurrenceDayOfWeek(day_of_the_week=n, week_number=0))
    rule = api.reminders.create_recurrence_rule(
        r,
        frequency=RecurrenceFrequency(_FREQ_TO_WIRE[freq_key]),
        interval=interval,
        occurrence_count=occurrence_count,
        days_of_the_week=dow,
        days_of_the_month=days_of_the_month,
        weeks_of_the_year=weeks_of_the_year,
        months_of_the_year=months_of_the_year,
        set_positions=set_positions,
    )
    _refresh_cache(cache, api, r, tz)
    return {"ok": True, "rule": _serialize_recurrence_rule(rule)}


def remove_recurrence(
    api: Any, *, reminder_id: str, rule_id: str, tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Detach and delete a recurrence rule from a reminder."""
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    for rule in api.reminders.recurrence_rules_for(r):
        if rule.id == rule_id:
            api.reminders.delete_recurrence_rule(r, rule)
            _refresh_cache(cache, api, r, tz)
            return {"ok": True, "removed": rule_id}
    raise NotFoundError(f"recurrence rule not found: {rule_id}")


def add_tag(
    api: Any, *, reminder_id: str, name: str, tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Attach a hashtag (tag) to a reminder."""
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    h = api.reminders.create_hashtag(r, name.lstrip("#"))
    _refresh_cache(cache, api, r, tz)
    return {"ok": True, "tag": {"id": h.id, "name": h.name}}


def remove_tag(
    api: Any, *, reminder_id: str, name: str, tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Remove a hashtag from a reminder, by exact name or id."""
    r = api.reminders.get(reminder_id)
    if not r:
        raise NotFoundError(f"reminder not found: {reminder_id}")
    target = name.lstrip("#")
    for h in api.reminders.tags_for(r):
        if h.name == target or h.id == name:
            api.reminders.delete_hashtag(r, h)
            _refresh_cache(cache, api, r, tz)
            return {"ok": True, "removed": {"id": h.id, "name": h.name}}
    raise NotFoundError(f"tag not found on reminder: {name}")


def get_agenda(
    api: Any,
    *,
    range_name: str = "today",
    tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Events plus due tasks for a named range. Tasks come from the cache.

    Tasks due within the range are included. Ranges that start today (today,
    week, month) also pull in incomplete tasks overdue from earlier days,
    flagged `overdue`; a range that starts later (tomorrow) contains only its
    own day. An all-day task is overdue when its date is before today, and not
    overdue when dated today; timed tasks are overdue once past their time.
    """
    from .formatting import _midnight, named_range

    rng = range_name or "today"
    frm, to = named_range(rng, tz)
    now = now_local(tz)
    starts_today = frm == _midnight(tz)
    events = _calendar.list_events(api, frm, to, tz)

    tasks: list[dict[str, Any]] = []
    from_cache = False
    stale = False
    data = None
    if cache:
        if cache.fresh():
            data = cache.read()
            from_cache = True
        else:
            # cache missing or stale — rescan all lists and refresh the cache.
            # If the rescan fails, still return whatever old cache exists,
            # flagged stale, rather than losing the tasks entirely.
            try:
                data = get_reminders(
                    api, status="incomplete", tz=tz, cache=cache, refresh=True
                )
            except Exception:
                data = cache.read()
                stale = True
    if data and data.get("reminders") is not None:
        for r in data["reminders"]:
            due_local_str = r.get("due_local")
            if not due_local_str:
                continue
            local = parse_dt(due_local_str, tz)
            if local >= to:
                continue  # due after the range
            if local < frm and not starts_today:
                continue  # only ranges starting today pull in earlier days
            all_day = bool(r.get("all_day", False))
            t = dict(r)
            if all_day:
                # all-day is overdue when its date is before today
                t["overdue"] = local.date() < now.date()
            else:
                t["overdue"] = local < now
            tasks.append(t)
        tasks.sort(key=lambda t: (t.get("all_day", False), t.get("due_local") or ""))

    return {
        "range": rng,
        "now": fmt_iso(now),
        "events_count": len(events),
        "events": events,
        "tasks_due_count": len(tasks),
        "tasks_due": tasks,
        "tasks_from_cache": from_cache,
        "tasks_stale": stale,
    }
