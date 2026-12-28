"""Calendar read/write against pyicloud's `CalendarService`.

The API returns more events than the window asks for, so we re-filter on the
client side. Datetimes are serialized as ISO-8601, and new events use the
configured tz name rather than a hardcoded one.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any
from zoneinfo import ZoneInfo

from .formatting import NotFoundError, dt_from_apple_array, fmt_iso


def _get(e: Any, key: str) -> Any:
    return e.get(key) if isinstance(e, dict) else getattr(e, key, None)


_OFFSET_RE = re.compile(r"^([+-])(\d{1,2})(?::?(\d{2}))?$")


def _parse_tz_name(name: str) -> ZoneInfo | _dt.timezone | None:
    """Resolve an event tz string to a tzinfo.

    Handles IANA names (`America/New_York`) and fixed-offset strings written
    by `add_event` for non-IANA zones (`UTC-05:00`, `-05:00`, `+05:30`).
    Returns None when the string is neither, so the caller can fall back.
    """
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        pass
    s = name.strip()
    if s.upper().startswith("UTC"):
        s = s[3:]
    m = _OFFSET_RE.match(s)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        delta = _dt.timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
        return _dt.timezone(sign * delta)
    return None


def _event_tz(e: Any, default: ZoneInfo) -> ZoneInfo:
    """The event's own zone when present and parseable, else the session default."""
    name = _get(e, "tz")
    if not name:
        return default
    tz = _parse_tz_name(name)
    return tz if tz is not None else default


def event_start(e: Any, tz: ZoneInfo) -> _dt.datetime | None:
    """Aware start datetime of a raw event, in the event's own zone."""
    return dt_from_apple_array(_get(e, "startDate"), _event_tz(e, tz))


def event_end(e: Any, tz: ZoneInfo) -> _dt.datetime | None:
    """Aware end datetime of a raw event, in the event's own zone."""
    return dt_from_apple_array(_get(e, "endDate"), _event_tz(e, tz))


def list_calendars(api: Any) -> list[dict[str, Any]]:
    """Return `[{"title", "guid"}]` for every calendar."""
    out: list[dict[str, Any]] = []
    for c in api.calendar.get_calendars(as_objs=False):
        out.append({"title": _get(c, "title"), "guid": _get(c, "guid")})
    return out


def get_events_in_range(
    api: Any, frm: _dt.datetime, to: _dt.datetime, tz: ZoneInfo
) -> list[Any]:
    """Fetch events and keep those that overlap the half-open `[frm, to)`.

    pyicloud over-returns (whole month, inclusive endDate), so the window is
    enforced client-side. An event is included when it starts before `to` AND
    ends after `frm` — i.e. anything overlapping the window, including events
    that started before it and span into it — not only events that start in it.
    """
    res = []
    for e in api.calendar.get_events(from_dt=frm, to_dt=to):
        s = event_start(e, tz)
        if s is None:
            continue
        en = event_end(e, tz) or s
        if s == en:
            # zero-length / all-day event: include when its start is inside
            # the window (the half-open overlap test would drop it)
            if frm <= s < to:
                res.append(e)
        elif s < to and en > frm:
            res.append(e)
    res.sort(key=lambda e: event_start(e, tz) or _dt.datetime.max.replace(tzinfo=tz))
    return res


def serialize_event(
    e: Any, tz: ZoneInfo, cal_names: dict[str, str] | None = None
) -> dict[str, Any]:
    """Serialize a raw event to the canonical JSON shape.

    `calendar` stays the calendar's pGuid for backwards compatibility;
    `calendar_name` resolves it to a title when a `cal_names` map is given
    (one lookup per list_events call, not per event).
    """
    etz = _event_tz(e, tz)
    start = dt_from_apple_array(_get(e, "startDate"), etz)
    end = dt_from_apple_array(_get(e, "endDate"), etz)
    pguid = _get(e, "pGuid")
    return {
        "guid": _get(e, "guid"),
        "title": _get(e, "title"),
        "start": fmt_iso(start),
        "end": fmt_iso(end),
        "all_day": bool(_get(e, "allDay")),
        "location": _get(e, "location") or None,
        "description": _get(e, "description") or None,
        "calendar": pguid,
        "calendar_name": (cal_names or {}).get(pguid),
    }


