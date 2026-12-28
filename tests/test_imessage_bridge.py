"""Tests for the optional iPhone iMessage bridge example.

Runs examples/imessage-bridge/imsg-clean.py as a subprocess against a
temporary HOME with invented data (no real messages, names or numbers).
Dates are generated relative to now, because the script prunes messages
older than 30 days.

Run with: python -m unittest discover -s tests   (or pytest).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "examples" / "imessage-bridge" / "imsg-clean.py"

ME = "A. Tester"
OTHER = "B. Other"


def recent_date(hours_ago=1):
    return (datetime.now() - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def block(chat, sender, date, text):
    return f"CHAT: {chat}\nFROM: {sender}\nDATE: {date}\nTEXT: {text}\n====\n"


@unittest.skipIf(sys.platform == "win32", "uses POSIX fcntl")
class BridgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / ".imsg-bridge.json").write_text(
            json.dumps({"me": ME}), "utf-8")
        self.inbox = self.home / "imsg-inbox"
        self.inbox.mkdir()
        self.out = self.home / "imsg-clean"

    def run_script(self):
        env = dict(os.environ, HOME=str(self.home))
        r = subprocess.run([sys.executable, str(SCRIPT)], env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def drop_and_run(self, text, name="drop-1.txt"):
        (self.inbox / name).write_text(text, "utf-8")
        return self.run_script()

    def batches(self):
        if not self.out.exists():
            return []
        return sorted(self.out.glob("*.md"))

    def batch_text(self):
        files = self.batches()
        self.assertTrue(files, "expected at least one output batch")
        return files[-1].read_text("utf-8")

    def test_repeat_delivery_adds_nothing(self):
        msg = block("Trip", OTHER, recent_date(2), "Lunch at noon?")
        first = self.drop_and_run(msg)
        self.assertIn("1 new", first)
        body = self.batch_text()
        second = self.drop_and_run(msg)  # same delivery again
        self.assertIn("0 new", second)
        self.assertEqual(len(self.batches()), 1, "repeat must not create a batch")
        self.assertEqual(body, self.batch_text(), "repeat must not duplicate text")

    def test_both_sides_of_chat_kept(self):
        self.drop_and_run(block("Trip", ME, recent_date(2), "See you at noon")
                          + block("Trip", OTHER, recent_date(1), "Perfect"))
        body = self.batch_text()
        self.assertIn(f"{ME} (me): See you at noon", body)
        self.assertIn(f"{OTHER}: Perfect", body)
        self.assertIn("## Trip", body)

    def test_empty_text_becomes_attachment(self):
        self.drop_and_run(block("Trip", OTHER, recent_date(1), ""))
        self.assertIn("[attachment]", self.batch_text())

    def test_media_reactions_dropped_text_reactions_kept(self):
        self.drop_and_run(block("Trip", OTHER, recent_date(2), "Liked 2 photos.")
                          + block("Trip", OTHER, recent_date(1),
                                  "Liked \u201cDinner Friday at 7?\u201d"))
        body = self.batch_text()
        self.assertNotIn("Liked 2 photos", body)
        self.assertIn("Liked \u201cDinner Friday at 7?\u201d", body)

    def test_login_code_hidden(self):
        self.drop_and_run(block("Bank", OTHER, recent_date(1),
                                "Your verification code is 482913"))
        body = self.batch_text()
        self.assertIn("[possible login code hidden]", body)
        self.assertNotIn("482913", body)

    def test_instruction_and_alphanumeric_codes_hidden(self):
        self.drop_and_run(block("Acme", OTHER, recent_date(2),
                                "Use 482913 to finish joining Acme")
                          + block("Acme", OTHER, recent_date(1),
                                  "Your security code: AB12CD"))
        body = self.batch_text()
        self.assertNotIn("482913", body)
        self.assertNotIn("AB12CD", body)
        self.assertEqual(body.count("[possible login code hidden]"), 2)

    def test_alphanumeric_codes_next_to_code_word_hidden(self):
        self.drop_and_run(block("Acme", OTHER, recent_date(3),
                                "Your security code: AB12CD")
                          + block("Acme", OTHER, recent_date(2),
                                  "AB12CD is your Acme code")
                          + block("Acme", OTHER, recent_date(1),
                                  "Your code is X7K9P2"))
        body = self.batch_text()
        self.assertNotIn("AB12CD", body)
        self.assertNotIn("X7K9P2", body)
        self.assertEqual(body.count("[possible login code hidden]"), 3)

    def test_ordinary_plans_not_hidden(self):
        texts = ["Dinner at 10AM", "Call at 11PM tomorrow",
                 "Meet 730PM Friday", "Landing on UA1234 at 6",
                 "Dress code is casual, 10AM"]
        drop = ""
        for i, t in enumerate(texts):
            drop += block("Trip", OTHER, recent_date(len(texts) - i), t)
        self.drop_and_run(drop)
        body = self.batch_text()
        for t in texts:
            self.assertIn(t, body)
        self.assertNotIn("[possible login code hidden]", body)

    def test_ordinary_numbers_not_hidden(self):
        self.drop_and_run(block("Trip", OTHER, recent_date(2),
                                "Dinner at 7, use the side door")
                          + block("Trip", OTHER, recent_date(1),
                                  "Meet at 1200 Main St"))
        body = self.batch_text()
        self.assertIn("Dinner at 7, use the side door", body)
        self.assertIn("Meet at 1200 Main St", body)
        self.assertNotIn("[possible login code hidden]", body)

    def test_non_object_config_is_no_config(self):
        (self.home / ".imsg-bridge.json").write_text("[]", "utf-8")
        self.drop_and_run(block("Trip", ME, recent_date(1), "See you at noon"))
        body = self.batch_text()
        self.assertIn(f"{ME}: See you at noon", body)
        self.assertNotIn("(me)", body)

    def test_multiline_and_emoji_survive(self):
        self.drop_and_run(block("Trip", OTHER, recent_date(1),
                                "Bring the maps 🗺️\nand the good coffee ☕"))
        body = self.batch_text()
        self.assertIn("Bring the maps 🗺️", body)
        self.assertIn("and the good coffee ☕", body)

    def test_unreadable_input_set_aside_not_lost(self):
        out = self.drop_and_run("this is not a message block at all\n",
                                name="junk.txt")
        self.assertIn("unreadable", out)
        self.assertTrue((self.inbox / "junk.bad").exists(),
                        "unreadable file must be kept as .bad, not deleted")
        self.assertFalse((self.inbox / "junk.txt").exists())
        self.assertEqual(self.batches(), [], "no batch for unreadable input")


if __name__ == "__main__":
    unittest.main()
