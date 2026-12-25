"""Compact monitored folders table for the Windows control panel."""
import tkinter as tk
from tkinter import font, ttk
from pathlib import Path


class SourceTable(ttk.Treeview):
    def __init__(self, parent, tr):
        self.labels = {
            "sim": "Sim", "name": tr("desktop_name","Name"),
            "path": tr("desktop_path","Path"), "prequal": tr("prequal","Prequalifying"),
            "announce": tr("desktop_announce_name","Announcement name"),
            "enabled": tr("desktop_enabled","Enabled"), "record": tr("records","Records"),
            "session": tr("sessions","Sessions"), "license": tr("licenses","Licenses"),
            "live": tr("live_leaderboard","Live leaderboard"),
            "server_log": tr("desktop_server_log","Server log"), "webhook": "Webhook",
        }
        self.symbols = {"enabled":"●", "record":"★", "session":"≡", "license":"◆",
                        "live":"▶", "server_log":"▤", "webhook":"↗"}
        self.weights = {"name":.34, "path":.28, "prequal":.20, "announce":.18}
        self.rows = {}
        self.states = (tr("no","No"),tr("yes","Yes"))
        self.popup = self.pending = self.hover = None
        self.text_font = font.nametofont("TkDefaultFont")
        style = ttk.Style(parent)
        style.configure("Sources.Treeview",rowheight=self.text_font.metrics("linespace")+12,
                        font=self.text_font)
        style.configure("Sources.Treeview.Heading",font=("Segoe UI",10,"bold"))
        super().__init__(parent,columns=list(self.labels),show="headings",selectmode="browse",
                         style="Sources.Treeview",height=12)
        self.tag_configure("odd",background="#eff5f9")
        self.tag_configure("off",foreground="#667383")
        for col,label in self.labels.items():
            self.heading(col,text=self.symbols.get(col,label))
            self.column(col,anchor="w" if col in self.weights else "center",
                        width=60,minwidth=22,stretch=False)
        legend = ttk.Frame(parent)
        legend.pack(side="bottom",fill="x",pady=(6,0))
        for col,symbol in self.symbols.items():
            ttk.Label(legend,text=symbol+" "+self.labels[col],foreground="#285477").pack(side="left",padx=6)
        ttk.Label(legend,text="✓ "+tr("yes","Yes")+"    – "+tr("no","No")).pack(side="right",padx=5)
        bar = ttk.Scrollbar(parent,orient="vertical",command=self.yview)
        bar.pack(side="right",fill="y")
        self.configure(yscrollcommand=bar.set)
        self.pack(fill="both",expand=True)
        self.bind("<Configure>",self._resize)
        self.bind("<Motion>",self._motion)
        self.bind("<Leave>",self._leave)
        for event in ("<ButtonPress>", "<MouseWheel>", "<Unmap>", "<Escape>"):
            self.bind(event,self._close)

    def clear(self):
        self._close()
        self.delete(*self.get_children())
        self.rows.clear()

    def add(self,idx,src,events,live):
        iid = str(idx)
        row = dict(sim=(src.get("sim") or "evo").upper(), name=src.get("name") or "",
                   path=src.get("path") or "", prequal=" | ".join(events),
                   announce=src.get("announce_name") or "", enabled=src.get("enabled",True),
                   record=src.get("announce_records"),session=src.get("session_notify_enabled"),
                   license=src.get("license_enabled"), live=live,server_log=src.get("server_log_path"),
                   webhook=bool(src.get("discord_webhook_url")))
        self.rows[iid] = row
        tags = (["odd"] if idx%2 else []) + ([] if row["enabled"] else ["off"])
        self.insert("","end",iid=iid,tags=tags)
        self._render(iid,row)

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

    def _render(self,iid,row):
        for col,value in row.items():
            if col in self.symbols:
                text = "✓" if value else "–"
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
        if iid and col in self.symbols:
            value = self.labels[col]+": "+(str(value) if copyable else self.states[bool(value)])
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
