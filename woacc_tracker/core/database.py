import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional, Tuple

from .utils import make_server_key


class Database:
    def __init__(self, path: str):
        self.path = str(path)
        self._local = threading.local()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as db:
            db.executescript(SCHEMA)
            self._ensure_columns(db)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='license_evidence'").fetchone():
                db.executescript(LICENSE_SCHEMA)
            self._backfill_layout_server_keys(db)
            db.commit()

    def _ensure_columns(self, db: sqlite3.Connection) -> None:
        def cols(table: str) -> set[str]:
            return {r[1] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}

        def add(table: str, name: str, ddl: str) -> None:
            if name not in cols(table):
                db.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")

        add("session_entries", "potential_lap_ms", "potential_lap_ms INTEGER")
        add("session_entries", "avg_valid_lap_ms", "avg_valid_lap_ms INTEGER")
        add("session_entries", "avg_all_lap_ms", "avg_all_lap_ms INTEGER")
        add("session_entries", "driver_category", "driver_category TEXT")
        add("session_entries", "car_class", "car_class TEXT NOT NULL DEFAULT ''")
        add("sessions", "car_classes_checked", "car_classes_checked INTEGER NOT NULL DEFAULT 0")
        add("drivers", "driver_category", "driver_category TEXT")
        add("laps", "invalid_reason", "invalid_reason TEXT")
        add("sessions", "weather_log_at", "weather_log_at TEXT")
        add("sessions", "ambient_temperature_c", "ambient_temperature_c REAL")
        add("sessions", "track_temperature_c", "track_temperature_c REAL")
        add("sessions", "weather_type", "weather_type TEXT")
        add("sessions", "sky_coverage", "sky_coverage REAL")
        add("sessions", "gloominess", "gloominess REAL")
        add("sessions", "precipitation", "precipitation REAL")
        add("sessions", "fog", "fog REAL")
        add("sessions", "humidity", "humidity REAL")
        add("sessions", "pressure_psi", "pressure_psi REAL")
        add("sessions", "wind_speed_m_s", "wind_speed_m_s REAL")
        add("sessions", "wind_gust", "wind_gust REAL")
        add("sessions", "wind_direction_deg", "wind_direction_deg REAL")
        add("sessions", "initial_global_wetness", "initial_global_wetness REAL")
        add("sessions", "is_dynamic_weather", "is_dynamic_weather INTEGER")
        add("sessions", "initial_grip_label", "initial_grip_label TEXT")
        add("sessions", "track_grip", "track_grip REAL")
        add("sessions", "track_rubber", "track_rubber REAL")
        add("sessions", "track_marbles", "track_marbles REAL")

        add("import_sources", "announce_records", "announce_records INTEGER NOT NULL DEFAULT 0")
        add("import_sources", "announce_name", "announce_name TEXT")
        add("import_sources", "discord_webhook_url", "discord_webhook_url TEXT")
        add("import_sources", "record_window_started_at", "record_window_started_at TEXT")
        add("import_sources", "weekly_recap_enabled", "weekly_recap_enabled INTEGER NOT NULL DEFAULT 0")
        add("import_sources", "weekly_recap_started_at", "weekly_recap_started_at TEXT")
        add("import_sources", "server_log_path", "server_log_path TEXT")
        add("import_sources", "sim", "sim TEXT NOT NULL DEFAULT 'evo'")
        add("import_files", "file_size", "file_size INTEGER")
        add("import_files", "file_mtime_ns", "file_mtime_ns INTEGER")
        db.execute("CREATE INDEX IF NOT EXISTS idx_import_files_path_source ON import_files(file_path, source_id)")
        add("servers", "sim", "sim TEXT NOT NULL DEFAULT 'evo'")
        add("sessions", "sim", "sim TEXT NOT NULL DEFAULT 'evo'")
        db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_server_id ON sessions(server_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_sim_datetime ON sessions(sim, session_datetime DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_session_entries_session_id ON session_entries(session_id)")

        # Discord/session/license settings (v13.2 social)
        add("import_sources", "session_notify_enabled", "session_notify_enabled INTEGER NOT NULL DEFAULT 0")
        add("import_sources", "session_notify_webhook_url", "session_notify_webhook_url TEXT")
        add("import_sources", "session_notify_mode", "session_notify_mode TEXT")
        add("import_sources", "session_notify_started_at", "session_notify_started_at TEXT")
        add("import_sources", "license_enabled", "license_enabled INTEGER NOT NULL DEFAULT 0")
        add("import_sources", "license_webhook_url", "license_webhook_url TEXT")
        add("import_sources", "license_levels_json", "license_levels_json TEXT")
        add("import_sources", "license_started_at", "license_started_at TEXT")

    def _backfill_layout_server_keys(self, db: sqlite3.Connection) -> None:
        done = db.execute(
            "SELECT value FROM app_meta WHERE key='layout_server_key_backfill_v1'"
        ).fetchone()
        if done:
            return

        rows = db.execute(
            """SELECT
                   sess.id AS session_id,
                   sess.file_path,
                   sess.session_datetime,
                   sess.server_id,
                   srv.server_name,
                   srv.track_name,
                   COALESCE(srv.track_layout, '') AS track_layout
               FROM sessions sess
               JOIN servers srv ON srv.id=sess.server_id"""
        ).fetchall()

        for row in rows:
            file_path = Path(row["file_path"] or "")
            if not file_path.exists():
                continue
            try:
                with file_path.open("r", encoding="utf-8-sig") as f:
                    data = json.load(f)
            except Exception:
                continue

            server_name = data.get("server_name") or row["server_name"] or "Unknown server"
            track_name = data.get("track_name") or row["track_name"] or "Unknown track"
            track_layout = data.get("track_layout_name") or ""
            server_key = make_server_key(server_name, track_name, track_layout)

            server = db.execute("SELECT id, first_session_at, last_session_at FROM servers WHERE server_key=?", (server_key,)).fetchone()
            if server:
                server_id = int(server["id"])
                first = min(filter(None, [server["first_session_at"], row["session_datetime"]]))
                last = max(filter(None, [server["last_session_at"], row["session_datetime"]]))
                db.execute(
                    "UPDATE servers SET server_name=?, track_name=?, track_layout=?, first_session_at=?, last_session_at=? WHERE id=?",
                    (server_name, track_name, track_layout, first, last, server_id),
                )
            else:
                cur = db.execute(
                    "INSERT INTO servers(server_key, server_name, track_name, track_layout, first_session_at, last_session_at) VALUES(?,?,?,?,?,?)",
                    (server_key, server_name, track_name, track_layout, row["session_datetime"], row["session_datetime"]),
                )
                server_id = int(cur.lastrowid)

            if int(row["server_id"]) != server_id:
                db.execute("UPDATE sessions SET server_id=? WHERE id=?", (server_id, row["session_id"]))

        db.execute("DELETE FROM servers WHERE id NOT IN (SELECT DISTINCT server_id FROM sessions)")
        server_ids = [int(r[0]) for r in db.execute("SELECT id FROM servers").fetchall()]
        for server_id in server_ids:
            bounds = db.execute(
                "SELECT MIN(session_datetime), MAX(session_datetime) FROM sessions WHERE server_id=?",
                (server_id,),
            ).fetchone()
            if bounds:
                db.execute(
                    "UPDATE servers SET first_session_at=?, last_session_at=? WHERE id=?",
                    (bounds[0], bounds[1], server_id),
                )

        db.execute(
            "INSERT OR REPLACE INTO app_meta(key, value) VALUES('layout_server_key_backfill_v1', 'done')"
        )

    def execute(self, sql: str, params: Tuple = ()) -> sqlite3.Cursor:
        transaction = getattr(self._local, "transaction", None)
        if transaction is not None:
            return transaction.execute(sql, params)
        with self.connect() as db:
            cur = db.execute(sql, params)
            db.commit()
            return cur

    def query(self, sql: str, params: Tuple = ()) -> List[sqlite3.Row]:
        transaction = getattr(self._local, "transaction", None)
        if transaction is not None:
            return transaction.execute(sql, params).fetchall()
        with self.connect() as db:
            return db.execute(sql, params).fetchall()

    def one(self, sql: str, params: Tuple = ()) -> Optional[sqlite3.Row]:
        transaction = getattr(self._local, "transaction", None)
        if transaction is not None:
            return transaction.execute(sql, params).fetchone()
        with self.connect() as db:
            return db.execute(sql, params).fetchone()

    @contextmanager
    def transaction(self):
        if getattr(self._local, "transaction", None) is not None:
            raise RuntimeError("Nested database transactions are not supported")
        with self.connect() as db:
            self._local.transaction = db
            try:
                yield
            finally:
                del self._local.transaction


LICENSE_SCHEMA = """
BEGIN IMMEDIATE;
DROP VIEW IF EXISTS current_licenses;
DROP VIEW IF EXISTS license_controls;
CREATE VIEW license_controls AS
SELECT * FROM (
    SELECT c.*,s.sim,ROW_NUMBER() OVER (
        PARTITION BY s.sim,c.steam_id ORDER BY c.id DESC
    ) AS seq FROM license_changes c JOIN import_sources s ON s.id=c.source_id
) WHERE seq=1 AND action IN ('assign','revoke');

CREATE VIEW IF NOT EXISTS license_evidence AS
SELECT a.*,src.sim,
       CASE WHEN upper(substr(a.steam_id,1,1))='S' THEN substr(a.steam_id,2) ELSE a.steam_id END AS steam_key,
       CASE WHEN lower(trim(a.license_name))='pro' THEN max(2,a.license_rank) ELSE a.license_rank END AS grade
FROM license_achievements a JOIN import_sources src ON src.id=a.source_id;

CREATE VIEW current_licenses AS
SELECT source_id,steam_key AS steam_id,driver_name,license_name,grade AS license_rank,
       best_time_ms,session_id,updated_at,sim
FROM (
    SELECT a.*,ROW_NUMBER() OVER (
        PARTITION BY sim,steam_key ORDER BY grade DESC,updated_at DESC,id DESC
    ) AS seq FROM license_evidence a
) ranked WHERE seq=1 AND NOT EXISTS (
    SELECT 1 FROM license_controls c WHERE c.sim=ranked.sim AND c.steam_id=ranked.steam_key
)
UNION ALL SELECT source_id,steam_id,driver_name,license_name,license_rank,NULL,NULL,updated_at,sim
FROM license_controls WHERE action='assign';

CREATE TABLE IF NOT EXISTS license_archive (
    source_id INTEGER,steam_id TEXT,driver_name TEXT,license_name TEXT,
    best_time_ms INTEGER,session_id INTEGER,updated_at TEXT
);
CREATE TRIGGER IF NOT EXISTS archive_license_update BEFORE UPDATE ON license_achievements
BEGIN
    INSERT INTO license_archive VALUES(OLD.source_id,OLD.steam_id,OLD.driver_name,OLD.license_name,
                                      OLD.best_time_ms,OLD.session_id,OLD.updated_at);
END;
CREATE TRIGGER IF NOT EXISTS archive_license_delete BEFORE DELETE ON license_achievements
BEGIN
    INSERT INTO license_archive VALUES(OLD.source_id,OLD.steam_id,OLD.driver_name,OLD.license_name,
                                      OLD.best_time_ms,OLD.session_id,OLD.updated_at);
END;
COMMIT;
"""

SCHEMA = r"""
CREATE TABLE IF NOT EXISTS import_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_scan_at TEXT,
    announce_records INTEGER NOT NULL DEFAULT 0,
    announce_name TEXT,
    discord_webhook_url TEXT,
    record_window_started_at TEXT,
    weekly_recap_enabled INTEGER NOT NULL DEFAULT 0,
    weekly_recap_started_at TEXT,
    server_log_path TEXT,
    session_notify_enabled INTEGER NOT NULL DEFAULT 0,
    session_notify_webhook_url TEXT,
    session_notify_mode TEXT,
    session_notify_started_at TEXT,
    license_enabled INTEGER NOT NULL DEFAULT 0,
    license_webhook_url TEXT,
    license_levels_json TEXT,
    license_started_at TEXT
);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS import_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL,
    file_hash TEXT NOT NULL UNIQUE,
    source_id INTEGER,
    status TEXT NOT NULL,
    reason TEXT,
    imported_at TEXT NOT NULL,
    session_id INTEGER,
    FOREIGN KEY(source_id) REFERENCES import_sources(id),
    FOREIGN KEY(session_id) REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS servers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server_key TEXT NOT NULL UNIQUE,
    server_name TEXT NOT NULL,
    track_name TEXT NOT NULL,
    track_layout TEXT,
    first_session_at TEXT,
    last_session_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id INTEGER NOT NULL,
    source_id INTEGER,
    file_hash TEXT NOT NULL UNIQUE,
    file_path TEXT NOT NULL,
    session_name TEXT,
    session_type TEXT NOT NULL,
    session_datetime TEXT NOT NULL,
    is_completed INTEGER NOT NULL DEFAULT 0,
    laps_total INTEGER NOT NULL DEFAULT 0,
    drivers_count INTEGER NOT NULL DEFAULT 0,
    best_lap_ms INTEGER,
    weather_log_at TEXT,
    ambient_temperature_c REAL,
    track_temperature_c REAL,
    weather_type TEXT,
    sky_coverage REAL,
    gloominess REAL,
    precipitation REAL,
    fog REAL,
    humidity REAL,
    pressure_psi REAL,
    wind_speed_m_s REAL,
    wind_gust REAL,
    wind_direction_deg REAL,
    initial_global_wetness REAL,
    is_dynamic_weather INTEGER,
    initial_grip_label TEXT,
    track_grip REAL,
    track_rubber REAL,
    track_marbles REAL,
    FOREIGN KEY(server_id) REFERENCES servers(id),
    FOREIGN KEY(source_id) REFERENCES import_sources(id)
);

CREATE TABLE IF NOT EXISTS drivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    steam_id TEXT UNIQUE,
    guid_key TEXT,
    display_name TEXT NOT NULL,
    normalized_name TEXT,
    nation TEXT,
    driver_category TEXT,
    first_seen_at TEXT,
    last_seen_at TEXT
);

CREATE TABLE IF NOT EXISTS session_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    driver_id INTEGER NOT NULL,
    driver_guid_key TEXT NOT NULL,
    car_key TEXT NOT NULL,
    car_name TEXT NOT NULL,
    race_number INTEGER,
    driver_category TEXT,
    position INTEGER,
    best_lap_ms INTEGER,
    potential_lap_ms INTEGER,
    avg_valid_lap_ms INTEGER,
    avg_all_lap_ms INTEGER,
    laps_total INTEGER NOT NULL DEFAULT 0,
    laps_valid INTEGER NOT NULL DEFAULT 0,
    gap_ms INTEGER,
    race_total_time_ms INTEGER,
    status TEXT,
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE,
    FOREIGN KEY(driver_id) REFERENCES drivers(id),
    UNIQUE(session_id, driver_guid_key, car_key)
);

CREATE TABLE IF NOT EXISTS laps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL,
    lap_number INTEGER NOT NULL,
    lap_time_ms INTEGER NOT NULL,
    is_valid INTEGER NOT NULL DEFAULT 0,
    invalid_reason TEXT,
    flags INTEGER,
    s1_ms INTEGER,
    s2_ms INTEGER,
    s3_ms INTEGER,
    FOREIGN KEY(entry_id) REFERENCES session_entries(id) ON DELETE CASCADE,
    UNIQUE(entry_id, lap_number)
);

CREATE TABLE IF NOT EXISTS record_windows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    track_name TEXT NOT NULL,
    track_layout TEXT,
    window_started_at TEXT NOT NULL,
    best_lap_ms INTEGER,
    driver_id INTEGER,
    driver_name TEXT,
    car_name TEXT,
    session_id INTEGER,
    lap_id INTEGER,
    updated_at TEXT,
    UNIQUE(source_id, track_name, track_layout, window_started_at),
    FOREIGN KEY(source_id) REFERENCES import_sources(id),
    FOREIGN KEY(driver_id) REFERENCES drivers(id),
    FOREIGN KEY(session_id) REFERENCES sessions(id),
    FOREIGN KEY(lap_id) REFERENCES laps(id)
);
CREATE TABLE IF NOT EXISTS record_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    track_name TEXT NOT NULL,
    track_layout TEXT,
    window_started_at TEXT NOT NULL,
    lap_ms INTEGER NOT NULL,
    old_lap_ms INTEGER,
    driver_id INTEGER,
    driver_name TEXT,
    car_name TEXT,
    session_id INTEGER,
    lap_id INTEGER,
    session_type TEXT,
    session_datetime TEXT,
    announced_at TEXT NOT NULL,
    discord_status TEXT,
    FOREIGN KEY(source_id) REFERENCES import_sources(id),
    FOREIGN KEY(driver_id) REFERENCES drivers(id),
    FOREIGN KEY(session_id) REFERENCES sessions(id),
    FOREIGN KEY(lap_id) REFERENCES laps(id)
);


CREATE TABLE IF NOT EXISTS notification_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_type TEXT NOT NULL,
    source_id INTEGER,
    session_id INTEGER,
    event_key TEXT,
    sent_at TEXT NOT NULL,
    discord_status TEXT,
    UNIQUE(notification_type, source_id, session_id, event_key),
    FOREIGN KEY(source_id) REFERENCES import_sources(id),
    FOREIGN KEY(session_id) REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS license_track_levels (
    sim TEXT NOT NULL, track TEXT NOT NULL, layout TEXT NOT NULL, levels TEXT NOT NULL,
    PRIMARY KEY(sim,track,layout)
);
CREATE TABLE IF NOT EXISTS license_changes (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, steam_id TEXT NOT NULL,
    driver_name TEXT NOT NULL, action TEXT NOT NULL, license_name TEXT, license_rank INTEGER,
    reason TEXT, operator TEXT, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS license_changes_driver ON license_changes(source_id,steam_id,id);

CREATE TABLE IF NOT EXISTS prequal_events (
    id INTEGER PRIMARY KEY, sim TEXT NOT NULL, settings TEXT NOT NULL, enabled INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS prequal_reports (
    event_id INTEGER NOT NULL REFERENCES prequal_events(id), day TEXT NOT NULL,
    created TEXT NOT NULL, snapshot TEXT NOT NULL, status TEXT NOT NULL, final INTEGER NOT NULL,
    PRIMARY KEY(event_id,day)
);

CREATE TABLE IF NOT EXISTS license_achievements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER,
    steam_id TEXT NOT NULL,
    driver_id INTEGER,
    driver_name TEXT NOT NULL,
    license_name TEXT NOT NULL,
    license_rank INTEGER NOT NULL,
    best_time_ms INTEGER NOT NULL,
    session_id INTEGER,
    achieved_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    discord_status TEXT,
    UNIQUE(source_id, steam_id),
    FOREIGN KEY(source_id) REFERENCES import_sources(id),
    FOREIGN KEY(driver_id) REFERENCES drivers(id),
    FOREIGN KEY(session_id) REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS community_delivery (
    sim TEXT PRIMARY KEY, slot TEXT NOT NULL, status TEXT NOT NULL,
    pages TEXT NOT NULL, page INTEGER NOT NULL DEFAULT 0, retry_at TEXT, last_sent TEXT
);

CREATE TABLE IF NOT EXISTS record_weekly_recaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    records_count INTEGER NOT NULL DEFAULT 0,
    discord_status TEXT,
    FOREIGN KEY(source_id) REFERENCES import_sources(id)
);
"""
