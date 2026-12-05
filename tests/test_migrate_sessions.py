import sqlite3
import tempfile
import unittest
from pathlib import Path

from agent.migrate_sessions import migrate


class SessionMigrationTests(unittest.TestCase):
    def test_migrates_history_and_can_be_retried(self):
        for mode, previous in (("gateway", "old-provider"), ("standard", "gateway")):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                old = home / previous if mode == "gateway" else home
                new = home / mode if mode == "gateway" else home
                session = Path("sessions/rollout.jsonl")
                (old / session.parent).mkdir(parents=True)
                (old / session).write_bytes(b"history\n")
                with sqlite3.connect(old / "state_5.sqlite") as db:
                    db.execute("CREATE TABLE threads (id TEXT, model_provider TEXT, rollout_path TEXT)")
                    db.execute("INSERT INTO threads VALUES (?, ?, ?)", ("same-id", previous, str(old / session)))
                self.assertEqual(migrate(home, mode, previous), 1)
                self.assertEqual(migrate(home, mode, previous), 0)
                with sqlite3.connect(new / "state_5.sqlite") as db:
                    self.assertEqual(db.execute("SELECT * FROM threads").fetchall(),
                                     [("same-id", mode, str(new / session))])
                self.assertEqual((new / session).read_bytes(), b"history\n")

    def test_does_not_merge_existing_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / "old-provider").mkdir()
            (home / "gateway").mkdir()
            with self.assertRaisesRegex(ValueError, "同时存在"):
                migrate(home, "gateway", "old-provider")
