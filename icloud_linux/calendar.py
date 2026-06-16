"""Calendar read/write against pyicloud's ``CalendarService``.

Preserves the over-return client-side filtering quirk (the API returns more
events than the window asks for) and serializes datetimes as ISO-8601. The
timezone passed to new events is the configured tz name, never hardcoded.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any
from zoneinfo import ZoneInfo

from .formatting import NotFoundError, dt_from_apple_array, fmt_iso


def _get(e: Any, key: str) -> Any:
    return e.get(key) if isinstance(e, dict) else getattr(e, key, None)


def event_start(e: Any, tz: ZoneInfo) -> _dt.datetime | None:
    """Aware start datetime of a raw event, or ``None``."""
    return dt_from_apple_array(_get(e, "startDate"), tz)


def list_calendars(api: Any) -> list[dict[str, Any]]:
    """Return ``[{"title", "guid"}]`` for every calendar."""
    out: list[dict[str, Any]] = []
    for c in api.calendar.get_calendars(as_objs=False):
        out.append({"title": _get(c, "title"), "guid": _get(c, "guid")})
    return out


def get_events_in_range(
    api: Any, frm: _dt.datetime, to: _dt.datetime, tz: ZoneInfo
) -> list[Any]:
    """Fetch events and re-filter half-open ``frm <= start < to``, sorted.

    The pyicloud API over-returns (whole month, inclusive endDate), so the
    window must be enforced client-side.
    """
    res = [
        e
        for e in api.calendar.get_events(from_dt=frm, to_dt=to)
        if (event_start(e, tz) is not None and frm <= event_start(e, tz) < to)
    ]
    res.sort(key=lambda e: event_start(e, tz) or _dt.datetime.max.replace(tzinfo=tz))
    return res


def serialize_event(e: Any, tz: ZoneInfo) -> dict[str, Any]:
    """Serialize a raw event to the canonical JSON shape."""
    start = event_start(e, tz)
    end = dt_from_apple_array(_get(e, "endDate"), tz)
    return {
        "guid": _get(e, "guid"),
        "title": _get(e, "title"),
        "start": fmt_iso(start),
        "end": fmt_iso(end),
        "all_day": bool(_get(e, "allDay")),
        "location": _get(e, "location") or None,
        "calendar": _get(e, "pGuid"),
    }


def list_events(
    api: Any, frm: _dt.datetime, to: _dt.datetime, tz: ZoneInfo
) -> list[dict[str, Any]]:
    """Serialized events within the half-open window."""
    return [serialize_event(e, tz) for e in get_events_in_range(api, frm, to, tz)]


def _calendar_guid(api: Any, title: str) -> str | None:
    for c in api.calendar.get_calendars(as_objs=False):
        if _get(c, "title") == title:
            return _get(c, "guid")
    return None


def add_event(
    api: Any,
    *,
    calendar: str,
    title: str,
    start: _dt.datetime,
    end: _dt.datetime | None,
    location: str | None,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """Create an event in ``calendar`` (resolved by title). End defaults to +1h."""
    from pyicloud.services.calendar import EventObject

    guid = _calendar_guid(api, calendar)
    if not guid:
        raise NotFoundError(f"calendar not found: {calendar}")
    if end is None:
        end = start + _dt.timedelta(hours=1)
    ev = EventObject(
        pguid=guid,
        title=title,
        start_date=start,
        end_date=end,
        tz=str(tz),
        location=location or "",
    )
    api.calendar.add_event(ev)
    return {
        "guid": getattr(ev, "guid", None),
        "title": title,
        "start": fmt_iso(start),
        "end": fmt_iso(end),
        "all_day": False,
        "location": location or None,
        "calendar": guid,
    }


def delete_event(
    api: Any,
    *,
    guid: str,
    frm: _dt.datetime | None,
    to: _dt.datetime | None,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """Locate an event in a date window and remove it (recovering its etag)."""
    from pyicloud.services.calendar import EventObject

    now = _dt.datetime.now(tz)
    if frm is None or to is None:
        frm = now - _dt.timedelta(days=7)
        to = now + _dt.timedelta(days=60)

    target = None
    for e in api.calendar.get_events(from_dt=frm, to_dt=to):
        if _get(e, "guid") == guid:
            target = e
            break
    if target is None:
        raise NotFoundError(f"event not found by guid: {guid} (try --range/--from/--to)")

    ev = EventObject(
        pguid=_get(target, "pGuid"),
        title=_get(target, "title") or "",
        guid=_get(target, "guid"),
    )
    ev.etag = _get(target, "etag")
    api.calendar.remove_event(ev)
    return serialize_event(target, tz)
