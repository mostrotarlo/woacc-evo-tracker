import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from woacc_tracker.core.database import Database
from woacc_tracker.core.utils import make_server_key
from woacc_tracker.web.app import create_app


class HomeServerOrderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.temp.name) / "tracker.db"))
        self.db.init_schema()

    def tearDown(self):
        self.temp.cleanup()

    def test_running_servers_are_visible_independently_of_live_leaderboard(self):
        for sim in ("evo", "acc"):
            with self.subTest(sim=sim):
                sources = [
                    {"name": f"{sim} {label}", "sim": sim, "enabled": enabled,
                     "live_leaderboard_enabled": leaderboard}
                    for label, enabled, leaderboard in [
                        ("without ranking", True, False), ("with ranking", True, True),
                        ("disabled source", False, True), ("stopped server", True, False),
                    ]
                ]
                cfg = {"tracker_mode": sim, "sources": sources, "language": "en",
                       "theme": {}, "password_enabled": False}
                app = create_app(self.db, cfg)
                probe = "server_log" if sim == "evo" else "acc_live"

                def runtime(source):
                    return {"is_online": not source["name"].endswith("stopped server"),
                            "process_status_known": True, "process_id": None, "process_started_at": None}

                with patch(f"woacc_tracker.core.{probe}.server_process_status", side_effect=runtime):
                    client = app.test_client()
                    summary = client.get("/api/live/status").get_json()
                    self.assertEqual(summary["active_count"], 2)
                    self.assertEqual(summary["players_online"], 0)
                    html = client.get("/servers").get_data(as_text=True)
                    for source in sources[:2]:
                        self.assertIn(source["name"], html)
                    for source in sources[2:]:
                        self.assertNotIn(source["name"], html)
                    self.assertNotIn('href="/live/leaderboard/0"', html)
                    self.assertIn('href="/live/leaderboard/1"', html)
                    self.assertEqual(client.get("/live/leaderboard/0").status_code, 404)
                    self.assertEqual(client.get("/api/live/leaderboard/0").status_code, 404)

    def server(self, name, date, track="spa", sim="acc", layout=""):
        key = ("acc::" if sim == "acc" else "") + make_server_key(name, track, layout)
        cursor = self.db.execute(
            "INSERT INTO servers(server_key,server_name,track_name,track_layout,sim,first_session_at,last_session_at) VALUES(?,?,?,?,?,?,?)",
            (key, name, track, layout, sim, date, date))
        return cursor.lastrowid

    def home(self, online_names=(), sim="acc", layout=""):
        sources = [{"name": name, "sim": sim, "enabled": True, "live_leaderboard_enabled": True} for name in online_names]
        cfg = {"tracker_mode": sim, "sources": sources, "language": "en", "theme": {}, "password_enabled": False}
        app = create_app(self.db, cfg)
        app.testing = True

        def status(source, **kwargs):
            return {"has_log": True, "is_online": True, "players_online": 0,
                    "server_name": source["name"], "source_name": source["name"],
                    "track_name": "spa", "track_layout": layout}

        with patch("woacc_tracker.web.app.read_acc_status", side_effect=status), patch(
            "woacc_tracker.web.app.read_live_servers_status",
            return_value={"online": [status(s) for s in sources], "has_logs": True,
                          "active_count": len(sources), "players_online": 0}):
            response = app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        html = response.data.decode()
        ids = [int(value) for value in re.findall(r'class="server-card" href="/server/(\d+)"', html)]
        return ids, html

    def test_old_online_server_is_selected_before_home_limit(self):
        offline = [self.server(f"Archived {i}", f"2026-12-{i+1:02d}T12:00:00") for i in range(10)]
        active = self.server("License", "2026-11-12T12:00:00")
        ids, html = self.home(["License"])
        self.assertEqual(ids, [active] + list(reversed(offline))[:7])
        self.assertEqual(html.count('<span class="badge live">Online</span>'), 1)

    def test_online_and_offline_groups_each_use_latest_session_first(self):
        recent_offline = self.server("Offline recent", "2026-12-10T12:00:00")
        older_offline = self.server("Offline old", "2026-10-10T12:00:00")
        older_online = self.server("Online old", "2026-11-01T12:00:00")
        recent_online = self.server("Online recent", "2026-11-20T12:00:00")
        ids, _ = self.home(["Online old", "Online recent"])
        self.assertEqual(ids, [recent_online, older_online, recent_offline, older_offline])

    def test_no_online_servers_keeps_chronological_order(self):
        old = self.server("Old", "2026-10-01T12:00:00")
        new = self.server("New", "2026-12-01T12:00:00")
        ids, _ = self.home()
        self.assertEqual(ids, [new, old])

    def test_online_server_without_history_appears_before_archive(self):
        practice = self.server("Practice", "2026-11-01T12:00:00", sim="evo", layout="GP")
        offline = self.server("Archived", "2026-12-01T12:00:00", sim="evo", layout="GP")
        ids, html = self.home(["Free Roam", "Practice"], sim="evo", layout="GP")
        self.assertEqual(ids, [practice, offline])
        self.assertIn('<a class="server-card" href="/servers">', html)
        self.assertLess(html.index("<h3>Practice "), html.index("<h3>Free Roam "))
        self.assertLess(html.index("<h3>Free Roam "), html.index("<h3>Archived"))
        self.assertEqual(html.count('<span class="badge live">Online</span>'), 2)

    def test_all_online_servers_are_kept_even_beyond_home_limit(self):
        names = [f"Online {i}" for i in range(10)]
        active = [self.server(name, f"2026-11-{i+1:02d}T12:00:00") for i, name in enumerate(names)]
        self.server("Offline", "2026-12-01T12:00:00")
        ids, html = self.home(names + ["No sessions yet"])
        self.assertEqual(ids, list(reversed(active)))
        self.assertEqual(html.count('class="server-card"'), 11)
        self.assertEqual(html.count('<span class="badge live">Online</span>'), 11)

    def test_current_name_does_not_promote_historical_names(self):
        old_name = self.server("Old season name", "2026-10-01T12:00:00")
        latest = self.server("Recent archive", "2026-12-01T12:00:00")
        current = self.server("Current name", "2026-11-01T12:00:00")
        ids, _ = self.home(["Current name"])
        self.assertEqual(ids, [current, latest, old_name])

    def test_evo_layouts_remain_separate(self):
        other = self.server("EVO", "2026-12-01T12:00:00", sim="evo", layout="Mini")
        current = self.server("EVO", "2026-11-01T12:00:00", sim="evo", layout="GP")
        self.server("ACC", "2026-12-10T12:00:00")
        ids, _ = self.home(["EVO"], sim="evo", layout="GP")
        self.assertEqual(ids, [current, other])


if __name__ == "__main__":
    unittest.main()
