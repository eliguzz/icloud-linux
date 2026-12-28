"""Unit tests for the pure logic in icloud-linux (no network, no iCloud).

Run with: python -m unittest discover -s tests   (or pytest).
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import io
import logging
import os
import tempfile
import threading
import time
import tomllib
import unittest
from importlib.util import find_spec
from unittest import mock
from zoneinfo import ZoneInfo

from icloud_linux import calendar as cal
from icloud_linux import contacts as con
from icloud_linux import notes as notes_mod
from icloud_linux import reminders as rem
from icloud_linux.config import Config, load_config, save_config
from icloud_linux.reminders import _DOW_TO_WIRE, _FREQ_TO_WIRE, Cache

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EST = ZoneInfo("America/New_York")


class TestCalendarTz(unittest.TestCase):
    def test_parse_offset_strings(self):
        self.assertEqual(
            cal._parse_tz_name("UTC-05:00"),
            _dt.timezone(_dt.timedelta(hours=-5)),
        )
        self.assertEqual(
            cal._parse_tz_name("-05:00"),
            _dt.timezone(_dt.timedelta(hours=-5)),
        )
        self.assertEqual(
            cal._parse_tz_name("+05:30"),
            _dt.timezone(_dt.timedelta(hours=5, minutes=30)),
        )
        self.assertEqual(
            cal._parse_tz_name("UTC+5"),
            _dt.timezone(_dt.timedelta(hours=5)),
        )

    def test_parse_iana(self):
        self.assertEqual(
            cal._parse_tz_name("America/New_York"),
            ZoneInfo("America/New_York"),
        )

    def test_parse_garbage_is_none(self):
        self.assertIsNone(cal._parse_tz_name("garbage"))
        self.assertIsNone(cal._parse_tz_name(""))
        self.assertIsNone(cal._parse_tz_name(None))

    def test_event_tz_falls_back(self):
        default = ZoneInfo("America/New_York")
        self.assertEqual(
            cal._event_tz({"tz": "UTC-05:00"}, default),
            _dt.timezone(_dt.timedelta(hours=-5)),
        )
        self.assertEqual(
            cal._event_tz({"tz": "America/New_York"}, default),
            ZoneInfo("America/New_York"),
        )
        self.assertEqual(cal._event_tz({}, default), default)
        self.assertEqual(cal._event_tz({"tz": "garbage"}, default), default)


class TestCache(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cache = Cache(os.path.join(self.dir, "c.json"))

    def test_upsert_replaces_and_appends(self):
        self.cache.write({"scope": "all_incomplete", "count": 2,
                          "reminders": [
                              {"id": "A", "title": "x"},
                              {"id": "B", "title": "y"},
                          ]})
        self.cache.upsert({"id": "A", "title": "x-edited"})
        d = self.cache.read()
        self.assertEqual(d["count"], 2)
        self.assertEqual([r["title"] for r in d["reminders"]], ["y", "x-edited"])
        self.cache.upsert({"id": "C", "title": "new"})
        self.assertEqual(self.cache.read()["count"], 3)

    def test_upsert_noop_without_cache(self):
        c = Cache(os.path.join(self.dir, "none.json"))
        c.upsert({"id": "Z"})
        self.assertIsNone(c.read())

    def test_drop_removes(self):
        self.cache.write({"scope": "all_incomplete", "count": 2,
                          "reminders": [{"id": "A"}, {"id": "B"}]})
        self.cache.drop("A")
        self.assertEqual([r["id"] for r in self.cache.read()["reminders"]], ["B"])


class TestContacts(unittest.TestCase):
    def test_name_falls_back_to_company(self):
        self.assertEqual(con._name({"firstName": "Eli", "lastName": "G"}), "Eli G")
        self.assertEqual(con._name({"organization": "Acme"}), "Acme")
        self.assertEqual(con._name({}), "(no name)")

    def test_serialize_includes_company_name(self):
        out = con.serialize_contact(
            {"contactId": "1", "organization": "Acme", "isCompany": True}
        )
        self.assertEqual(out["company_name"], "Acme")
        self.assertTrue(out["company"])

    def test_search_matches_company(self):
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Josh", "lastName": "G"},
                {"contactId": "2", "organization": "Acme Corp"},
            ]
        class FakeAPI:
            contacts = FakeContacts()
        res = con.list_contacts(FakeAPI(), search="acme")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["contacts"][0]["name"], "Acme Corp")


class TestWeekdayAndFrequencyMaps(unittest.TestCase):
    def test_weekday_wire_values(self):
        self.assertEqual(_DOW_TO_WIRE["sun"], 1)
        self.assertEqual(_DOW_TO_WIRE["sat"], 7)

    def test_frequency_wire_values(self):
        self.assertEqual(_FREQ_TO_WIRE["daily"], 0)
        self.assertEqual(_FREQ_TO_WIRE["hourly"], 4)


class TestConfigPathAndContacts(unittest.TestCase):
    def test_path_roundtrip_and_contacts_enabled(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "config.toml")
        cfg = load_config(p)
        self.assertEqual(cfg.path, p)
        self.assertFalse(cfg.contacts_enabled)
        object.__setattr__(cfg, "contacts_enabled", True)
        object.__setattr__(cfg, "apple_id", "me@example.com")
        save_config(cfg)  # no explicit path -> writes to cfg.path
        reloaded = load_config(p)
        self.assertEqual(reloaded.apple_id, "me@example.com")
        self.assertTrue(reloaded.contacts_enabled)
        self.assertEqual(reloaded.path, p)

    def test_save_defaults_to_cfg_path_not_default(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "custom.toml")
        cfg = load_config(p)
        object.__setattr__(cfg, "apple_id", "x@y.com")
        save_config(cfg)
        self.assertTrue(os.path.exists(p))


# --------------------------------------------------------------------------- #
# Fakes shared by the second-round tests
# --------------------------------------------------------------------------- #


class _FakeReminder:
    def __init__(self, id, title, list_id="L1", **kw):
        self.id = id
        self.title = title
        self.list_id = list_id
        self.desc = kw.get("desc", "")
        self.completed = kw.get("completed", False)
        self.due_date = kw.get("due_date")
        self.priority = kw.get("priority", 0)
        self.flagged = kw.get("flagged", False)
        self.all_day = kw.get("all_day", False)
        self.deleted = False
        self.parent_reminder_id = kw.get("parent")
        self.early_reminders = ()
        self.urgent = None
        self.created = self.modified = None


class _FakeList:
    def __init__(self, id, title):
        self.id = id
        self.title = title


class TestAddReminderUpsertsCache(unittest.TestCase):
    """Fix 2: add_reminder must upsert the new reminder into the cache."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cache = Cache(os.path.join(self.dir, "c.json"))
        self.cache.write({"scope": "all_incomplete", "count": 1,
                          "reminders": [{"id": "old", "title": "old"}],
                          "scanned_at": 1.0})

    def test_add_reminder_upserts_into_cache(self):
        class FakeAPI:
            class reminders:
                @staticmethod
                def lists():
                    return [_FakeList("L1", "Reminders")]

                @staticmethod
                def create(list_id, title, desc="", due_date=None, priority=0,
                           flagged=False, all_day=False, parent_reminder_id=None,
                           time_zone=None, alarm=False):
                    return _FakeReminder("new", title, list_id=list_id, desc=desc,
                                         due_date=due_date, priority=priority,
                                         flagged=flagged)

        out = rem.add_reminder(FakeAPI, list_name="Reminders", title="Buy milk",
                               due=_dt.datetime(2026, 12, 25, 9, 0, tzinfo=EST),
                               notes=None, priority=0, tz=EST, cache=self.cache)
        self.assertTrue(out["ok"])
        d = self.cache.read()
        ids = [r["id"] for r in d["reminders"]]
        self.assertIn("new", ids)
        self.assertIn("old", ids)  # existing entry preserved
        self.assertEqual(d["count"], 2)


