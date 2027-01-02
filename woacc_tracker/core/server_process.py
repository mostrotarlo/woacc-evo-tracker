"""Identify a local dedicated server by its configured sockets and owning process."""
import json
import socket
import threading
from pathlib import Path
from time import monotonic

import psutil

from .utils import json_file_encoding

LIVE_STATE_SECONDS = 300
_SOCKET_CACHE = None
_SOCKET_CACHE_AT = 0.0
_SOCKET_LOCK = threading.Lock()


def _socket_owners():
    global _SOCKET_CACHE, _SOCKET_CACHE_AT
    with _SOCKET_LOCK:
        now = monotonic()
        if _SOCKET_CACHE_AT and now - _SOCKET_CACHE_AT < 5:
            return _SOCKET_CACHE
        owners = {}
        try:
            for connection in psutil.net_connections(kind="inet"):
                if not connection.laddr or not connection.pid:
                    continue
                if connection.type == socket.SOCK_STREAM and connection.status != psutil.CONN_LISTEN:
                    continue
                key = (connection.type, connection.laddr.port)
                owners.setdefault(key, set()).add(connection.pid)
        except (psutil.Error, OSError):
            _SOCKET_CACHE, _SOCKET_CACHE_AT = None, now
            return None
        _SOCKET_CACHE, _SOCKET_CACHE_AT = owners, now
        return owners


def server_process_status(source):
    result = {"is_online": False, "process_status_known": False,
              "process_id": None, "process_started_at": None}
    server_dir = Path(source.get("path") or "").parent
    acc = source.get("sim") == "acc"
    config_path = server_dir / ("configuration.json" if acc else "server.json")
    try:
        with config_path.open(encoding=json_file_encoding(config_path)) as stream:
            config = json.load(stream)
        ports = [(socket.SOCK_STREAM, int(config.get("tcpPort" if acc else "tcp_port") or 0)),
                 (socket.SOCK_DGRAM, int(config.get("udpPort" if acc else "udp_port") or 0))]
        ports = [(kind, port) for kind, port in ports if 0 < port <= 65535]
    except (OSError, ValueError, TypeError, AttributeError):
        return result
    if not ports:
        return result
    owners = _socket_owners()
    if owners is None:
        return result
    candidates = set.intersection(*(owners.get(port, set()) for port in ports))
    result["process_status_known"] = True
    expected = "accserver.exe" if acc else "assettocorsaevoserver.exe"
    for pid in candidates:
        try:
            process = psutil.Process(pid)
            if process.name().lower() not in {expected, expected.removesuffix(".exe")}:
                continue
            if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
                continue
            # EVO instances can reuse the same ports when started alternately.
            # ACC may instead share a binary across multiple configuration folders.
            if not acc:
                executable = process.exe()
                if not executable:
                    result["process_status_known"] = False
                    continue
                if Path(executable).resolve().parent != server_dir.resolve():
                    continue
            result.update(is_online=True, process_status_known=True,
                          process_id=pid, process_started_at=process.create_time())
            return result
        except psutil.AccessDenied:
            result["process_status_known"] = False
        except (psutil.NoSuchProcess, OSError):
            continue
    return result
