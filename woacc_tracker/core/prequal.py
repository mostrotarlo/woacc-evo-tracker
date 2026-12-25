import json
import re
from datetime import datetime

from .discord_notifications import _tracker_url
from .licenses import steam_key
from .records_discord import _post_discord
from .utils import ms_to_time


def category_mode(event):
    # Events created before the explicit mode selector.
    return event.get("category_mode") or ("license" if event.get("license") else
                                          "manual" if event.get("groups") else "none")


def category_name(value):
    value = value.strip()
    return value.upper() if value.casefold() in ("am", "pro") else value


def web_categories(db,event,rows=()):
    mode = category_mode(event)
    if mode == "none":
        return []
    selected = event.get("web_categories",{}).get(mode)
    if selected:
        names = selected
    elif mode == "manual":
        names = [*event.get("categories",[]),*event["groups"]]
    else:
        from .licenses import parse_license_levels
        names = []
        for raw, in db.query("""SELECT license_levels_json FROM import_sources WHERE sim=? AND license_enabled=1
                               UNION ALL SELECT levels FROM license_track_levels WHERE sim=?""",
                             (event["sim"],event["sim"])):
            names.extend(item["name"] for item in parse_license_levels(raw))
        names.extend(r["category"] for r in rows)
    return list(dict.fromkeys(category_name(n) for n in names if n and n!="Open"))


def validate(db, event):
    e = dict(event)
    if not e["name"] or not e["sources"]:
        raise ValueError("Evento / server")
    for field in ("start", "end"):
        dt = datetime.fromisoformat(e[field])
        if dt.tzinfo:
            raise ValueError("Ora locale")
        e[field] = dt.isoformat(timespec="seconds")
    datetime.strptime(e["time"], "%H:%M")
    if e["start"] >= e["end"] or e["count"] < 1 or (e["limit"] is not None and e["count"] > e["limit"]):
        raise ValueError("Periodo / numero giri")
    if e["quota"] not in ("valid", "total") or e["sim"] not in ("acc", "evo"):
        raise ValueError("Modalità")
    for sid in e["sources"]:
        if not db.one("SELECT 1 FROM import_sources WHERE id=? AND sim=?", (sid,e["sim"])):
            raise ValueError("Server incompatibile")
    e["category_mode"] = category_mode(e)
    if e["category_mode"] not in ("none","manual","license"):
        raise ValueError("Modalità categorie")
    e["license"] = e["category_mode"] == "license"
    if e["hook"] and not re.fullmatch(r"https://discord\.com/api/webhooks/\d+/[\w.-]+", e["hook"]):
        raise ValueError("Webhook Discord")
    seen = set()
    for category, members in e["groups"].items():
        if not category.strip():
            raise ValueError("Categoria")
        for steam, name in members.items():
            key = steam_key(steam)
            if not key or key in seen or not name.strip():
                raise ValueError("Steam ID / nome: "+steam)
            seen.add(key)
    return e


def hide_event(db,event_id):
    row = db.one("SELECT settings FROM prequal_events WHERE id=? AND enabled=1",(event_id,))
    if not row:
        return
    final = db.one("SELECT 1 FROM prequal_reports WHERE event_id=? AND final=1",(event_id,))
    snapshot = None if final else json.dumps(standings(db,json.loads(row[0])))
    with db.transaction():
        if not db.execute("UPDATE prequal_events SET enabled=0 WHERE id=? AND enabled=1 AND settings=?",
                          (event_id,row[0])).rowcount:
            raise ValueError("Evento modificato. Ricarica.")
        if snapshot and not db.one("SELECT 1 FROM prequal_reports WHERE event_id=? AND final=1",(event_id,)):
            stamp = datetime.now().isoformat()
            db.execute("INSERT INTO prequal_reports VALUES(?,?,?,?,?,0)",
                       (event_id,"archive-"+stamp,stamp,snapshot,"archive"))


def save_event(db, event, enabled, event_id=None):
    e = validate(db,event)
    args = (e["sim"],json.dumps(e),int(enabled))
    if event_id is None:
        return db.execute("INSERT INTO prequal_events(sim,settings,enabled) VALUES(?,?,?)",args).lastrowid
    if not db.execute("""UPDATE prequal_events SET sim=?,settings=?,enabled=? WHERE id=?
                      AND (sim=? OR NOT EXISTS (SELECT 1 FROM prequal_reports WHERE event_id=?))""",
                      (*args,event_id,e["sim"],event_id)).rowcount:
        raise ValueError("Sim")
    return event_id