class TestCacheAgeNotReset(unittest.TestCase):
    """Fix 3: upsert/drop must not reset the cache age; fresh() uses scanned_at."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cache = Cache(os.path.join(self.dir, "c.json"))

    def test_fresh_uses_scanned_at_not_mtime(self):
        self.cache.write({"scope": "all_incomplete", "count": 0, "reminders": [],
                          "scanned_at": time.time()})
        self.assertTrue(self.cache.fresh())
        self.cache.write({"scope": "all_incomplete", "count": 0, "reminders": [],
                          "scanned_at": time.time() - rem.CACHE_TTL - 10})
        self.assertFalse(self.cache.fresh())

    def test_upsert_and_drop_preserve_scanned_at(self):
        old = time.time() - 100
        self.cache.write({"scope": "all_incomplete", "count": 1,
                          "reminders": [{"id": "A", "title": "x"}],
                          "scanned_at": old})
        self.cache.upsert({"id": "B", "title": "y"})
        self.assertEqual(self.cache.read()["scanned_at"], old)
        self.cache.drop("A")
        self.assertEqual(self.cache.read()["scanned_at"], old)
        self.assertTrue(self.cache.fresh())

    def test_fresh_false_without_scanned_at(self):
        self.cache.write({"scope": "all_incomplete", "count": 0, "reminders": []})
        self.assertFalse(self.cache.fresh())


class TestRefreshCacheSwallowsErrors(unittest.TestCase):
    """Fix 4: a cache refresh failure after a successful write is logged, not raised."""

    def test_update_reminder_returns_success_when_cache_refresh_fails(self):
        class BoomCache(Cache):
            def upsert(self, reminder):
                raise RuntimeError("cache boom")

        class FakeAPI:
            class reminders:
                @staticmethod
                def get(rid):
                    return _FakeReminder("R1", "task")

                @staticmethod
                def update(r):
                    pass

                @staticmethod
                def lists():
                    return [_FakeList("L1", "Reminders")]

        cache = BoomCache(os.path.join(tempfile.mkdtemp(), "c.json"))
        out = rem.update_reminder(FakeAPI, reminder_id="R1", title="renamed",
                                  tz=EST, cache=cache)
        self.assertTrue(out["ok"])
        self.assertEqual(out["changed"], ["title"])


@unittest.skipUnless(find_spec("pyicloud"), "requires pyicloud")
class TestAddEventFixedOffset(unittest.TestCase):
    """Fix 5: a fixed-offset start is saved in the session timezone, not the offset."""

    def test_fixed_offset_start_uses_session_tz(self):
        captured = {}

        class FakeCalendar:
            def get_calendars(self, as_objs=False):
                return [{"title": "Work", "guid": "g1"}]

            def add_event(self, ev):
                captured["ev"] = ev

        class FakeAPI:
            calendar = FakeCalendar()

        start = _dt.datetime(2026, 12, 25, 10, 0,
                             tzinfo=_dt.timezone(_dt.timedelta(hours=-5)))
        end = _dt.datetime(2026, 12, 25, 11, 0,
                           tzinfo=_dt.timezone(_dt.timedelta(hours=-5)))
        out = cal.add_event(FakeAPI, calendar="Work", title="Meeting",
                            start=start, end=end, location=None, tz=EST)
        ev = captured["ev"]
        # saved zone is the session IANA zone, not the fixed offset
        self.assertEqual(ev.tz, "America/New_York")
        # 10:00 at -05:00 == 10:00 EST, so the wall clock is preserved
        self.assertEqual(ev.start_date.hour, 10)
        self.assertEqual(ev.end_date.hour, 11)
        self.assertEqual(out["title"], "Meeting")


class TestGetAgendaRescans(unittest.TestCase):
    """Fix 3: get_agenda rescans when the cache is missing or stale."""

    def _api(self, due):
        class FakeCalendar:
            def get_calendars(self, as_objs=False):
                return [{"title": "Work", "guid": "g1"}]

            def get_events(self, from_dt, to_dt):
                return []

        class FakeReminders:
            def lists(self):
                return [_FakeList("L1", "Reminders")]

            def reminders(self, list_id=None):
                return [_FakeReminder("R1", "due today", due_date=due)]

            def list_reminders(self, list_id=None, include_completed=False,
                               results_limit=200, *, max_reminders=None,
                               download_assets=True):
                return _FakeListResult([_FakeReminder("R1", "due today", due_date=due)])

        class FakeAPI:
            calendar = FakeCalendar()
            reminders = FakeReminders()

        return FakeAPI()

    def test_rescans_when_cache_missing(self):
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        due = _dt.datetime.now(EST).replace(hour=12, minute=0, second=0, microsecond=0)
        out = rem.get_agenda(self._api(due), range_name="today", tz=EST, cache=cache)
        self.assertFalse(out["tasks_from_cache"])
        self.assertEqual(out["tasks_due_count"], 1)
        self.assertEqual(out["tasks_due"][0]["title"], "due today")

    def test_uses_fresh_cache(self):
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        noon = _dt.datetime.now(EST).replace(hour=12, minute=0, second=0, microsecond=0)
        cache.write({"scope": "all_incomplete", "count": 1,
                     "reminders": [{"id": "R1", "title": "cached",
                                    "due_iso": noon.isoformat(),
                                    "due_local": noon.isoformat(),
                                    "all_day": False}],
                     "scanned_at": time.time()})
        out = rem.get_agenda(self._api(noon), range_name="today", tz=EST, cache=cache)
        self.assertTrue(out["tasks_from_cache"])
        self.assertEqual(out["tasks_due"][0]["title"], "cached")


class TestPyprojectAndExampleConfig(unittest.TestCase):
    """Fix 1 + Fix 6: packaging flag and example config."""

    def test_pyproject_allows_direct_references(self):
        with open(os.path.join(ROOT, "pyproject.toml"), "rb") as fh:
            data = tomllib.load(fh)
        self.assertTrue(data["tool"]["hatch"]["metadata"]["allow-direct-references"])

    def test_example_config_has_contacts_disabled(self):
        with open(os.path.join(ROOT, "examples", "config.example.toml"), "rb") as fh:
            data = tomllib.load(fh)
        self.assertFalse(data["contacts"]["enabled"])


class _FakeListResult:
    """Stands in for pyicloud's ListRemindersResult."""

    def __init__(self, reminders):
        self.reminders = list(reminders)


