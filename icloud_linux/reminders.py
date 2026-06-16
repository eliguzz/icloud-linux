"""Reminders R/W via CloudKit plus the agenda view.

Preserves the proven quirks: ``deleted`` filtering, completion by setting
``completed=True`` + ``update`` (pyicloud has no ``complete()``), the slow
all-lists scan backed by an on-disk cache (TTL 1800s, scope ``all_incomplete``),
and the agenda half-open gating with overdue suppression for all-day tasks.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import time
from typing import Any, Literal
from zoneinfo import ZoneInfo

from . import calendar as _calendar
from .formatting import (
    NotFoundError,
    fmt_iso,
    now_local,
    parse_dt,
    reminder_due,
)

APP_NAME = "icloud-linux"
CACHE_TTL = 1800
CACHE_SCOPE = "all_incomplete"


class Cache:
    """JSON disk cache for the all-lists incomplete scan."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or _default_cache_path()

    def fresh(self) -> bool:
        return (
            os.path.exists(self.path)
            and (time.time() - os.path.getmtime(self.path)) < CACHE_TTL
        )

    def read(self) -> dict[str, Any] | None:
        if not os.path.exists(self.path):
            return None
        try:
            with open(self.path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def write(self, data: dict[str, Any]) -> None:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, default=str)
        except Exception:
            pass

    def drop(self, reminder_id: str) -> None:
        """Surgically remove an id from the cache and decrement count."""
        c = self.read()
        if c and c.get("reminders") is not None:
            c["reminders"] = [
                r for r in c["reminders"] if r.get("id") != reminder_id
            ]
            c["count"] = len(c["reminders"])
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


def list_reminder_lists(api: Any) -> list[dict[str, Any]]:
    """Return ``[{"title", "id"}]`` for every reminders list."""
    return [{"title": lst.title, "id": lst.id} for lst in api.reminders.lists()]


def serialize_reminder(
    r: Any, tz: ZoneInfo, list_name: str | None
) -> dict[str, Any]:
    """Serialize a Reminder to the canonical JSON shape."""
    raw = str(r.due_date) if r.due_date else None
    due = reminder_due(raw, tz)
    due_time: str | None = None
    if due["due_local"] and not due["all_day"]:
        local = parse_dt(due["due_local"], tz)
        due_time = local.strftime("%H:%M")
    return {
        "id": r.id,
        "title": r.title,
        "notes": (getattr(r, "desc", None) or None),
        "completed": bool(r.completed),
        "due_iso": due["due_iso"],
        "due_local": due["due_local"],
        "due_time": due_time,
        "all_day": due["all_day"],
        "priority": getattr(r, "priority", 0),
        "list": list_name,
    }


def get_reminders(
    api: Any,
    *,
    list_name: str | None = None,
    status: Literal["incomplete", "completed", "all"] = "incomplete",
    limit: int | None = None,
    tz: ZoneInfo,
    cache: Cache | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """Fetch reminders, optionally for one list, with status filtering.

    When ``list_name`` is ``None`` the slow all-lists scan is served from the
    cache (unless ``refresh``).
    """
    if list_name is not None:
        lid = _list_id_by_name(api, list_name)
        if not lid:
            raise NotFoundError(f"list not found: {list_name}")
        names = _name_map(api)
        items = [
            r
            for r in api.reminders.reminders(list_id=lid)
            if not getattr(r, "deleted", False)
        ]
        items = _status_filter(items, status)
        if limit:
            items = items[:limit]
        return {
            "list": list_name,
            "scope": "list",
            "count": len(items),
            "cached": False,
            "reminders": [
                serialize_reminder(r, tz, names.get(r.list_id)) for r in items
            ],
        }

    # All-lists scan (slow) — cache only the incomplete scope.
    if cache and status == "incomplete" and not refresh and cache.fresh():
        data = cache.read()
        if data is not None:
            return {
                "list": None,
                "scope": CACHE_SCOPE,
                "count": data.get("count", len(data.get("reminders", []))),
                "cached": True,
                "reminders": data.get("reminders", []),
            }

    names = _name_map(api)
    items = [
        r
        for r in api.reminders.reminders()
        if not getattr(r, "deleted", False)
    ]
    items = _status_filter(items, status)
    if limit:
        items = items[:limit]
    serialized = [serialize_reminder(r, tz, names.get(r.list_id)) for r in items]
    result = {
        "list": None,
        "scope": CACHE_SCOPE if status == "incomplete" else status,
        "count": len(serialized),
        "cached": False,
        "reminders": serialized,
    }
    if cache and status == "incomplete" and not limit:
        cache.write(
            {"scope": CACHE_SCOPE, "count": len(serialized), "reminders": serialized}
        )
    return result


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
    tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Create a reminder. NOTE: pyicloud treats a naive ``due`` as UTC."""
    lid = _list_id_by_name(api, list_name)
    if not lid:
        raise NotFoundError(f"list not found: {list_name}")
    r = api.reminders.create(
        list_id=lid,
        title=title,
        desc=notes or "",
        due_date=due,
        priority=priority,
    )
    return {"ok": True, "created": serialize_reminder(r, tz, list_name)}


def complete_reminder(
    api: Any, *, reminder_id: str, tz: ZoneInfo, cache: Cache | None = None
) -> dict[str, Any]:
    """Mark a reminder complete via ``completed=True`` + ``update``."""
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


def get_agenda(
    api: Any,
    *,
    range_name: str = "today",
    tz: ZoneInfo,
    cache: Cache | None = None,
) -> dict[str, Any]:
    """Events + due tasks for a named range. Tasks are derived from cache.

    Tasks are gated half-open into the range; ``overdue`` is suppressed for
    all-day tasks.
    """
    from .formatting import named_range

    rng = range_name or "today"
    frm, to = named_range(rng, tz)
    now = now_local(tz)
    events = _calendar.list_events(api, frm, to, tz)

    tasks: list[dict[str, Any]] = []
    from_cache = False
    data = cache.read() if cache else None
    if data and data.get("reminders") is not None:
        from_cache = True
        for r in data["reminders"]:
            due = reminder_due(r.get("due_iso") or r.get("due"), tz)
            if not due["due_local"]:
                continue
            local = parse_dt(due["due_local"], tz)
            if not (frm <= local < to):
                continue
            t = dict(r)
            t["overdue"] = (not due["all_day"]) and (local < now)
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
    }
