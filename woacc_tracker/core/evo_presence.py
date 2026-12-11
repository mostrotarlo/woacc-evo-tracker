"""Incremental presence tracking for EVO's confirmed connection events."""
import re
from dataclasses import dataclass, field
from threading import Lock


CONFIRMED = re.compile(r"\[ConnectionRequest\] Connection with user (\d+) was successful\s*$")
CAR_CONNECTION = re.compile(r"\[C:(\d+)\|G:\d+\].*?Creating Car \(.*[\t ](\d{17})\)\s*$")
FAILED = re.compile(r"connection closed (\d+) due to not established conn\b", re.I)
REMOVED = re.compile(r"Removing dead connection (\d+)\b", re.I)
EMPTY = re.compile(r"Alive connections:\s*0\s*$", re.I)
READ_LIMIT = 512 * 1024
_LOCK = Lock()
_STATES = {}


@dataclass
class _Presence:
    identity: tuple
    offset: int = 0
    players: set = field(default_factory=set)
    cars: dict = field(default_factory=dict)
    failed: set = field(default_factory=set)
    removed: set = field(default_factory=set)
    last_event: str = ""

    def apply(self, message, timestamp):
        if match := CONFIRMED.search(message):
            self.players.add(match[1])
        elif match := CAR_CONNECTION.search(message):
            connection, player = match.groups()
            if player not in self.players:
                return
            for old, owner in list(self.cars.items()):
                if owner == player:
                    del self.cars[old]
            self.cars[connection] = player
            self.failed.discard(connection)
            self.removed.discard(connection)
        elif match := FAILED.search(message):
            self.failed.add(match[1])
            return
        elif match := REMOVED.search(message):
            connection = match[1]
            if connection in self.removed:
                return
            self.removed.add(connection)
            player = self.cars.pop(connection, None)
            if connection in self.failed:
                self.failed.discard(connection)
                return
            if player is None:
                # Players can leave before creating a car. Only resolve an unambiguous exit.
                unbound = self.players.difference(self.cars.values())
                if len(unbound) != 1:
                    return
                player = unbound.pop()
            self.players.discard(player)
        elif self.players and EMPTY.search(message):
            self.players.clear()
            self.cars.clear()
        else:
            return
        self.last_event = timestamp.isoformat()


def read_presence(path, runtime, line_parts, parse_ts):
    with _LOCK:
        try:
            stat = path.stat()
            started = runtime.get("process_started_at")
            identity = (stat.st_dev, stat.st_ino, started)
            state = _STATES.get(path)
            if state is None or state.identity != identity or not 0 <= stat.st_size - state.offset <= READ_LIMIT:
                state = _STATES[path] = _Presence(identity)
            if stat.st_size == state.offset:
                return len(state.players), state.last_event
            with path.open("rb") as stream:
                if state.offset == 0 and stat.st_size > READ_LIMIT:
                    stream.seek(stat.st_size - READ_LIMIT)
                    stream.readline(READ_LIMIT)
                else:
                    stream.seek(state.offset)
                offset = stream.tell()
                raw = stream.read(min(READ_LIMIT, max(0, stat.st_size - offset)))
            end = raw.rfind(b"\n") + 1
            state.offset = offset + end
        except OSError:
            return 0, ""
        for line in raw[:end].decode("utf-8", errors="replace").splitlines():
            ts, message = line_parts(line)
            timestamp = parse_ts(ts)
            if timestamp and (not started or timestamp.timestamp() >= started):
                state.apply(message, timestamp)
        return len(state.players), state.last_event