class _FakeReminders:
    def __init__(self, reminders=None, lists=None):
        self._reminders = list(reminders or [])
        self._lists = lists if lists is not None else [_FakeList("L1", "Reminders")]
        self.created = []
        self.updated = []
        self.calls = []
        self.lists_raises = False
        self.reminders_raises = False

    def lists(self):
        if self.lists_raises:
            raise RuntimeError("lists boom")
        return self._lists

    def reminders(self, list_id=None):
        if self.reminders_raises:
            raise RuntimeError("reminders boom")
        return list(self._reminders)

    def list_reminders(self, list_id=None, include_completed=False,
                       results_limit=200, *, max_reminders=None,
                       download_assets=True):
        self.calls.append({
            "list_id": list_id,
            "include_completed": include_completed,
            "download_assets": download_assets,
        })
        items = self._reminders
        if list_id is not None:
            items = [r for r in items if r.list_id == list_id]
        if not include_completed:
            items = [r for r in items if not r.completed]
        return _FakeListResult(items)

    def create(self, **kw):
        self.created.append(kw)
        return _FakeReminder(
            kw.get("id", "new"), kw.get("title"), list_id=kw.get("list_id"),
            due_date=kw.get("due_date"), all_day=kw.get("all_day", False),
            priority=kw.get("priority", 0), flagged=kw.get("flagged", False),
        )

    def get(self, rid):
        for r in self._reminders:
            if r.id == rid:
                return r
        return None

    def update(self, r):
        self.updated.append(r)

    def tags_for(self, r):
        return []

    def recurrence_rules_for(self, r):
        return []

    def alarms_for(self, r):
        return []

    def attachments_for(self, r):
        return []


class _FakeCalendar:
    def __init__(self, events=None):
        self._events = list(events or [])

    def get_calendars(self, as_objs=False):
        return [{"title": "Work", "guid": "g1"}]

    def get_events(self, from_dt, to_dt):
        return list(self._events)

    def add_event(self, ev):
        self.added = ev


class _FakeAPI:
    def __init__(self, reminders=None, calendar=None):
        self.reminders = reminders if reminders is not None else _FakeReminders()
        self.calendar = calendar if calendar is not None else _FakeCalendar()


def _cached(due_local, all_day=False, title="t", rid="R1"):
    return {"id": rid, "title": title, "due_local": due_local,
            "all_day": all_day, "completed": False}


class TestDueTimezoneConversion(unittest.TestCase):
    """Fix 1: fixed-offset/UTC due converts to the session IANA zone; time_zone set."""

    def test_add_reminder_fixed_offset(self):
        api = _FakeAPI()
        due = _dt.datetime(2027, 1, 5, 10, 0,
                           tzinfo=_dt.timezone(_dt.timedelta(hours=-5)))
        rem.add_reminder(api, list_name="Reminders", title="t", due=due,
                         notes=None, tz=EST, alarm=True)
        kw = api.reminders.created[0]
        self.assertEqual(kw["time_zone"], "America/New_York")
        self.assertEqual(kw["due_date"].hour, 10)
        self.assertEqual(kw["due_date"].utcoffset(), _dt.timedelta(hours=-5))
        self.assertTrue(kw["alarm"])

    def test_add_reminder_utc(self):
        api = _FakeAPI()
        due = _dt.datetime(2027, 1, 5, 15, 0, tzinfo=_dt.UTC)
        rem.add_reminder(api, list_name="Reminders", title="t", due=due,
                         notes=None, tz=EST)
        kw = api.reminders.created[0]
        self.assertEqual(kw["time_zone"], "America/New_York")
        self.assertEqual(kw["due_date"].hour, 10)  # 15:00 UTC == 10:00 EST

    def test_update_reminder_sets_time_zone(self):
        r = _FakeReminder("R1", "task")
        api = _FakeAPI(reminders=_FakeReminders(reminders=[r]))
        rem.update_reminder(api, reminder_id="R1",
                            due="2027-01-05T10:00:00-05:00", tz=EST)
        self.assertEqual(r.time_zone, "America/New_York")
        self.assertEqual(r.due_date.hour, 10)


class TestAllDayFromModel(unittest.TestCase):
    """Fix 2: all_day comes from the reminder's field, never the hour."""

    def test_all_day_true_from_field(self):
        r = _FakeReminder("R1", "t", due_date=_dt.datetime(2027, 1, 5, 0, 0,
                          tzinfo=_dt.UTC), all_day=True)
        out = rem.serialize_reminder(r, EST, "Reminders")
        self.assertTrue(out["all_day"])

    def test_midnight_hour_does_not_imply_all_day(self):
        r = _FakeReminder("R1", "t",
                          due_date=_dt.datetime(2027, 1, 5, 0, 0, tzinfo=EST),
                          all_day=False)
        out = rem.serialize_reminder(r, EST, "Reminders")
        self.assertFalse(out["all_day"])

    def test_all_day_carried_through_cache_to_agenda(self):
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        noon = _dt.datetime.now(EST).replace(hour=12, minute=0, second=0, microsecond=0)
        cache.write({"scope": "all_incomplete", "count": 1,
                     "reminders": [
                         _cached(noon.isoformat(), all_day=True, title="allday")
                     ],
                     "scanned_at": time.time()})
        api = _FakeAPI()
        out = rem.get_agenda(api, range_name="today", tz=EST, cache=cache)
        self.assertEqual(out["tasks_due"][0]["all_day"], True)
        self.assertFalse(out["tasks_due"][0]["overdue"])  # all-day never overdue


class TestAllDayKeepsDate(unittest.TestCase):
    """Fix 3: an all-day reminder keeps its calendar date (Jan 5 stays Jan 5)."""

    def test_jan5_stays_jan5(self):
        # Apple stores all-day reminders at UTC midnight of the date
        r = _FakeReminder("R1", "t",
                          due_date=_dt.datetime(2027, 1, 5, 0, 0,
                                                tzinfo=_dt.UTC),
                          all_day=True)
        out = rem.serialize_reminder(r, EST, "Reminders")
        self.assertTrue(out["due_local"].startswith("2027-01-05"),
                        out["due_local"])


class TestTimedKeepsTimeAndOverdue(unittest.TestCase):
    """Fix 4: a timed 7pm reminder keeps its time and can go overdue."""

    def test_keeps_time(self):
        today = _dt.datetime.now(EST).replace(
            hour=19, minute=0, second=0, microsecond=0
        )
        r = _FakeReminder("R1", "t", due_date=today, all_day=False)
        out = rem.serialize_reminder(r, EST, "Reminders")
        self.assertEqual(out["due_time"], "19:00")
        self.assertFalse(out["all_day"])

    def test_can_go_overdue(self):
        today_mid = _dt.datetime.now(EST).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        yesterday_7pm = (today_mid - _dt.timedelta(days=1)).replace(hour=19)
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        cache.write({"scope": "all_incomplete", "count": 1,
                     "reminders": [_cached(yesterday_7pm.isoformat(), title="old")],
                     "scanned_at": time.time()})
        out = rem.get_agenda(_FakeAPI(), range_name="today", tz=EST, cache=cache)
        self.assertTrue(out["tasks_due"][0]["overdue"])


class TestAgendaIncludesOverdueEarlierDays(unittest.TestCase):
    """Fix 5: today's agenda includes incomplete reminders overdue from earlier."""

    def test_overdue_from_yesterday_included(self):
        today_mid = _dt.datetime.now(EST).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        yesterday = (today_mid - _dt.timedelta(days=2)).replace(hour=19)
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        cache.write({"scope": "all_incomplete", "count": 1,
                     "reminders": [_cached(yesterday.isoformat(), title="stale task")],
                     "scanned_at": time.time()})
        out = rem.get_agenda(_FakeAPI(), range_name="today", tz=EST, cache=cache)
        self.assertEqual(out["tasks_due_count"], 1)
        self.assertEqual(out["tasks_due"][0]["title"], "stale task")
        self.assertTrue(out["tasks_due"][0]["overdue"])


