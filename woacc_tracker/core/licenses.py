from __future__ import annotations

import json
import getpass
import sqlite3
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Optional

from .database import Database
from .discord_notifications import post_license_notification
from .translations import DEFAULT_LANGUAGE


def web_licenses_allowed(db, sim):
    row = db.one("SELECT value FROM app_meta WHERE key=?", ("web_licenses_"+sim,))
    return row is None or row[0] != "0"


def set_web_licenses_allowed(db, sim, allowed):
    if sim not in ("acc","evo"):
        raise ValueError("Simulatore non valido")
    db.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES(?,?)",
               ("web_licenses_"+sim, "1" if allowed else "0"))


def reset_sim_licenses(db: Database, sim: str) -> Path:
    if sim not in ("acc","evo"):
        raise ValueError("Simulatore non valido")
    folder = Path(db.path).parent / "backups"
    folder.mkdir(exist_ok=True)
    backup = folder / f"prima-reset-licenze-{sim}-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    with db.connect() as writer:
        # Reserve writes while a second connection snapshots the committed database.
        writer.execute("BEGIN IMMEDIATE")
        backup.touch(exist_ok=False)
        with db.connect() as reader:
            target = sqlite3.connect(backup)
            try:
                reader.backup(target)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("Verifica del backup non riuscita")
            finally:
                target.close()
        scope = "source_id IN (SELECT id FROM import_sources WHERE sim=?)"
        # The delete trigger archives achievements, so clear the archive last.
        for table in ("license_achievements","license_changes","license_archive"):
            writer.execute(f"DELETE FROM {table} WHERE {scope}",(sim,))
        writer.execute(f"DELETE FROM notification_history WHERE notification_type='license' AND {scope}",(sim,))
    return backup


def steam_key(value):
    value = str(value or "").strip()
    if value[:1].upper() == "S":
        value = value[1:]
    return value if value.isascii() and value.isdigit() and int(value) else ""


