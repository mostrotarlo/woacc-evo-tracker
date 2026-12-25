import calendar
from concurrent.futures import ThreadPoolExecutor
import json
import tkinter as tk
from datetime import datetime, timedelta
from tkinter import ttk, messagebox, simpledialog

from .core.licenses import (change_license, license_choices, steam_key, reset_sim_licenses,
                            web_licenses_allowed, set_web_licenses_allowed)
from .core.prequal import standings, validate, save_event, category_mode, category_name, hide_event
from .core.utils import ms_to_time


def button(parent, label, action):
    def run():
        try:
            action()
        except (ValueError, KeyError, IndexError) as exc:
            messagebox.showwarning("WOACC",str(exc),parent=parent)
    ttk.Button(parent,text=label,command=run).pack(side="left",padx=3)


def line(parent):
    frame = ttk.Frame(parent)
    frame.pack(fill="x",pady=4)
    return frame


def guide(before, tr, steps):
    """Keep the original form editable; the guide never writes or saves it."""
    host = before.master
    for child in host.winfo_children():
        if child.winfo_name() == "assistant":
            child.destroy()
    bar = tk.Frame(host, name="assistant", bg="#e1f1f8", padx=10, pady=6)
    bar.pack(before=before, fill="x")
    title = tk.Label(bar, bg=bar["bg"], fg="#075573", font=("Segoe UI", 10, "bold"))
    title.grid(row=0, column=0, sticky="w")
    hint = tk.Label(bar, bg=bar["bg"], fg="#183746", justify="left", anchor="w", wraplength=420)
    hint.grid(row=1, column=0, sticky="ew")
    bar.columnconfigure(0, weight=1)
    bar.bind("<Configure>", lambda e: hint.configure(wraplength=max(220,e.width-285)))
    index = 0

    def show(direction):
        nonlocal index
        items = steps()
        index = min(index, len(items)-1)
        if direction > 0 and index == len(items)-1:
            bar.destroy()
            return
        index = max(0, index+direction)
        label, text, target = items[index]
        title.configure(text=f"{index+1} / {len(items)}    {label}")
        hint.configure(text=text)
        back.configure(state="normal" if index else "disabled")
        forward.configure(text=tr("setup_finish") if index==len(items)-1 else tr("setup_next"))
        if target is not None:
            target.focus_set()

    back = ttk.Button(bar,text=tr("setup__back"),command=lambda:show(-1))
    forward = ttk.Button(bar,command=lambda:show(1))
    for i,control in enumerate((back,forward,ttk.Button(bar,text=tr("setup_close"),command=bar.destroy)),1):
        control.grid(row=0,column=i,rowspan=2,padx=2)
    show(0)


def field(parent,label,width=20,options=None):
    ttk.Label(parent,text=label).pack(side="left",padx=4)
    widget = (ttk.Entry(parent,width=width) if options is None else
              ttk.Combobox(parent,width=width,state="readonly",values=options))
    widget.pack(side="left",padx=3)
    return widget


def fill(widget,value):
    if isinstance(widget,ttk.Combobox):
        widget.set(value)
    else:
        widget.delete(0,"end")
        widget.insert(0,value)


def calendar_popup(entry):
    month = datetime.strptime(entry.get(),"%d/%m/%Y").date()
    win = tk.Toplevel(entry)
    win.title("Calendario")
    win.transient(entry.winfo_toplevel())
    win.geometry(f"+{entry.winfo_rootx()}+{entry.winfo_rooty()+entry.winfo_height()}")
    win.bind("<Escape>",lambda _:win.destroy())

    def choose(day):
        fill(entry,day.strftime("%d/%m/%Y"))
        win.destroy()

    def show(day):
        for widget in win.winfo_children():
            widget.destroy()
        first = day.replace(day=1)
        weeks = calendar.Calendar().monthdayscalendar(day.year,day.month)
        ttk.Button(win,text="<",width=4,command=lambda:show(first-timedelta(days=1))).grid(row=0,column=0)
        ttk.Label(win,text=day.strftime("%m / %Y")).grid(row=0,column=1,columnspan=5)
        ttk.Button(win,text=">",width=4,command=lambda:show(first+timedelta(days=32))).grid(row=0,column=6)
        for col,label in enumerate("Lu Ma Me Gi Ve Sa Do".split()):
            ttk.Label(win,text=label).grid(row=1,column=col)
        for row,week in enumerate(weeks,2):
            for col,n in enumerate(week):
                if n:
                    date = first.replace(day=n)
                    ttk.Button(win,text=str(n),width=4,command=lambda d=date:choose(d)).grid(row=row,column=col)
    show(month)
    win.grab_set()


