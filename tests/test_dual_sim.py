import json
import os
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from woacc_tracker.core.acc_parser import parse_acc_results
from woacc_tracker.core.acc_live import read_acc_leaderboard
from woacc_tracker.core.database import Database
from woacc_tracker.core.importer import Importer
from woacc_tracker.core.source_discovery import discover_managed_sources, sync_managed_sources
from woacc_tracker.core.config import DEFAULT_WOACC_API_KEY
from woacc_tracker.core.discord_notifications import _tracker_url
from woacc_tracker.web.app import create_app


class DualSimTest(unittest.TestCase):
    def test_record_schedule_retry_only_failed_channel(self):
        from woacc_tracker.core.community_records import check,delivery
        cfg = {"community_records":{}}
        for sim,path in (("evo",self._evo_file()),("acc",self._acc_file())):
            sid = self.importer.ensure_source(path.parent,sim,{"sim":sim})
            self.importer.import_file(path,sid)
            cfg["community_records"][sim] = dict(enabled=True,weekday=0,time="20:00",webhook=sim,
                                                 start="2026-01-02T10:00:00",group="car")
        with patch("woacc_tracker.core.records_discord._post_discord",
                   side_effect=[(True,"ok"),(False,"failed"),(True,"ok")]) as post:
            def tick(hour,minute):
                check(self.db,cfg,lambda _:None,datetime(2026,1,5,hour,minute))
            tick(19,59)
            post.assert_not_called()
            tick(20,0)
            self.assertIsNone(delivery(self.db,"acc")["last_sent"])
            self.assertEqual(delivery(self.db,"evo")["status"],"sent")
            tick(20,4)
            self.assertEqual(post.call_count,2)
            tick(20,5)
            tick(20,10)
            self.assertEqual([c.args[0] for c in post.call_args_list],["evo","acc","acc"])
            self.assertEqual(delivery(self.db,"acc")["last_sent"],"2026-01-05T20:05:00")

    def test_records_all_time_category_split(self):
        from woacc_tracker.core.community_records import records
        file = self._evo_file()
        sid = self.importer.ensure_source(file.parent,"test",{"sim":"evo"})
        self.importer.import_file(file,sid)
        self.db.execute("UPDATE session_entries SET car_class='GT3',driver_category='AM'")
        self.db.execute("""INSERT INTO session_entries(session_id,driver_id,driver_guid_key,car_key,car_name,
                          car_class,driver_category)
                          SELECT session_id,driver_id,driver_guid_key,'other','car','GT4','PRO'
                          FROM session_entries LIMIT 1""")
        self.db.execute("INSERT INTO laps(entry_id,lap_number,lap_time_ms,is_valid) SELECT max(id),1,100000,1 FROM session_entries")
        self.assertEqual(len(records(self.db,"evo","none")),1)
        self.assertEqual([r["category"] for r in records(self.db,"evo","car")],[""])
        self.db.execute("UPDATE sessions SET sim='acc'")
        self.assertEqual([r["category"] for r in records(self.db,"acc","car")],["GT3","GT4"])
        for i,category in enumerate(("GT2",""," n/d ","ND")):
            self.db.execute("""INSERT INTO session_entries(session_id,driver_id,driver_guid_key,car_key,car_name,car_class)
                            SELECT session_id,driver_id,driver_guid_key,?,'legacy',? FROM session_entries LIMIT 1""",
                            (str(i+1000),category))
            self.db.execute("INSERT INTO laps(entry_id,lap_number,lap_time_ms,is_valid) SELECT max(id),1,?,1 FROM session_entries",
                            (60000-i,))
        rows = records(self.db,"acc","car")
        self.assertEqual([r["category"] for r in rows],["GT2","GT3","GT4"])
        self.assertEqual(rows[1]["lap_ms"],59997)
        self.assertEqual(rows[2]["lap_ms"],100000)
        self.db.execute("UPDATE session_entries SET car_name='ACC car #60' WHERE car_class IN ('ND','GT2')")
        self.db.execute("UPDATE session_entries SET car_name='McLaren 570S GT4' WHERE car_class=''")
        rows = records(self.db,"acc","car")
        self.assertEqual([(r["category"],r["lap_ms"]) for r in rows],
                         [("GT2",60000),("GT3",59998),("GT4",59997)])
        self.assertEqual(rows[2]["car_name"],"Mercedes-AMG GT4")
        self.assertEqual(len(records(self.db,"acc","none")),1)

    def test_weekly_recap_keeps_separate_winners_for_shared_track(self):
        for sim, path in (("evo", self._evo_file()), ("acc", self._acc_file())):
            source_id = self.importer.ensure_source(path.parent, sim, {"sim": sim})
            self.assertEqual(self.importer.import_file(path, source_id), "imported")
        cfg = {"weekly_recap_enabled": True, "weekly_recap_webhook_url": "https://example.com/recap",
               "weekly_recap_started_at": "2026-10-10T00:00:00", "language": "en"}
        with patch("woacc_tracker.core.importer.load_config", return_value=cfg), patch(
            "woacc_tracker.core.records_discord._post_discord", return_value=(True, "sent")
        ) as post:
            self.importer.check_weekly_recaps()
        self.assertEqual(post.call_count,2)
        evo, acc = [call.args[1]["embeds"][0] for call in post.call_args_list]
        self.assertTrue(evo["title"].endswith(" - EVO"))
        self.assertTrue(acc["title"].endswith(" - ACC"))
        self.assertIn("Ben Test", evo["description"])
        self.assertNotIn("Ada Test", evo["description"])
        self.assertIn("Ada Test", acc["description"])
        self.assertNotIn("Ben Test", acc["description"])
        self.assertIn("monza", evo["description"])
        self.assertIn("monza", acc["description"])

    def test_server_detail_defaults_to_history_and_filters_rankings_by_car_and_layout(self):
        practice = self._evo_file()
        evo_id = self.importer.ensure_source(practice.parent, "EVO", {"sim": "evo"})
        data = json.loads(practice.read_text(encoding="utf-8"))
        data["track_layout_name"] = "GP"
        data["cars"][0]["car_class"] = "GT3"
        practice.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.importer.import_file(practice, evo_id), "imported")
        gp = self.db.one("SELECT id FROM servers WHERE sim='evo'")["id"]

        other_car = practice.with_name("results_20261010_130000_practice.json")
        data["drivers"][0]["first_name"] = "Second"
        data["drivers"][0]["player_id"] = "457"
        data["cars"][0]["model_displayname"] = "BMW M4 GT4"
        data["cars"][0]["car_class"] = "GT4"
        other_car.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.importer.import_file(other_car, evo_id), "imported")

        other_layout = practice.with_name("results_20261010_140000_practice.json")
        data["drivers"][0]["first_name"] = "Short"
        data["drivers"][0]["player_id"] = "458"
        data["track_layout_name"] = "Short"
        other_layout.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.importer.import_file(other_layout, evo_id), "imported")
        short = self.db.one("SELECT id FROM servers WHERE sim='evo' AND track_layout='Short'")["id"]

        acc = self._acc_file()
        acc_id = self.importer.ensure_source(acc.parent, "ACC", {"sim": "acc"})
        self.assertEqual(self.importer.import_file(acc, acc_id), "imported")
        acc_server = self.db.one("SELECT id FROM servers WHERE sim='acc'")["id"]

        client = create_app(self.db, {"tracker_mode": "both", "default_sim": "evo", "sources": []}).test_client()
        url = f"/server/{gp}"
        history = client.get(url)
        self.assertEqual(history.status_code, 200)
        self.assertIn(b'id="server-session-history"', history.data)
        self.assertNotIn(b'id="server-best-times"', history.data)
        self.assertIn(b'2026-10-10T12:00:00', history.data)
        self.assertNotIn(b'2026-10-10T14:00:00', history.data)

        def ranking(**filters):
            page = client.get(url, query_string={"tab": "leaderboard", **filters})
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(b'id="server-session-history"', page.data)
            self.assertIn(b'id="server-best-times"', page.data)
            return page.data

        default = ranking()
        self.assertIn(b"<td>Ben Test</td>", default)
        self.assertIn(b"<td>Second Test</td>", default)
        by_car = ranking(car="BMW M4 GT4")
        self.assertNotIn(b"<td>Ben Test</td>", by_car)
        self.assertIn(b"<td>Second Test</td>", by_car)
        by_layout = ranking(track=short, car="BMW M4 GT4")
        self.assertIn(b"<td>Short Test</td>", by_layout)
        self.assertNotIn(b"<td>Second Test</td>", by_layout)
        foreign = ranking(track=acc_server)
        self.assertIn(b"<td>Ben Test</td>", foreign)
        self.assertNotIn(b"<td>Ada Test</td>", foreign)
        by_class = ranking(car_class="GT4")
        self.assertIn(b"<td>GT4</td>", by_class)
        self.assertIn(b"<td>Second Test</td>", by_class)
        self.assertNotIn(b"<td>Ben Test</td>", by_class)

    def test_acc_car_group_is_backfilled_without_reimport_and_is_separate_from_cup(self):
        path = self._acc_file()
        data = json.loads(path.read_text(encoding="utf-16"))
        car = data["sessionResult"]["leaderBoardLines"][0]["car"]
        car["carGroup"] = "gt3"
        path.write_text(json.dumps(data), encoding="utf-16")
        source_id = self.importer.ensure_source(path.parent, "ACC", {"sim": "acc"})
        self.assertEqual(self.importer.import_file(path, source_id), "imported")
        self.assertEqual(tuple(self.db.one("SELECT car_class, driver_category FROM session_entries")), ("GT3", "PRO"))
        self.db.execute("UPDATE session_entries SET car_class=''")
        self.db.execute("UPDATE sessions SET car_classes_checked=0")
        self.assertEqual(self.importer.import_file(path, source_id), "skipped")
        self.assertEqual(tuple(self.db.one("SELECT car_class, driver_category FROM session_entries")), ("GT3", "PRO"))
        self.assertEqual(len(self.db.query("SELECT id FROM sessions")), 1)

    def test_discord_session_announces_server_not_record_event(self):
        cases = (("evo", self._evo_file(), "simple"), ("acc", self._acc_file(), "detailed"))
        for sim, path, mode in cases:
            with self.subTest(sim=sim), patch(
                "woacc_tracker.core.discord_notifications._post_discord", return_value=(True, "sent")
            ) as post, patch(
                "woacc_tracker.core.discord_notifications.load_config",
                return_value={"public_url": "https://tracker.example.com", "base_path": "/tracker"},
            ):
                source_id = self.importer.ensure_source(path.parent, "Local source", {
                    "sim": sim, "announce_name": "Fmp Record", "session_notify_enabled": True,
                    "session_notify_webhook_url": "https://example.com/session-webhook",
                    "session_notify_mode": mode,
                })
                self.assertEqual(self.importer.import_file(path, source_id), "imported")
                post.assert_called_once()
                embed = post.call_args.args[1]["embeds"][0]
                self.assertTrue(embed["description"].startswith("**Shared name**\n"))
                self.assertNotIn("Fmp Record", str(embed))
                row = self.db.one("SELECT * FROM sessions WHERE sim=?", (sim,))
                links = re.findall(r"\]\(([^)]+)\)", embed["fields"][0]["value"])
                root = "https://tracker.example.com/tracker"
                url = f"/session/{row['id']}?ref={row['file_hash']}"
                self.assertEqual(links, [root + url, root + url + "&tab=leaderboard"])
                cfg = {"tracker_mode": "both", "sources": [], "base_path": "/tracker",
                       "default_sim": "evo" if sim == "acc" else "acc"}
                app = create_app(self.db, cfg)
                headers = {"X-Forwarded-Prefix": "/tracker", "X-Forwarded-Host": "tracker.example.com"}
                target = f"/tracker/server/{row['server_id']}?tab=leaderboard"
                page = app.test_client().get(url, headers=headers)
                self.assertIn(f'href="{target}"'.encode(), page.data)
                client = app.test_client()
                redirect = client.get(links[1].removeprefix(root), headers=headers)
                self.assertEqual(redirect.location, target)
                ranking = client.get(target.removeprefix("/tracker"), headers=headers)
                self.assertIn(b'id="server-best-times"', ranking.data)
                driver = b"Ben Test" if sim == "evo" else b"Ada Test"
                self.assertIn(driver, ranking.data)
                self.assertIn(driver, client.get(f"/session/99999?ref={row['file_hash']}", headers=headers).data)
                self.assertEqual(client.get(f"/session/{row['id']}?ref=missing", headers=headers).status_code, 404)
                self.assertTrue(any("https://tracker.example.com/tracker/session/" in field["value"]
                                    for field in embed["fields"]))
                if mode == "detailed":
                    self.assertTrue(any("Ada Test \u2014 **1:40.000** \u00b7 Ferrari 296 GT3" in field["value"]
                                        for field in embed["fields"]))

    def test_discord_session_link_selects_its_simulator(self):
        for sim, path in (("evo", self._evo_file()), ("acc", self._acc_file())):
            source_id = self.importer.ensure_source(path.parent, sim, {"sim": sim})
            self.assertEqual(self.importer.import_file(path, source_id), "imported")
        cfg = {"tracker_mode": "both", "default_sim": "acc", "sources": [],
               "base_path": "/tracker", "public_url": "https://tracker.example.com/tracker"}
        client = create_app(self.db, cfg).test_client()
        headers = {"X-Forwarded-Prefix": "/tracker", "X-Forwarded-Host": "tracker.example.com"}
        for row in self.db.query("SELECT id, sim FROM sessions ORDER BY sim DESC"):
            with self.subTest(sim=row["sim"]), patch(
                "woacc_tracker.core.discord_notifications.load_config", return_value=cfg
            ):
                url = _tracker_url(row["id"])
                self.assertEqual(url, f"https://tracker.example.com/tracker/session/{row['id']}")
                page = client.get(url.removeprefix(cfg["public_url"]), headers=headers)
                self.assertEqual(page.status_code, 200)
                self.assertIn(b"Ben Test" if row["sim"] == "evo" else b"Ada Test", page.data)
                with client.session_transaction() as browser_session:
                    self.assertEqual(browser_session["active_sim"], row["sim"])
        self.assertEqual(client.get("/session/99999", headers=headers).status_code, 404)

    def test_session_link_does_not_open_a_disabled_simulator_or_bypass_login(self):
        path = self._evo_file()
        source_id = self.importer.ensure_source(path.parent, "EVO", {"sim": "evo"})
        self.assertEqual(self.importer.import_file(path, source_id), "imported")
        session_id = self.db.one("SELECT id FROM sessions")["id"]
        url = f"/session/{session_id}"
        client = create_app(self.db, {"tracker_mode": "acc", "sources": []}).test_client()
        self.assertEqual(client.get(url).status_code, 404)
        client = create_app(self.db, {"tracker_mode": "both", "password_enabled": True, "sources": []}).test_client()
        response = client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, f"/login?next=/session/{session_id}")

    def test_proxy_prefix_static_links_and_direct_access(self):
        app = create_app(self.db, {"base_path": "/tracker", "tracker_mode": "both", "sources": []})
        client = app.test_client()
        headers = {"X-Forwarded-Prefix": "/tracker", "X-Forwarded-Host": "tracker.example.com", "X-Forwarded-Proto": "https"}
        page = client.get("/", headers=headers)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'/tracker/static/style.css', page.data)
        self.assertNotIn(b'/tracker/tracker/', page.data)
        with client.get("/static/style.css", headers=headers) as asset:
            self.assertEqual(asset.status_code, 200)
        direct = client.get("/", environ_overrides={"SCRIPT_NAME": ""})
        self.assertIn(b'/static/style.css', direct.data)
        self.assertNotIn(b'/tracker/static/style.css', direct.data)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.temp.name)
        self.db = Database(str(self.root / "tracker.db"))
        self.db.init_schema()
        self.importer = Importer(self.db, log=lambda _message: None)

    def tearDown(self):
        self.temp.cleanup()

    def _acc_file(self):
        path = self.root / "acc_results" / "261010_120000_Q.json"
        path.parent.mkdir()
        data = {
            "serverName": "Shared name", "trackName": "monza", "sessionType": "Q",
            "sessionResult": {"isWetSession": 1, "leaderBoardLines": [
                {"car": {"carId": 1001, "carModel": 32, "raceNumber": 7, "cupCategory": 0,
                         "drivers": [{"firstName": "Ada", "lastName": "Test", "playerId": "S123"}]},
                 "currentDriver": {"firstName": "Ada", "lastName": "Test", "playerId": "S123"},
                 "timing": {"totalTime": 300000}}
            ]},
            "laps": [
                {"carId": 1001, "driverIndex": 0, "laptime": 98000, "isValidForBest": False, "splits": [30000, 35000, 33000]},
                {"carId": 1001, "driverIndex": 0, "laptime": 100000, "isValidForBest": True, "splits": [31000, 36000, 33000]},
            ],
        }
        path.write_text(json.dumps(data), encoding="utf-16")
        return path

    def _evo_file(self):
        path = self.root / "evo_result" / "results_20261010_120000_practice.json"
        path.parent.mkdir()
        data = {
            "server_name": "Shared name", "track_name": "monza", "session_type": "Practice",
            "is_completed": True,
            "drivers": [{"guid": {"a": 1, "b": 2}, "first_name": "Ben", "last_name": "Test", "player_id": "456"}],
            "cars": [{"car_id": {"a": 3, "b": 4}, "model_displayname": "Ferrari 296 GT3", "race_number": 8}],
            "laps": [{"driver_key": {"a": 1, "b": 2}, "car_key": {"a": 3, "b": 4},
                      "time": 101000, "split": [30000, 35000, 36000], "flags": 2}],
        }
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_folder_scan_reuses_unchanged_file_metadata(self):
        path = self._evo_file()
        source = {"sim": "evo"}
        self.assertEqual(self.importer.import_folder(path.parent, "evo", source)["imported"], 1)
        with patch.object(self.importer, "import_file", return_value="skipped") as import_file:
            stats = self.importer.import_folder(path.parent, "evo", source)
            self.assertEqual(stats["skipped"], 1)
            import_file.assert_not_called()

            mtime = path.stat().st_mtime_ns + 1_000_000_000
            os.utime(path, ns=(mtime, mtime))
            self.importer.import_folder(path.parent, "evo", source)
            import_file.assert_called_once()

        self.assertIn("idx_sessions_server_id", {row[1] for row in self.db.query("PRAGMA index_list(sessions)")})
        self.assertIn("idx_session_entries_session_id", {row[1] for row in self.db.query("PRAGMA index_list(session_entries)")})

    def test_import_transaction_rolls_back_on_failure(self):
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                self.db.execute("INSERT INTO app_meta(key, value) VALUES(?, ?)", ("rollback_test", "1"))
                raise RuntimeError("failed import")
        self.assertIsNone(self.db.one("SELECT value FROM app_meta WHERE key=?", ("rollback_test",)))
        self.assertEqual(self.importer.import_folder(self._evo_file().parent, "evo", {"sim": "evo"})["imported"], 1)

    def test_acc_parser_uses_official_validity(self):
        parsed = parse_acc_results(self._acc_file())
        self.assertEqual(parsed["entries"][0]["best_lap_ms"], 100000)
        self.assertEqual(parsed["entries"][0]["laps_valid"], 1)
        self.assertEqual(parsed["entries"][0]["car_name"], "Ferrari 296 GT3")
        self.assertEqual(parsed["entries"][0]["car_class"], "")
        self.assertEqual(parsed["weather"]["weather_type"], "RAIN")
        self.assertIsNone(parsed["weather"]["initial_global_wetness"])
        self.assertEqual(parsed["entries"][0]["steam_id"], "S123")
        self.assertIsNone(parsed["weather"]["ambient_temperature_c"])
        self.assertIsNone(parsed["weather"]["track_temperature_c"])
        self.assertIsNone(parsed["weather"]["track_grip"])

    def test_acc_event_rain_setting_does_not_override_dry_session_flag(self):
        path = self._acc_file()
        data = json.loads(path.read_text(encoding="utf-16"))
        data["sessionResult"]["isWetSession"] = 0
        path.write_text(json.dumps(data), encoding="utf-16")
        event = path.parent.parent / "event.json"
        event.write_text(json.dumps({"rain": 0.022}), encoding="utf-8")

        weather = parse_acc_results(path)["weather"]
        self.assertEqual(weather["weather_type"], "DRY")
        self.assertIsNone(weather["precipitation"])
        self.assertIsNone(weather["initial_global_wetness"])

    def test_existing_acc_session_weather_is_refreshed_from_event_file(self):
        path = self._acc_file()
        data = json.loads(path.read_text(encoding="utf-16"))
        data["sessionResult"]["isWetSession"] = 0
        path.write_text(json.dumps(data), encoding="utf-16")
        source_id = self.importer.ensure_source(path.parent, "ACC", {"sim": "acc"})
        self.assertEqual(self.importer.import_file(path, source_id), "imported")
        session_id = self.db.one("SELECT id FROM sessions WHERE sim='acc'")["id"]
        self.db.execute(
            "UPDATE sessions SET weather_type='DRY', initial_global_wetness=0 WHERE id=?",
            (session_id,),
        )

        event = path.parent.parent / "event.json"
        event.write_text(json.dumps({"track": "monza", "ambientTemp": 17, "trackTemp": 27,
                                    "rain": 0.022, "weatherRandomness": 2}), encoding="utf-16")
        event_time = datetime(2026, 10, 10, 11).timestamp()
        os.utime(event, (event_time, event_time))
        original = path.read_bytes()

        self.assertEqual(self.importer.import_file(path, source_id), "skipped")
        row = self.db.one(
            "SELECT weather_type, precipitation, initial_global_wetness, ambient_temperature_c, track_temperature_c FROM sessions WHERE id=?",
            (session_id,),
        )
        self.assertEqual(row["weather_type"], "DRY")
        self.assertIsNone(row["precipitation"])
        self.assertIsNone(row["initial_global_wetness"])
        self.assertEqual(row["ambient_temperature_c"], 17)
        self.assertEqual(row["track_temperature_c"], 27)
        self.assertEqual(path.read_bytes(), original)
        cfg = {"tracker_mode": "both", "default_sim": "acc", "language": "it", "sources": [],
               "theme": {}, "woacc_api_enabled": True, "woacc_api_key": DEFAULT_WOACC_API_KEY,
               "password_enabled": False, "base_path": ""}
        client = create_app(self.db, cfg).test_client()
        conditions = client.get("/api/woacc/sessions?sim=acc",
                                headers={"X-WOACC-API-Key": DEFAULT_WOACC_API_KEY}).get_json()["items"][0]["conditions"]
        self.assertEqual(conditions["ambient_temperature_c"], 17)
        self.assertEqual(conditions["track_temperature_c"], 27)
        self.assertIn("Asciutto | Aria 17.0", client.get("/").data.decode("utf-8"))

    def test_acc_config_temperature_does_not_use_later_or_other_track_settings(self):
        path = self._acc_file()
        event = path.parent.parent / "event.json"
        event.write_text(json.dumps({"track": "monza", "ambientTemp": 24}), encoding="utf-8")
        later = datetime(2026, 10, 10, 13).timestamp()
        os.utime(event, (later, later))
        self.assertIsNone(parse_acc_results(path)["weather"]["ambient_temperature_c"])

        event.write_text(json.dumps({"track": "suzuka", "ambientTemp": 24}), encoding="utf-8")
        earlier = datetime(2026, 10, 10, 11).timestamp()
        os.utime(event, (earlier, earlier))
        self.assertIsNone(parse_acc_results(path)["weather"]["ambient_temperature_c"])

        event.write_text(json.dumps({"track": "monza", "ambientTemp": 24}), encoding="utf-8")
        os.utime(event, (earlier, earlier))
        weather = parse_acc_results(path)["weather"]
        self.assertEqual(weather["ambient_temperature_c"], 24)
        self.assertIsNone(weather["track_temperature_c"])
        self.assertIsNone(weather["track_grip"])

    def test_acc_old_session_shows_missing_values_and_default_view(self):
        path = self._acc_file()
        source_id = self.importer.ensure_source(path.parent, "ACC", {"sim": "acc"})
        self.assertEqual(self.importer.import_file(path, source_id), "imported")
        session_id = self.db.one("SELECT id FROM sessions WHERE sim='acc'")["id"]
        cfg = {"tracker_mode": "both", "default_sim": "acc", "language": "it",
               "sources": [], "theme": {}, "woacc_api_enabled": False,
               "password_enabled": False, "base_path": ""}
        client = create_app(self.db, cfg).test_client()
        self.assertIn(b"Ada Test", client.get("/leaderboard").data)
        page = client.get(f"/session/{session_id}").data.decode("utf-8")
        self.assertIn("<span>Aria</span><strong>ND</strong>", page)
        self.assertIn("<span>Pista</span><strong>ND</strong>", page)
        self.assertIn("<span>Steam ID</span><strong>S123</strong>", page)
        client.get("/select-sim/evo")
        self.assertNotIn(b"Ada Test", client.get("/leaderboard").data)
        cfg["default_sim"] = "evo"
        self.assertNotIn(b"Ada Test", client.get("/leaderboard").data)
        cfg["default_sim"] = "acc"
        self.assertIn(b"Ada Test", client.get("/leaderboard").data)

    def test_acc_explicit_conditions_are_preserved_without_changing_original(self):
        path = self._acc_file()
        data = json.loads(path.read_text(encoding="utf-16"))
        data["conditions"] = {"ambient_temperature_c": 23.4,
                              "track_temperature_c": 31.2, "track_grip": 0.98}
        path.write_text(json.dumps(data), encoding="utf-16")
        original = path.read_bytes()
        source_id = self.importer.ensure_source(path.parent, "ACC", {"sim": "acc"})
        self.assertEqual(self.importer.import_file(path, source_id), "imported")
        row = self.db.one("SELECT ambient_temperature_c, track_temperature_c, track_grip FROM sessions WHERE sim='acc'")
        self.assertEqual(tuple(row), (23.4, 31.2, 0.98))
        self.assertEqual(path.read_bytes(), original)

    def test_import_and_web_keep_simulators_separate(self):
        acc = self._acc_file()
        evo = self._evo_file()
        for path, sim in ((acc, "acc"), (evo, "evo")):
            source_id = self.importer.ensure_source(path.parent, sim, {"sim": sim})
            self.assertEqual(self.importer.import_file(path, source_id), "imported")
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM servers")["n"], 2)
        cfg = {"tracker_mode": "both", "sources": [], "theme": {}, "woacc_api_enabled": False,
               "password_enabled": False, "base_path": ""}
        app = create_app(self.db, cfg)
        client = app.test_client()
        self.assertEqual(client.get("/sessions").status_code, 200)
        self.assertIn(b"Ben Test", client.get("/leaderboard").data)
        self.assertNotIn(b"Ada Test", client.get("/leaderboard").data)
        self.assertEqual(client.get("/select-sim/acc").status_code, 302)
        self.assertIn(b"Ada Test", client.get("/leaderboard").data)
        self.assertNotIn(b"Ben Test", client.get("/leaderboard").data)
        self.assertEqual(client.get("/licenses").status_code,404)
        for endpoint in ("/", "/servers", "/sessions", "/records"):
            self.assertEqual(client.get(endpoint).status_code, 200, endpoint)
        app_with_prefix = create_app(self.db, dict(cfg, base_path="/tracker"))
        prefixed_client = app_with_prefix.test_client()
        response = prefixed_client.get("/select-sim/acc")
        self.assertIn("Path=/", response.headers["Set-Cookie"])
        self.assertIn(b"Ada Test", prefixed_client.get("/leaderboard").data)
        bridge_app = create_app(self.db, dict(cfg, woacc_api_enabled=True, woacc_api_key=DEFAULT_WOACC_API_KEY))
        bridge = bridge_app.test_client()
        headers = {"X-WOACC-API-Key": DEFAULT_WOACC_API_KEY}
        index = bridge.get("/api/woacc/sessions", headers=headers).get_json()
        self.assertEqual(index["count"], 1)
        self.assertEqual(index["items"][0]["sim"], "evo")
        acc_session_id = self.db.one("SELECT id FROM sessions WHERE sim='acc'")["id"]
        acc_index = bridge.get("/api/woacc/sessions?sim=acc", headers=headers).get_json()
        self.assertEqual(acc_index["count"], 1)
        self.assertEqual(acc_index["items"][0]["sim"], "acc")
        self.assertEqual(bridge.get("/api/woacc/sessions?sim=all", headers=headers).get_json()["count"], 2)
        original = bridge.get(f"/api/woacc/session/{acc_session_id}/original.json", headers=headers)
        self.assertEqual(original.status_code, 200)
        self.assertEqual(original.data, acc.read_bytes())

    def test_bomless_utf16_acc_result(self):
        path = self._acc_file()
        path.write_bytes(path.read_text(encoding="utf-16").encode("utf-16-le"))
        self.assertEqual(parse_acc_results(path)["entries"][0]["laps_valid"], 1)

    def test_manager_sync_preserves_source_options(self):
        manager = self.root / "accweb"
        server = manager / "config" / "100"
        (server / "results").mkdir(parents=True)
        (server / "settings.json").write_text(json.dumps({"serverName": "My ACC"}), encoding="utf-16")
        (server / "accwebConfig.json").write_text("{}", encoding="utf-8")
        self.assertEqual(len(discover_managed_sources("acc", str(manager))), 1)
        cfg = {"sources": [], "accweb_path": str(manager), "evo_manager_path": ""}
        self.assertTrue(sync_managed_sources(cfg))
        cfg["sources"][0]["announce_records"] = True
        self.assertFalse(sync_managed_sources(cfg))
        self.assertTrue(cfg["sources"][0]["announce_records"])
        manager.rename(self.root / "temporarily_offline")
        self.assertFalse(sync_managed_sources(cfg))
        self.assertEqual(len(cfg["sources"]), 1)

    def test_existing_evo_source_is_adopted_without_losing_settings(self):
        manager = self.root / "manager"
        server = manager / "servers" / "server_1"
        server.mkdir(parents=True)
        (server / "server.json").write_text(json.dumps({"name": "Manager name"}), encoding="utf-8")
        result_path = str((server / "result").resolve())
        cfg = {"sources": [{"name": "Custom name", "path": result_path, "sim": "evo", "enabled": False,
                            "server_log_path": "custom.log", "announce_records": True}],
               "evo_manager_path": str(manager), "accweb_path": ""}
        self.assertTrue(sync_managed_sources(cfg))
        source = cfg["sources"][0]
        self.assertEqual(source["name"], "Custom name")
        self.assertEqual(source["server_log_path"], "custom.log")
        self.assertFalse(source["enabled"])
        self.assertTrue(source["announce_records"])
        self.assertEqual(source["managed_by"], "evo_manager")

    def test_unchanged_result_does_not_rehash(self):
        path = self._acc_file()
        source_id = self.importer.ensure_source(path.parent, "ACC", {"sim": "acc"})
        self.assertEqual(self.importer.import_file(path, source_id), "imported")
        with patch("woacc_tracker.core.importer.file_sha256", side_effect=AssertionError("rehash")):
            self.assertEqual(self.importer.import_file(path, source_id), "skipped")

    def test_acc_live_resets_laps_on_session_change(self):
        path = self.root / "server.log"
        path.write_text("\n".join([
            "Session changed: Qualifying -> Qualifying 0",
            "New connection request: id 1 Ada Test S123 on car model 32",
            "Creating new car connection: carId 1001, carModel 32",
            "New laptime: 100000 for carId 1001 with lapstates:  (raw 0)",
            "Session changed: Qualifying -> Qualifying 1",
            "New laptime: 99000 for carId 1001 with lapstates: HasCut,  (raw 1)",
            "New laptime: 101000 for carId 1001 with lapstates:  (raw 0)",
        ]), encoding="utf-8")
        source = {"name": "ACC", "sim": "acc", "server_log_path": str(path)}
        with patch("woacc_tracker.core.acc_live.server_process_status", return_value={"is_online": True, "process_id": 1, "process_started_at": None}):
            result = read_acc_leaderboard(source)
        self.assertEqual(result["status"]["players_online"], 1)
        self.assertEqual(result["entries"][0]["best_lap_ms"], 101000)
        self.assertEqual(result["entries"][0]["laps_candidate"], 1)


if __name__ == "__main__":
    unittest.main()
