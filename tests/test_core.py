"""Unit tests for the pure logic in icloud-linux (no network, no iCloud).

Run with: python -m unittest discover -s tests   (or pytest).
"""

from __future__ import annotations

import datetime as _dt
import os
import tempfile
import unittest
from zoneinfo import ZoneInfo

from icloud_linux import calendar as cal
from icloud_linux import contacts as con
from icloud_linux.config import Config, load_config, save_config
from icloud_linux.reminders import Cache, _DOW_TO_WIRE, _FREQ_TO_WIRE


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


if __name__ == "__main__":
    unittest.main()