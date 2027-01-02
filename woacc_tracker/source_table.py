"""Compact monitored folders table for the Windows control panel."""
import re
import unicodedata
import tkinter as tk
from tkinter import font, ttk
from pathlib import Path


def record_status(src, tr):
    return discord_status(src,tr,"announce_records","discord_webhook_url")


def discord_status(src,tr,flag,hook):
    if not src.get(flag):
        return 0, tr("setup_inactive","Inactive")
    problems = []
    url = (src.get(hook) or "").strip()
    if not url:
        problems.append(tr("discord_missing_webhook","Missing webhook"))
    elif not re.fullmatch(r"https://discord\.com/api/webhooks/[0-9]+/[\w.-]+(?:\?[^\s#]*)?",url,re.ASCII):
        problems.append(tr("discord_invalid_webhook","Invalid webhook"))
    if not src.get("enabled",True):
        problems.append("Server " + tr("desktop_disabled","disabled"))
    if flag != "announce_records":
        return (1, " · ".join(problems)) if problems else (2,tr("setup_active","Active"))
    if not (src.get("announce_name") or "").strip() and not (src.get("name") or "").strip():
        problems.append(tr("discord_event_server_name","Event/server name") + " ✗")
    try:
        from datetime import datetime
        datetime.fromisoformat(src.get("record_window_started_at") or "")
    except (ValueError,TypeError):
        problems.append(tr("setup_start_time","Start time") + " ✗")
    return (1, " · ".join(problems)) if problems else (2,tr("setup_active","Active") + " ✓")


def record_icon(master,state):

    icon = tk.PhotoImage(master=master,width=16,height=16)
    if state==0:
        icon.put("#707880",to=(3,7,13,9))
        return icon
    for y in range(16):
        for x in range(16):
            if (x-7.5)**2+(y-7.5)**2<=58:
                icon.put("#bc2634" if state==1 else "#08794c",(x,y))
    if state==1:
        icon.put("white",to=(7,3,9,10))
        icon.put("white",to=(7,11,9,13))
    else:
        for x,y in enumerate([8,9,10,11,10,9,8,7,6,5],3):
            icon.put("white",to=(x,y-1,x+1,y+1))
    return icon