class TestEventsOverlapWindow(unittest.TestCase):
    """Fix 6: events overlapping the window are included, not just those
    starting in it."""

    def test_spanning_event_included(self):
        # event 08:00-12:00 spans a 10:00-11:00 window
        ev = {"guid": "g1", "title": "span", "tz": "America/New_York",
              "startDate": [0, 2027, 1, 5, 8, 0], "endDate": [0, 2027, 1, 5, 12, 0]}
        api = _FakeAPI(calendar=_FakeCalendar(events=[ev]))
        frm = _dt.datetime(2027, 1, 5, 10, 0, tzinfo=EST)
        to = _dt.datetime(2027, 1, 5, 11, 0, tzinfo=EST)
        res = cal.get_events_in_range(api, frm, to, EST)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["title"], "span")

    def test_non_overlapping_event_excluded(self):
        ev = {"guid": "g1", "title": "later", "tz": "America/New_York",
              "startDate": [0, 2027, 1, 5, 13, 0], "endDate": [0, 2027, 1, 5, 14, 0]}
        api = _FakeAPI(calendar=_FakeCalendar(events=[ev]))
        frm = _dt.datetime(2027, 1, 5, 10, 0, tzinfo=EST)
        to = _dt.datetime(2027, 1, 5, 11, 0, tzinfo=EST)
        self.assertEqual(cal.get_events_in_range(api, frm, to, EST), [])


class TestAgendaRescanFailureStale(unittest.TestCase):
    """Fix 7: a failed rescan still returns events + old cached reminders,
    flagged stale."""

    def test_stale_cache_returned_on_rescan_failure(self):
        today_mid = _dt.datetime.now(EST).replace(
            hour=12, minute=0, second=0, microsecond=0
        )
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        cache.write({"scope": "all_incomplete", "count": 1,
                     "reminders": [_cached(today_mid.isoformat(), title="cached task")],
                     "scanned_at": time.time() - rem.CACHE_TTL - 10})  # stale
        api = _FakeAPI()
        api.reminders.lists_raises = True  # rescan's name lookup fails
        out = rem.get_agenda(api, range_name="today", tz=EST, cache=cache)
        self.assertTrue(out["tasks_stale"])
        self.assertFalse(out["tasks_from_cache"])
        self.assertEqual(out["tasks_due"][0]["title"], "cached task")
        self.assertIn("events", out)  # events still returned


class TestUpdateReminderListLookupFailure(unittest.TestCase):
    """Fix 8: update_reminder returns success if the list-name lookup fails
    after the write."""

    def test_success_when_list_lookup_fails(self):
        r = _FakeReminder("R1", "task")
        api = _FakeAPI(reminders=_FakeReminders(reminders=[r]))
        api.reminders.lists_raises = True
        out = rem.update_reminder(api, reminder_id="R1", title="renamed", tz=EST)
        self.assertTrue(out["ok"])
        self.assertEqual(out["changed"], ["title"])
        self.assertIsNone(out["reminder"]["list"])


class TestZeroLengthEventsIncluded(unittest.TestCase):
    """Fix 1: zero-length/all-day events with start inside the window are included."""

    def _ev(self, y, m, d, h):
        return {"guid": "g", "title": "z", "tz": "America/New_York",
                "startDate": [0, y, m, d, h, 0], "endDate": [0, y, m, d, h, 0]}

    def test_zero_length_inside_window_included(self):
        api = _FakeAPI(calendar=_FakeCalendar(events=[self._ev(2027, 1, 5, 10)]))
        frm = _dt.datetime(2027, 1, 5, 9, 0, tzinfo=EST)
        to = _dt.datetime(2027, 1, 5, 11, 0, tzinfo=EST)
        self.assertEqual(len(cal.get_events_in_range(api, frm, to, EST)), 1)

    def test_zero_length_at_window_start_included(self):
        api = _FakeAPI(calendar=_FakeCalendar(events=[self._ev(2027, 1, 5, 10)]))
        frm = _dt.datetime(2027, 1, 5, 10, 0, tzinfo=EST)  # start == frm
        to = _dt.datetime(2027, 1, 5, 11, 0, tzinfo=EST)
        self.assertEqual(len(cal.get_events_in_range(api, frm, to, EST)), 1)

    def test_zero_length_outside_window_excluded(self):
        api = _FakeAPI(calendar=_FakeCalendar(events=[self._ev(2027, 1, 5, 13)]))
        frm = _dt.datetime(2027, 1, 5, 10, 0, tzinfo=EST)
        to = _dt.datetime(2027, 1, 5, 11, 0, tzinfo=EST)
        self.assertEqual(cal.get_events_in_range(api, frm, to, EST), [])


class TestAgendaTomorrowOnlyOwnDay(unittest.TestCase):
    """Fix 2: tomorrow holds only tomorrow's tasks; today pulls in earlier overdue."""

    def _cache(self, *entries):
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        cache.write({"scope": "all_incomplete", "count": len(entries),
                     "reminders": list(entries), "scanned_at": time.time()})
        return cache

    def test_tomorrow_excludes_earlier_overdue(self):
        today_mid = _dt.datetime.now(EST).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        yesterday = (today_mid - _dt.timedelta(days=1)).isoformat()
        tomorrow = (today_mid + _dt.timedelta(days=1)).isoformat()
        cache = self._cache(
            _cached(yesterday, title="old"),
            _cached(tomorrow, title="tomorrow task"),
        )
        out = rem.get_agenda(_FakeAPI(), range_name="tomorrow", tz=EST, cache=cache)
        self.assertEqual([t["title"] for t in out["tasks_due"]], ["tomorrow task"])

    def test_today_includes_earlier_overdue(self):
        today_mid = _dt.datetime.now(EST).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        yesterday = (today_mid - _dt.timedelta(days=1)).isoformat()
        cache = self._cache(_cached(yesterday, title="old"))
        out = rem.get_agenda(_FakeAPI(), range_name="today", tz=EST, cache=cache)
        self.assertEqual(out["tasks_due_count"], 1)
        self.assertTrue(out["tasks_due"][0]["overdue"])


class TestAllDayOverdueByDate(unittest.TestCase):
    """Fix 3: an all-day task is overdue when its date is before today, not on it."""

    def test_all_day_overdue_when_past_and_not_when_today(self):
        today_mid = _dt.datetime.now(EST).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        yesterday = (today_mid - _dt.timedelta(days=1)).isoformat()
        today = today_mid.isoformat()
        cache = Cache(os.path.join(tempfile.mkdtemp(), "c.json"))
        cache.write({"scope": "all_incomplete", "count": 2,
                     "reminders": [_cached(yesterday, all_day=True, title="past"),
                                   _cached(today, all_day=True, title="today")],
                     "scanned_at": time.time()})
        out = rem.get_agenda(_FakeAPI(), range_name="today", tz=EST, cache=cache)
        by_title = {t["title"]: t["overdue"] for t in out["tasks_due"]}
        self.assertTrue(by_title["past"])
        self.assertFalse(by_title["today"])


class TestAllDayDropsTime(unittest.TestCase):
    """Fix 4: all-day reminders drop the time of day before saving."""

    def test_add_reminder_all_day_drops_time(self):
        api = _FakeAPI()
        due = _dt.datetime(2027, 1, 5, 14, 30, tzinfo=EST)
        rem.add_reminder(api, list_name="Reminders", title="t", due=due,
                         notes=None, all_day=True, tz=EST)
        kw = api.reminders.created[0]
        self.assertEqual(kw["due_date"].hour, 0)
        self.assertEqual(kw["due_date"].minute, 0)
        self.assertEqual(kw["due_date"].day, 5)
        self.assertEqual(kw["time_zone"], "America/New_York")

    def test_update_reminder_all_day_drops_time(self):
        r = _FakeReminder("R1", "task")
        api = _FakeAPI(reminders=_FakeReminders(reminders=[r]))
        rem.update_reminder(api, reminder_id="R1",
                            due="2027-01-05T14:30:00", all_day=True, tz=EST)
        self.assertEqual(r.due_date.hour, 0)
        self.assertEqual(r.due_date.day, 5)