def table(parent,columns,height=7,*,expand=False):
    frame = line(parent)
    if expand:
        frame.pack_configure(fill="both",expand=True)
    tree = ttk.Treeview(frame,columns=list(columns),show="headings",height=height,selectmode="browse")
    for title,width in columns.items():
        tree.heading(title,text=title)
        tree.column(title,width=width)
    bar = ttk.Scrollbar(frame,command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    bar.pack(side="right",fill="y")
    tree.pack(fill="both",expand=True)
    return tree


class Competition:
    def __init__(self,app,nb):
        self.app,self.db = app,app.db
        for title,build in [(app._t("licenses","Licenses"),self.licenses),
                            (app._t("prequal","Prequalifying"),self.events)]:
            frame = ttk.Frame(nb,padding=10)
            nb.add(frame,text=title)
            build(frame)

    def sources(self,licenses=False,sim=None):
        items = {}
        for src in self.app.cfg.get("sources",[]):
            game = src.get("sim","evo")
            if (sim and game!=sim) or (licenses and not src.get("license_enabled")):
                continue
            sid = self.app._source_id_for_path(src)
            if sid:
                items[f'{game.upper()} #{sid} {src.get("name","")}'] = sid
        if licenses:
            for sid,game,name in self.db.query("""SELECT id,sim,name FROM import_sources WHERE
                    id IN (SELECT source_id FROM license_achievements UNION SELECT source_id FROM license_changes
                           UNION SELECT source_id FROM license_archive)
                    ORDER BY sim,name"""):
                if sid not in items.values() and (not sim or game==sim):
                    items[f"{game.upper()} #{sid} {name} (storico)"] = sid
        return items

    def licenses(self,parent):
        tr = self.app._t
        top = line(parent)
        server = field(top,tr("setup_simulator"),10,[])
        search = field(top,tr("setup_search"))
        notice = ttk.Label(parent)
        notice.pack(anchor="w")
        tree = table(parent,{tr("setup_driver"):220,"Steam ID":180,tr("setup_license"):130,tr("setup_time"):110,tr("setup_date"):160},10)
        edit = line(parent)
        name = field(edit,tr("setup_driver"),26)
        steam = field(edit,"Steam ID",22)
        level = field(edit,tr("setup_license"),18,[])
        reason = field(line(parent),tr("setup_reason"),60)
        actions = line(parent)
        history = table(parent,{tr("setup_date"):145,tr("setup_operator"):100,tr("setup_driver"):140,tr("setup_action"):90,tr("setup_license"):120,tr("setup_reason"):200},5)

        def refresh(clear=False):
            choices = {}
            for label,source_id in self.sources(True).items():
                choices.setdefault(label.split()[0],source_id)
            server["values"] = list(choices)
            if server.get() not in choices:
                server.set(next(iter(choices),""))
                clear = True
            if clear:
                for w in (name,steam,reason,level):
                    fill(w,"")
            sid = choices.get(server.get())
            reset_all.state(["!disabled" if sid else "disabled"])
            notice.configure(text="" if sid else "Abilita Licenze in Cartelle monitorate > Setup Discord e avvia il monitoraggio.")
            for t in (tree,history):
                t.delete(*t.get_children())
            if not sid:
                return
            level["values"] = list(license_choices(self.db,sid))
            if not level["values"]:
                notice.configure(text=tr("setup_set_thresholds_in_discord_setup_licenses"))
            sim = server.get().lower()
            rows = self.db.query("""SELECT driver_name,steam_id,license_name,best_time_ms,updated_at
                FROM current_licenses WHERE sim=? UNION ALL
                SELECT driver_name,steam_id,'Revocata',NULL,updated_at FROM license_controls
                WHERE sim=? AND action='revoke' ORDER BY 1""",(sim,sim))
            for n,k,l,ms,stamp in rows:
                if search.get().lower() in (n+" "+k).lower():
                    tree.insert("","end",values=(n,k,l,ms_to_time(ms),stamp))
            for row in self.db.query("""WITH results AS (
                    SELECT updated_at,driver_name,steam_id,license_name,best_time_ms,session_id,source_id FROM license_archive
                    UNION ALL SELECT updated_at,driver_name,steam_id,license_name,best_time_ms,session_id,source_id FROM license_achievements
                )
                SELECT c.updated_at,c.operator,c.driver_name,c.action,coalesce(c.license_name,''),c.reason,NULL,c.steam_id
                FROM license_changes c JOIN import_sources src ON src.id=c.source_id WHERE src.sim=?
                UNION ALL SELECT a.updated_at,'Tracker',a.driver_name,'Auto',a.license_name,
                    coalesce(t.track_name,'') || ' ' || coalesce(t.track_layout,''),a.best_time_ms,a.steam_id
                FROM results a JOIN import_sources src ON src.id=a.source_id
                LEFT JOIN sessions s ON s.id=a.session_id LEFT JOIN servers t ON t.id=s.server_id
                WHERE src.sim=? ORDER BY 1 DESC""",(sim,sim)):
                if search.get().lower() in (row[2]+" "+row[7]).lower():
                    detail = (row[5] or "") + (" · "+ms_to_time(row[6]) if row[6] else "")
                    history.insert("","end",values=(*row[:5],detail))

        def select(_):
            if tree.selection():
                for w,v in zip((name,steam,level),tree.item(tree.selection()[0],"values")):
                    fill(w,v)

        def apply(action,title):
            sid = next(iter(self.sources(True,server.get().lower()).values()),None)
            if action=="assign" and level.get() not in level["values"]:
                raise ValueError(tr("setup_select_a_configured_license"))
            if sid and messagebox.askyesno(title,f"{server.get()}\n{name.get()} · {steam.get()}\n{reason.get()}"):
                change_license(self.db,sid,steam.get(),name.get(),action,level.get(),reason.get())
                refresh(True)

        def reset_licenses():
            game = server.get()
            if game not in ("ACC","EVO"):
                return
            answer = simpledialog.askstring("Azzera tutte le licenze "+game,
                f"Verranno cancellate tutte le licenze {game}, comprese quelle fuori dal filtro di ricerca,\n"
                "le revoche, le assegnazioni manuali e lo storico di tutti i server.\n"
                "Le soglie e le sessioni resteranno invariate. Verrà creato un backup.\n\n"
                f"Per confermare scrivi AZZERA {game}",parent=parent)
            if answer is None or answer.strip()!=f"AZZERA {game}":
                return
            progress = tk.Toplevel(parent)
            progress.title("Licenze "+game)
            progress.transient(parent.winfo_toplevel())
            progress.protocol("WM_DELETE_WINDOW",lambda:None)
            ttk.Label(progress,text="Backup e azzeramento in corso...",padding=20).pack()
            progress.grab_set()
            pool = ThreadPoolExecutor(max_workers=1)
            task = pool.submit(reset_sim_licenses,self.db,game.lower())

            def finish():
                if not task.done():
                    parent.after(150,finish)
                    return
                pool.shutdown(wait=False)
                progress.destroy()
                try:
                    backup = task.result()
                except Exception as exc:
                    messagebox.showerror("Reset non eseguito",str(exc),parent=parent)
                    return
                fill(search,"")
                refresh(True)
                messagebox.showinfo("Licenze "+game,f"Licenze {game} azzerate.\nBackup: {backup}",parent=parent)
            parent.after(150,finish)

        def assist():
            win = tk.Toplevel(parent)
            win.title(tr("setup_guided_setup_licenses"))
            win.transient(parent.winfo_toplevel())
            win.grab_set()
            box = ttk.Frame(win,padding=16)
            box.pack(fill="both",expand=True)
            ttk.Label(box,text=tr("setup_automatic_setup"),font=("Segoe UI",11,"bold")).pack(anchor="w")
            ttk.Label(box,text=tr("setup_select_one_monitored_license_server_per"),wraplength=460).pack(anchor="w",pady=6)
            servers = [s for s in self.app.cfg.get("sources",[]) if s.get("enabled",True)]
            choice = ttk.Combobox(box,width=68,state="readonly",values=[
                f'{s.get("sim","evo").upper()}  {s.get("name") or s.get("path")}'+
                (" (licenze attive)" if s.get("license_enabled") else "") for s in servers])
            choice.pack(fill="x")
            if servers:
                choice.current(next((i for i,s in enumerate(servers) if s.get("license_enabled")),0))
            else:
                ttk.Label(box,text=tr("setup_first_add_and_enable_a_folder")).pack(anchor="w")

            def setup():
                source = servers[choice.current()]
                win.destroy()
                self.app.setup_discord_source(license_source=source)

            ttk.Button(box,text=tr("setup_set_thresholds_and_alerts"),command=setup,
                       state="normal" if servers else "disabled").pack(anchor="w",pady=8)
            ttk.Separator(box).pack(fill="x",pady=8)
            ttk.Label(box,text=tr("setup_manual_management"),font=("Segoe UI",11,"bold")).pack(anchor="w")

            def manual():
                win.destroy()
                refresh()
                guide(top,tr,lambda:[
                    (tr("setup_simulator"),tr("setup_choose_evo_or_acc_licenses_apply"),server),
                    (tr("setup_search_hint"),tr("setup_select_an_existing_driver_or_leave"),search),
                    (tr("setup_driver"),tr("setup_enter_the_driver_s_public_name"),name),
                    ("Steam ID",tr("setup_check_the_numeric_steam_id_before"),steam),
                    (tr("setup_license"),tr("setup_choose_a_configured_license_level"),level),
                    (tr("setup_reason"),tr("setup_the_reason_is_recorded_in_the"),reason),
                    (tr("setup_confirm"),tr("setup_use_assign_edit_to_confirm_or"),None)])

            ttk.Button(box,text=tr("setup_assign_or_edit_a_license"),command=manual,
                       state="normal" if server.get() else "disabled").pack(anchor="w",pady=6)
            ttk.Button(box,text=tr("setup_cancel"),command=win.destroy).pack(anchor="e")

        button(top,tr("setup_refresh"),refresh)
        button(top,tr("setup_guided_setup"),assist)
        visibility = ttk.Frame(top)
        visibility.pack(side="right")
        ttk.Label(visibility,text=self.app._t("licenses_web","Show licenses on web:")).pack(side="left")

        def toggle_web(sim,var):
            try:
                set_web_licenses_allowed(self.db,sim,var.get())
            except Exception as exc:
                var.set(not var.get())
                messagebox.showerror("WOACC",str(exc),parent=parent)

        for game in ("evo","acc"):
            allowed = tk.BooleanVar(parent,value=web_licenses_allowed(self.db,game))
            ttk.Checkbutton(visibility,text=game.upper(),variable=allowed,
                            command=lambda s=game,v=allowed:toggle_web(s,v)).pack(side="left",padx=5)
        for action,title in [("assign",tr("setup_assign_edit")),("revoke",tr("setup_revoke")),("restore",tr("setup_restore_automatic")),("reset",tr("setup_reset_driver"))]:
            button(actions,title,lambda a=action,t=title:apply(a,t))
        reset_all = ttk.Button(actions,text=tr("setup_reset_all_licenses"),command=reset_licenses,state="disabled")
        reset_all.pack(side="right",padx=3)
        tree.bind("<<TreeviewSelect>>",select)
        server.bind("<<ComboboxSelected>>",lambda _:refresh(True))
        search.bind("<KeyRelease>",lambda _:refresh())
        parent.bind("<Map>",lambda _:refresh())

    def events(self,parent):
        tr = self.app._t
        top = line(parent)
        picker = field(top,tr("setup_event"),38,[])
        active = tk.BooleanVar()
        active_box = ttk.Checkbutton(top,text=tr("setup_active"),variable=active)
        active_box.pack(side="left")
        status = ttk.Label(parent)
        status.pack(anchor="w")
        info = line(parent)
        fields = {"name":field(info,tr("setup_name"),28),"sim":field(info,"Sim",5,["evo","acc"])}
        dates = line(parent)
        clocks = {}
        for k,label in (("start",tr("setup_from")),("end",tr("setup_until"))):
            fields[k] = field(dates,label,11,[])
            fields[k].configure(postcommand=lambda:None)
            fields[k].bind("<Button-1>",lambda _,w=fields[k]:calendar_popup(w) or "break")
            fields[k].bind("<Return>",lambda _,w=fields[k]:calendar_popup(w) or "break")
            clocks[k] = field(dates,"",9)
        fields["time"] = field(dates,tr("setup_post_pc_time"),7)
        rules = line(parent)
        fields.update(limit=field(rules,tr("setup_lap_limit"),12,[tr("setup_unlimited"),10,20,30,50,100]),quota=field(rules,tr("setup_count"),9,["valid","total"]),
                      count=field(rules,tr("setup_best_n_combined_1_fastest"),5))
        fields["limit"].configure(state="normal")
        body = ttk.Frame(parent)
        left = ttk.LabelFrame(body,text=tr("setup_prequalifying_servers"))
        left.pack(side="left",fill="both",padx=5)
        servers = tk.Canvas(left,width=285,height=140,highlightthickness=0,yscrollincrement=25)
        scroll = ttk.Scrollbar(left,command=servers.yview)
        scroll.pack(side="right",fill="y")
        servers.configure(yscrollcommand=scroll.set)
        servers.pack(fill="both",expand=True)
        checks = ttk.Frame(servers)
        window = servers.create_window(0,0,anchor="nw",window=checks)
        checks.bind("<Configure>",lambda _:servers.configure(scrollregion=servers.bbox("all")))
        servers.bind("<Configure>",lambda event:servers.itemconfigure(window,width=event.width))

        def scroll_servers(event):
            servers.yview_scroll(-1 if event.delta>0 else 1,"units")
        servers.bind("<MouseWheel>",scroll_servers)
        checks.bind("<MouseWheel>",scroll_servers)
        right = ttk.Frame(body)
        right.pack(side="left",expand=True,fill="both")
        modes = {tr("setup_none"):"none",tr("setup_by_license"):"license",tr("setup_manual"):"manual"}
        category_line = line(right)
        mode = field(category_line,tr("setup_driver_groups"),12,list(modes))
        editor = ttk.LabelFrame(right,text=tr("setup_edit_driver"),padding=(4,0))
        editor.pack(fill="x")
        member = line(editor)
        driver = field(member,tr("setup_driver"),19)
        key = field(member,"Steam ID",20)
        group = field(member,tr("setup_category"),14,[])
        custom = []
        visible = {}

        def choose_tabs():
            selected_mode = modes[mode.get()]
            if selected_mode=="none":
                return
            category_options()
            options = list(group["values"])
            if selected_mode=="manual":
                options.append("Non assegnati")
            options = list(dict.fromkeys([*options,*visible.get(selected_mode,[])]))
            win = tk.Toplevel(parent)
            win.title(tr("setup_public_categories"))
            win.transient(parent.winfo_toplevel())
            win.grab_set()
            default = tk.BooleanVar(win,value=not visible.get(selected_mode))
            checks = {}
            def update_checks():
                for widget in choices.winfo_children():
                    widget.state(["disabled" if default.get() else "!disabled"])
            ttk.Checkbutton(win,text=tr("setup_use_configured_categories"),variable=default,
                            command=update_checks).pack(anchor="w",padx=12,pady=8)
            choices = ttk.Frame(win,padding=10)
            choices.pack(fill="x")
            for label in options:
                checks[label] = tk.BooleanVar(win,value=label in visible.get(selected_mode,[]))
                ttk.Checkbutton(choices,text=label,variable=checks[label]).pack(anchor="w")
            update_checks()
            def confirm():
                names = [n for n,var in checks.items() if var.get()]
                if default.get():
                    visible.pop(selected_mode,None)
                elif not names:
                    messagebox.showwarning("WOACC",tr("setup_select_at_least_one_category"),parent=win)
                    return
                else:
                    visible[selected_mode] = names
                win.destroy()
            ttk.Button(win,text=tr("setup_confirm"),command=confirm).pack(pady=8)

        def category_options():
            options = ["AM","PRO","Senza licenza"]
            options.extend(r[0] for r in self.db.query(
                "SELECT DISTINCT license_name FROM current_licenses WHERE sim=?",(fields["sim"].get(),)))
            for sid in self.sources(True,fields["sim"].get()).values():
                options.extend(license_choices(self.db,sid))
            options.extend(custom)
            group["values"] = list(dict.fromkeys(category_name(x) for x in options))
            if group.get() not in group["values"]:
                group.set("AM")

        def create_category():
            label = simpledialog.askstring(tr("setup_new_category"),tr("setup_category_name"),parent=parent)
            if label is None:
                return
            label = category_name(label)
            if label.casefold() in ("","nessuna","open","non assegnati"):
                raise ValueError(tr("setup_invalid_category_name"))
            existing = next((v for v in group["values"] if v.casefold()==label.casefold()),None)
            if not existing:
                custom.append(label)
                category_options()
            group.set(existing or label)

        button(member,tr("setup__category"),create_category)
        controls = line(editor)
        listing = ttk.LabelFrame(right,text=tr("setup_search_and_filters"),padding=(4,0))
        listing.pack(fill="x",pady=(6,3))
        filters = line(listing)
        query = tk.StringVar()
        search = field(filters,tr("setup_name_or_steam_id"),22)
        search.configure(textvariable=query)
        category_filter = field(filters,tr("setup_category"),15,[tr("setup_all")])
        count_label = ttk.Label(filters)
        count_label.pack(side="right",padx=5)
        members = table(right,{tr("setup_category"):115,tr("setup_driver"):160,"Steam ID":165},4,expand=True)
        # Keep the complete roster independent from the rows currently visible.
        roster = {}

        def filter_members(*_):
            term = query.get().strip().casefold()
            category = category_filter.get() if category_filter.current()>0 else None
            digits = term[1:] if term.startswith("s") and term[1:].isdigit() else term
            selected = members.selection()
            members.delete(*members.get_children())
            for steam,(cat,name) in roster.items():
                if category and category!=cat:
                    continue
                if term not in name.casefold() and digits not in steam:
                    continue
                members.insert("","end",iid=steam,values=(cat,name,steam))
            if selected and members.exists(selected[0]):
                members.selection_set(selected[0])
            count_label.configure(text=f"{len(members.get_children())} / {len(roster)}")

        def refresh_filters(reset=False):
            categories = sorted({cat for cat,_ in roster.values()},key=str.casefold)
            category_filter["values"] = [tr("setup_all"),*categories]
            if reset or category_filter.get() not in categories:
                category_filter.current(0)
            if reset and query.get():
                query.set("")
            else:
                filter_members()

        def remove_member():
            for steam in members.selection():
                roster.pop(steam)
            refresh_filters()

        query.trace_add("write",filter_members)
        category_filter.bind("<<ComboboxSelected>>",filter_members)
        button(filters,tr("setup_reset"),lambda:refresh_filters(True))
        footer = line(parent)
        footer.pack_configure(side="bottom")
        webhook = line(parent)
        webhook.pack_configure(side="bottom")
        fields["hook"] = field(webhook,tr("setup_discord_webhook_optional"),70)
        fields["hook"].configure(show="*")
        body.pack(fill="both",expand=True,pady=4)
        event_ids = {}
        sources = {}
        current = None

        def update_sources(*_,selected=()):
            sim = fields["sim"].get()
            for widget in checks.winfo_children():
                widget.destroy()
            sources.clear()
            for label,sid in self.sources(sim=sim).items():
                sources[sid] = tk.BooleanVar(checks,value=sid in selected)
                row = ttk.Frame(checks)
                row.pack(fill="x",pady=3)
                box = ttk.Checkbutton(row,variable=sources[sid])
                box.pack(side="left",anchor="n",padx=(4,0))
                title = ttk.Label(row,text=label,wraplength=246,cursor="hand2")
                title.pack(side="left",fill="x",expand=True)
                title.bind("<Button-1>",lambda _,b=box:b.invoke())
                for widget in (row,box,title):
                    widget.bind("<MouseWheel>",scroll_servers)
            servers.yview_moveto(0)
            category_options()

        def update_editor(_=None):
            manual = modes[mode.get()] == "manual"
            tabs_button.state(["disabled" if modes[mode.get()]=="none" else "!disabled"])
            for widget in (*member.winfo_children(), *controls.winfo_children(), *filters.winfo_children(), members):
                widget.state(["!disabled" if manual else "disabled"])
            if not manual:
                members.selection_remove(*members.selection())

        def load(event_id=None):
            nonlocal current
            current = event_id
            event_ids.clear()
            for i,raw,on in self.db.query("SELECT id,settings,enabled FROM prequal_events ORDER BY id DESC"):
                label = tr("setup_active") if on else tr("setup_inactive")
                event_ids[f'#{i} {json.loads(raw)["name"]} ({label})'] = i
            picker["values"] = list(event_ids)
            picker.set(next((k for k,v in event_ids.items() if v==current),""))
            today = datetime.now().date()
            e = dict(name="",sim="evo",start=f"{today} 00:00:00",
                     end=f"{today+timedelta(days=6)} 23:59:59",time="21:00",limit=20,
                     quota="valid",count=1,hook="",groups={},sources=[],license=None)
            active.set(False)
            status.configure(text="")
            if current:
                raw,on = self.db.one("SELECT settings,enabled FROM prequal_events WHERE id=?",(current,))
                e = json.loads(raw)
                active.set(bool(on))
                last = self.db.one("SELECT created,status FROM prequal_reports WHERE event_id=? ORDER BY created DESC LIMIT 1",(current,))
                if last:
                    status.configure(text=tr("setup_last_posted")+" | ".join(last))
            for k,w in fields.items():
                if k in clocks:
                    dt = datetime.fromisoformat(e[k])
                    fill(w,dt.strftime("%d/%m/%Y"))
                    fill(clocks[k],dt.strftime("%H:%M:%S"))
                else:
                    fill(w,tr("setup_unlimited") if k=="limit" and e[k] is None else e[k])
            custom[:] = list(dict.fromkeys([*e.get("categories",[]),*e["groups"]]))
            visible.clear()
            visible.update(e.get("web_categories",{}))
            update_sources(selected=e["sources"])
            mode.set(next(label for label,value in modes.items() if value==category_mode(e)))
            roster.clear()
            for cat,people in e["groups"].items():
                for steam,n in people.items():
                    roster[steam_key(steam)] = (category_name(cat),n)
            refresh_filters(True)
            for entry in (driver,key):
                entry.state(["!disabled"])
                fill(entry,"")
            group.set("AM")
            update_editor()

        def add():
            k = steam_key(key.get())
            if not k or not driver.get().strip() or not group.get().strip():
                raise ValueError(tr("setup_category_name_steam_id"))
            if k in roster:
                if not messagebox.askyesno("WOACC",f"Aggiornare {k}?"):
                    return
            members.selection_remove(*members.selection())
            roster[k] = (group.get().strip(),driver.get().strip())
            refresh_filters()
            fill(driver,"")
            fill(key,"")

        def select(_):
            if modes[mode.get()]=="manual" and members.selection():
                for w,v in zip((group,driver,key),members.item(members.selection()[0],"values")):
                    fill(w,v)

        def data():
            e = {k:w.get().strip() for k,w in fields.items()}
            for k,clock in clocks.items():
                e[k] = datetime.strptime(e[k],"%d/%m/%Y").date().isoformat()+"T"+clock.get().strip()
            e.update(limit=None if e["limit"].casefold()==tr("setup_unlimited").casefold() else int(e["limit"]),count=int(e["count"]),groups={},
                     sources=[sid for sid,checked in sources.items() if checked.get()],
                     category_mode=modes[mode.get()],categories=list(custom),web_categories=dict(visible))
            for k,(cat,n) in roster.items():
                e["groups"].setdefault(cat,{})[k] = n
            return validate(self.db,e)

        def preview(saved=False):
            reports = {}
            if saved:
                for day,stamp,final,state in self.db.query(
                        "SELECT day,created,final,status FROM prequal_reports WHERE event_id=? ORDER BY created DESC",(current,)):
                    label = tr("setup_final") if final else tr("setup_deactivation") if state=="archive" else tr("setup_provisional")
                    reports[f"{stamp} · {label}"] = day
                if not reports:
                    messagebox.showinfo(tr("setup_history"),tr("setup_no_saved_standings_for_this_event"),parent=parent)
                    return
            event_id = current
            result = None if saved else standings(self.db,data())
            win = tk.Toplevel(parent)
            if saved:
                selector = field(line(win),tr("setup_history"),44,list(reports))
                selector.current(0)
            grid = table(win,{tr("setup_track_layout"):210,tr("setup_category"):130,"#":45,tr("setup_driver"):220,tr("guide_laps"):60,tr("setup_time"):110},16)
            review = ttk.Label(win,wraplength=550)
            review.pack()
            def show(*_):
                report = json.loads(self.db.one("SELECT snapshot FROM prequal_reports WHERE event_id=? AND day=?",
                                    (event_id,reports[selector.get()]))[0]) if saved else result
                win.title(report["name"])
                grid.delete(*grid.get_children())
                for r in report["rows"]:
                    track = " / ".join(filter(None,[r.get(k,report.get(k)) for k in ("track","layout")]))
                    grid.insert("","end",values=(track,r["category"],r["rank"] or "-",r["name"],r["used"],ms_to_time(r["score"])))
                review.configure(text="Da verificare: "+", ".join(report["review"]))
            if saved:
                selector.bind("<<ComboboxSelected>>",show)
            show()

        def save():
            if current and not active.get() and self.db.one("SELECT 1 FROM prequal_events WHERE id=? AND enabled=1",(current,)):
                if messagebox.askyesno(tr("setup_deactivate"),tr("setup_hide_this_event_and_keep_its")):
                    hide_event(self.db,current)
                    load(current)
                    self.app._load_sources_to_tree()
                return
            if current and self.db.one("SELECT 1 FROM prequal_reports WHERE event_id=? AND final=1",(current,)):
                self.db.execute("UPDATE prequal_events SET enabled=? WHERE id=?",(int(active.get()),current))
                load(current)
                self.app._load_sources_to_tree()
                messagebox.showinfo("WOACC",tr("setup_the_event_has_ended_only_visibility"))
                return
            e = data()
            if active.get() and not messagebox.askyesno("WOACC",tr("setup_show_this_event_on_the_site")):
                return
            load(save_event(self.db,e,active.get(),current))
            self.app._load_sources_to_tree()
            if not status.cget("text"):
                status.configure(text=tr("setup_event_saved"))

        def steps():
            items = [
                (tr("setup_event"),tr("setup_save_pending_changes_before_choosing_new"),picker),
                (tr("setup_name"),tr("setup_enter_a_public_title_track_and"),fields["name"]),
                (tr("setup_simulator"),tr("setup_choose_evo_or_acc_first_switching"),fields["sim"]),
                ("Server",tr("setup_check_one_or_more_servers_if"),next((r.winfo_children()[0] for r in checks.winfo_children()),None)),
                (tr("setup_from"),tr("setup_choose_the_first_day_on_the"),fields["start"]),
                (tr("setup_start_time"),tr("setup_enter_hh_mm_ss_use_00"),clocks["start"]),
                (tr("setup_until"),tr("setup_choose_the_last_day"),fields["end"]),
                (tr("setup_end_time"),tr("setup_end_after_the_start_e_g"),clocks["end"]),
                (tr("setup_lap_limit"),tr("setup_enter_a_limit_per_driver_or"),fields["limit"]),
                (tr("setup_count"),tr("setup_valid_counts_only_valid_laps_total"),fields["quota"]),
                (tr("setup_best_n_combined"),tr("setup_enter_1_for_fastest_lap_or"),fields["count"]),
                (tr("setup_driver_groups"),tr("setup_none_combined_by_license_automatic_manual"),mode)]
            if modes[mode.get()]=="manual":
                items.extend([
                    (tr("setup_driver"),tr("setup_enter_the_name_in_the_editor"),driver),
                    ("Steam ID",tr("setup_enter_the_numeric_steam_id_used"),key),
                    (tr("setup_category"),tr("setup_choose_am_pro_or_add_a"),group)])
            if modes[mode.get()]!="none":
                items.append((tr("setup_public_categories"),tr("setup_select_the_tabs_shown_in_the"),tabs_button))
            return items + [
                (tr("setup_posting_time"),tr("setup_daily_discord_time_in_hh_mm"),fields["time"]),
                (tr("setup_discord_webhook"),tr("setup_enter_the_channel_webhook_or_leave"),fields["hook"]),
                (tr("setup_activate_and_save"),tr("setup_preview_check_active_for_public_access"),active_box)]

        button(top,tr("setup_new"),load)
        button(top,tr("setup_reload"),lambda:load(current))
        button(top,tr("setup_guided_setup"),lambda:guide(top,tr,steps))
        button(controls,tr("setup_add_update"),add)
        button(controls,tr("setup_remove"),remove_member)
        button(footer,tr("setup_preview"),preview)
        tabs_button = ttk.Button(footer,text=tr("setup_public_categories"),command=choose_tabs)
        tabs_button.pack(side="left",padx=3)
        button(footer,tr("setup_history"),lambda:preview(True))
        button(footer,tr("setup_save"),save)
        picker.bind("<<ComboboxSelected>>",lambda _:load(event_ids[picker.get()]))
        fields["sim"].bind("<<ComboboxSelected>>",update_sources)
        members.bind("<<TreeviewSelect>>",select)
        mode.bind("<<ComboboxSelected>>",update_editor)
        load()

