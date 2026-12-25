import json
import os
import socket
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psutil

from woacc_tracker.core import acc_live, server_log, server_process


class LivePresenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.log = self.root / "log" / "server.log"
        self.log.parent.mkdir()
        self.source = {"name": "Test", "sim": "acc", "path": str(self.root / "results"),
                       "server_log_path": str(self.log)}
        self.runtime = {"is_online": True, "process_status_known": True,
                        "process_id": 10, "process_started_at": 0}
        self.probe = patch.object(acc_live, "server_process_status", return_value=self.runtime)
        self.probe.start()
        acc_live._CACHE.clear()
        server_log._LIVE_CACHE.clear()
        server_process._SOCKET_CACHE = None
        server_process._SOCKET_CACHE_AT = 0.0

    def tearDown(self):
        self.probe.stop()
        self.temp.cleanup()

    def write(self, lines, age=0):
        self.log.write_text("\n".join(lines), encoding="utf-8")
        now = datetime.now().timestamp() - age
        os.utime(self.log, (now, now))

    def lap_lines(self):
        return ["1000: Session changed: Practice -> Qualifying",
                "1010: New connection request: id 1 Ada Test S123 on car model 32",
                "1020: Creating new car connection: carId 1001, carModel 32",
                "1030: New laptime: 100000 for carId 1001 with lapstates: (raw 0)"]

    def test_running_silent_server_stays_online_but_empty(self):
        self.write(self.lap_lines(), age=301)
        status = acc_live.read_acc_status(self.source)
        self.assertTrue(status["is_online"])
        self.assertFalse(status["has_fresh_state"])
        self.assertEqual(status["players_online"], 0)
        self.assertEqual(acc_live.read_acc_leaderboard(self.source)["entries"], [])

    def test_state_under_five_minutes_is_kept(self):
        self.write(self.lap_lines(), age=299)
        result = acc_live.read_acc_leaderboard(self.source)
        self.assertTrue(result["status"]["has_fresh_state"])
        self.assertEqual(result["status"]["players_online"], 1)
        self.assertEqual(len(result["entries"]), 1)

    def test_recent_log_does_not_make_stopped_server_online(self):
        self.write(self.lap_lines())
        self.runtime["is_online"] = False
        status = acc_live.read_acc_status(self.source)
        self.assertFalse(status["is_online"])
        self.assertEqual(status["players_online"], 0)
        self.assertEqual(acc_live.read_acc_leaderboard(self.source)["entries"], [])

    def test_unrelated_log_warnings_do_not_refresh_player_state(self):
        self.write(["1000: Alive connections: 1", "302000: ==ERR: unrelated connection timeout"])
        status = acc_live.read_acc_status(self.source)
        self.assertTrue(status["is_online"])
        self.assertFalse(status["has_fresh_state"])
        self.assertGreaterEqual(status["state_age_seconds"], 301)

    def test_log_without_player_state_is_empty(self):
        self.write(["1000: unrelated diagnostics"])
        status = acc_live.read_acc_status(self.source)
        self.assertTrue(status["is_online"])
        self.assertFalse(status["has_fresh_state"])

    def test_running_server_without_log_is_online(self):
        status = acc_live.read_acc_status(self.source)
        self.assertTrue(status["is_online"])
        self.assertFalse(status["has_log"])
        self.assertEqual(status["players_online"], 0)

    def test_cached_leaderboard_expires_even_without_file_changes(self):
        self.write(self.lap_lines())
        now = datetime.now()
        with patch.object(acc_live, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            self.assertEqual(len(acc_live.read_acc_leaderboard(self.source)["entries"]), 1)
            clock.now.return_value = now + timedelta(seconds=301)
            result = acc_live.read_acc_leaderboard(self.source)
            self.assertTrue(result["status"]["is_online"])
            self.assertEqual(result["entries"], [])

    def test_lobby_zero_resets_old_laps_before_reconnection(self):
        self.write(self.lap_lines() + ["1040: Updated lobby with 0 drivers",
            "1050: New connection request: id 1 Ada Test S123 on car model 32",
            "1060: Creating new car connection: carId 1001, carModel 32",
            "1070: New laptime: 110000 for carId 1001 with lapstates: (raw 0)"])
        result = acc_live.read_acc_leaderboard(self.source)
        self.assertEqual(result["entries"][0]["best_lap_ms"], 110000)
        self.assertEqual(result["entries"][0]["laps_total"], 1)

    def test_restart_does_not_reuse_previous_process_log(self):
        self.write(self.lap_lines(), age=10)
        self.runtime["process_started_at"] = datetime.now().timestamp() - 2
        self.assertFalse(acc_live.read_acc_status(self.source)["has_fresh_state"])

    def test_evo_confirmed_connections_ignore_probes_and_count_departures(self):
        now = datetime.now()
        a, b = "76561198000000001", "76561198000000002"

        def append(*messages, age=0):
            with self.log.open("a", encoding="utf-8") as stream:
                for message in messages:
                    stream.write(f"[{now.isoformat(sep=' ')}] [server] [info] {message}\n")
            server_log._LIVE_CACHE.clear()
            return server_log.read_live_server_status(
                self.source, now + timedelta(seconds=age), include_details=False)["players_online"]

        with patch.object(server_log, "server_process_status", return_value=self.runtime):
            self.assertEqual(append("New connection received 1188", "Alive connections: 1"), 0)
            self.assertEqual(append(f"[ConnectionRequest] Connection with user {a} was successful",
                                    f"[C:1|G:0] [ServerVehicleSystem][car] Creating Car (Test\t{a})"), 1)
            self.assertEqual(append("Alive connections: 2", "connection closed 2 due to not established conn",
                                    "Removing dead connection 2", "Alive connections: 1"), 1)
            self.assertEqual(append(f"[ConnectionRequest] Connection with user {b} was successful",
                                    f"[ConnectionRequest] Connection with user {b} was successful"), 2)
            self.assertEqual(append(age=301), 2)
            self.assertEqual(append("Removing dead connection 1", "Removing dead connection 1"), 1)
            self.assertEqual(append("Removing dead connection 3"), 0)
            self.assertEqual(append("Alive connections: 2"), 0)

    def test_evo_leaderboard_uses_confirmed_joins_and_only_identified_departures(self):
        now = datetime.now().isoformat(sep=" ")
        a, b = "76561198000000001", "76561198000000002"
        messages = [
            f"[ConnectionRequest] Connection with user {a} was successful",
            f"[C:1|G:0] [ServerVehicleSystem][abcd-0001] Creating Car (Test A\t{a})",
            "TimeAttackRemote Practice created",
            f"[ConnectionRequest] Connection with user {b} was successful",
            f"[C:2|G:0] [ServerVehicleSystem][abcd-0002] Creating Car (Test B\t{b})",
            "New lap carId abcd-0001: 01:41.000",
            "New lap carId abcd-0002: 01:42.000",
            "New lap carId abcd-0003: 01:43.000",
            "connection closed 3 due to not established conn",
            "Removing dead connection 3",
            "Removing dead connection 2",
            "Disconnected carId abcd0002",
            "",
        ]
        self.write([f"[{now}] [server] [info] {msg}" if msg else "" for msg in messages])
        with patch.object(server_log, "server_process_status", return_value=self.runtime):
            leaderboard = server_log.read_live_server_leaderboard(self.source)
        self.assertEqual(leaderboard["status"]["players_online"], 1)
        self.assertEqual({row["car_id"]: row["online_state"] for row in leaderboard["entries"]},
                         {"abcd-0001": "online", "abcd-0002": "offline", "abcd-0003": "unknown"})

    def test_evo_driver_finishing_lap_does_not_clear_session_leaderboard(self):
        now = datetime.now().isoformat(sep=" ")
        messages = [
            "TimeAttackRemote Qualifying created",
            "New lap carId previous: 01:39.000",
            "OnExitGamemode",
            "InstantRaceRemote Race created",
            "Server updated: 2 players",
            "New lap carId first: 01:41.000",
            "END_SESSION WatingForOthers Ending Lap for first car",
            "New lap carId second: 01:42.000",
            "END_SESSION WatingForOthers Ending Lap for second car",
        ]
        self.write([f"[{now}] [gameplay] [info] {msg}" for msg in messages])
        with patch.object(server_log, "server_process_status", return_value=self.runtime):
            leaderboard = server_log.read_live_server_leaderboard(self.source)
        self.assertEqual([row["car_id"] for row in leaderboard["entries"]], ["first", "second"])

    def test_evo_cold_start_uses_same_presence_for_count_and_rows(self):
        now = datetime.now().isoformat(sep=" ")
        a = "76561198000000001"
        messages = [
            f"[ConnectionRequest] Connection with user {a} was successful",
            f"[C:1|G:0] [ServerVehicleSystem][abcd-0001] Creating Car (Test A\t{a})",
            f"[C:1|G:0] [ServerVehicleSystem][abcd-0002] Creating Car (Test A\t{a})",
            "New lap carId abcd-0001: 01:41.000",
            "New lap carId abcd-0002: 01:42.000",
            *("diagnostic " + "x" * 1000 for _ in range(600)),
            "New lap carId abcd-0002: 01:43.000",
            "",
        ]
        self.write([f"[{now}] [server] [info] {msg}" if msg else "" for msg in messages])
        with patch.object(server_log, "server_process_status", return_value=self.runtime):
            status = server_log.read_live_server_status(self.source, include_details=False)
            leaderboard = server_log.read_live_server_leaderboard(self.source)
        self.assertEqual(status["players_online"], 1)
        self.assertEqual(leaderboard["status"]["players_online"], 1)
        self.assertEqual(leaderboard["online_entries"], 1)
        self.assertEqual({row["car_id"]: row["online_state"] for row in leaderboard["entries"]},
                         {"abcd-0001": "unknown", "abcd-0002": "online"})

    def test_evo_online_and_state_freshness_are_independent(self):
        now = datetime.now()
        line = f"[{(now-timedelta(seconds=301)).isoformat(sep=' ')}] [server] [info] Server updated: 3 players"
        self.write([line])
        with patch.object(server_log, "server_process_status", return_value=self.runtime):
            status = server_log.read_live_server_status(self.source, now=now)
            self.assertTrue(status["is_online"])
            self.assertFalse(status["has_fresh_state"])
            self.assertEqual(status["players_online"], 3)

    def test_evo_fresh_log_does_not_make_stopped_server_online(self):
        now = datetime.now()
        self.write([f"[{now.isoformat(sep=' ')}] [server] [info] Server updated: 3 players"])
        self.runtime["is_online"] = False
        with patch.object(server_log, "server_process_status", return_value=self.runtime):
            status = server_log.read_live_server_status(self.source, now=now)
            self.assertFalse(status["is_online"])
            self.assertEqual(status["players_online"], 0)

    def test_evo_restart_does_not_restore_previous_process_count(self):
        now = datetime.now()
        self.write([f"[{now.isoformat(sep=' ')}] [server] [info] Server updated: 3 players"])
        with patch.object(server_log, "server_process_status", return_value=self.runtime):
            self.assertEqual(server_log.read_live_server_status(self.source, now=now)["players_online"], 3)
            self.runtime["process_started_at"] = (now + timedelta(seconds=1)).timestamp()
            status = server_log.read_live_server_status(self.source, now=now + timedelta(seconds=2))
            self.assertTrue(status["is_online"])
            self.assertEqual(status["players_online"], 0)

    def test_evo_cached_leaderboard_cannot_outlive_state_timeout(self):
        status = dict(self.runtime, has_fresh_state=False, players_online=2)
        key = server_log._source_cache_key("leaderboard", self.source)
        server_log._cache_set(key, {"result": {"status": dict(status, has_fresh_state=True),
                                               "entries": [{"driver": "Old driver"}]}, "presence": None})
        with patch.object(server_log, "_read_live_server_state", return_value=(status, None)):
            result = server_log.read_live_server_leaderboard(self.source)
            self.assertTrue(result["status"]["is_online"])
            self.assertEqual(result["status"]["players_online"], 2)
            self.assertEqual(result["entries"], [])

    def configure_ports(self):
        (self.root / "configuration.json").write_text(json.dumps({"tcpPort": 9005, "udpPort": 9006}))

    def test_socket_owner_must_be_the_correct_dedicated_process(self):
        self.configure_ports()
        owners = {(socket.SOCK_STREAM, 9005): {10}, (socket.SOCK_DGRAM, 9006): {10}}
        process = Mock()
        process.name.return_value = "accServer.exe"
        process.is_running.return_value = True
        process.status.return_value = psutil.STATUS_RUNNING
        process.create_time.return_value = 100
        with patch.object(server_process, "_socket_owners", return_value=owners), patch.object(psutil, "Process", return_value=process):
            self.assertTrue(server_process.server_process_status(self.source)["is_online"])
            process.name.return_value = "other-app.exe"
            self.assertFalse(server_process.server_process_status(self.source)["is_online"])

    def test_ports_from_different_processes_do_not_match(self):
        self.configure_ports()
        owners = {(socket.SOCK_STREAM, 9005): {10}, (socket.SOCK_DGRAM, 9006): {20}}
        with patch.object(server_process, "_socket_owners", return_value=owners):
            self.assertFalse(server_process.server_process_status(self.source)["is_online"])

    def test_permission_failure_is_unknown_not_confirmed_stopped(self):
        self.configure_ports()
        with patch.object(server_process, "_socket_owners", return_value=None):
            status = server_process.server_process_status(self.source)
            self.assertFalse(status["is_online"])
            self.assertFalse(status["process_status_known"])

    def test_socket_scan_is_shared_by_multiple_servers(self):
        self.configure_ports()
        connection = SimpleNamespace(type=socket.SOCK_STREAM, laddr=SimpleNamespace(port=9005),
                                     pid=10, status=psutil.CONN_LISTEN)
        with patch.object(psutil, "net_connections", return_value=[connection]) as scan:
            for _ in range(15):
                server_process.server_process_status(self.source)
            scan.assert_called_once()


if __name__ == "__main__":
    unittest.main()