class TestScanSkipsCompletedAndAssets(unittest.TestCase):
    """Open scans never request completed reminders and never download assets."""

    def test_incomplete_scan_omits_completed_and_assets(self):
        rec = _FakeReminders(reminders=[
            _FakeReminder("o", "open"),
            _FakeReminder("d", "done", completed=True),
        ])
        out = rem.get_reminders(_FakeAPI(reminders=rec), status="incomplete", tz=EST)
        self.assertEqual(rec.calls[0]["include_completed"], False)
        self.assertEqual(rec.calls[0]["download_assets"], False)
        self.assertEqual([r["id"] for r in out["reminders"]], ["o"])

    def test_completed_and_all_scans_request_completed(self):
        for status in ("completed", "all"):
            rec = _FakeReminders(reminders=[
                _FakeReminder("o", "open"),
                _FakeReminder("d", "done", completed=True),
            ])
            rem.get_reminders(_FakeAPI(reminders=rec), status=status, tz=EST)
            self.assertEqual(rec.calls[0]["include_completed"], True)
            self.assertEqual(rec.calls[0]["download_assets"], False)

    def test_single_list_scan_uses_one_list(self):
        rec = _FakeReminders(
            reminders=[_FakeReminder("o", "open")],
            lists=[_FakeList("L1", "Reminders")],
        )
        rem.get_reminders(
            _FakeAPI(reminders=rec), list_name="Reminders",
            status="incomplete", tz=EST,
        )
        self.assertEqual(len(rec.calls), 1)
        self.assertEqual(rec.calls[0]["list_id"], "L1")


class TestSubtasksScanOneList(unittest.TestCase):
    """get_reminder / list_subtasks scan only the parent's own list."""

    def test_get_reminder_subtasks_only_parent_list(self):
        parent = _FakeReminder("P", "parent", list_id="L1")
        child = _FakeReminder("C", "child", list_id="L1", parent="P")
        other = _FakeReminder("O", "other", list_id="L2", parent="P")
        rec = _FakeReminders(
            reminders=[parent, child, other],
            lists=[_FakeList("L1", "One"), _FakeList("L2", "Two")],
        )
        out = rem.get_reminder(_FakeAPI(reminders=rec), reminder_id="P", tz=EST)
        self.assertEqual([c["list_id"] for c in rec.calls], ["L1"])
        self.assertEqual([s["id"] for s in out["reminder"]["subtasks"]], ["C"])

    def test_list_subtasks_open_by_default(self):
        parent = _FakeReminder("P", "parent", list_id="L1")
        open_child = _FakeReminder("C1", "open", list_id="L1", parent="P")
        done_child = _FakeReminder("C2", "done", list_id="L1", parent="P",
                                   completed=True)
        rec = _FakeReminders(reminders=[parent, open_child, done_child])
        out = rem.list_subtasks(_FakeAPI(reminders=rec), reminder_id="P", tz=EST)
        self.assertEqual(rec.calls[0]["include_completed"], False)
        self.assertEqual(rec.calls[0]["download_assets"], False)
        self.assertEqual([s["id"] for s in out["subtasks"]], ["C1"])

    def test_list_subtasks_include_completed(self):
        parent = _FakeReminder("P", "parent", list_id="L1")
        open_child = _FakeReminder("C1", "open", list_id="L1", parent="P")
        done_child = _FakeReminder("C2", "done", list_id="L1", parent="P",
                                   completed=True)
        rec = _FakeReminders(reminders=[parent, open_child, done_child])
        out = rem.list_subtasks(
            _FakeAPI(reminders=rec), reminder_id="P", tz=EST,
            include_completed=True,
        )
        self.assertEqual(rec.calls[0]["include_completed"], True)
        self.assertEqual(sorted(s["id"] for s in out["subtasks"]), ["C1", "C2"])


