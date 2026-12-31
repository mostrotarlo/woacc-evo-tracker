import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch


@unittest.skipUnless(sys.platform == "win32", "Windows service")
class UpgradeTest(unittest.TestCase):
    def setUp(self):
        import run_tracker_service as service
        self.module = service
        self.path = Path("config.json")
        self.events = Mock()
        self.manage = self.enterContext(patch.object(service, "manage"))
        self.events.attach_mock(self.manage, "control")
        self.status = self.enterContext(patch.object(service.win32serviceutil, "QueryServiceStatus"))
        self.status.side_effect = [(0, 4), (0, 1)]

    def upgrade(self):
        self.module.migrate_engine(self.path, "old", "new", self.events.change, self.events.backup)

    def test_running(self):
        self.upgrade()
        self.assertEqual(self.events.mock_calls, [
            call.control("stop", self.path), call.backup(self.path, self.path),
            call.change("new"), call.control("start", self.path)])

    def test_stopped(self):
        self.status.side_effect = [(0, 1)]
        self.upgrade()
        self.manage.assert_called_once_with("start", self.path)

    def test_backup_failure(self):
        self.events.backup.side_effect = OSError("disk full")
        with self.assertRaises(OSError):
            self.upgrade()
        self.events.change.assert_not_called()
        self.manage.assert_called_with("start", self.path)

    def test_rollback(self):
        self.manage.side_effect = [None, RuntimeError("start failed"), None]
        with self.assertRaisesRegex(RuntimeError, "start failed"):
            self.upgrade()
        self.assertEqual(self.events.change.call_args_list, [call("new"), call("old")])
        self.assertEqual(self.manage.call_count, 3)

    def test_other_profile(self):
        with patch.object(self.module, "service_config_path", return_value=self.path), \
                patch("woacc_tracker.windows_service.service_status", return_value="running"), \
                patch("woacc_tracker.windows_service.run_service_action") as action:
            with self.assertRaises(RuntimeError):
                self.module.update_tracker([])
            action.assert_not_called()
