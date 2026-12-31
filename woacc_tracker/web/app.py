from functools import wraps
from datetime import datetime
from hashlib import sha256
from woacc_tracker.core.prequal import standings, web_categories, category_mode
import json
from typing import Any, Dict
from pathlib import Path
import ipaddress
import logging
from woacc_tracker.core.importer import Importer

from flask import Flask, abort, flash, g, jsonify, make_response, redirect, render_template, request, send_file, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from woacc_tracker.core.database import Database
from woacc_tracker.core.licenses import web_licenses_allowed
from woacc_tracker.core.security import verify_password
from woacc_tracker.core.utils import ms_to_time, format_gap, make_server_key
from woacc_tracker.core.translations import available_languages, load_vocabulary, pick_language
from woacc_tracker.core.config import save_config, DEFAULT_WOACC_API_KEY
from woacc_tracker.core.server_log import is_live_leaderboard_enabled, read_live_server_leaderboard, read_live_servers_status
from woacc_tracker.core.acc_live import read_acc_status, read_acc_leaderboard


def normalize_base_path(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if not value.startswith("/"):
        value = "/" + value
    return value.rstrip("/")


class _LivePollingLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return "/api/live/leaderboard/" not in msg and "/api/live/status" not in msg


def _silence_live_polling_logs() -> None:
    logger = logging.getLogger("werkzeug")
    if any(isinstance(item, _LivePollingLogFilter) for item in logger.filters):
        return
    logger.addFilter(_LivePollingLogFilter())


def create_app(db: Database, cfg: Dict[str, Any]) -> Flask:
    _silence_live_polling_logs()
    base_path = normalize_base_path(cfg.get("base_path", ""))

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
        static_url_path="/static"
    )

    app.secret_key = cfg.get("secret_key") or "woacc-tracker-dev-secret-change-me"
    app.config["SESSION_COOKIE_PATH"] = "/"
    app.config["WOACC_CFG"] = cfg
    app.config["WOACC_DB"] = db
    app.config["APPLICATION_ROOT"] = base_path or "/"

    def default_sim() -> str:
        selected = cfg.get("default_sim")
        return selected if selected in {"evo", "acc"} else "evo"

    def remember_sim(sim: str) -> None:
        session["active_sim"] = sim
        session["sim_default_at_selection"] = default_sim()

    def active_sim() -> str:
        mode = cfg.get("tracker_mode") or "evo"
        if mode in {"evo", "acc"}:
            return mode
        default = default_sim()
        if session.get("sim_default_at_selection") != default:
            remember_sim(default)
        selected = session.get("active_sim")
        return selected if selected in {"evo", "acc"} else default

    def show_licenses():
        sim = active_sim()
        if not web_licenses_allowed(db,sim):
            return False
        if any((src.get("sim") or "evo")==sim and src.get("enabled",True) and src.get("license_enabled")
               for src in cfg.get("sources") or []):
            return True
        return bool(db.one("SELECT 1 FROM current_licenses WHERE sim=? LIMIT 1",(sim,)))

    def live_status(include_details=False):
        sim = active_sim()
        if sim == "evo":
            scoped = dict(cfg, sources=[dict(source, enabled=False) if (source.get("sim") or "evo") != "evo" else source
                                        for source in cfg.get("sources") or []])
            return read_live_servers_status(scoped, include_details=include_details)
        items = []
        for index, source in enumerate(cfg.get("sources") or []):
            if source.get("sim") != "acc" or not source.get("enabled", True):
                continue
            item = read_acc_status(source, include_details=include_details)
            item["source_index"] = index
            item["live_leaderboard_enabled"] = is_live_leaderboard_enabled(source)
            if item["has_log"] or item["is_online"]:
                items.append(item)
        online = [item for item in items if item["is_online"]]
        return {"items": items, "online": online, "has_logs": bool(items),
                "active_count": len(online), "players_online": sum(item["players_online"] for item in online)}

    # WOACC Bridge API v13:
    # enabled by default, protected by the shared ACC_JSON_Monitor_Plus 2 key.
    # Users can opt out from the desktop app by disabling woacc_api_enabled.
    if "woacc_api_enabled" not in cfg:
        cfg["woacc_api_enabled"] = True
    cfg["woacc_api_key"] = (cfg.get("woacc_api_key") or DEFAULT_WOACC_API_KEY).strip()
    # Supporto reverse proxy e sottopercorso Caddy, es. /tracker.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    @app.template_filter("lap_time")
    def _lap_time(ms):
        return ms_to_time(ms)

    @app.template_filter("gap")
    def _gap(ms):
        return format_gap(ms)

    @app.context_processor
    def inject_theme_and_i18n():
        lang = pick_language(request, cfg)
        vocab = load_vocabulary(lang)
        live_servers = getattr(g, "live_servers", None)
        if live_servers is None:
            live_servers = live_status()

        def t(key: str, default: str | None = None) -> str:
            return str(vocab.get(key, default if default is not None else key))

        def track_label(row: Any) -> str:
            def get(key: str):
                try:
                    return row[key]
                except Exception:
                    return getattr(row, key, None)

            name = str(get("track_name") or t("unknown_track", "Unknown track")).strip()
            layout = str(get("track_layout") or "").strip()
            return f"{name} / {layout}" if layout else name

        def conditions_label(row: Any) -> str:
            def get(key: str):
                try:
                    return row[key]
                except Exception:
                    return getattr(row, key, None)

            has_data = bool(get("weather_log_at") or get("weather_type") or get("ambient_temperature_c") is not None)
            if not has_data:
                return ""

            parts = []
            precipitation = get("precipitation")
            wetness = get("initial_global_wetness")
            weather_type = str(get("weather_type") or "").strip().upper()
            try:
                is_rain = precipitation is not None and float(precipitation) > 0
            except (TypeError, ValueError):
                is_rain = False
            try:
                is_wet = weather_type in {"RAIN", "WET", "WETTRACK"} or is_rain or (wetness is not None and float(wetness) > 0)
            except (TypeError, ValueError):
                is_wet = weather_type in {"RAIN", "WET", "WETTRACK"} or is_rain
            parts.append(t("condition_wet", "Bagnato") if is_wet else t("condition_dry", "Asciutto"))
            if is_rain:
                try:
                    parts.append(f"RAIN {float(precipitation):.2f}")
                except (TypeError, ValueError):
                    parts.append("RAIN")

            temp = get("ambient_temperature_c")
            if temp is not None:
                try:
                    parts.append(f"{t('air_temp', 'Air')} {float(temp):.1f} °C")
                except (TypeError, ValueError):
                    pass
            track_temp = get("track_temperature_c")
            if track_temp is not None:
                try:
                    parts.append(f"{t('track_temp', 'Track')} {float(track_temp):.1f} °C")
                except (TypeError, ValueError):
                    pass

            grip = get("track_grip")
            if grip is not None:
                try:
                    parts.append(f"G {float(grip):.2f}")
                except (TypeError, ValueError):
                    pass
            elif get("initial_grip_label"):
                parts.append(str(get("initial_grip_label")))

            wind = get("wind_speed_m_s")
            if wind is not None:
                try:
                    parts.append(f"WIND {float(wind):.1f}")
                except (TypeError, ValueError):
                    pass

            return " | ".join(parts)

        script_root = (request.script_root or "").rstrip("/")
        host = (request.host or "").split(":", 1)[0].lower()
        # In locale diretto (127.0.0.1:PORT) non forziamo cfg.base_path,
        # altrimenti il cambio lingua genera /tracker/set-language e va in 404.
        if host in {"localhost", "127.0.0.1", "::1"} or host.startswith("127."):
            public_base_path = script_root
        else:
            public_base_path = script_root or base_path

        return {
            "theme": cfg.get("theme", {}),
            "lang": lang,
            "languages": available_languages(),
            "t": t,
            "track_label": track_label,
            "conditions_label": conditions_label,
            "base_path": public_base_path,
            "live_servers": live_servers,
            "active_sim": active_sim(),
            "show_licenses": show_licenses(),
            "has_prequal": bool(db.one("SELECT 1 FROM prequal_events WHERE enabled=1 AND sim=? LIMIT 1",(active_sim(),))),
        }

    @app.route("/select-sim/<sim>")
    def select_sim(sim: str):
        if sim not in {"evo", "acc"} or cfg.get("tracker_mode") not in {"both", sim}:
            abort(404)
        remember_sim(sim)
        return redirect(url_for("home"))

    def _safe_local_redirect_target(target: str | None) -> str:
        """Redirect solo verso URL locali e compatibili con il sottopercorso Caddy."""
        target = (target or "").strip()
        script_root = (request.script_root or "").rstrip("/")
        host = (request.host or "").split(":", 1)[0].lower()
        if host in {"localhost", "127.0.0.1", "::1"} or host.startswith("127."):
            public_base_path = script_root
        else:
            public_base_path = script_root or base_path

        if not target or target.startswith("//") or "://" in target:
            return f"{public_base_path}/" if public_base_path else url_for("home")

        if not target.startswith("/"):
            target = "/" + target

        # Se l'app gira sotto /tracker ma il next arriva come /leaderboard o /,
        # lo riportiamo dentro il prefisso pubblico invece di finire sulla root WOACC.
        if public_base_path and not (target == public_base_path or target.startswith(public_base_path + "/")):
            target = public_base_path + target

        return target

    @app.route("/set-language/<lang_code>")
    def set_language(lang_code: str):

        lang_code = (lang_code or "").strip().lower()

        if lang_code not in available_languages():
            abort(404)

        next_url = _safe_local_redirect_target(
            request.args.get("next")
        )

        resp = make_response(
            redirect(next_url)
        )

        # SOLO preferenza browser utente
        resp.set_cookie(
            "woacc_lang",
            lang_code,
            max_age=60*60*24*365,
            samesite="Lax"
        )

        return resp

    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if cfg.get("password_enabled") and not session.get("logged_in"):
                target = request.full_path if request.query_string else request.path
                return redirect(url_for("login", next=request.script_root + target))
            return fn(*args, **kwargs)
        return wrapper

    def _condition_clause(alias: str, value: str) -> str:
        has_conditions = (
            f"(COALESCE({alias}.weather_log_at,'')<>'' "
            f"OR {alias}.ambient_temperature_c IS NOT NULL "
            f"OR COALESCE({alias}.weather_type,'')<>'')"
        )
        wet = f"(COALESCE({alias}.precipitation,0)>0 OR COALESCE({alias}.initial_global_wetness,0)>0)"
        if value == "dry":
            return f"{has_conditions} AND NOT {wet}"
        if value == "wet":
            return f"{has_conditions} AND {wet}"
        return ""

    def local_only_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            remote = (request.remote_addr or "").split(",", 1)[0].strip()
            host = (request.host or "").split(":", 1)[0].strip().lower()
            allowed_hosts = {"localhost", "127.0.0.1", "::1"}
            allowed = host in allowed_hosts or host.startswith("127.") or remote in allowed_hosts or remote.startswith("127.")
            if not allowed:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not cfg.get("password_enabled"):
            session["logged_in"] = True
            return redirect(url_for("home"))
        if request.method == "POST":
            password = request.form.get("password", "")
            if verify_password(password, cfg.get("password_hash", "")):
                session["logged_in"] = True
                return redirect(request.args.get("next") or url_for("home"))
            flash(load_vocabulary(pick_language(request, cfg)).get("wrong_password", "Password errata"))
        return render_template("login.html", cfg=cfg)

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login" if cfg.get("password_enabled") else "home"))

    @app.route("/")
    @login_required
    def home():
        sim = active_sim()
        status = live_status(include_details=True)
        g.live_servers = status
        online_servers = [
            (("acc::" if sim == "acc" else "") + make_server_key(
                item.get("server_name") or item.get("source_name") or "",
                item.get("track_name") or "",
                (item.get("track_layout") or "") if sim == "evo" else "",
            ), item)
            for item in status.get("online", [])
        ]
        online_keys = sorted({key for key, _ in online_servers})
        priority = ("CASE WHEN s.server_key IN (" + ",".join("?" for _ in online_keys) + ") THEN 1 ELSE 0 END"
                    if online_keys else "0")
        stats = db.one(
            """SELECT
                (SELECT COUNT(*) FROM servers WHERE sim=?) AS servers,
                (SELECT COUNT(*) FROM sessions WHERE sim=?) AS sessions,
                (SELECT COUNT(DISTINCT track_name || '::' || COALESCE(track_layout,'')) FROM servers WHERE sim=?) AS tracks,
                (SELECT MAX(session_datetime) FROM sessions WHERE sim=?) AS last_session
            """, (sim, sim, sim, sim)
        )
        archived = db.query(
            f"""SELECT s.*, {priority} AS is_online,
                      COUNT(se.id) AS entries_count, COUNT(DISTINCT se.driver_id) AS drivers_count, COUNT(sess.id) AS sessions_count
               FROM servers s
               LEFT JOIN sessions sess ON sess.server_id=s.id
               LEFT JOIN session_entries se ON se.session_id=sess.id
               WHERE s.sim=?
               GROUP BY s.id
               ORDER BY is_online DESC, s.last_session_at DESC, s.id DESC
               LIMIT ?""", (*online_keys, sim, max(8, len(online_keys)))
        )
        online_archive = {row["server_key"]: dict(row) for row in archived if row["is_online"]}
        servers = [
            online_archive.get(key) or dict(item, id=None, server_name=item.get("server_name") or item.get("source_name"),
                                            sessions_count=0, last_session_at="")
            for key, item in online_servers
        ]
        servers.sort(key=lambda row: (row["last_session_at"] or "", row["id"] or 0), reverse=True)
        offline = [row for row in archived if not row["is_online"]]
        servers.extend(offline[:max(0, 8 - len(servers))])
        sessions = db.query(
            """SELECT sess.*, srv.server_name, srv.track_name, srv.track_layout
               FROM sessions sess JOIN servers srv ON srv.id=sess.server_id
               WHERE sess.sim=? ORDER BY sess.session_datetime DESC LIMIT 12""", (sim,)
        )
        return render_template("home.html", cfg=cfg, stats=stats, servers=servers, sessions=sessions)

    @app.route("/servers")
    @login_required
    def servers():
        q = (request.args.get("q") or "").strip().lower()
        sort = request.args.get("sort") or "last"
        direction = request.args.get("dir") or "desc"
        order_map = {"name": "s.server_name", "track": "s.track_name, COALESCE(s.track_layout,'')", "first": "s.first_session_at", "last": "s.last_session_at", "sessions": "sessions_count"}
        order = order_map.get(sort, "s.last_session_at")
        direction_sql = "ASC" if direction == "asc" else "DESC"
        params = []
        where = ""
        where = "WHERE s.sim=?"
        params.append(active_sim())
        if q:
            where += " AND (lower(s.server_name) LIKE ? OR lower(s.track_name) LIKE ? OR lower(COALESCE(s.track_layout,'')) LIKE ?)"
            params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
        rows = db.query(
            f"""SELECT s.*, COUNT(sess.id) AS sessions_count
                FROM servers s
                LEFT JOIN sessions sess ON sess.server_id=s.id
                {where}
                GROUP BY s.id
                ORDER BY {order} {direction_sql}""",
            tuple(params),
        )
        status_page = live_status(include_details=True)
        g.live_servers = status_page
        return render_template("servers.html", cfg=cfg, servers=rows, live_status=status_page, q=q, sort=sort, direction=direction)

    @app.route("/server/<int:server_id>")
    @login_required
    def server_detail(server_id: int):
        server = db.one("SELECT * FROM servers WHERE id=?", (server_id,))
        if not server or (cfg.get("tracker_mode") or "evo") not in {"both", server["sim"]}:
            return "Server non trovato", 404
        if server["sim"] != active_sim():
            remember_sim(server["sim"])
        if request.args.get("tab") != "leaderboard":
            sessions = db.query(
                "SELECT * FROM sessions WHERE server_id=? ORDER BY session_datetime DESC", (server_id,)
            )
            return render_template("server_detail.html", cfg=cfg, server=server, tab="sessions", sessions=sessions)

        group = (server["sim"], server["server_name"])
        tracks = db.query(
            """SELECT id, track_name, track_layout FROM servers
               WHERE sim=? AND server_name=?
               ORDER BY track_name COLLATE NOCASE, track_layout COLLATE NOCASE, id""",
            group,
        )
        requested_track = request.args.get("track", type=int)
        track_id = requested_track if any(row["id"] == requested_track for row in tracks) else server_id
        cars = db.query(
            """SELECT DISTINCT se.car_name FROM session_entries se
               JOIN sessions sess ON sess.id=se.session_id
               JOIN servers srv ON srv.id=sess.server_id
               WHERE srv.sim=? AND srv.server_name=? AND se.best_lap_ms IS NOT NULL AND se.car_name<>''
               ORDER BY se.car_name COLLATE NOCASE""",
            group,
        )
        car = request.args.get("car", "")
        if car and not any(row["car_name"] == car for row in cars):
            car = ""
        car_classes = db.query(
            """SELECT DISTINCT se.car_class FROM session_entries se
               JOIN sessions sess ON sess.id=se.session_id
               JOIN servers srv ON srv.id=sess.server_id
               WHERE srv.sim=? AND srv.server_name=? AND se.best_lap_ms IS NOT NULL AND se.car_class<>''
               ORDER BY se.car_class COLLATE NOCASE""",
            group,
        )
        selected_class = request.args.get("car_class", "")
        if selected_class and not any(row["car_class"] == selected_class for row in car_classes):
            selected_class = ""
        bests = db.query(
            """WITH filtered AS (
                   SELECT
                       se.driver_id,
                       d.display_name,
                       COALESCE(se.driver_category, d.driver_category, '') AS driver_category,
                       se.car_name,
                       se.car_class,
                       se.best_lap_ms,
                       se.laps_total,
                       se.laps_valid,
                       sess.id AS session_id,
                       sess.session_type,
                       sess.session_datetime,
                       sess.weather_log_at,
                       sess.ambient_temperature_c,
                       sess.weather_type,
                       sess.precipitation,
                       sess.wind_speed_m_s,
                       sess.initial_global_wetness,
                       sess.initial_grip_label,
                       sess.track_grip,
                       ROW_NUMBER() OVER (
                           PARTITION BY se.driver_id, se.car_name
                           ORDER BY se.best_lap_ms ASC, sess.session_datetime DESC
                       ) AS rn
                   FROM session_entries se
                   JOIN drivers d ON d.id=se.driver_id
                   JOIN sessions sess ON sess.id=se.session_id
                   WHERE sess.server_id=? AND se.best_lap_ms IS NOT NULL
                         AND (?='' OR se.car_name=?) AND (?='' OR se.car_class=?)
               ), totals AS (
                   SELECT
                       driver_id,
                       car_name,
                       SUM(laps_total) AS laps_total,
                       SUM(laps_valid) AS laps_valid
                   FROM filtered
                   GROUP BY driver_id, car_name
               )
               SELECT
                   filtered.display_name,
                   filtered.driver_category,
                   filtered.car_name,
                   filtered.car_class,
                   filtered.best_lap_ms,
                   totals.laps_total,
                   totals.laps_valid,
                   filtered.session_id,
                   filtered.session_type,
                   filtered.session_datetime,
                   filtered.weather_log_at,
                   filtered.ambient_temperature_c,
                   filtered.weather_type,
                   filtered.precipitation,
                   filtered.wind_speed_m_s,
                   filtered.initial_global_wetness,
                   filtered.initial_grip_label,
                   filtered.track_grip
               FROM filtered
               JOIN totals ON totals.driver_id=filtered.driver_id AND totals.car_name=filtered.car_name
               WHERE filtered.rn=1
               ORDER BY filtered.best_lap_ms ASC""",
            (track_id, car, car, selected_class, selected_class),
        )

        return render_template(
            "server_detail.html",
            cfg=cfg,
            server=server,
            tab="leaderboard",
            bests=bests,
            tracks=tracks,
            track_id=track_id,
            cars=cars,
            car=car,
            car_classes=car_classes,
            selected_class=selected_class,
        )

    @app.route("/live/leaderboard/<int:source_index>")
    @login_required
    def live_leaderboard(source_index: int):
        sources = cfg.get("sources") or []
        if source_index < 0 or source_index >= len(sources):
            abort(404)
        src = sources[source_index]
        if not src.get("enabled", True):
            abort(404)
        if not is_live_leaderboard_enabled(src):
            abort(404)
        data = read_acc_leaderboard(src) if src.get("sim") == "acc" else read_live_server_leaderboard(src)
        return render_template("live_leaderboard.html", cfg=cfg, source=src, source_index=source_index, data=data)

    @app.route("/api/live/leaderboard/<int:source_index>")
    @login_required
    def api_live_leaderboard(source_index: int):
        sources = cfg.get("sources") or []
        if source_index < 0 or source_index >= len(sources):
            abort(404)
        src = sources[source_index]
        if not src.get("enabled", True) or not is_live_leaderboard_enabled(src):
            abort(404)
        return jsonify(read_acc_leaderboard(src) if src.get("sim") == "acc" else read_live_server_leaderboard(src))

    @app.route("/api/live/status")
    @login_required
    def api_live_status():
        status = live_status()
        return jsonify({
            "has_logs": status.get("has_logs", False),
            "active_count": status.get("active_count", 0),
            "players_online": status.get("players_online", 0),
        })
    
    @app.route("/sessions")
    @login_required
    def sessions_page():
        q = (request.args.get("q") or "").strip().lower()
        stype = request.args.get("type") or ""
        condition = (request.args.get("condition") or "").strip().lower()
        params = []
        clauses = ["sess.sim=?"]
        params.append(active_sim())
        if q:
            clauses.append("(lower(srv.server_name) LIKE ? OR lower(srv.track_name) LIKE ? OR lower(COALESCE(srv.track_layout,'')) LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
        if stype:
            clauses.append("sess.session_type=?")
            params.append(stype)
        condition_sql = _condition_clause("sess", condition)
        if condition_sql:
            clauses.append(condition_sql)
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        rows = db.query(
            f"""SELECT sess.*, srv.server_name, srv.track_name, srv.track_layout
                FROM sessions sess JOIN servers srv ON srv.id=sess.server_id
                {where}
                ORDER BY sess.session_datetime DESC""",
            tuple(params),
        )
        types = db.query("SELECT DISTINCT session_type FROM sessions WHERE sim=? ORDER BY session_type", (active_sim(),))
        return render_template("sessions.html", cfg=cfg, sessions=rows, q=q, stype=stype, condition=condition, types=types)

    @app.route("/session/<int:session_id>")
    @login_required
    def session_detail(session_id: int):
        # A reimport can assign the old numeric ID to a different result.
        ref = request.args.get("ref")
        if ref is not None:
            match = db.one("SELECT id FROM sessions WHERE file_hash=?", (ref,))
            if not ref or not match:
                return "Sessione non trovata", 404
            session_id = match["id"]
        sess = db.one(
            """SELECT sess.*, srv.server_name, srv.track_name, srv.track_layout
               FROM sessions sess JOIN servers srv ON srv.id=sess.server_id WHERE sess.id=?""",
            (session_id,),
        )
        mode = cfg.get("tracker_mode") or "evo"
        if not sess or sess["sim"] not in {"evo", "acc"} or mode not in {"both", sess["sim"]}:
            return "Sessione non trovata", 404
        if mode == "both" and active_sim() != sess["sim"]:
            remember_sim(sess["sim"])
        if request.args.get("tab") == "leaderboard":
            return redirect(url_for("server_detail", server_id=sess["server_id"], tab="leaderboard"))
        entries = db.query(
            """SELECT se.*, d.display_name, d.steam_id, d.nation, COALESCE(se.driver_category, d.driver_category, '') AS driver_category
               FROM session_entries se JOIN drivers d ON d.id=se.driver_id
               WHERE se.session_id=?
               ORDER BY se.position IS NULL, se.position ASC, se.best_lap_ms IS NULL, se.best_lap_ms ASC""",
            (session_id,),
        )
        laps_by_entry = {}
        for e in entries:
            laps_by_entry[e["id"]] = db.query("SELECT * FROM laps WHERE entry_id=? ORDER BY lap_number ASC", (e["id"],))
        return render_template("session_detail.html", cfg=cfg, sess=sess, entries=entries, laps_by_entry=laps_by_entry)

    @app.route("/leaderboard")
    @login_required
    def leaderboard():
        """Classifica aggregata filtrando le sessioni per nome server e pista.

        Uso tipico:
        - server_q=season IV
        - track=COTA
        Il risultato prende il miglior giro valido di ogni pilota/auto nelle sessioni filtrate.
        """
        server_q = (request.args.get("server_q") or "").strip()
        track_value = (request.args.get("track") or "").strip()
        track = ""
        track_layout = ""
        if track_value:
            parts = track_value.split("||", 1)
            track = parts[0].strip()
            track_layout = parts[1].strip() if len(parts) > 1 else ""
        stype = (request.args.get("type") or "").strip()
        condition = (request.args.get("condition") or "").strip().lower()

        track_clauses = ["srv.sim=?"]
        track_params = [active_sim()]
        if server_q:
            track_clauses.append("lower(srv.server_name) LIKE ?")
            track_params.append(f"%{server_q.lower()}%")
        track_where = "WHERE " + " AND ".join(track_clauses) if track_clauses else ""
        tracks = db.query(
            f"""SELECT srv.track_name, COALESCE(srv.track_layout, '') AS track_layout, COUNT(sess.id) AS sessions_count
                FROM servers srv
                JOIN sessions sess ON sess.server_id=srv.id
                {track_where}
                GROUP BY srv.track_name, COALESCE(srv.track_layout, '')
                ORDER BY srv.track_name ASC, COALESCE(srv.track_layout, '') ASC""",
            tuple(track_params),
        )

        clauses = ["se.best_lap_ms IS NOT NULL", "srv.sim=?"]
        params = [active_sim()]
        if server_q:
            clauses.append("lower(srv.server_name) LIKE ?")
            params.append(f"%{server_q.lower()}%")
        if track:
            clauses.append("srv.track_name = ?")
            params.append(track)
            clauses.append("COALESCE(srv.track_layout, '') = ?")
            params.append(track_layout)
        if stype:
            clauses.append("sess.session_type = ?")
            params.append(stype)
        condition_sql = _condition_clause("sess", condition)
        if condition_sql:
            clauses.append(condition_sql)
        where = "WHERE " + " AND ".join(clauses)

        rows = db.query(
            f"""WITH filtered AS (
                    SELECT
                        se.*,
                        d.display_name,
                        d.nation,
                        COALESCE(se.driver_category, d.driver_category, '') AS driver_category,
                        sess.id AS session_id,
                        sess.session_type,
                        sess.session_datetime,
                        sess.weather_log_at,
                        sess.ambient_temperature_c,
                        sess.weather_type,
                        sess.precipitation,
                        sess.initial_global_wetness,
                        sess.initial_grip_label,
                        sess.track_grip,
                        sess.wind_speed_m_s,
                        srv.server_name,
                        srv.track_name,
                        COALESCE(srv.track_layout, '') AS track_layout
                    FROM session_entries se
                    JOIN drivers d ON d.id=se.driver_id
                    JOIN sessions sess ON sess.id=se.session_id
                    JOIN servers srv ON srv.id=sess.server_id
                    {where}
                ), totals AS (
                    SELECT
                        driver_id,
                        car_name,
                        SUM(laps_total) AS laps_total,
                        SUM(laps_valid) AS laps_valid,
                        COUNT(DISTINCT session_id) AS sessions_count
                    FROM filtered
                    GROUP BY driver_id, car_name
                ), best_rows AS (
                    SELECT
                        filtered.*,
                        ROW_NUMBER() OVER (
                            PARTITION BY filtered.driver_id, filtered.car_name
                            ORDER BY filtered.best_lap_ms ASC, filtered.session_datetime DESC
                        ) AS rn
                    FROM filtered
                )
                SELECT
                    best_rows.display_name,
                    best_rows.nation,
                    best_rows.driver_category,
                    best_rows.car_name,
                    best_rows.best_lap_ms,
                    totals.laps_total,
                    totals.laps_valid,
                    totals.sessions_count,
                    best_rows.session_id,
                    best_rows.session_type,
                    best_rows.session_datetime,
                    best_rows.weather_log_at,
                    best_rows.ambient_temperature_c,
                    best_rows.weather_type,
                    best_rows.precipitation,
                    best_rows.initial_global_wetness,
                    best_rows.initial_grip_label,
                    best_rows.track_grip,
                    best_rows.wind_speed_m_s,
                    best_rows.server_name,
                    best_rows.track_name,
                    best_rows.track_layout
                FROM best_rows
                JOIN totals ON totals.driver_id=best_rows.driver_id AND totals.car_name=best_rows.car_name
                WHERE best_rows.rn=1
                ORDER BY best_rows.best_lap_ms ASC, best_rows.display_name ASC""",
            tuple(params),
        )
        types = db.query("SELECT DISTINCT session_type FROM sessions WHERE sim=? ORDER BY session_type", (active_sim(),))
        return render_template(
            "leaderboard.html",
            cfg=cfg,
            rows=rows,
            tracks=tracks,
            types=types,
            server_q=server_q,
            track=track_value,
            stype=stype,
            condition=condition,
        )

    @app.route("/records")
    @login_required
    def records():
        sim = active_sim()
        selected_track = (request.args.get("track") or "").strip()
        selected_layout = (request.args.get("layout") or "").strip()
        selected_car = (request.args.get("car") or "").strip()
        selected_condition = (request.args.get("condition") or "").strip().lower()

        tracks = db.query(
            """
            SELECT
                srv.track_name,
                COALESCE(srv.track_layout, '') AS track_layout,
                COUNT(DISTINCT sess.id) AS sessions_count,
                COUNT(DISTINCT se.driver_id) AS drivers_count,
                COUNT(DISTINCT se.car_name) AS cars_count,
                MIN(l.lap_time_ms) AS best_lap_ms
            FROM servers srv
            JOIN sessions sess ON sess.server_id = srv.id
            JOIN session_entries se ON se.session_id = sess.id
            JOIN laps l ON l.entry_id = se.id
            WHERE l.is_valid = 1 AND srv.sim = ?
              AND srv.track_name IS NOT NULL
              AND srv.track_name <> ''
            GROUP BY srv.track_name, COALESCE(srv.track_layout, '')
            ORDER BY srv.track_name ASC, COALESCE(srv.track_layout, '') ASC
            """, (sim,)
        )

        cars = []
        rows = []
        current_track = None

        if selected_track:
            current_track = db.one(
                """
                SELECT
                    srv.track_name,
                    COALESCE(srv.track_layout, '') AS track_layout,
                    COUNT(DISTINCT sess.id) AS sessions_count,
                    COUNT(DISTINCT se.driver_id) AS drivers_count,
                    COUNT(DISTINCT se.car_name) AS cars_count,
                    MIN(l.lap_time_ms) AS best_lap_ms
                FROM servers srv
                JOIN sessions sess ON sess.server_id = srv.id
                JOIN session_entries se ON se.session_id = sess.id
                JOIN laps l ON l.entry_id = se.id
                WHERE l.is_valid = 1 AND srv.sim = ?
                  AND srv.track_name = ?
                  AND COALESCE(srv.track_layout, '') = ?
                GROUP BY srv.track_name, COALESCE(srv.track_layout, '')
                """,
                (sim, selected_track, selected_layout),
            )

            cars = db.query(
                """
                SELECT se.car_name, COUNT(DISTINCT se.driver_id) AS drivers_count, MIN(l.lap_time_ms) AS best_lap_ms
                FROM servers srv
                JOIN sessions sess ON sess.server_id = srv.id
                JOIN session_entries se ON se.session_id = sess.id
                JOIN laps l ON l.entry_id = se.id
                WHERE l.is_valid = 1 AND srv.sim = ?
                  AND srv.track_name = ?
                  AND COALESCE(srv.track_layout, '') = ?
                  AND se.car_name IS NOT NULL
                  AND se.car_name <> ''
                GROUP BY se.car_name
                ORDER BY se.car_name ASC
                """,
                (sim, selected_track, selected_layout),
            )

            params = [sim, selected_track, selected_layout]
            car_filter = ""
            if selected_car:
                car_filter = "AND se.car_name = ?"
                params.append(selected_car)
            condition_filter = _condition_clause("sess", selected_condition)
            if condition_filter:
                condition_filter = f"AND {condition_filter}"

            rows = db.query(
                f"""
                WITH ranked AS (
                    SELECT
                        d.id AS driver_id,
                        d.display_name,
                        d.nation,
                        d.driver_category,
                        se.car_name,
                        l.lap_time_ms AS best_lap_ms,
                        l.lap_number,
                        sess.id AS session_id,
                        sess.session_type,
                        sess.session_datetime,
                        sess.weather_log_at,
                        sess.ambient_temperature_c,
                        sess.weather_type,
                        sess.sky_coverage,
                        sess.gloominess,
                        sess.precipitation,
                        sess.fog,
                        sess.humidity,
                        sess.pressure_psi,
                        sess.wind_speed_m_s,
                        sess.wind_gust,
                        sess.wind_direction_deg,
                        sess.initial_global_wetness,
                        sess.is_dynamic_weather,
                        sess.initial_grip_label,
                        sess.track_grip,
                        sess.track_rubber,
                        sess.track_marbles,
                        srv.server_name,
                        srv.track_name,
                        COALESCE(srv.track_layout, '') AS track_layout,
                        ROW_NUMBER() OVER (
                            PARTITION BY d.id, se.car_name
                            ORDER BY l.lap_time_ms ASC, sess.session_datetime DESC, l.lap_number ASC
                        ) AS rn
                    FROM servers srv
                    JOIN sessions sess ON sess.server_id = srv.id
                    JOIN session_entries se ON se.session_id = sess.id
                    JOIN drivers d ON d.id = se.driver_id
                    JOIN laps l ON l.entry_id = se.id
                    WHERE l.is_valid = 1 AND srv.sim = ?
                      AND srv.track_name = ?
                      AND COALESCE(srv.track_layout, '') = ?
                      {car_filter}
                      {condition_filter}
                )
                SELECT *
                FROM ranked
                WHERE rn = 1
                ORDER BY best_lap_ms ASC, display_name ASC, car_name ASC
                """,
                tuple(params),
            )

        return render_template(
            "records.html",
            cfg=cfg,
            tracks=tracks,
            cars=cars,
            rows=rows,
            selected_track=selected_track,
            selected_layout=selected_layout,
            selected_car=selected_car,
            selected_condition=selected_condition,
            current_track=current_track,
        )



    @app.route("/licenses")
    @login_required
    def licenses_page():
        if not show_licenses():
            abort(404)
        q = (request.args.get("q") or "").strip().lower()
        mode = (request.args.get("mode") or "ranking").strip().lower()
        clauses = ["src.sim=?"]
        params = [active_sim()]
        if q:
            clauses.append("lower(driver_name) LIKE ?")
            params.append(f"%{q}%")
        where = "WHERE " + " AND ".join(clauses) if clauses else ""

        ranking = db.query(
            f"""SELECT la.*, sess.session_type, sess.session_datetime, srv.track_name, srv.track_layout, srv.server_name
                FROM current_licenses la JOIN import_sources src ON src.id=la.source_id
                LEFT JOIN sessions sess ON sess.id=la.session_id
                LEFT JOIN servers srv ON srv.id=sess.server_id
                {where}
                ORDER BY la.license_rank DESC, la.best_time_ms ASC, la.driver_name ASC""",
            tuple(params),
        )
        latest = db.query(
            f"""SELECT la.*, sess.session_type, sess.session_datetime, srv.track_name, srv.track_layout, srv.server_name
                FROM current_licenses la JOIN import_sources src ON src.id=la.source_id
                LEFT JOIN sessions sess ON sess.id=la.session_id
                LEFT JOIN servers srv ON srv.id=sess.server_id
                {where}
                ORDER BY la.updated_at DESC
                LIMIT 100""",
            tuple(params),
        )
        return render_template("licenses.html", cfg=cfg, q=q, mode=mode, ranking=ranking, latest=latest), 200, {"Cache-Control":"no-store"}

    def public_events(sim):
        return {r["id"]:json.loads(r["settings"]) for r in db.query(
            "SELECT id,settings FROM prequal_events WHERE sim=? AND enabled=1 ORDER BY id DESC",(sim,))}

    def event_version(events,event_id,now):
        event = events[event_id]
        latest = db.one("SELECT max(created),max(final) FROM prequal_reports WHERE event_id=?",(event_id,))
        version = [events,tuple(latest),now>=event["start"],now>=event["end"]]
        if not latest[1]:
            version.append(db.one("SELECT max(id) FROM sessions")[0])
            if event.get("license"):
                version.append(tuple(db.one("""SELECT (SELECT max(id) FROM license_changes),
                         (SELECT max(id) FROM license_achievements),(SELECT count(*) FROM license_archive)""")))
        return sha256(json.dumps(version).encode()).hexdigest()

    @app.route("/api/prequal/status")
    @login_required
    def prequal_status():
        sim = active_sim()
        event_id = request.args.get("event",type=int)
        if not event_id:
            visible = db.one("SELECT 1 FROM prequal_events WHERE sim=? AND enabled=1 LIMIT 1",(sim,))
            return jsonify(visible=bool(visible),licenses=show_licenses())
        events = public_events(sim)
        now = datetime.now().isoformat(timespec="seconds")
        return jsonify(visible=bool(events),licenses=show_licenses(),
                       version=event_version(events,event_id,now) if event_id in events else None)

    @app.route("/prequal", defaults={"event_id": None})
    @app.route("/prequal/<int:event_id>")
    @login_required
    def prequal(event_id):
        if event_id is not None:
            event = db.one("SELECT sim FROM prequal_events WHERE enabled=1 AND id=?", (event_id,))
            if not event or cfg.get("tracker_mode","evo") not in ("both",event[0]):
                abort(404)
            remember_sim(event[0])
        sim = active_sim()
        events = public_events(sim)
        now = datetime.now().isoformat(timespec="seconds")
        if not events:
            abort(404)
        if event_id is None:
            event_id = next((i for i,e in events.items() if e["start"]<=now<e["end"]),next(iter(events)))
        if event_id not in events:
            abort(404)
        e = events[event_id]
        version = event_version(events,event_id,now)
        final = db.one("SELECT snapshot FROM prequal_reports WHERE event_id=? AND final=1",(event_id,))
        state = "final" if final else "scheduled" if now<e["start"] else "provisional"
        report = json.loads(final[0]) if final else standings(db,e) if state=="provisional" else None
        categories = report.get("web_categories") if report else None
        if categories is None:
            categories = web_categories(db,e,report["rows"] if report else [])
        category = request.args.get("category")
        if category not in categories:
            category = categories[0] if categories else None
        if report and category_mode(e)!="none":
            report["rows"] = [r for r in report["rows"] if r["category"]==category]
        links = []
        if not final:
            paths = {str(Path(path).resolve()).casefold():name for sid,path,name in db.query(
                     "SELECT id,path,name FROM import_sources WHERE sim=?",(sim,)) if sid in e["sources"]}
            for idx,src in enumerate(cfg.get("sources",[])):
                if (src.get("sim","evo")!=sim or not src.get("enabled",True)
                        or not is_live_leaderboard_enabled(src) or not src.get("path")):
                    continue
                path = str(Path(src["path"]).resolve()).casefold()
                if path in paths:
                    links.append((idx,src.get("name") or paths[path]))
        return render_template("prequal.html",cfg=cfg,events={i:v["name"] for i,v in events.items()},
                               event_id=event_id,report=report,state=state,version=version,links=links,
                               categories=categories,category=category,
                               start=e["start"].replace("T"," "),end=e["end"].replace("T"," "))

    @app.route("/logs")
    @login_required
    @local_only_required
    def logs():
        rows = db.query("SELECT * FROM import_files ORDER BY imported_at DESC LIMIT 300")
        return render_template("logs.html", cfg=cfg, rows=rows)

    @app.route("/logs/retry/<int:file_id>", methods=["POST"])
    @login_required
    @local_only_required
    def retry_import_file(file_id: int):
        row = db.one("SELECT * FROM import_files WHERE id=?", (file_id,))
        if not row:
            flash("File log non trovato")
            return redirect(url_for("logs"))

        file_path = Path(row["file_path"])
        source_id = row["source_id"]

        if not file_path.exists():
            flash(f"File non trovato: {file_path}")
            return redirect(url_for("logs"))

        # Rimuove il vecchio record del log per forzare la rilettura.
        # L'importer normalmente salta i file già presenti tramite file_hash.
        db.execute("DELETE FROM import_files WHERE id=?", (file_id,))

        importer = Importer(db, log=print)
        result = importer.import_file(file_path, source_id)

        if result == "imported":
            flash("Rilettura forzata completata: importato correttamente")
        elif result == "skipped":
            flash("Rilettura forzata completata: file saltato. Controlla il motivo nei log.")
        elif result == "error":
            flash("Rilettura forzata completata: ERRORE. Apri i log per vedere il dettaglio completo.")
        else:
            flash(f"Rilettura forzata completata: {result}")

        return redirect(url_for("logs"))


    @app.route("/woacc-community")
    @login_required
    def woacc_community():
        def _is_local_host(hostname: str) -> bool:
            h = (hostname or "").strip().lower()
            if h in {"localhost", "127.0.0.1", "::1"}:
                return True
            try:
                ip = ipaddress.ip_address(h)
                return bool(ip.is_loopback or ip.is_private or ip.is_link_local)
            except Exception:
                return False

        def _request_is_local() -> bool:
            # Con ProxyFix attivo, request.remote_addr usa X-Forwarded-For se arriva da Caddy.
            # Da remoto quindi risulta l'IP reale del client; in locale resta 127.0.0.1/LAN.
            remote = (request.remote_addr or "").split(",", 1)[0].strip()
            host = (request.host or "").split(":", 1)[0].strip()
            return _is_local_host(remote) or _is_local_host(host)

        woacc_main_url = (cfg.get("woacc_main_url") or "https://woacc.zapto.org/").strip()
        if not _request_is_local():
            return redirect(woacc_main_url)

        def _normalize_public_tracker_url(value: str) -> str:
            value = (value or "").strip().rstrip("/")
            if not value:
                return ""
            if not value.startswith(("http://", "https://")):
                value = "http://" + value if ":" in value.split("/", 1)[0] else "https://" + value
            bp = normalize_base_path(cfg.get("base_path", ""))
            if bp and not value.rstrip("/").endswith(bp):
                value += bp
            return value.rstrip("/")

        script_root = (request.script_root or "").rstrip("/")
        public_base_path = script_root or base_path

        configured_public_url = _normalize_public_tracker_url(cfg.get("public_url", ""))
        request_host = (request.host or "").split(":", 1)[0]

        if configured_public_url:
            tracker_url = configured_public_url
            tracker_url_source = "configured"
        elif not _is_local_host(request_host):
            tracker_url = (request.url_root.rstrip("/") + (public_base_path or "")).rstrip("/")
            tracker_url_source = "detected"
        else:
            tracker_url = ""
            tracker_url_source = "missing"

        base_message = (cfg.get("woacc_request_message") or "").strip() or "Ciao Fabio, vorrei collegare il mio WOACC Tracker EVO al WOACC globale. Indirizzo tracker da aggiungere:"
        request_message = base_message
        if tracker_url:
            request_message = f"{base_message} {tracker_url}".strip()

        return render_template(
            "woacc_community.html",
            cfg=cfg,
            tracker_url=tracker_url,
            tracker_url_source=tracker_url_source,
            woacc_url=woacc_main_url,
            discord_url=(cfg.get("woacc_discord_url") or "https://discord.com/channels/@me").strip(),
            discord_contact=(cfg.get("woacc_discord_contact") or "Fabio / WOACC").strip(),
            request_message=request_message,
        )



    # ============================================================
    # WOACC BRIDGE API
    # ============================================================
    # Questi endpoint rendono il Tracker una "costola" di WOACC:
    # - il Tracker continua a monitorare/importare i JSON originali
    # - WOACC può interrogare l'indice e scaricare i JSON completi
    # - WOACC poi li elabora con il suo parser centrale

    def woacc_api_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not cfg.get("woacc_api_enabled", True):
                return jsonify({"ok": False, "error": "WOACC API disabled"}), 403

            api_key = (cfg.get("woacc_api_key") or DEFAULT_WOACC_API_KEY).strip()
            provided = (
                request.headers.get("X-WOACC-API-Key")
                or request.args.get("api_key")
                or ""
            ).strip()

            if provided != api_key:
                return jsonify({"ok": False, "error": "Unauthorized"}), 401

            return fn(*args, **kwargs)
        return wrapper

    def api_url_for(endpoint: str, **values) -> str:
        """
        Restituisce SEMPRE URL relativo pulito (senza duplicare /tracker).
        Il monitor si occupa di aggiungere il base_url.
        """
        return url_for(endpoint, **values)

    @app.route("/api/woacc/ping")
    @woacc_api_required
    def woacc_api_ping():
        return jsonify({
            "ok": True,
            "service": "WOACC Tracker",
            "community_name": cfg.get("community_name", "WOACC Tracker"),
            "base_path": base_path,
            "api_version": 1,
            "supported_sims": ["evo", "acc"],
        })

    @app.route("/api/woacc/sessions")
    @woacc_api_required
    def woacc_api_sessions():
        """
        Indice dei JSON originali disponibili.

        Query utili lato WOACC:
        - ?status=imported      default: solo JSON importati correttamente dal Tracker
        - ?status=all           include anche skipped/error
        - ?after=ISO_DATE       filtra per data importazione
        - ?limit=500            limite risultati, max 5000
        - ?sim=evo|acc|all      default evo per i client esistenti
        """
        status = (request.args.get("status") or "imported").strip().lower()
        sim = (request.args.get("sim") or "evo").strip().lower()
        if sim not in {"evo", "acc", "all"}:
            return jsonify({"ok": False, "error": "Invalid sim filter"}), 400
        after = (request.args.get("after") or "").strip()
        try:
            limit = int(request.args.get("limit") or 1000)
        except ValueError:
            limit = 1000
        limit = max(1, min(limit, 5000))

        clauses = []
        params = []
        if sim != "all":
            clauses.append("COALESCE(src.sim, 'evo')=?")
            params.append(sim)

        if status != "all":
            clauses.append("f.status=?")
            params.append(status)

        if after:
            clauses.append("f.imported_at > ?")
            params.append(after)

        where = "WHERE " + " AND ".join(clauses) if clauses else ""

        rows = db.query(
            f"""SELECT
                    f.id AS import_file_id,
                    f.file_hash,
                    f.file_path,
                    f.status,
                    f.reason,
                    f.imported_at,
                    f.session_id,
                    src.id AS source_id,
                    src.name AS source_name,
                    COALESCE(src.sim, 'evo') AS sim,
                    sess.session_name,
                    sess.session_type,
                    sess.session_datetime,
                    sess.is_completed,
                    sess.laps_total,
                    sess.drivers_count,
                    sess.weather_log_at,
                    sess.ambient_temperature_c,
                    sess.track_temperature_c,
                    sess.weather_type,
                    sess.sky_coverage,
                    sess.gloominess,
                    sess.precipitation,
                    sess.fog,
                    sess.humidity,
                    sess.pressure_psi,
                    sess.wind_speed_m_s,
                    sess.wind_gust,
                    sess.wind_direction_deg,
                    sess.initial_global_wetness,
                    sess.is_dynamic_weather,
                    sess.initial_grip_label,
                    sess.track_grip,
                    sess.track_rubber,
                    sess.track_marbles,
                    srv.server_name,
                    srv.track_name,
                    srv.track_layout
                FROM import_files f
                LEFT JOIN import_sources src ON src.id=f.source_id
                LEFT JOIN sessions sess ON sess.id=f.session_id
                LEFT JOIN servers srv ON srv.id=sess.server_id
                {where}
                ORDER BY f.imported_at DESC
                LIMIT ?""",
            tuple(params + [limit]),
        )

        items = []
        for r in rows:
            session_id = r["session_id"]
            file_hash = r["file_hash"]
            download_url = None
            if session_id:
                download_url = api_url_for("woacc_api_original_json", session_id=int(session_id))

            items.append({
                "import_file_id": r["import_file_id"],
                "session_id": session_id,
                "file_hash": file_hash,
                "status": r["status"],
                "reason": r["reason"],
                "imported_at": r["imported_at"],
                "source_id": r["source_id"],
                "source_name": r["source_name"],
                "sim": r["sim"],
                "server_name": r["server_name"],
                "track_name": r["track_name"],
                "track_layout": r["track_layout"],
                "session_name": r["session_name"],
                "session_type": r["session_type"],
                "session_datetime": r["session_datetime"],
                "is_completed": bool(r["is_completed"]) if r["is_completed"] is not None else None,
                "laps_total": r["laps_total"],
                "drivers_count": r["drivers_count"],
                "conditions": {
                    "weather_log_at": r["weather_log_at"],
                    "ambient_temperature_c": r["ambient_temperature_c"],
                    "track_temperature_c": r["track_temperature_c"],
                    "weather_type": r["weather_type"],
                    "sky_coverage": r["sky_coverage"],
                    "gloominess": r["gloominess"],
                    "precipitation": r["precipitation"],
                    "fog": r["fog"],
                    "humidity": r["humidity"],
                    "pressure_psi": r["pressure_psi"],
                    "wind_speed_m_s": r["wind_speed_m_s"],
                    "wind_gust": r["wind_gust"],
                    "wind_direction_deg": r["wind_direction_deg"],
                    "initial_global_wetness": r["initial_global_wetness"],
                    "is_dynamic_weather": bool(r["is_dynamic_weather"]) if r["is_dynamic_weather"] is not None else None,
                    "initial_grip_label": r["initial_grip_label"],
                    "track_grip": r["track_grip"],
                    "track_rubber": r["track_rubber"],
                    "track_marbles": r["track_marbles"],
                },
                "download_url": download_url,
            })

        return jsonify({
            "ok": True,
            "api_version": 1,
            "sim": sim,
            "count": len(items),
            "items": items,
        })

    @app.route("/api/woacc/session/<int:session_id>/original.json")
    @woacc_api_required
    def woacc_api_original_json(session_id: int):
        row = db.one(
            """SELECT sess.id, sess.file_hash, sess.file_path
               FROM sessions sess
               WHERE sess.id=?""",
            (session_id,),
        )
        if not row:
            abort(404, description="Sessione non trovata")

        path = Path(row["file_path"])
        if not path.exists() or not path.is_file():
            abort(404, description="File JSON originale non trovato sul Tracker")

        # Evita di servire file non JSON se il DB fosse stato alterato manualmente.
        if path.suffix.lower() != ".json":
            abort(403, description="Tipo file non consentito")

        return send_file(
            path,
            mimetype="application/json",
            as_attachment=False,
            download_name=f"woacc_session_{session_id}_{row['file_hash'][:12]}.json",
            max_age=0,
        )

    return app