@unittest.skipUnless(find_spec("mcp"), "requires mcp")
class TestToolLogging(unittest.TestCase):
    """mcp.call_tool runs the @_logged wrapper: one log line per call."""

    def _capture(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = logging.getLogger("icloud-linux-mcp")
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
        self.addCleanup(lg.removeHandler, h)
        return buf

    def _lines(self, buf, tool):
        return [ln for ln in buf.getvalue().splitlines() if tool in ln]

    def test_successful_call_logs_name_and_duration_only(self):
        from icloud_linux import client, mcp_server

        buf = self._capture()
        with mock.patch.object(mcp_server, "_get_session", return_value=object()), \
                mock.patch.object(client, "list_calendars",
                                  return_value=[{"title": "Secret", "guid": "g1"}]):
            asyncio.run(mcp_server.mcp.call_tool("list_calendars", {}))
        lines = self._lines(buf, "list_calendars")
        self.assertEqual(len(lines), 1)
        self.assertIn(" ok ", lines[0])
        self.assertRegex(lines[0], r"in \d+\.\d+s")
        # no arguments or results leaked into the log line
        self.assertNotIn("Secret", lines[0])
        self.assertNotIn("title", lines[0])
        self.assertNotIn("g1", lines[0])

    def test_failing_call_logs_failure(self):
        from icloud_linux import mcp_server
        from icloud_linux.formatting import NeedsLoginError

        buf = self._capture()

        def _boom():
            raise NeedsLoginError("no session")

        with mock.patch.object(mcp_server, "_get_session", side_effect=_boom):
            asyncio.run(mcp_server.mcp.call_tool("list_calendars", {}))
        lines = self._lines(buf, "list_calendars")
        self.assertEqual(len(lines), 1)
        self.assertIn(" failed ", lines[0])
        self.assertRegex(lines[0], r"in \d+\.\d+s")
        # the error detail is not echoed into the log line
        self.assertNotIn("needs_login", lines[0])
        self.assertNotIn("no session", lines[0])


class TestCacheAtomicWrites(unittest.TestCase):
    """Phase 1: concurrent upsert/drop must not tear the cache file."""

    def test_concurrent_upsert_drop_leaves_valid_cache(self):
        d = tempfile.mkdtemp()
        cache = Cache(os.path.join(d, "c.json"))
        cache.write({"scope": "all_incomplete", "count": 50,
                     "reminders": [{"id": f"R{i}", "title": f"t{i}"}
                                   for i in range(50)],
                     "scanned_at": time.time()})
        errors: list[Exception] = []

        def worker(n):
            try:
                for i in range(30):
                    cache.upsert({"id": f"new{n}", "title": f"n{n}-{i}"})
                    cache.drop(f"R{(n * 7 + i) % 50}")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        data = cache.read()
        self.assertIsNotNone(data, "cache must still be valid JSON")
        ids = [r["id"] for r in data["reminders"]]
        self.assertEqual(len(ids), len(set(ids)), "duplicate ids after races")
        self.assertEqual(data["count"], len(data["reminders"]))
        stray = [f for f in os.listdir(d) if f != "c.json"]
        self.assertEqual(stray, [], f"stray temp files left behind: {stray}")


class TestCacheHitHonorsLimit(unittest.TestCase):
    """Phase 1: a fresh cache hit must apply limit, not return everything."""

    def test_limit_applied_on_cache_hit(self):
        d = tempfile.mkdtemp()
        cache = Cache(os.path.join(d, "c.json"))
        cache.write({"scope": "all_incomplete", "count": 5,
                     "reminders": [{"id": f"R{i}", "title": f"t{i}"}
                                   for i in range(5)],
                     "scanned_at": time.time()})
        out = rem.get_reminders(None, list_name=None, tz=EST, cache=cache,
                                limit=2)
        self.assertTrue(out["cached"])
        self.assertEqual(out["count"], 2)
        self.assertEqual(len(out["reminders"]), 2)


class TestAllDayToggleWithoutDueStripsTime(unittest.TestCase):
    """Phase 1: toggling all_day=True without a due strips the time of day."""

    def test_timed_due_becomes_midnight_in_session_zone(self):
        r = _FakeReminder("R1", "task",
                          due_date=_dt.datetime(2027, 1, 5, 14, 30, tzinfo=EST))
        api = _FakeAPI(reminders=_FakeReminders(reminders=[r]))
        out = rem.update_reminder(api, reminder_id="R1", all_day=True, tz=EST)
        self.assertEqual(r.due_date.hour, 0)
        self.assertEqual(r.due_date.minute, 0)
        self.assertEqual(r.due_date.day, 5)
        self.assertEqual(r.time_zone, "America/New_York")
        self.assertIn("due", out["changed"])

    def test_utc_evening_due_keeps_local_date(self):
        # 2027-01-06T02:00Z is 2027-01-05 21:00 in New York: the stored date
        # must stay the 5th, not shift to the 6th.
        r = _FakeReminder("R1", "task",
                          due_date=_dt.datetime.fromisoformat(
                              "2027-01-06T02:00:00+00:00"))
        api = _FakeAPI(reminders=_FakeReminders(reminders=[r]))
        rem.update_reminder(api, reminder_id="R1", all_day=True, tz=EST)
        self.assertEqual((r.due_date.year, r.due_date.month, r.due_date.day),
                         (2027, 1, 5))
        self.assertEqual(r.due_date.hour, 0)
        self.assertEqual(r.time_zone, "America/New_York")


class TestGetContactEmptyGuard(unittest.TestCase):
    """Phase 1: an empty id_or_name must not match the first company-less
    contact."""

    def test_empty_and_blank_raise_not_found(self):
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Josh", "lastName": "G"},
                {"contactId": "2", "organization": "Acme Corp"},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        for q in ("", "   "):
            with self.assertRaises(con.NotFoundError):
                con.get_contact(FakeAPI(), id_or_name=q)


class _NotesFolder:
    def __init__(self, id, name):
        self.id = id
        self.name = name


class _NotesNote:
    def __init__(self, id, folder):
        self.id = id
        self.folder_name = folder
        self.title = "note"
        self.text = "body text"
        self.is_locked = False


class _NotesAPI:
    """Fake notes service with one allowed folder (Work) and one not (Secret)."""

    def __init__(self):
        self.queried = []

    def folders(self):
        return [_NotesFolder("F1", "Work"), _NotesFolder("F2", "Secret")]

    def in_folder(self, fid, limit=None):
        self.queried.append(fid)
        if fid == "F2":
            return [_NotesNote("N2", "Secret")]
        return [_NotesNote("N1", "Work")]

    def get(self, nid):
        return _NotesNote(nid, "Work")


class TestNotesGetSkipsDisallowedFolders(unittest.TestCase):
    """Phase 1: notes_get only queries allowlisted folders."""

    def test_disallowed_folder_never_queried(self):
        cfg = Config(notes_enabled=True, notes_allowed_folders=["Work"])
        api_notes = _NotesAPI()

        class _API:
            notes = api_notes

        with self.assertRaises(notes_mod.NotFoundError):
            notes_mod.notes_get(_API(), cfg, note_id="N2", tz=EST)
        self.assertEqual(api_notes.queried, ["F1"])

    def test_allowed_note_returned(self):
        cfg = Config(notes_enabled=True, notes_allowed_folders=["Work"])
        api_notes = _NotesAPI()

        class _API:
            notes = api_notes

        out = notes_mod.notes_get(_API(), cfg, note_id="N1", tz=EST)
        self.assertEqual(out["text"], "body text")
        self.assertEqual(out["folder"], "Work")

    def test_empty_allowlist_fails_fast(self):
        class _Notes:
            def folders(self):
                raise AssertionError("folders must not be consulted")

        class _API:
            notes = _Notes()

        cfg = Config(notes_enabled=True, notes_allowed_folders=[])
        with self.assertRaises(notes_mod.NotFoundError):
            notes_mod.notes_get(_API(), cfg, note_id="N1", tz=EST)


@unittest.skipUnless(find_spec("mcp"), "requires mcp")
class TestSessionCache(unittest.TestCase):
    """Phase 2: the MCP server caches the session and reloads on disk changes."""

    def setUp(self):
        from icloud_linux import mcp_server
        self.ms = mcp_server
        mcp_server._invalidate_session()
        self.addCleanup(mcp_server._invalidate_session)
        self.dir = tempfile.mkdtemp()
        self.cfg_path = os.path.join(self.dir, "config.toml")
        with open(self.cfg_path, "w") as fh:
            fh.write('apple_id = "me@example.com"\n')
        self.session_dir = os.path.join(self.dir, "session")
        os.makedirs(self.session_dir)
        self.cfg = Config(apple_id="me@example.com", session_dir=self.session_dir,
                          path=self.cfg_path)

    def _patched(self, calls, sess):
        from unittest import mock
        return (
            mock.patch.object(self.ms, "load_config", return_value=self.cfg),
            mock.patch("icloud_linux.client.connect",
                       side_effect=lambda c: calls.append(c) or sess),
        )

    def test_consecutive_calls_reuse_session(self):
        calls, sess = [], object()
        p1, p2 = self._patched(calls, sess)
        with p1, p2:
            s1 = self.ms._get_session()
            s2 = self.ms._get_session()
        self.assertIs(s1, sess)
        self.assertIs(s2, sess)
        self.assertEqual(len(calls), 1)

    def test_session_dir_file_change_triggers_reload(self):
        calls, sess = [], object()
        p1, p2 = self._patched(calls, sess)
        cookie = os.path.join(self.session_dir, "cookies.db")
        with p1, p2:
            self.ms._get_session()
            self.assertEqual(len(calls), 1)
            with open(cookie, "w") as fh:  # new file: fingerprint changes
                fh.write("v1")
            self.ms._get_session()
            self.assertEqual(len(calls), 2)
            time.sleep(0.01)
            with open(cookie, "w") as fh:  # overwrite: mtime changes
                fh.write("v2-longer")
            self.ms._get_session()
            self.assertEqual(len(calls), 3)

    def test_config_change_triggers_reload(self):
        calls, sess = [], object()
        p1, p2 = self._patched(calls, sess)
        with p1, p2:
            self.ms._get_session()
            time.sleep(0.01)
            with open(self.cfg_path, "a") as fh:
                fh.write("# touched\n")
            self.ms._get_session()
        self.assertEqual(len(calls), 2)

    def test_auth_error_invalidates_and_retries_once(self):
        calls, sess = [], object()
        p1, p2 = self._patched(calls, sess)
        state = {"n": 0}

        class AuthBoom(Exception):
            status_code = 401

        def fn(session, **kw):
            state["n"] += 1
            if state["n"] == 1:
                raise AuthBoom("mid-call auth failure")
            return {"ok": True}

        fn.__name__ = "get_reminders"  # read-only: retries automatically
        with p1, p2:
            out = self.ms._run(fn)
        self.assertIn('"ok": true', out)
        self.assertEqual(state["n"], 2)
        self.assertEqual(len(calls), 2)  # session was dropped and reconnected

    def test_failing_write_runs_once(self):
        calls, sess = [], object()
        p1, p2 = self._patched(calls, sess)
        state = {"n": 0}

        class AuthBoom(Exception):
            status_code = 421

        def fn(session, **kw):
            state["n"] += 1
            raise AuthBoom("mid-call auth failure")

        fn.__name__ = "add_reminder"  # a write: no automatic retry
        with p1, p2:
            out = self.ms._run(fn)
        self.assertEqual(state["n"], 1, "write must run exactly once")
        self.assertIn("check before trying again", out)
        self.assertIn('"code": "auth"', out)

    def test_session_files_written_by_calls_do_not_force_reconnect(self):
        # pyicloud saves its session files on every request; the
        # fingerprint must be re-recorded after each call so the session
        # is reused instead of reconnected.
        calls, sess = [], object()
        cookie = os.path.join(self.session_dir, "cookies.db")

        def connect(cfg):
            calls.append(cfg)
            with open(cookie, "a") as fh:
                fh.write("session\n")
            return sess

        def fn(session, **kw):
            with open(cookie, "a") as fh:
                fh.write("request\n")
            return {"ok": True}

        fn.__name__ = "get_reminders"
        with mock.patch.object(self.ms, "load_config", return_value=self.cfg), \
                mock.patch("icloud_linux.client.connect", side_effect=connect):
            for _ in range(5):
                out = self.ms._run(fn)
                self.assertIn('"ok": true', out)
        self.assertEqual(len(calls), 1, "five calls must connect once")

    def test_login_from_another_process_reconnects(self):
        calls, sess = [], object()
        cookie = os.path.join(self.session_dir, "cookies.db")

        def fn(session, **kw):
            return {"ok": True}

        fn.__name__ = "get_reminders"
        with mock.patch.object(self.ms, "load_config", return_value=self.cfg), \
                mock.patch("icloud_linux.client.connect",
                           side_effect=lambda c: calls.append(c) or sess):
            self.ms._run(fn)
            self.assertEqual(len(calls), 1)
            time.sleep(0.01)
            with open(cookie, "w") as fh:  # login from another process
                fh.write("fresh login\n")
            self.ms._run(fn)
            self.assertEqual(len(calls), 2)

    def test_run_holds_lock_during_call(self):
        # _run must hold _SESSION_LOCK across fn(session, **kwargs) so
        # concurrent HTTP requests cannot interleave on one session;
        # _get_session re-acquires it reentrantly inside that.
        calls, sess = [], object()
        p1, p2 = self._patched(calls, sess)
        seen = {}

        def fn(session, **kw):
            def probe():
                acquired = self.ms._SESSION_LOCK.acquire(blocking=False)
                if acquired:
                    self.ms._SESSION_LOCK.release()
                seen["other_thread_acquired"] = acquired

            t = threading.Thread(target=probe)
            t.start()
            t.join()
            return {"ok": True}

        with p1, p2:
            out = self.ms._run(fn)
        self.assertIn('"ok": true', out)
        self.assertFalse(
            seen["other_thread_acquired"],
            "another thread acquired _SESSION_LOCK while fn was running",
        )


_PHONE_EMAIL_CONTACTS = [
    {"contactId": "1", "firstName": "Josh", "lastName": "G",
     "phones": [{"field": "+1 (240) 555-1234"}],
     "emails": [{"field": "josh@example.com"}]},
    {"contactId": "2", "firstName": "Ray", "lastName": "P",
     "phones": [{"field": "240-555-9999"}]},
]


class _PhoneEmailContacts:
    all = _PHONE_EMAIL_CONTACTS


class _PhoneEmailAPI:
    contacts = _PhoneEmailContacts()


class TestContactsPhoneEmail(unittest.TestCase):
    """Phase 2: contacts match by phone and email; the TTL cache reuses the list."""

    def test_phone_matches(self):
        for q, want in (("+1 (240) 555-1234", ["1"]),
                        ("2405551234", ["1"]),
                        ("240-555-9999", ["2"])):
            res = con.list_contacts(_PhoneEmailAPI(), search=q)
            self.assertEqual([c["id"] for c in res["contacts"]], want, q)

    def test_email_substring_matches(self):
        res = con.list_contacts(_PhoneEmailAPI(), search="OSH@EXAMPLE")
        self.assertEqual([c["id"] for c in res["contacts"]], ["1"])

    def test_non_phone_query_does_not_match_phones(self):
        res = con.list_contacts(_PhoneEmailAPI(), search="Bob 2")
        self.assertEqual(res["count"], 0)

    def test_get_contact_by_phone(self):
        out = con.get_contact(_PhoneEmailAPI(), id_or_name="(240) 555-9999")
        self.assertEqual(out["contact"]["id"], "2")

    def test_get_contact_exact_name_beats_email_substring(self):
        # Jordan is listed before Dan; "dan" is inside jordan@example.com,
        # but the exact name must win regardless of list order.
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Jordan", "lastName": "Lee",
                 "emails": [{"field": "jordan@example.com"}]},
                {"contactId": "2", "firstName": "Dan",
                 "emails": [{"field": "dan.lee@example.com"}]},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        out = con.get_contact(FakeAPI(), id_or_name="Dan")
        self.assertEqual(out["contact"]["id"], "2")

    def test_get_contact_unique_partial_email(self):
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Jordan", "lastName": "Lee",
                 "emails": [{"field": "jordan@example.com"}]},
                {"contactId": "2", "firstName": "Dan",
                 "emails": [{"field": "dan.lee@example.com"}]},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        out = con.get_contact(FakeAPI(), id_or_name="dan.lee@")
        self.assertEqual(out["contact"]["id"], "2")

    def test_get_contact_ambiguous_partial_lists_names(self):
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Jordan", "lastName": "Lee",
                 "emails": [{"field": "jordan.lee@example.com"}]},
                {"contactId": "2", "firstName": "Dan",
                 "emails": [{"field": "dan.lee@example.com"}]},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        with self.assertRaises(con.NotFoundError) as ctx:
            con.get_contact(FakeAPI(), id_or_name="lee@")
        self.assertIn("Jordan Lee", str(ctx.exception))
        self.assertIn("Dan", str(ctx.exception))

    def test_get_contact_partial_name_with_no_email(self):
        # The real complaint: "Dan" must find "Dan Smith" (no email), not
        # Jordan Lee, because "dan" is inside jordan@example.com.
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Jordan", "lastName": "Lee",
                 "emails": [{"field": "jordan@example.com"}]},
                {"contactId": "2", "firstName": "Dan", "lastName": "Smith"},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        out = con.get_contact(FakeAPI(), id_or_name="Dan")
        self.assertEqual(out["contact"]["id"], "2")
        self.assertEqual(out["contact"]["name"], "Dan Smith")

    def test_get_contact_two_dans_ambiguous(self):
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Dan", "lastName": "Smith"},
                {"contactId": "2", "firstName": "Dan", "lastName": "Lee"},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        with self.assertRaises(con.NotFoundError) as ctx:
            con.get_contact(FakeAPI(), id_or_name="Dan")
        self.assertIn("Dan Smith", str(ctx.exception))
        self.assertIn("Dan Lee", str(ctx.exception))

    def test_get_contact_no_dan_never_returns_jordan(self):
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Jordan", "lastName": "Lee",
                 "emails": [{"field": "jordan@example.com"}]},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        with self.assertRaises(con.NotFoundError) as ctx:
            con.get_contact(FakeAPI(), id_or_name="Dan")
        self.assertNotIn("Jordan", str(ctx.exception))

    def test_get_contact_partial_email_needs_at(self):
        class FakeContacts:
            all = [
                {"contactId": "1", "firstName": "Jordan", "lastName": "Lee",
                 "emails": [{"field": "jordan@example.com"}]},
                {"contactId": "2", "firstName": "Dan", "lastName": "Smith"},
            ]

        class FakeAPI:
            contacts = FakeContacts()

        out = con.get_contact(FakeAPI(), id_or_name="jordan@")
        self.assertEqual(out["contact"]["id"], "1")

    def test_get_contact_full_phone_matches_exactly(self):
        out = con.get_contact(_PhoneEmailAPI(), id_or_name="+1 (240) 555-1234")
        self.assertEqual(out["contact"]["id"], "1")

    def test_ttl_cache_reuses_list_within_ttl(self):
        cache = con.ContactsCache(ttl=60)
        calls = []

        class CountingContacts:
            @property
            def all(self):
                calls.append(1)
                return _PHONE_EMAIL_CONTACTS

        class CountingAPI:
            contacts = CountingContacts()

        con.list_contacts(CountingAPI(), cache=cache)
        con.list_contacts(CountingAPI(), cache=cache)
        self.assertEqual(len(calls), 1)