def change_license(db, source, steam, name, action, level="", reason=""):
    key = steam_key(steam)
    if not key or not name.strip() or action not in ("assign", "revoke", "reset", "restore"):
        raise ValueError("Nome / Steam ID")
    row = db.one("""SELECT license_levels_json,sim FROM import_sources WHERE id=? AND
                  (license_enabled=1 OR id IN (SELECT source_id FROM license_achievements)
                   OR id IN (SELECT source_id FROM license_changes))""", (source,))
    if not row:
        raise ValueError("Licenze non attive")
    rank = license_choices(db,source).get(level) if action=="assign" else None
    if action=="assign" and not rank:
        raise ValueError("Licenza non configurata")
    with db.transaction():
        db.execute("""INSERT INTO license_changes(source_id,steam_id,driver_name,action,license_name,
                    license_rank,reason,operator,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                   (source,key,name.strip(),action,level if rank else None,rank,reason,getpass.getuser(),
                    datetime.now().isoformat(timespec="seconds")))
        if action == "reset":
            db.execute("DELETE FROM license_achievements WHERE id IN (SELECT id FROM license_evidence WHERE sim=? AND steam_key=?)",
                       (row["sim"],key))


def parse_license_levels(value: str | None) -> List[Dict[str, Any]]:
    try:
        raw = json.loads(value or "[]")
    except Exception:
        raw = []
    levels = []
    for item in raw:
        name = str(item.get("name") or "").strip()
        try:
            time_ms = int(item.get("time_ms") or 0)
        except Exception:
            time_ms = 0
        if name and time_ms > 0:
            levels.append({"name": name, "time_ms": time_ms})
    # slowest threshold first, fastest/hardest last; rank increases with difficulty
    levels.sort(key=lambda x: x["time_ms"], reverse=True)
    return levels[:3]


def license_choices(db,source):
    row = db.one("SELECT sim,license_levels_json FROM import_sources WHERE id=?",(source,))
    choices = {}
    for raw in [row[1],*(r[0] for r in db.query("SELECT levels FROM license_track_levels WHERE sim=?",(row[0],)))]:
        for rank,item in enumerate(parse_license_levels(raw),1):
            name = item["name"]
            choices[name] = max(rank,choices.get(name,0),2 if name.casefold()=="pro" else 1)
    return choices


def best_license_for_time(lap_ms: int, levels: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    best = None
    for idx, lvl in enumerate(levels, start=1):
        if lap_ms <= int(lvl["time_ms"]):
            best = {"name": lvl["name"], "time_ms": int(lvl["time_ms"]), "rank": idx}
    return best


def process_license_notifications(db: Database, source_id: int, session_id: int, src: Dict[str, Any], lang: str = DEFAULT_LANGUAGE, log=print) -> None:
    if not src or not int(src.get("license_enabled") or 0):
        return
    webhook = (src.get("license_webhook_url") or "").strip()
    session = db.one("""SELECT s.sim,s.server_id,p.levels FROM sessions s JOIN servers t ON s.server_id=t.id
                      LEFT JOIN license_track_levels p ON p.sim=s.sim AND p.track=t.track_name
                      AND p.layout=coalesce(t.track_layout,'') WHERE s.id=? AND s.source_id=?""", (session_id,source_id))
    if not session:
        return
    levels = parse_license_levels(session["levels"] or src.get("license_levels_json"))
    if not levels:
        return
    sim = session["sim"]
    rows = db.query(
        """SELECT se.id AS entry_id,
                  se.best_lap_ms,
                  d.id AS driver_id,
                  d.steam_id,
                  d.display_name
           FROM session_entries se
           JOIN drivers d ON d.id=se.driver_id
           WHERE se.session_id=?
             AND se.best_lap_ms IS NOT NULL
             AND se.best_lap_ms > 0
           ORDER BY se.best_lap_ms ASC""",
        (session_id,),
    )
    now = datetime.now().isoformat(timespec="seconds")

    for r in rows:
        steam_id = (r["steam_id"] or "").strip()
        if not steam_id:
            # SteamID resta interno, ma è necessario come chiave stabile.
            continue
        lap_ms = int(r["best_lap_ms"])
        key = steam_key(steam_id)
        if not key or db.one("SELECT 1 FROM license_controls WHERE sim=? AND steam_id=?", (sim,key)):
            continue
        lic = best_license_for_time(lap_ms, levels)
        if not lic:
            continue

        current = db.one("SELECT * FROM current_licenses WHERE sim=? AND steam_id=?", (sim,key))
        old_rank = current["license_rank"] if current else 0
        if lic["name"].casefold()=="pro":
            lic["rank"] = max(2,lic["rank"])
        if lic["rank"] < old_rank or (current and lic["rank"] == old_rank and
                                      lic["name"].casefold()!=current["license_name"].casefold()):
            continue
        old = db.one("""SELECT a.*,s.server_id FROM license_evidence a LEFT JOIN sessions s ON s.id=a.session_id
                        WHERE a.source_id=? AND a.steam_key=? ORDER BY grade DESC LIMIT 1""",(source_id,key))
        old_best = int(old["best_time_ms"]) if old and old["best_time_ms"] else None
        should_notify = int(lic["rank"]) > old_rank
        status = "not announced"

        if should_notify and webhook:
            ok, status = post_license_notification(webhook, r["display_name"], lic["name"], lap_ms, session_id, lang)
        elif should_notify:
            status = "missing webhook"

        if old:
            # Se migliora il tempo ma resta nella stessa licenza, aggiorna classifica senza rinotificare.
            if lic["rank"] > old["grade"] or old["server_id"] != session["server_id"] or old_best is None or lap_ms < old_best:
                db.execute(
                    """UPDATE license_achievements
                       SET driver_id=?, driver_name=?, license_name=?, license_rank=?, best_time_ms=?, session_id=?, updated_at=?, discord_status=?
                       WHERE id=?""",
                    (r["driver_id"], r["display_name"], lic["name"], int(lic["rank"]), lap_ms, session_id, now, status if should_notify else old["discord_status"], old["id"]),
                )
        else:
            db.execute(
                """INSERT INTO license_achievements(
                    source_id, steam_id, driver_id, driver_name, license_name, license_rank,
                    best_time_ms, session_id, achieved_at, updated_at, discord_status
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (source_id, steam_id, r["driver_id"], r["display_name"], lic["name"], int(lic["rank"]), lap_ms, session_id, now, now, status),
            )

        if should_notify:
            log(f"Licenza {lic['name']} per {r['display_name']} ({lap_ms} ms): {status}")