def _calendar_name_map(api: Any) -> dict[str, str]:
    """One guid -> title lookup for every calendar, per list_events call."""
    out: dict[str, str] = {}
    for c in api.calendar.get_calendars(as_objs=False):
        guid = _get(c, "guid")
        if guid:
            out[guid] = _get(c, "title")
    return out


def list_events(
    api: Any, frm: _dt.datetime, to: _dt.datetime, tz: ZoneInfo
) -> list[dict[str, Any]]:
    """Serialized events within the half-open window."""
    names = _calendar_name_map(api)
    return [
        serialize_event(e, tz, names)
        for e in get_events_in_range(api, frm, to, tz)
    ]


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
    all_day: bool = False,
    description: str | None = None,
) -> dict[str, Any]:
    """Create an event in `calendar` (resolved by title). End defaults to +1h,
    or +1 day for all-day events (EventObject requires start < end)."""
    from dataclasses import dataclass as _dataclass

    from pyicloud.services.calendar import EventObject

    @_dataclass
    class _EventWithDescription(EventObject):
        """EventObject plus a description field.

        The pinned pyicloud's EventObject has `all_day` but no `description`;
        the wire format (AppleCalendarEvent) does, so override the conversion
        to carry it through.
        """

        description: str = ""

        def to_apple_event(self):
            apple = super().to_apple_event()
            apple.description = self.description
            return apple

    guid = _calendar_guid(api, calendar)
    if not guid:
        raise NotFoundError(f"calendar not found: {calendar}")
    # EventObject expects naive wall-clock times plus an IANA tz string.
    # Derive the event's zone from the start datetime's own tzinfo (the
    # session tz may differ — e.g. a UTC server — and would shift the event),
    # then express BOTH start and end in that zone before stripping the
    # offset. Converting end into start's zone matters when the two arrive
    # with different UTC offsets: stripping each independently would label
    # end's wall-clock time with start's zone and save the wrong instant.
    # A fixed-offset start (no IANA key) is not a valid EventObject zone, so
    # fall back to the session timezone and save that instead.
    # Convert into the event zone BEFORE normalizing an all-day start to
    # midnight: zeroing first would shift a fixed-offset or UTC start off
    # midnight once converted (00:00+02:00 becomes 17:00 of the previous
    # day in EST).
    start_tz = start.tzinfo or tz
    if getattr(start_tz, "key", None) is None:
        start_tz = tz
    start = start.astimezone(start_tz)
    if all_day:
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        if end is None:
            end = start + _dt.timedelta(days=1)
    elif end is None:
        end = start + _dt.timedelta(hours=1)
    end = end.astimezone(start_tz)
    ev = _EventWithDescription(
        pguid=guid,
        title=title,
        start_date=start.replace(tzinfo=None),
        end_date=end.replace(tzinfo=None),
        tz=str(start_tz.key),
        location=location or "",
        all_day=all_day,
        description=description or "",
    )
    api.calendar.add_event(ev)
    return {
        "guid": getattr(ev, "guid", None),
        "title": title,
        "start": fmt_iso(start),
        "end": fmt_iso(end),
        "all_day": all_day,
        "location": location or None,
        "description": description or None,
        "calendar": guid,
        "calendar_name": calendar,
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
        raise NotFoundError(
            f"event not found by guid: {guid} (try --range/--from/--to)"
        )

    ev = EventObject(
        pguid=_get(target, "pGuid"),
        title=_get(target, "title") or "",
        guid=_get(target, "guid"),
    )
    ev.etag = _get(target, "etag")
    api.calendar.remove_event(ev)
    return serialize_event(target, tz)
