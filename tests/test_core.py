"""Unit tests for the pure logic in icloud-linux (no network, no iCloud).

Run with: python -m unittest discover -s tests   (or pytest).
"""

from __future__ import annotations

import datetime as _dt
import os
import tempfile
import time
import tomllib
import unittest
from zoneinfo import ZoneInfo

from icloud_linux import calendar as cal
from icloud_linux import contacts as con
from icloud_linux import reminders as rem
from icloud_linux.config import Config, load_config, save_config
from icloud_linux.reminders import Cache, _DOW_TO_WIRE, _FREQ_TO_WIRE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EST = ZoneInfo("America/New_York")


class TestCalendarTz(unittest.TestCase):
    def test_parse_offset_strings(self):
        self.assertEqual(cal._parse_tz_name("UTC-05:00"), _dt.timezone(_dt.timedelta(hours=-5)))
        self.assertEqual(cal._parse_tz_name("-05:00"), _dt.timezone(_dt.timedelta(hours=-5)))
        self.assertEqual(cal._parse_tz_name("+05:30"), _dt.timezone(_dt.timedelta(hours=5, minutes=30)))
        self.assertEqual(cal._parse_tz_name("UTC+5"), _dt.timezone(_dt.timedelta(hours=5)))

    def test_parse_iana(self):
        self.assertEqual(cal._parse_tz_name("America/New_York"), ZoneInfo("America/New_York"))

    def test_parse_garbage_is_none(self):
        self.assertIsNone(cal._parse_tz_name("garbage"))
        self.assertIsNone(cal._parse_tz_name(""))
        self.assertIsNone(cal._parse_tz_name(None))

    def test_event_tz_falls_back(self):
        default = ZoneInfo("America/New_York")
        self.assertEqual(cal._event_tz({"tz": "UTC-05:00"}, default), _dt.timezone(_dt.timedelta(hours=-5)))
        self.assertEqual(cal._event_tz({"tz": "America/New_York"}, default), ZoneInfo("America/New_York"))
        self.assertEqual(cal._event_tz({}, default), default)
        self.assertEqual(cal._event_tz({"tz": "garbage"}, default), default)


class TestCache(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cache = Cache(os.path.join(self.dir, "c.json"))

    def test_upsert_replaces_and_appends(self):
        self.cache.write({"scope": "all_incomplete", "count": 2,
                          "reminders": [{"id": "A", "title": "x"}, {"id": "B", "title": "y"}]})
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
        out = con.serialize_contact({"contactId": "1", "organization": "Acme", "isCompany": True})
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
            def get_events(self, from_dt, to_dt):
                return []

        class FakeReminders:
            def lists(self):
                return [_FakeList("L1", "Reminders")]

            def reminders(self, list_id=None):
                return [_FakeReminder("R1", "due today", due_date=due)]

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
                                    "due_iso": noon.isoformat(), "all_day": False}],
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


if __name__ == "__main__":
    unittest.main()