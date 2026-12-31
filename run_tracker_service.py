"""Standalone service executable. Configuration is selected before engine imports."""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import threading

import servicemanager
import win32service
import win32serviceutil
import winreg

from woacc_tracker.windows_service import SERVICE_NAME, PARAMETERS_KEY, service_config_path


class TrackerService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = "WOACC Tracker"
    _svc_description_ = "ACC and EVO results monitoring, live timing and web API."

    def __init__(self, args):
        super().__init__(args)
        self.stopped = threading.Event()

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        self.stopped.set()

    def SvcDoRun(self):
        path = service_config_path()
        if not path.is_file():
            raise FileNotFoundError(f"Registered configuration not found: {path}")
        settings = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(settings, dict) or not settings.get("database_path") or not Path(settings["database_path"]).is_absolute():
            raise ValueError("The service requires an explicit absolute database path")
        os.environ["WOACC_CONFIG_PATH"] = str(path)
        os.chdir(path.parent)
        logger = logging.getLogger("woacc.service")
        logger.setLevel(logging.INFO)
        handler = RotatingFileHandler(path.parent / "service.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        from woacc_tracker.core.config import load_config
        from woacc_tracker.runtime import TrackerRuntime
        runtime = TrackerRuntime(load_config(), logger.info)
        try:
            runtime.start()
            logger.info("WOACC Tracker service started")
            self.stopped.wait()
        except Exception:
            logger.exception("Tracker service failed")
            raise
        finally:
            # Report pending periodically while a current import finishes.
            done = threading.Event()
            def stop_runtime():
                try:
                    runtime.stop()
                finally:
                    done.set()
            threading.Thread(target=stop_runtime).start()
            while not done.wait(2):
                self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=10000)
            logger.info("WOACC Tracker service stopped")
            handler.close()


def manage(action, path):
    executable = str(Path(sys.executable).resolve())
    if action == "install":
        if not getattr(sys, "frozen", False):
            raise RuntimeError("Install the compiled engine, not the Python script")
        if not path.is_file():
            raise FileNotFoundError(path)
        win32serviceutil.InstallService(
            None, SERVICE_NAME, TrackerService._svc_display_name_,
            startType=win32service.SERVICE_AUTO_START, exeName=executable,
            description=TrackerService._svc_description_, delayedstart=True,
        )
        try:
            with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, PARAMETERS_KEY) as key:
                winreg.SetValueEx(key, "ConfigPath", 0, winreg.REG_SZ, str(path))
            win32serviceutil.StartService(SERVICE_NAME)
            win32serviceutil.WaitForServiceStatus(SERVICE_NAME, win32service.SERVICE_RUNNING, 60)
        except Exception:
            try:
                if win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1] != win32service.SERVICE_STOPPED:
                    win32serviceutil.StopService(SERVICE_NAME)
                    win32serviceutil.WaitForServiceStatus(SERVICE_NAME, win32service.SERVICE_STOPPED, 120)
                win32serviceutil.RemoveService(SERVICE_NAME)
            except Exception:
                logging.exception("Unable to roll back service installation")
            raise
    elif action in {"stop", "remove", "restart"}:
        if win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1] != win32service.SERVICE_STOPPED:
            win32serviceutil.StopService(SERVICE_NAME)
            win32serviceutil.WaitForServiceStatus(SERVICE_NAME, win32service.SERVICE_STOPPED, 120)
        if action == "remove":
            win32serviceutil.RemoveService(SERVICE_NAME)
        elif action == "restart":
            win32serviceutil.StartService(SERVICE_NAME)
            win32serviceutil.WaitForServiceStatus(SERVICE_NAME, win32service.SERVICE_RUNNING, 60)
    elif action == "start":
        win32serviceutil.StartService(SERVICE_NAME)
        win32serviceutil.WaitForServiceStatus(SERVICE_NAME, win32service.SERVICE_RUNNING, 60)


def upgrade_service(path):
    from woacc_tracker.core.profile_upgrade import upgrade_profile

    if not getattr(sys, "frozen", False) or service_config_path() != path.resolve():
        raise RuntimeError("The installed service uses another profile or this is not a packaged engine")
    engine = Path(sys.executable).resolve()
    if not (engine.parent.parent / "WOACC Tracker.exe").is_file():
        raise FileNotFoundError("Extract the entire Windows distribution before updating")
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        rights = win32service.SERVICE_QUERY_CONFIG | win32service.SERVICE_CHANGE_CONFIG
        service = win32service.OpenService(manager, SERVICE_NAME, rights)
        try:
            previous = win32service.QueryServiceConfig(service)[3]
            def set_binary(command):
                keep = win32service.SERVICE_NO_CHANGE
                win32service.ChangeServiceConfig(service, keep, keep, keep, command,
                                                 None, 0, None, None, None, None)

            migrate_engine(path, previous, f'"{engine}"', set_binary, upgrade_profile)
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)


def migrate_engine(path, previous, replacement, set_binary, backup):
    state = win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1]
    if state not in (win32service.SERVICE_RUNNING, win32service.SERVICE_STOPPED):
        raise RuntimeError("Service is busy. Retry when it is running or stopped.")
    running = state == win32service.SERVICE_RUNNING
    changed = False
    if running:
        manage("stop", path)
    try:
        backup(path, path)
        if previous != replacement:
            set_binary(replacement)
            changed = True
        manage("start", path)
    except Exception:
        if changed:
            set_binary(previous)
        if running and win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1] == win32service.SERVICE_STOPPED:
            manage("start", path)
        raise


def update_tracker(argv):
    from woacc_tracker.core.config import CONFIG_PATH
    from woacc_tracker.windows_service import service_status, run_service_action
    if service_status() == "not_installed":
        from woacc_tracker.core.profile_upgrade import main as upgrade
        return upgrade(argv)
    path = CONFIG_PATH.resolve()
    if argv or path != service_config_path():
        raise RuntimeError("Use the registered Windows profile without a separate import path.")
    run_service_action("upgrade", path)
    print("OK - WOACC Tracker service updated and restarted. Backup:", path.parent / "upgrade_backups")
    return 0


def main():
    if sys.argv[1:2] == ["--upgrade-tracker"]:
        try:
            raise SystemExit(update_tracker(sys.argv[2:]))
        except Exception as error:
            print("Update failed:", error)
            raise SystemExit(1)
    if sys.argv[1:2] == ["--upgrade-profile"]:
        from woacc_tracker.core.profile_upgrade import main as upgrade
        raise SystemExit(upgrade(sys.argv[2:]))
    if len(sys.argv) == 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(TrackerService)
        servicemanager.StartServiceCtrlDispatcher()
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--action", choices=("install", "start", "stop", "restart", "remove", "upgrade"), required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "upgrade":
            upgrade_service(args.config.resolve())
        else:
            manage(args.action, args.config.resolve())
    except Exception:
        logging.basicConfig(filename=args.config.parent / "service-control.log", level=logging.ERROR)
        logging.exception("Service control failed")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