class TestCalendarNameAndDescription(unittest.TestCase):
    """Phase 2: events carry calendar_name and description."""

    def test_list_events_adds_calendar_name_and_description(self):
        ev = {"guid": "g1", "title": "Standup", "pGuid": "c1",
              "tz": "America/New_York", "allDay": False, "location": "",
              "description": "daily sync",
              "startDate": [0, 2027, 1, 5, 9, 0],
              "endDate": [0, 2027, 1, 5, 9, 30]}

        class FakeCal:
            def get_calendars(self, as_objs=False):
                return [{"title": "Work", "guid": "c1"}]

            def get_events(self, from_dt, to_dt):
                return [ev]

        class FakeAPI:
            calendar = FakeCal()

        frm = _dt.datetime(2027, 1, 5, 0, 0, tzinfo=EST)
        to = _dt.datetime(2027, 1, 6, 0, 0, tzinfo=EST)
        out = cal.list_events(FakeAPI(), frm, to, EST)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["calendar"], "c1")
        self.assertEqual(out[0]["calendar_name"], "Work")
        self.assertEqual(out[0]["description"], "daily sync")

    @unittest.skipUnless(find_spec("pyicloud"), "requires pyicloud")
    def test_add_event_all_day_fixed_offset_start_stays_midnight(self):
        captured = {}

        class FakeCal:
            def get_calendars(self, as_objs=False):
                return [{"title": "Work", "guid": "c1"}]

            def add_event(self, ev):
                captured["ev"] = ev

        class FakeAPI:
            calendar = FakeCal()

        # 02:00 at a fixed +02:00 offset (no IANA key): the event zone
        # falls back to the session zone (EST), so the start converts to
        # Jan 4 19:00 EST before being normalized to midnight. Zeroing
        # before converting would store 17:00 of the previous day instead.
        start = _dt.datetime(2027, 1, 5, 2, 0,
                             tzinfo=_dt.timezone(_dt.timedelta(hours=2)))
        out = cal.add_event(FakeAPI(), calendar="Work", title="Offsite",
                            start=start, end=None, location=None, tz=EST,
                            all_day=True)
        ev = captured["ev"]
        self.assertEqual(ev.start_date.hour, 0)
        self.assertEqual(ev.start_date.minute, 0)
        self.assertEqual(
            (ev.start_date.year, ev.start_date.month, ev.start_date.day),
            (2027, 1, 4),
        )
        self.assertEqual(ev.tz, "America/New_York")
        self.assertEqual(out["calendar_name"], "Work")

    @unittest.skipUnless(find_spec("pyicloud"), "requires pyicloud")
    def test_add_event_all_day_and_description(self):
        captured = {}

        class FakeCal:
            def get_calendars(self, as_objs=False):
                return [{"title": "Work", "guid": "c1"}]

            def add_event(self, ev):
                captured["ev"] = ev

        class FakeAPI:
            calendar = FakeCal()

        start = _dt.datetime(2027, 1, 5, 14, 30, tzinfo=EST)
        out = cal.add_event(FakeAPI(), calendar="Work", title="Offsite",
                            start=start, end=None, location=None, tz=EST,
                            all_day=True, description="bring laptop")
        ev = captured["ev"]
        self.assertTrue(ev.all_day)
        self.assertEqual(ev.description, "bring laptop")
        # start normalized to midnight, end defaults to the next day
        self.assertEqual((ev.start_date.hour, ev.start_date.minute), (0, 0))
        self.assertEqual(ev.start_date.day, 5)
        self.assertEqual((ev.end_date.day, ev.end_date.hour), (6, 0))
        self.assertTrue(out["all_day"])
        self.assertEqual(out["description"], "bring laptop")