class SourceTable(ttk.Treeview):
    def __init__(self, parent, tr):
        self.labels = {
            "sim": "Sim", "name": tr("desktop_name","Name"),
            "path": tr("desktop_path","Path"), "prequal": tr("prequal","Prequalifying"),
            "announce": tr("desktop_announce_name","Announcement name"),
            "enabled": tr("desktop_enabled","Enabled"), "record": tr("records","Records"),
            "session": tr("sessions","Sessions"), "license": tr("licenses","Licenses"),
            "live": tr("live_leaderboard","Live leaderboard"),
            "server_log": tr("desktop_server_log","Server log"),
        }
        self.symbols = {"enabled":"●", "record":"★", "session":"≡", "license":"◆",
                        "live":"▶", "server_log":"▤"}
        self.weights = {"name":.34, "path":.28, "prequal":.20, "announce":.18}
        self.tr = tr
        self.indicators = {}
        self.badges = []
        self.badge_job = None
        self.rows = {}
        self.search_text = {}
        self.order = None
        self.descending = False
        self.states = (tr("no","No"),tr("yes","Yes"))
        self.popup = self.pending = self.hover = None
        self.text_font = font.nametofont("TkDefaultFont")
        style = ttk.Style(parent)
        style.configure("Sources.Treeview",rowheight=self.text_font.metrics("linespace")+12,
                        font=self.text_font)
        style.configure("Sources.Treeview.Heading",font=("Segoe UI",10,"bold"))
        super().__init__(parent,columns=list(self.labels),show="headings",selectmode="browse",
                         style="Sources.Treeview",height=12)
        self.icons = [record_icon(self,i) for i in range(3)]
        self.tag_configure("odd",background="#eff5f9")
        self.tag_configure("off",foreground="#667383")
        for col,label in self.labels.items():
            self.heading(col,text=self.symbols.get(col,label),command=lambda c=col:self.sort_by(c))
            self.column(col,anchor="w" if col in self.weights else "center",
                        width=60,minwidth=22,stretch=False)
        search = ttk.Frame(parent)
        search.pack(fill="x",pady=(0,5))
        self.query = tk.StringVar(master=self)
        ttk.Label(search,text=tr("search","Search")+":").pack(side="left",padx=(4,6))
        self.entry = ttk.Entry(search,textvariable=self.query)
        self.entry.pack(side="left",fill="x",expand=True)
        self.counter = ttk.Label(search,anchor="center",width=12)
        self.counter.pack(side="left",padx=4)
        ttk.Button(search,text=tr("reset","Reset"),command=self.reset_view).pack(side="left")
        self.entry.bind("<Escape>",lambda event:self.query.set(""))
        self.query.trace_add("write",lambda *_: self.refresh_view())
        legend = ttk.Frame(parent)
        legend.pack(side="bottom",fill="x",pady=(6,0))
        for col,symbol in self.symbols.items():
            ttk.Label(legend,text=symbol+" "+self.labels[col],foreground="#285477").pack(side="left",padx=6)
        for state,text in enumerate((tr("setup_inactive","Inactive"),tr("setup_incomplete","Incomplete"),tr("setup_active","Active"))):
            ttk.Label(legend,image=self.icons[state],compound="left",text=" "+text).pack(side="right",padx=4)
        bar = ttk.Scrollbar(parent,orient="vertical",command=self.yview)
        bar.pack(side="right",fill="y")
        def scrolled(first,last):
            bar.set(first,last)
            self._schedule_badges()
        self.configure(yscrollcommand=scrolled)
        for event in ("<Map>", "<<TreeviewSelect>>", "<B1-Motion>", "<ButtonRelease-1>"):
            self.bind(event,self._schedule_badges)
        self.pack(fill="both",expand=True)
        self.bind("<Configure>",self._resize)
        self.bind("<Motion>",self._motion)
        self.bind("<Leave>",self._leave)
        for event in ("<ButtonPress>", "<MouseWheel>", "<Unmap>", "<Escape>"):
            self.bind(event,self._close)

    def clear(self):
        self._close()
        if self.rows:
            self.delete(*self.rows)
        self.rows.clear()
        self.indicators.clear()
        for badge in self.badges:
            badge.place_forget()
        self.search_text.clear()

    @staticmethod
    def _fold(value):
        return "".join(ch for ch in unicodedata.normalize("NFD",str(value).casefold())
                       if not unicodedata.combining(ch))

    def reset_view(self):
        self.order = None
        self.descending = False
        self.query.set("")
        self.entry.focus_set()

    def sort_by(self,col):
        self.descending = not self.descending if self.order == col else False
        self.order = col
        self.refresh_view()

    def refresh_view(self):
        self._close()
        for col,label in self.labels.items():
            arrow = ("▼" if self.descending else "▲") if col == self.order else ""
            self.heading(col,text=self.symbols.get(col,label)+arrow)
        terms = self._fold(self.query.get()).split()
        visible = [iid for iid in self.rows if all(t in self.search_text[iid] for t in terms)]
        if self.order:
            def sort_key(iid):
                value = self.rows[iid][self.order]
                if self.order=="record":
                    return value
                if self.order in self.symbols:
                    return bool(value)
                return tuple(int(t) if t.isdecimal() else t for t in re.split(r"(\d+)",self._fold(value)))
            visible.sort(key=sort_key,reverse=self.descending)
        # Reorder only the view. IDs remain the source indices used by all actions.
        hidden = [iid for iid in self.selection() if iid not in visible]
        if hidden:
            self.selection_remove(*hidden)
        if self.focus() not in visible:
            self.focus("")
        self.set_children("",*visible)
        for pos,iid in enumerate(visible):
            tags = (["odd"] if pos%2 else []) + ([] if self.rows[iid]["enabled"] else ["off"])
            self.item(iid,tags=tags)
        self.counter.configure(text=f"{len(visible)} / {len(self.rows)}")
        if self.selection():
            self.see(self.selection()[0])
        else:
            self.yview_moveto(0)
        self._schedule_badges()

    # Tk 8.6 supports native images only in the leading tree column.
    # Reuse a pool of icons for the visible cells, keeping the real column order.
    def _schedule_badges(self,event=None):
        if self.badge_job is None:
            self.badge_job = self.after_idle(self._position_badges)

    def _badge_motion(self,event):
        event.x = event.x_root-self.winfo_rootx()
        event.y = event.y_root-self.winfo_rooty()
        self._motion(event)

    def _select_badge(self,event):
        self._close()
        iid = self.identify_row(event.y_root-self.winfo_rooty())
        if iid:
            self.focus_set()
            self.focus(iid)
            self.selection_set(iid)

    def _position_badges(self):
        self.badge_job = None
        if not self.winfo_ismapped():
            return
        selected = set(self.selection())
        style = ttk.Style(self)
        highlight = style.lookup("Sources.Treeview","background",("selected",)) or "#0078d7"
        normal = style.lookup("Sources.Treeview","background") or "white"
        used = 0
        children = self.get_children()
        first,last = self.yview()
        for pos in range(max(0,int(first*len(children))-1),min(len(children),int(last*len(children))+2)):
            iid = children[pos]
            bg = highlight if iid in selected else ("#eff5f9" if pos%2 else normal)
            for col,(state,_) in self.indicators[iid].items():
                if not state:
                    continue
                box = self.bbox(iid,col)
                if not box:
                    continue
                x,y,w,h = box
                if used == len(self.badges):
                    badge = tk.Label(self,bd=0,highlightthickness=0,padx=0,pady=0,takefocus=0)
                    badge.bind("<Button-1>",self._select_badge)
                    badge.bind("<MouseWheel>",lambda e:self.event_generate("<MouseWheel>",delta=e.delta))
                    badge.bind("<Enter>",self._badge_motion)
                    badge.bind("<Motion>",self._badge_motion)
                    badge.bind("<Leave>",self._leave)
                    self.badges.append(badge)
                badge = self.badges[used]
                badge.configure(image=self.icons[state],bg=bg)
                badge.place(x=x+(11 if col=="prequal" else w//2),y=y+h//2,anchor="center")
                used += 1
        for badge in self.badges[used:]:
            badge.place_forget()

    def add(self,idx,src,events,live):
        iid = str(idx)
        state,hint = record_status(src,self.tr)
        row = dict(sim=(src.get("sim") or "evo").upper(), name=src.get("name") or "",
                   path=src.get("path") or "", prequal=" | ".join(events),
                   announce=src.get("announce_name") or "", enabled=src.get("enabled",True),
                   record=state,session=src.get("session_notify_enabled"),
                   license=src.get("license_enabled"), live=live,server_log=src.get("server_log_path"))
        active = (2,self.tr("setup_active","Active"))
        off = (0,self.tr("setup_inactive","Inactive"))
        blocked = (1,"Server " + self.tr("desktop_disabled","disabled"))
        ready = active if row["enabled"] else blocked
        log = (row["server_log"] or "").strip()
        log_ok = bool(log and Path(log).is_file())
        missing = (1,self.labels["server_log"]+" ✗")
        self.indicators[iid] = {
            "enabled": active if row["enabled"] else off,
            "record": (state,hint),
            "session": discord_status(src,self.tr,"session_notify_enabled","session_notify_webhook_url"),
            "license": discord_status(src,self.tr,"license_enabled","license_webhook_url"),
            "prequal": ready if events else off,
            "live": (ready if log_ok else missing) if live else off,
            "server_log": (active if log_ok else missing) if log else off,
        }
        self.rows[iid] = row
        self.search_text[iid] = self._fold(" ".join(str(row[k] or "") for k in
            ("sim","name","path","prequal","announce","server_log")))
        tags = (["odd"] if idx%2 else []) + ([] if row["enabled"] else ["off"])
        self.insert("","end",iid=iid,tags=tags)
        self._render(iid,row)
        self._schedule_badges()

    def _resize(self,event):
        self._close()
        width = max(1,event.width-5)
        icon = min(36,max(23,int(width*.033)))
        self.column("sim",width=52)
        for col in self.symbols:
            self.column(col,width=icon)
        remaining = max(1,width-52-icon*len(self.symbols))
        for col,share in self.weights.items():
            self.column(col,width=int(remaining*share))
        for iid,row in self.rows.items():
            self._render(iid,row)
        self._schedule_badges()

    def _render(self,iid,row):
        for col,value in row.items():
            if col in self.symbols:
                text = "" if self.indicators[iid][col][0] else "–"
            elif col=="prequal" and value:
                text = "      "+self._shorten(value,self.column(col,"width")-38,False)
            elif col in self.weights:
                text = self._shorten(value or "–",self.column(col,"width")-14,col=="path")
            else:
                text = value
            self.set(iid,col,text)

    def _shorten(self,text,width,path):
        measure = self.text_font.measure
        if measure(text)<=width:
            return text
        if path:
            text = str(Path(text))
            parts = Path(text).parts
            for start in range(1,len(parts)):
                tail = "…\\"+"\\".join(parts[start:])
                if measure(tail)<=width:
                    return tail
        low,high = 0,len(text)
        while low<high:
            mid = (low+high+1)//2
            candidate = "…"+text[-mid:] if path else text[:mid]+"…"
            if measure(candidate)<=width:
                low = mid
            else:
                high = mid-1
        return "…"+text[-low:] if path and low else text[:low]+"…"

    def _cancel(self):
        if self.pending:
            self.after_cancel(self.pending)
            self.pending = None

    def _close(self,event=None):
        self._cancel()
        if self.popup:
            self.popup.destroy()
        self.popup = self.hover = None

    def _leave(self,event):
        self._cancel()
        self.pending = self.after(350,self._close)

    def _motion(self,event):
        iid = self.identify_row(event.y)
        column = self.identify_column(event.x)
        if not column or column=="#0":
            self._close()
            return
        col = self.column(column,"id")
        if self.hover==(iid,col):
            if self.popup:
                self._cancel()
            return
        self._close()
        if not iid and self.identify_region(event.x,event.y)!="heading":
            return
        value = self.rows[iid][col] if iid else self.labels[col]
        copyable = bool(iid and col in ("path","server_log") and value)
        if iid and col in self.indicators[iid]:
            hint = self.indicators[iid][col][1]
            detail = str(value) if value and col in ("server_log","prequal") else ""
            value = " · ".join(filter(None,(self.labels[col],hint,detail)))
        elif iid and not copyable and (col not in self.weights or not value or value==self.set(iid,col)):
            return
        self.hover = (iid,col)
        original = self.rows[iid][col] if copyable else None
        self.pending = self.after(250,lambda:self._show(event.x_root,event.y_root,value,original))

    def _show(self,x,y,text,copy_text):
        self.pending = None
        popup = self.popup = tk.Toplevel(self)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.winfo_toplevel())
        popup.configure(background="#254057")
        tk.Label(popup,text=text,justify="left",wraplength=500,bg="#254057",fg="white",
                 padx=10,pady=9).pack(side="left")
        if copy_text:
            def copy():
                self.clipboard_clear()
                self.clipboard_append(copy_text)
                action.configure(text="✓",font=("Segoe UI",12))
            action = tk.Button(popup,text="\ue8c8",font=("Segoe MDL2 Assets",12),command=copy,
                               cursor="hand2",bg="#254057",fg="white",relief="flat",bd=0)
            action.pack(side="left",before=popup.winfo_children()[0],padx=6)
        popup.bind("<Enter>",lambda _:self._cancel())
        popup.bind("<Leave>",self._leave)
        popup.update_idletasks()
        w,h = popup.winfo_reqwidth(),popup.winfo_reqheight()
        x = max(0,min(x-10,self.winfo_screenwidth()-w-4))
        y = y+2 if y+h+2<self.winfo_screenheight() else y-h-2
        popup.geometry(f"+{x}+{y}")
        popup.deiconify()
        popup.lift()
