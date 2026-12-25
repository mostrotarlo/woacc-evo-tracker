"""All-time community records. Delivery is tracked separately for each simulator."""
import json
from datetime import datetime, timedelta

from . import records_discord as discord
from .acc_parser import ACC_CARS
from .utils import ms_to_time

SIMS = ("evo", "acc")
GROUPS = ("none", "car")
RETRY = timedelta(minutes=5)

# Older imports kept the numeric model as "ACC car #60" instead of a name.
ACC_MODEL_CLASSES = {
    "GT4": (50, 51, 52, 53, 55, 56, 57, 58, 59, 60, 61),
    "GT2": (80, 82, 83, 84, 85, 86),
    "CUP": (9, 28), "ST": (18, 29), "CHL": (26,), "TCX": (27,),
}
ACC_LEGACY_NAMES = {f"ACC car #{i}": name for i, name in ACC_CARS.items()}


def settings(cfg, sim, now):
    saved = cfg.get("community_records", {}).get(sim)
    if saved:
        return dict(saved,group="none" if sim=="evo" or saved.get("group")=="none" else "car")
    # Keep the existing cadence and destination until the first explicit edit.
    stamp = cfg.get("weekly_recap_last_sent_at") or cfg.get("weekly_recap_started_at")
    anchor = datetime.fromisoformat(stamp) if stamp else now.replace(hour=21,minute=0)
    return dict(enabled=bool(cfg.get("weekly_recap_enabled")),
                webhook=cfg.get("weekly_recap_webhook_url") or "",
                weekday=anchor.weekday() if stamp else 6, time=anchor.strftime("%H:%M"),
                group="car" if sim=="acc" else "none", start=stamp or now.isoformat(timespec="seconds"))


def scheduled_slot(options, now):
    clock = datetime.strptime(options["time"],"%H:%M").time()
    slot = datetime.combine(now.date(),clock)
    slot -= timedelta(days=(now.weekday()-options["weekday"])%7)
    if slot>now:
        slot -= timedelta(days=7)
    return slot


def records(db, sim, group):
    if sim not in SIMS or group not in GROUPS:
        raise ValueError("Invalid simulator or category")
    car = "''"
    params = []
    if sim=="acc" and group=="car":
        car = """CASE WHEN upper(trim(coalesce(se.car_class,''))) NOT IN ('','ND','N/D','N.D.','N/A','-','—')
                      THEN upper(trim(se.car_class)) """
        for category, ids in ACC_MODEL_CLASSES.items():
            names = [name for i in ids for name in (ACC_CARS[i], f"ACC car #{i}")]
            car += f"WHEN se.car_name IN ({','.join('?' for _ in names)}) THEN ? "
            params.extend([*names, category])
        car += "ELSE 'GT3' END"
    rows = db.query(f"""
        WITH eligible AS (
            SELECT l.id AS lap_id, {car} AS car_group, srv.track_name, srv.track_layout,
                   l.lap_time_ms, sess.session_datetime, l.lap_number
            FROM laps l JOIN session_entries se ON se.id=l.entry_id
            JOIN sessions sess ON sess.id=se.session_id
            JOIN servers srv ON srv.id=sess.server_id
            WHERE sess.sim=? AND l.is_valid=1 AND l.lap_time_ms>0 AND trim(srv.track_name)<>''
        ), winners AS (
            SELECT lap_id, car_group, row_number() OVER (
                PARTITION BY track_name,coalesce(track_layout,''),car_group
                ORDER BY lap_time_ms,session_datetime DESC,lap_number,lap_id
            ) AS place FROM eligible
        )
        SELECT w.car_group AS category,srv.track_name,srv.track_layout,
               l.lap_time_ms AS lap_ms,d.display_name AS driver_name,se.car_name,sess.sim,
               sess.precipitation,sess.initial_global_wetness,sess.weather_type,sess.ambient_temperature_c,
               sess.track_grip,sess.initial_grip_label,sess.wind_speed_m_s
        FROM winners w JOIN laps l ON l.id=w.lap_id
        JOIN session_entries se ON se.id=l.entry_id JOIN drivers d ON d.id=se.driver_id
        JOIN sessions sess ON sess.id=se.session_id JOIN servers srv ON srv.id=sess.server_id
        WHERE w.place=1
        ORDER BY w.car_group,srv.track_name,srv.track_layout
    """,(*params,sim))
    result = [dict(r) for r in rows]
    if sim == "acc":
        for row in result:
            row["car_name"] = ACC_LEGACY_NAMES.get(row["car_name"], row["car_name"])
    return result