def standings(db,e):
    mode = category_mode(e)
    groups = {steam_key(k): (category_name(cat),n.strip())
              for cat, members in e["groups"].items() for k,n in members.items()}
    licenses = {}
    if mode == "license":
        for r in db.query("SELECT * FROM current_licenses WHERE sim=?",(e["sim"],)):
            label = r["license_name"]
            licenses[steam_key(r["steam_id"])] = category_name(label)
    marks = ",".join("?" for _ in e["sources"])
    laps = db.query(f"""SELECT d.display_name,d.steam_id,l.is_valid,l.lap_time_ms,s.id,s.session_datetime,
        t.track_name,coalesce(t.track_layout,''),a.id,l.lap_number
        FROM sessions s JOIN servers t ON s.server_id=t.id JOIN session_entries a ON a.session_id=s.id
        JOIN drivers d ON d.id=a.driver_id JOIN laps l ON l.entry_id=a.id
        WHERE s.sim=? AND s.source_id IN ({marks}) AND s.session_datetime BETWEEN ? AND ?
        ORDER BY s.session_datetime,s.id,l.lap_number,l.id""",
        (e["sim"],*e["sources"],e["start"],e["end"]))
    drivers = {}
    review = set()
    for name, steam, valid, ms, session, stamp, track, layout, entry, lap in laps:
        # Preserve the explicit filter on older events until they are edited.
        if e.get("track") and (track.casefold(),layout.casefold()) != (e["track"].casefold(),e["layout"].casefold()):
            continue
        key = steam_key(steam)
        if not key:
            review.add(name)
            continue
        if mode == "none":
            category = "Open"
        elif mode == "license":
            category = licenses.get(key) or "Senza licenza"
        elif key in groups:
            category,name = groups[key]
        else:
            category = "Non assegnati"
        driver = drivers.setdefault((track,layout,key),dict(name=name,category=category,
                                    track=track,layout=layout,used=0,times=[]))
        if driver.get("stamp") == stamp and driver["session"] != session:
            review.add(name)
        driver.update(stamp=stamp,session=session,entry=entry)
        if e["limit"] is not None and driver["used"] >= e["limit"]:
            continue
        if valid and ms > 0:
            driver["times"].append((ms,session,entry,lap))
        elif e["quota"] == "valid":
            continue
        driver["used"] += 1
    rows = []
    for driver in drivers.values():
        selected = sorted(driver.pop("times"),key=lambda item:item[0])[:e["count"]]
        times = [item[0] for item in selected]
        driver["origins"] = [dict(session=s,entry=a,lap=n) for _,s,a,n in selected]
        driver.pop("stamp")
        if selected:
            driver.update(driver["origins"][0])
        score = sum(times) if len(times)==e["count"] else None
        rows.append(dict(driver,score=score,parts=times))
    rows.sort(key=lambda r:(r["track"],r["layout"],r["category"],r["score"] or float("inf"),r["name"]))
    previous = None
    for row in rows:
        section = (row["track"],row["layout"],row["category"])
        if previous != section:
            previous, pos, last = section, 0, None
        pos += 1
        if row["score"] != last:
            last, rank = row["score"], pos
        row["rank"] = rank if row["score"] else None
    return dict(name=e["name"],limit=e["limit"],web_categories=web_categories(db,e,rows),
                count=e["count"],quota=e["quota"],rows=rows,review=sorted(review))


def publish_due(db,mode,log,now=None):
    now = now or datetime.now()
    stamp = now.isoformat(timespec="seconds")
    for event_id,sim,raw in db.query("SELECT id,sim,settings FROM prequal_events WHERE enabled=1"):
        if mode not in ("both",sim):
            continue
        try:
            e = json.loads(raw)
            final = stamp >= e["end"]
            day = "final" if final else stamp[:10]
            if stamp < e["start"] or (not final and stamp[11:16] < e["time"].zfill(5)):
                continue
            if db.one("SELECT 1 FROM prequal_reports WHERE event_id=? AND day IN (?, 'final')",(event_id,day)):
                continue
            report = standings(db,e)
            status = "pending" if e["hook"] else "web"
            if not db.execute("""INSERT OR IGNORE INTO prequal_reports
                SELECT id,?,?,?,?,? FROM prequal_events WHERE id=? AND enabled=1 AND settings=?""",
                (day,stamp,json.dumps(report),status,int(final),event_id,raw)).rowcount:
                continue
            if not e["hook"]:
                continue
            url = _tracker_url()
            lines = []
            previous = None
            for r in report["rows"]:
                if r["rank"]:
                    section = (r["track"], r["layout"])
                    if previous != section:
                        lines.append("**"+" / ".join(filter(None,section))+"**")
                        previous = section
                    line = f'{r["category"]} | {r["rank"]}. {r["name"]} | {ms_to_time(r["score"])}'
                    if sum(map(len,lines))+len(lines)+len(line)>3700:
                        lines.append("...")
                        break
                    lines.append(line)
            embed = dict(title=f'{sim.upper()} | {e["name"][:200]} | {day}',description="\n".join(lines) or "-")
            if url:
                embed["url"] = url+f"/prequal/{event_id}"
            ok,_ = _post_discord(e["hook"],{"embeds":[embed],"allowed_mentions":{"parse":[]}})
            db.execute("UPDATE prequal_reports SET status=? WHERE event_id=? AND day=?",
                       ("sent" if ok else "error",event_id,day))
            if not ok:
                log(f"Discord: errore prequalifica #{event_id}")
        except Exception as exc:
            log(f"Prequalifica #{event_id}: {type(exc).__name__}")

