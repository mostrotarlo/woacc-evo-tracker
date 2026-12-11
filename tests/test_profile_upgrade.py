import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from woacc_tracker.core.profile_upgrade import upgrade_profile


class ProfileUpgradeTest(unittest.TestCase):
    def test_import_copies_wal_history_and_keeps_settings_without_overwrite(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            source = root / "Legacy" / "config.json"
            target = root / "New" / "config.json"
            source.parent.mkdir()
            settings = {"database_path": "old.db", "port": 5057, "password_hash": "sample",
                        "sources": [{"path": "results", "server_log_path": "server.log",
                                     "discord_webhook_url": "sample"}]}
            source.write_text(json.dumps(settings), encoding="utf-8-sig")
            with closing(sqlite3.connect(source.parent / "old.db")) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("CREATE TABLE sessions (name TEXT)")
                db.execute("INSERT INTO sessions VALUES ('Imported')")
                db.commit()
                action, backup = upgrade_profile(source.parent, target)
            self.assertEqual(action, "import")
            self.assertEqual((backup / "config.json").read_bytes(), source.read_bytes())
            config = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(config["port"], settings["port"])
            self.assertEqual(config["password_hash"], settings["password_hash"])
            self.assertEqual(config["sources"][0]["discord_webhook_url"], "sample")
            self.assertEqual(config["sources"][0]["path"], str(source.parent / "results"))
            with closing(sqlite3.connect(config["database_path"])) as new_db:
                self.assertEqual(new_db.execute("SELECT name FROM sessions").fetchone(), ("Imported",))
            before = target.read_bytes()
            with self.assertRaises(FileExistsError):
                upgrade_profile(source, target)
            self.assertEqual(target.read_bytes(), before)

    def test_shared_profile_is_backed_up_without_rewriting(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            config = root / "config.json"
            config.write_text('{"port": 5055}', encoding="utf-8")
            with closing(sqlite3.connect(root / "woacc_tracker.db")) as db:
                db.execute("CREATE TABLE sessions (id INTEGER)")
            action, backup = upgrade_profile(config, config)
            self.assertEqual(action, "backup")
            self.assertEqual(config.read_bytes(), (backup / "config.json").read_bytes())
            self.assertTrue((backup / "woacc_tracker.db").is_file())