def messages(rows, community, lang, slot):
    if not rows:
        return []
    title = discord._tr(lang,"community_absolute","Community records")
    pages = []
    page = ""
    previous = None
    for row in rows:
        track = " / ".join(filter(None,[row["track_name"],row["track_layout"]]))
        block = (f'**{track[:180]}**\n{row["driver_name"][:120]} · **{ms_to_time(row["lap_ms"])}**'
                 f' · {(row["car_name"] or "-")[:140]}')
        conditions = discord._format_conditions(row,lang)
        if conditions:
            block += "\n"+conditions
        category = row["category"]
        heading = f'__**{category[:100]}**__\n' if category else ""
        if page and len(page)+len(heading)+len(block)>1900:
            pages.append(page.strip())
            page = ""
        if not page or previous!=category:
            page += heading
        page += block+"\n\n"
        previous = category
    pages.append(page.strip())
    return [{"username":"WOACC Tracker","allowed_mentions":{"parse":[]},
             "embeds":[{"title":title+" - "+rows[0]["sim"].upper(),"description":text,
                        "color":5814783,"footer":{"text":f"{community[:120]} | {slot:%Y-%m-%d} | {i}/{len(pages)}"}}]}
            for i,text in enumerate(pages,1)]


def delivery(db, sim):
    return db.one("SELECT * FROM community_delivery WHERE sim=?",(sim,))


def next_run(db, sim, options, now):
    slot = scheduled_slot(options,now)
    state = delivery(db,sim)
    if slot <= datetime.fromisoformat(options["start"]):
        return slot+timedelta(days=7)
    if state and state["slot"]==slot.isoformat():
        if state["status"] in ("sent","empty"):
            return slot+timedelta(days=7)
        if state["retry_at"]:
            return datetime.fromisoformat(state["retry_at"])
    return slot


def check(db,cfg,log,now=None):
    now = now or datetime.now()
    for sim in SIMS:
        try:
            options = settings(cfg,sim,now)
            if not options["enabled"] or not options["webhook"]:
                continue
            if next_run(db,sim,options,now)>now:
                continue
            slot = scheduled_slot(options,now)
            state = delivery(db,sim)
            if not state or state["slot"]!=slot.isoformat():
                rows = records(db,sim,options["group"])
                pages = messages(rows,cfg.get("community_name") or "WOACC Tracker",cfg.get("language") or "en",slot)
                db.execute("""INSERT INTO community_delivery(sim,slot,status,pages) VALUES(?,?,?,?)
                              ON CONFLICT(sim) DO UPDATE SET slot=excluded.slot,status=excluded.status,
                              pages=excluded.pages,page=0,retry_at=NULL
                              WHERE community_delivery.slot<excluded.slot""",
                           (sim,slot.isoformat(),"ready" if pages else "empty",json.dumps(pages)))
                state = delivery(db,sim)
            if state["slot"]!=slot.isoformat() or state["status"] in ("sent","empty"):
                continue
            # One page per pass. Claim it before posting so simultaneous scans cannot both send it.
            key = (sim,state["slot"],state["page"])
            claimed = db.execute("""UPDATE community_delivery SET status='sending',retry_at=?
                    WHERE sim=? AND slot=? AND page=? AND status NOT IN ('sent','empty')
                    AND (retry_at IS NULL OR retry_at<=?)""",
                    ((now+RETRY).isoformat(),*key,now.isoformat()))
            if not claimed.rowcount:
                continue
            pages = json.loads(state["pages"])
            try:
                ok,_ = discord._post_discord(options["webhook"],pages[state["page"]],cfg.get("language") or "en")
            except Exception:
                ok = False
            if not ok:
                db.execute("UPDATE community_delivery SET status='failed' WHERE sim=? AND slot=? AND page=?",key)
                log(f"Discord {sim.upper()}: invio record fallito, nuovo tentativo tra 5 minuti")
                continue
            done = state["page"]+1 == len(pages)
            db.execute("""UPDATE community_delivery SET page=page+1,status=?,retry_at=NULL,
                          last_sent=coalesce(?,last_sent),pages=CASE WHEN ? THEN '[]' ELSE pages END
                          WHERE sim=? AND slot=? AND page=?""",
                       ("sent" if done else "ready",now.isoformat(timespec="seconds") if done else None,done,*key))
            log(f"Discord {sim.upper()}: record community {state['page']+1}/{len(pages)}")
        except Exception as exc:
            log(f"Record community {sim.upper()}: {type(exc).__name__}")