class TestReminderFilters(unittest.TestCase):
    """Phase 2: get_reminders filters, and filtered scans never poison the cache."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cache = Cache(os.path.join(self.dir, "c.json"))
        self.rems = [
            _FakeReminder("R1", "Buy milk"),
            _FakeReminder("R2", "Call dentist",
                          due_date=_dt.datetime(2027, 1, 5, 10, 0, tzinfo=EST),
                          flagged=True),
            _FakeReminder("R3", "Pay rent",
                          due_date=_dt.datetime(2027, 1, 6, 9, 0, tzinfo=EST),
                          desc="landlord A"),
        ]
        self.api = _FakeAPI(reminders=_FakeReminders(reminders=self.rems))

    def _ids(self, out):
        return sorted(r["id"] for r in out["reminders"])

    def test_search_matches_title_and_notes(self):
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                search="dentist")
        self.assertEqual(self._ids(out), ["R2"])
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                search="landlord")
        self.assertEqual(self._ids(out), ["R3"])

    def test_flagged_filter(self):
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                flagged=True)
        self.assertEqual(self._ids(out), ["R2"])
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                flagged=False)
        self.assertEqual(self._ids(out), ["R1", "R3"])

    def test_due_window_half_open_and_excludes_no_due(self):
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                due_after="2027-01-05T10:00:00")
        self.assertEqual(self._ids(out), ["R2", "R3"])  # inclusive
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                due_before="2027-01-06T09:00:00")
        self.assertEqual(self._ids(out), ["R2"])  # exclusive, R1 has no due
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                due_after="2027-01-05T10:00:00",
                                due_before="2027-01-06T09:00:00")
        self.assertEqual(self._ids(out), ["R2"])

    def test_filtered_scan_caches_full_list_and_hits_filter_same(self):
        out = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                search="dentist", limit=5)
        self.assertFalse(out["cached"])
        self.assertEqual(self._ids(out), ["R2"])
        cached = self.cache.read()
        self.assertEqual(sorted(r["id"] for r in cached["reminders"]),
                         ["R1", "R2", "R3"])  # complete unfiltered list cached
        out2 = rem.get_reminders(self.api, tz=EST, cache=self.cache,
                                 search="dentist", limit=5)
        self.assertTrue(out2["cached"])
        self.assertEqual(self._ids(out2), ["R2"])


if __name__ == "__main__":
    unittest.main()