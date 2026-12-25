import re
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from tkinter import ttk, messagebox

from .core.community_records import GROUPS, SIMS, delivery, next_run, records, settings
from .core.utils import ms_to_time


def open_panel(app):
    tr = app._t
    win = tk.Toplevel(app.root)
    win.title(tr("community_manage","Community records"))
    win.transient(app.root)
    win.grab_set()
    win.columnconfigure(0,weight=1)
    win.rowconfigure(1,weight=1)
    days = tr("community_days","Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday").split("|")
    modes = tr("community_modes","Overall|Car class").split("|")
    ttk.Label(win,text=tr("community_absolute","Community records")+"  ·  "+
              (app.cfg.get("community_name") or "WOACC Tracker"),font=("Segoe UI",12,"bold")).grid(
                  row=0,column=0,sticky="w",padx=15,pady=10)
    tabs = ttk.Notebook(win)
    tabs.grid(row=1,column=0,sticky="nsew",padx=12)
    readers = {}

    def panel(sim):
        frame = ttk.Frame(tabs,padding=14)
        frame.columnconfigure(1,weight=1)
        tabs.add(frame,text="  "+sim.upper()+"  ")
        original = settings(app.cfg,sim,datetime.now())
        enabled = tk.BooleanVar(win,value=original["enabled"])
        ttk.Checkbutton(frame,text=tr("community_enable","Weekly publication")+" · "+sim.upper(),
                        variable=enabled).grid(row=0,columnspan=2,sticky="w",pady=6)
        for i,label in enumerate(("Discord webhook",tr("community_day","Day"),tr("community_clock","Local time"),
                                  tr("community_group","Split by")),1):
            ttk.Label(frame,text=label).grid(row=i,column=0,padx=(0,12),pady=6,sticky="w")
        hook = ttk.Entry(frame,width=57,show="*")
        hook.insert(0,original["webhook"])
        hook.grid(row=1,column=1,sticky="ew")
        day = ttk.Combobox(frame,values=days,state="readonly",width=28)
        day.current(original["weekday"])
        day.grid(row=2,column=1,sticky="w")
        clock = ttk.Entry(frame,width=9)
        clock.insert(0,original["time"])
        clock.grid(row=3,column=1,sticky="w")
        group = ttk.Combobox(frame,values=modes if sim=="acc" else modes[:1],
                             state="readonly" if sim=="acc" else "disabled",width=28)
        group.current(GROUPS.index(original["group"]))
        group.grid(row=4,column=1,sticky="w")
        ttk.Label(frame,text=tr("community_help_"+sim,"All servers, all valid laps."),wraplength=550,
                  foreground="#465969").grid(row=5,columnspan=2,sticky="w",pady=8)
        status = ttk.Label(frame)
        status.grid(row=6,columnspan=2,sticky="w")

        def read():
            raw = hook.get().strip()
            if (raw or enabled.get()) and not re.fullmatch(r"https://discord\.com/api/webhooks/\d+/[\w.-]+",raw):
                raise ValueError(sim.upper()+": "+tr("discord_invalid_webhook","Invalid webhook"))
            try:
                time = datetime.strptime(clock.get().strip(),"%H:%M").strftime("%H:%M")
            except ValueError:
                raise ValueError(sim.upper()+": "+tr("community_clock","Local time")+" (HH:MM)") from None
            options = dict(enabled=enabled.get(),webhook=raw,weekday=day.current(),time=time,
                           group=GROUPS[group.current()],start=original["start"])
            if any(original[k]!=options[k] for k in ("enabled","weekday","time")):
                options["start"] = datetime.now().isoformat(timespec="seconds")
            return options

        def update(*_):
            state = delivery(app.db,sim)
            last = state["last_sent"] if state else app.cfg.get("weekly_recap_last_sent_at")
            try:
                opt = read()
                when = next_run(app.db,sim,opt,datetime.now()) if opt["enabled"] else None
                upcoming = when.strftime("%Y-%m-%d %H:%M") if when else "-"
            except ValueError:
                upcoming = "-"
            text = tr("community_times","Last: {last} | Next: {next}").format(
                last=(last or "-").replace("T"," "),next=upcoming)
            if state and state["status"]=="failed" and enabled.get():
                text += "\n"+tr("community_failed","Failed. Retry after 5 minutes.")
            status.configure(text=text)

        def preview():
            selected = GROUPS[group.current()]
            preview_button.state(["disabled"])
            pool = ThreadPoolExecutor(max_workers=1)
            task = pool.submit(records,app.db,sim,selected)
            def finish():
                if not task.done():
                    win.after(100,finish)
                    return
                pool.shutdown(wait=False)
                preview_button.state(["!disabled"])
                try:
                    rows = task.result()
                except Exception as exc:
                    messagebox.showerror("WOACC",str(exc),parent=win)
                    return
                view = tk.Toplevel(win)
                view.transient(win)
                view.title(f"{sim.upper()} · {modes[GROUPS.index(selected)]} ({len(rows)})")
                cols = ["track","category","driver","time","car"]
                grid = ttk.Treeview(view,columns=cols,show="headings",height=16)
                if selected=="none":
                    grid.configure(displaycolumns=["track","driver","time","car"])
                for col,width in zip(cols,[220,125,170,90,200]):
                    grid.heading(col,text=tr(col,col.title()))
                    grid.column(col,width=width)
                bar = ttk.Scrollbar(view,command=grid.yview)
                grid.configure(yscrollcommand=bar.set)
                bar.pack(side="right",fill="y")
                grid.pack(expand=True,fill="both")
                for row in rows:
                    grid.insert("","end",values=(" / ".join(filter(None,[row["track_name"],row["track_layout"]])),
                                row["category"] or "-",row["driver_name"],ms_to_time(row["lap_ms"]),row["car_name"]))
                view.grab_set()
                view.protocol("WM_DELETE_WINDOW",lambda:(view.destroy(),win.grab_set()))
            win.after(100,finish)

        preview_button = ttk.Button(frame,text=tr("community_preview","Preview"),command=preview)
        preview_button.grid(row=7,columnspan=2,pady=(10,0),sticky="w")
        enabled.trace_add("write",update)
        day.bind("<<ComboboxSelected>>",update)
        for entry in (clock,hook):
            entry.bind("<FocusOut>",update)
        update()
        readers[sim] = read

    def save():
        try:
            options = {sim:read() for sim,read in readers.items()}
        except ValueError as exc:
            messagebox.showwarning("WOACC",str(exc),parent=win)
            return
        app.cfg["community_records"] = options
        app.cfg["weekly_recap_enabled"] = False
        app.cfg["weekly_recap_webhook_url"] = ""
        app._persist_settings(notify_service=False)
        app._update_weekly_recap_status()
        win.destroy()

    for sim in SIMS:
        panel(sim)
    footer = ttk.Frame(win,padding=12)
    footer.grid(row=2,column=0,sticky="ew")
    ttk.Button(footer,text=tr("save","Save"),command=save).pack(side="right")
    ttk.Button(footer,text=tr("cancel","Cancel"),command=win.destroy).pack(side="right",padx=8)

