import json
import socket
import sys
import threading
import queue
import webbrowser
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .core.config import load_config, save_config, DEFAULT_WOACC_API_KEY, CONFIG_PATH
from .core.translations import available_languages, load_vocabulary, DEFAULT_LANGUAGE
from .core.database import Database
from .core.importer import Importer
from .core.security import hash_password
from .core.server_log import is_live_leaderboard_enabled
from .core.source_discovery import sync_managed_sources
from . import __version__
from .runtime import TrackerRuntime
from .windows_service import service_status, service_config_path, run_service_action


WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS_RUN_VALUE = "WOACC Tracker"


class TrackerDesktop:
    def __init__(self, root: tk.Tk):
        self.root = root
        self._ui_thread = threading.get_ident()
        self.root.title(f"WOACC Tracker v{__version__}")
        self.root.geometry("1150x760")
        self.cfg = load_config()
        self._saved_settings = deepcopy(self.cfg)
        self._settings_revision = 0
        self._service_restart_required = False
        if sync_managed_sources(self.cfg):
            self._persist_settings()
        self._sync_windows_autostart(bool(self.cfg.get("auto_start_tracker", False)))
        self.languages = available_languages()
        self.lang = (self.cfg.get("language") or DEFAULT_LANGUAGE).lower()
        if self.lang not in self.languages:
            self.lang = DEFAULT_LANGUAGE
        self.vocab = load_vocabulary(self.lang)
        self.db = Database(self.cfg["database_path"])
        self.db.init_schema()
        self.importer = Importer(self.db, self._log_safe)
        self.monitor = None
        self.httpd = None
        self.server_thread = None
        self.running = False
        self.runtime = None
        self._service_busy = False
        self._local_stop_busy = False
        self._close_after_stop = False
        self._manual_import_running = False
        self._build_ui()
        self._load_sources_to_tree()
        self._log(self._t("desktop_ready", "Application ready"))
        self.root.after(700, self._auto_start_tracker_if_enabled)
        self.root.after(5000, self._poll_service_status)
        self.root.after(15000, self._refresh_managed_sources)


    def _t(self, key: str, default: str = None) -> str:
        return str(self.vocab.get(key, default if default is not None else key))

    def _language_values(self):
        return [f"{code} - {name}" for code, name in self.languages.items()]

    def _language_display(self, code: str) -> str:
        return f"{code} - {self.languages.get(code, code.upper())}"

    def _language_from_display(self, value: str) -> str:
        return (value.split(" - ", 1)[0] or DEFAULT_LANGUAGE).strip().lower()

    def _on_language_change(self, event=None):
        new_lang = self._language_from_display(self.language_var.get())
        if new_lang not in self.languages or new_lang == self.lang:
            return
        self.lang = new_lang
        self.cfg["language"] = new_lang
        self._persist_settings()
        self.vocab = load_vocabulary(new_lang)
        self._build_ui()
        self._load_sources_to_tree()
        self.refresh_stats()
        if self.running:
            self.status_var.set(self._t("desktop_status_active", "ACTIVE"))
        self._log(self._t("desktop_language_saved", "Language saved"))

    def _log_safe(self, msg: str):
        try:
            self._log(msg)
        except Exception:
            print(msg)

    def _build_ui(self):
        for child in self.root.winfo_children():
            child.destroy()
        self.root.title(f"{self._t('desktop_window_title', 'WOACC Tracker')} v{__version__}")
        self.status_var = tk.StringVar(value=self._t("desktop_status_stopped", "STOPPED"))
        top = ttk.Frame(self.root, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="WOACC Tracker", font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Label(top, textvariable=self.status_var, foreground="red", font=("Segoe UI", 12, "bold")).pack(side="right")

        # Native Windows notebook tabs ignore background colors.
        ttk.Style(self.root).layout("Tracker.TNotebook.Tab", [])
        self._restart_banner = tk.Frame(self.root, background="#fff2cd")
        self._restart_button = ttk.Button(
            self._restart_banner, text=self._t("desktop_service_restart", "Restart service"),
            command=lambda: self._service_action("restart"),
        )
        self._restart_button.pack(side="right", padx=8, pady=5)
        tk.Label(
            self._restart_banner, background="#fff2cd", foreground="#614500", anchor="w",
            text=self._t("desktop_service_restart_required", "Settings saved. Restart the Windows service to apply them."),
        ).pack(side="left", fill="x", expand=True, padx=8, pady=5)
        tab_bar = self._tab_bar = tk.Frame(self.root, background="#eef1f4")
        tab_bar.pack(fill="x", padx=10, pady=(8, 0))
        nb = ttk.Notebook(self.root, style="Tracker.TNotebook")
        nb.pack(fill="both", expand=True, padx=10, pady=8)
        self.tab_main = ttk.Frame(nb, padding=10)
        self.tab_evo = ttk.Frame(nb, padding=10)
        self.tab_acc = ttk.Frame(nb, padding=10)
        self.tab_sources = ttk.Frame(nb, padding=10)
        self.tab_theme = ttk.Frame(nb, padding=10)
        self.tab_logs = ttk.Frame(nb, padding=10)
        nb.add(self.tab_main, text=self._t("desktop_tab_general", "General"))
        nb.add(self.tab_evo, text="EVO")
        nb.add(self.tab_acc, text="ACC")
        nb.add(self.tab_sources, text=self._t("desktop_tab_sources", "Monitored folders"))
        nb.add(self.tab_theme, text=self._t("desktop_tab_theme", "Web theme"))
        nb.add(self.tab_logs, text=self._t("logs", "Logs"))
        from .competition import Competition
        self.competition = Competition(self, nb)

        selected_tab = tk.IntVar(value=0)
        tab_colors = (
            ("#e1e9f5", "#28558b"),
            ("#d9f2e5", "#17613e"),
            ("#fbe1e3", "#a12b37"),
            ("#e0eef5", "#235e78"),
            ("#eee3f5", "#704785"),
            ("#e5e8ec", "#45515f"),
            ("#fff2cd", "#795600"),
            ("#d5f3f0", "#16635e"),
        )
        tab_buttons = []
        for index, (background, accent) in enumerate(tab_colors):
            button = tk.Radiobutton(
                tab_bar, text=nb.tab(index, "text"), variable=selected_tab,
                value=index, indicatoron=False, font=("Segoe UI", 10, "bold"),
                background=background, foreground=accent, selectcolor=accent,
                activebackground=background, activeforeground=accent,
                relief="flat", offrelief="flat", borderwidth=0,
                padx=14, pady=8, highlightthickness=1, highlightbackground=background,
                highlightcolor=accent, command=lambda i=index: nb.select(i),
            )
            button.pack(side="left", padx=(0, 3))
            tab_buttons.append(button)

        def update_tab_colors(event=None):
            current = nb.index(nb.select())
            selected_tab.set(current)
            for index, button in enumerate(tab_buttons):
                background, accent = tab_colors[index]
                button.configure(
                    foreground="white" if index == current else accent,
                    activebackground=accent if index == current else background,
                    activeforeground="white" if index == current else accent,
                )

        nb.bind("<<NotebookTabChanged>>", update_tab_colors)
        update_tab_colors()

        self._build_main_tab()
        self._build_sim_tab(self.tab_evo, "evo")
        self._build_sim_tab(self.tab_acc, "acc")
        self._build_sources_tab()
        self._build_theme_tab()
        self._build_logs_tab()
        self._refresh_restart_banner()

    def _build_main_tab(self):
        frm = self.tab_main
        general = ttk.LabelFrame(frm, text=self._t("desktop_configuration", "Configuration"), padding=12)
        general.pack(fill="x")
        self.community_var = tk.StringVar(value=self.cfg.get("community_name", "WOACC Tracker"))
        self.port_var = tk.IntVar(value=int(self.cfg.get("port", 5055)))
        self.remote_var = tk.BooleanVar(value=bool(self.cfg.get("remote_access")))
        self.public_url_var = tk.StringVar(value=self.cfg.get("public_url", ""))
        self.base_path_var = tk.StringVar(value=self.cfg.get("base_path", ""))
        self.password_enabled_var = tk.BooleanVar(value=bool(self.cfg.get("password_enabled")))
        self.woacc_share_var = tk.BooleanVar(value=bool(self.cfg.get("woacc_api_enabled", True)))
        self.auto_start_tracker_var = tk.BooleanVar(value=bool(self.cfg.get("auto_start_tracker", False)))
        self.password_var = tk.StringVar(value="")
        self.scan_interval_var = tk.IntVar(value=int(self.cfg.get("scan_interval_sec", 10)))
        self.language_var = tk.StringVar(value=self._language_display(self.lang))
        self.mode_var = tk.StringVar(value=self.cfg.get("tracker_mode", "evo"))
        self.default_sim_var = tk.StringVar(value=self.cfg.get("default_sim", "evo"))

        opening_sim = ttk.Frame(general)
        ttk.Label(opening_sim, text=self._t("desktop_default_sim", "Opening view (both mode)")).pack(side="left", padx=(0, 8))
        ttk.Radiobutton(opening_sim, text="EVO", variable=self.default_sim_var, value="evo").pack(side="left", padx=(0, 5))
        ttk.Radiobutton(opening_sim, text="ACC", variable=self.default_sim_var, value="acc").pack(side="left")
        opening_sim.grid(row=0, column=2, sticky="w", padx=8)

        language_combo = ttk.Combobox(general, textvariable=self.language_var, values=self._language_values(), width=24, state="readonly")
        language_combo.bind("<<ComboboxSelected>>", self._on_language_change)
        rows = [
            (self._t("desktop_tracker_mode", "Tracker mode"), ttk.Combobox(general, textvariable=self.mode_var, values=("evo", "acc", "both"), width=12, state="readonly")),
            (self._t("desktop_community_name", "Community name"), ttk.Entry(general, textvariable=self.community_var, width=55)),
            (self._t("desktop_web_port", "Web app port"), ttk.Entry(general, textvariable=self.port_var, width=12)),
            (self._t("desktop_scan_interval", "Scan interval (sec)"), ttk.Entry(general, textvariable=self.scan_interval_var, width=12)),
            (self._t("desktop_public_url", "Optional public URL"), ttk.Entry(general, textvariable=self.public_url_var, width=55)),
            (self._t("desktop_base_path", "Reverse proxy base path"), ttk.Entry(general, textvariable=self.base_path_var, width=24)),
            (self._t("language", "Language"), language_combo),
        ]
        for i, (label, widget) in enumerate(rows):
            ttk.Label(general, text=label).grid(row=i, column=0, sticky="w", pady=5)
            widget.grid(row=i, column=1, sticky="w", pady=5, padx=8)
        ttk.Label(general, text=self._t("desktop_base_path_hint", "e.g. /tracker if you use Caddy under https://domain/tracker")).grid(row=5, column=2, sticky="w", pady=5)
        ttk.Checkbutton(general, text=self._t("desktop_remote_access", "Remote / LAN access (bind 0.0.0.0)"), variable=self.remote_var).grid(row=7, column=1, sticky="w", pady=5)
        ttk.Checkbutton(general, text=self._t("desktop_woacc_share", "Share data with WOACC (Bridge API enabled)"), variable=self.woacc_share_var).grid(row=8, column=1, sticky="w", pady=5)
        ttk.Label(general, text=self._t("desktop_woacc_share_hint", "Enabled by default. Disable only if you do not want ACC_JSON_Monitor_Plus 2 to import this tracker.")).grid(row=8, column=2, sticky="w", pady=5)
        ttk.Checkbutton(
            general,
            text=self._t("desktop_auto_start_tracker", "Start tracker automatically when the app opens"),
            variable=self.auto_start_tracker_var,
            command=self._on_auto_start_toggle,
        ).grid(row=9, column=1, sticky="w", pady=5)
        ttk.Checkbutton(general, text=self._t("desktop_password_protect", "Protect web app with password"), variable=self.password_enabled_var).grid(row=10, column=1, sticky="w", pady=5)
        ttk.Label(general, text=self._t("desktop_new_password", "New password (leave empty to keep current)")).grid(row=11, column=0, sticky="w", pady=5)
        ttk.Entry(general, textvariable=self.password_var, show="*", width=35).grid(row=11, column=1, sticky="w", pady=5, padx=8)

        service_box = ttk.LabelFrame(frm, text=self._t("desktop_windows_service", "Windows service"), padding=8)
        service_box.pack(fill="x", pady=(8, 0))
        self.service_status_var = tk.StringVar()
        ttk.Label(service_box, textvariable=self.service_status_var).pack(side="left", padx=5)
        for action, key, fallback in (
            ("install", "desktop_service_install", "Install and start"),
            ("restart", "desktop_service_restart", "Restart service"),
            ("remove", "desktop_service_remove", "Remove service"),
        ):
            ttk.Button(service_box, text=self._t(key, fallback),
                       command=lambda a=action: self._service_action(a)).pack(side="left", padx=5)
        self._refresh_service_status()

        actions = ttk.LabelFrame(frm, text=self._t("desktop_actions", "Actions"), padding=12)
        actions.pack(fill="x", pady=12)
        ttk.Button(actions, text=self._t("desktop_start_tracker", "🟢 Start Tracker"), command=self.start_tracker).pack(side="left", padx=5)
        ttk.Button(actions, text=self._t("desktop_stop_tracker", "🔴 Stop Tracker"), command=self.stop_tracker).pack(side="left", padx=5)
        ttk.Button(actions, text=self._t("desktop_open_web", "🌐 Open Web App"), command=self.open_web).pack(side="left", padx=5)
        ttk.Button(actions, text=self._t("desktop_open_logs", "📄 Open Logs"), command=self.open_logs).pack(side="left", padx=5)
        ttk.Button(actions, text=self._t("desktop_join_woacc", "🌍 Entra nella community WOACC"), command=self.open_woacc_community).pack(side="left", padx=5)
        ttk.Button(actions, text=self._t("desktop_import_now", "📥 Import now"), command=self.manual_import).pack(side="left", padx=5)
        ttk.Button(actions, text=self._t("desktop_save_settings", "💾 Save settings"), command=self.save_settings).pack(side="left", padx=5)

        urls = ttk.LabelFrame(frm, text="URL", padding=12)
        urls.pack(fill="x", pady=5)
        self.urls_text = tk.Text(urls, height=5, wrap="word")
        self.urls_text.pack(fill="x")
        self._update_urls()

        stats = ttk.LabelFrame(frm, text=self._t("desktop_database_status", "Database status"), padding=12)
        stats.pack(fill="x", pady=8)
        self.stats_var = tk.StringVar(value="")
        ttk.Label(stats, textvariable=self.stats_var).pack(anchor="w")
        ttk.Button(stats, text=self._t("desktop_refresh_status", "Refresh status"), command=self.refresh_stats).pack(anchor="w", pady=6)
        self.refresh_stats()



    def _build_sources_tab(self):
        top = ttk.Frame(self.tab_sources)
        top.pack(fill="x", pady=(0, 8))

        ttk.Button(top,text=self._t("desktop_edit_name", "✏️ Edit name"),command=self.edit_source_name).pack(side="left", padx=4)
        ttk.Button(top,text=self._t("desktop_remove", "❌ Remove"),command=self.remove_source).pack(side="left", padx=4)
        ttk.Button(top,text=self._t("desktop_toggle", "Enable/Disable"),command=self.toggle_source).pack(side="left", padx=4)
        ttk.Button(top,text=self._t("desktop_toggle_live_leaderboard", "Live leaderboard ON/OFF"),command=self.toggle_source_live_leaderboard).pack(side="left", padx=4)
        ttk.Button(top,text=self._t("desktop_select_server_log", "Edit log path"),command=self.set_source_server_log).pack(side="left", padx=4)
        maintenance = ttk.Menubutton(top, text=self._t("desktop_maintenance", "Maintenance"))
        maintenance_menu = tk.Menu(maintenance, tearoff=False)
        maintenance_menu.add_command(
            label=self._t("desktop_sync_server_log", "Sync server log"),
            command=self.sync_source_server_log,
        )
        maintenance.configure(menu=maintenance_menu)
        maintenance.pack(side="left", padx=4)

        ttk.Button(
            top,
            text=self._t("desktop_setup_discord", "🔗 Setup Discord"),
            command=self.setup_discord_source
        ).pack(side="left", padx=4)

        ttk.Button(top,text=self._t("community_manage","Community records"),
                   command=self.manage_community_records).pack(side="left",padx=4)
        self.weekly_recap_status_var = tk.StringVar()
        self._update_weekly_recap_status()
        self.source_events = tk.StringVar()
        status = ttk.Frame(self.tab_sources)
        status.pack(side="bottom",fill="x",pady=(6,0))
        ttk.Label(status,textvariable=self.weekly_recap_status_var).pack(side="right")
        ttk.Label(status,textvariable=self.source_events,wraplength=680).pack(side="left")
        from .source_table import SourceTable
        self.sources_tree = SourceTable(self.tab_sources,self._t)
        self.sources_tree.bind("<<TreeviewSelect>>",self._show_source_events,add="+")

    def _show_source_events(self, event=None):
        selection = self.sources_tree.selection()
        names = self.sources_tree.rows[selection[0]]["prequal"] if selection else ""
        self.source_events.set(f"{self._t('prequal','Prequalifying')}: {names}" if names else "")

    def _build_sim_tab(self, frame, sim: str):
        key = "evo_manager_path" if sim == "evo" else "accweb_path"
        label = "EVO Web Server Manager" if sim == "evo" else "ACCweb"
        var = tk.StringVar(value=self.cfg.get(key) or "")
        if sim == "evo":
            self.evo_manager_var = var
        else:
            self.accweb_var = var
        box = ttk.LabelFrame(frame, text=label, padding=12)
        box.pack(fill="x")
        ttk.Label(box, text=self._t("desktop_manager_folder", "Manager folder")).grid(row=0, column=0, sticky="w")
        ttk.Entry(box, textvariable=var, width=90).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(box, text=self._t("desktop_browse", "Browse"), command=lambda: self._browse_manager(var)).grid(row=0, column=2)
        ttk.Button(box, text=self._t("desktop_sync_managed", "Sync servers"), command=self._sync_sources_from_ui).grid(row=1, column=1, sticky="w", pady=10)
        ttk.Button(box, text=self._t("desktop_add_manual", "Add results folder"), command=lambda: self.add_source(sim)).grid(row=1, column=2, sticky="w", pady=10)
        box.columnconfigure(1, weight=1)
        ttk.Label(frame, text=self._t("desktop_evo_manager_hint" if sim == "evo" else "desktop_accweb_hint",
            "Server folders are detected automatically.")).pack(anchor="w", pady=12)

    def _browse_manager(self, var):
        chosen = filedialog.askdirectory(title="Select manager folder")
        if chosen:
            var.set(chosen)

    def _sync_sources_from_ui(self):
        self.cfg["evo_manager_path"] = self.evo_manager_var.get().strip()
        self.cfg["accweb_path"] = self.accweb_var.get().strip()
        if sync_managed_sources(self.cfg):
            self._persist_settings()
            self._load_sources_to_tree()
        self._log("Managed servers synchronized")

    def _refresh_managed_sources(self):
        if sync_managed_sources(self.cfg):
            self._persist_settings()
            self._load_sources_to_tree()
        self.root.after(15000, self._refresh_managed_sources)

    def _build_theme_tab(self):
        from tkinter import colorchooser
        from .core.config import DEFAULT_CONFIG

        defaults = DEFAULT_CONFIG["theme"].copy()
        defaults["community_color"] = defaults["text"]
        theme = self.cfg.get("theme", {})
        tab = self.tab_theme
        t = self._t
        self.theme_vars = values = {
            k: tk.StringVar(tab, value=theme.get(k) or v) for k, v in defaults.items()
        }
        if not theme.get("community_color"):
            values["community_color"].set(values["text"].get())
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(1, weight=1)
        typography = ttk.Frame(tab)
        typography.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        font_presets = [
            "Segoe UI, Arial, sans-serif",
            "Arial, sans-serif",
            "Verdana, sans-serif",
            "Tahoma, sans-serif",
            "Trebuchet MS, sans-serif",
            "Roboto, Arial, sans-serif"
        ]

        ttk.Label(typography, text=t("desktop_font", "Font")).pack(side="left")
        ttk.Combobox(typography, textvariable=values["font_family"], values=font_presets,
                     width=32).pack(side="left", padx=(8, 20))
        ttk.Label(typography, text=t("desktop_font_size", "Font size")).pack(side="left")
        ttk.Spinbox(typography, from_=8, to=48, width=5, textvariable=values["font_size"]).pack(side="left", padx=8)
        ttk.Label(typography, text="px").pack(side="left")
        community_label = t("desktop_community_name", "Community name")
        ttk.Separator(typography, orient="vertical").pack(side="left", fill="y", padx=18)
        ttk.Label(typography, text=community_label).pack(side="left")
        ttk.Spinbox(typography, from_=12, to=72, width=5, textvariable=values["community_size"]).pack(side="left", padx=8)
        ttk.Label(typography, text="px").pack(side="left")

        palette = ttk.LabelFrame(tab, text=t("theme_colors", "Colors"), padding=12)
        palette.grid(row=1, column=0, sticky="ns", padx=(0, 14))
        preview = ttk.LabelFrame(tab, text=t("theme_preview", "Preview"), padding=8)
        preview.grid(row=1, column=1, sticky="nsew")
        fields = [
            ("background", self._t("desktop_background", "Background")),
            ("card", self._t("desktop_card", "Card")),
            ("card2", self._t("desktop_secondary_card", "Secondary card")),
            ("line", self._t("desktop_lines", "Lines")),
            ("text", self._t("desktop_text", "Text")),
            ("muted", self._t("desktop_muted_text", "Secondary text")),
            ("accent", self._t("desktop_accent", "Accent")),
            ("danger", self._t("desktop_error", "Error")),
            ("warn", self._t("desktop_warning", "Warning")),
        ]

        def rgb(key):
            try:
                channels = tab.winfo_rgb(values[key].get())
            except tk.TclError:
                channels = tab.winfo_rgb(defaults[key])
            return tuple(c // 257 for c in channels)

        def choose(key, title):
            _, color = colorchooser.askcolor(rgb(key), parent=tab, title=title)
            if color:
                values[key].set(color)

        swatches = {}
        row = 0
        for key, label in fields:
            if key in ("text", "accent"):
                ttk.Separator(palette).grid(row=row, columnspan=2, sticky="ew", pady=6)
                row += 1
            ttk.Label(palette, text=label).grid(row=row, column=0, sticky="w", padx=(0, 18))
            button = tk.Button(palette, width=21, cursor="hand2", relief="solid", bd=1, pady=4,
                               command=lambda k=key, title=label: choose(k, title))
            button.grid(row=row, column=1, pady=3)
            swatches[key] = button
            row += 1

        title_button = tk.Button(typography, width=21, cursor="hand2", relief="solid", bd=1, pady=4,
                                 command=lambda: choose("community_color", community_label))
        title_button.pack(side="left", padx=10)
        swatches["community_color"] = title_button
        positions = ("left","center","right")
        if values["community_align"].get() not in positions:
            values["community_align"].set("left")
        placement = ttk.Combobox(typography,state="readonly",width=11,
                                 values=[t("align_"+p) for p in positions])
        placement.pack(side="left")
        placement.current(positions.index(values["community_align"].get()))
        placement.bind("<<ComboboxSelected>>",lambda _:values["community_align"].set(positions[placement.current()]))
        canvas = tk.Canvas(preview, width=1, height=1, highlightthickness=0)
        scroll = ttk.Scrollbar(preview,command=canvas.yview)
        scroll.pack(side="right",fill="y")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.bind("<MouseWheel>",lambda e:canvas.yview_scroll(-int(e.delta/120),"units"))
        canvas.pack(fill="both", expand=True)

        def refresh(*_):
            for key, button in swatches.items():
                r, g, b = rgb(key)
                color = f"#{r:02x}{g:02x}{b:02x}"
                ink = "black" if 299*r + 587*g + 114*b >= 140000 else "white"
                button.configure(bg=color, activebackground=color, fg=ink, activeforeground=ink,
                                 text=f"RGB   {r}   {g}   {b}")
            draw()

        def draw(event=None):
            c = {key: button.cget("background") for key, button in swatches.items()}
            family = values["font_family"].get().split(",")[0].strip(" '\"") or "Segoe UI"
            try:
                size = max(8, min(48, int(values["font_size"].get())))
            except ValueError:
                size = defaults["font_size"]
            w, h = canvas.winfo_width(), canvas.winfo_height()
            canvas.delete("all")
            canvas.configure(bg=c["background"])
            if w < 220 or h < 190:
                return
            size = max(9,min(round(size*.85), w//42, h//27))
            sim = self.mode_var.get() if self.mode_var.get() in ("acc","evo") else self.default_sim_var.get()
            samples = [src["name"] for src in self.cfg.get("sources", [])
                       if src.get("sim","evo")==sim and src.get("enabled",True) and src.get("name")]
            samples.extend(["Free Practice","Race Weekend"])

            def label(x,y,text,color="text",bold=False,anchor="w",limit=None):
                item = canvas.create_text(x,y,text=text,fill=c[color],anchor=anchor,
                                          font=(family,-size,"bold" if bold else "normal"))
                if limit:
                    while len(text)>1 and canvas.bbox(item)[2]-canvas.bbox(item)[0]>limit:
                        text = text[:-1]
                        canvas.itemconfigure(item,text=text+"…")

            def box(x,y,right,bottom,bg="card"):
                canvas.create_rectangle(x,y,right,bottom,fill=c[bg],outline=c["line"])

            box(0,0,w,2.6*size,"card2")
            label(15,1.3*size,"WOACC Tracker","accent",True)
            if w>560:
                label(w/2,1.3*size,"    ".join(t(k) for k in ("home","servers","sessions","leaderboard")),
                      "muted",anchor="center",limit=w-330)
            label(w-15,1.3*size,"EVO   /   ACC","muted",anchor="e")
            try:
                title_size = max(12,min(72,int(values["community_size"].get())))
            except ValueError:
                title_size = defaults["community_size"]
            align = values["community_align"].get()
            x,anchor = {"left":(16,"nw"),"center":(w/2,"n"),"right":(w-16,"ne")}[align]
            title = canvas.create_text(x,2.6*size+10,anchor=anchor,width=w-32,justify=align,
                                       text=self.community_var.get().strip() or "WOACC Tracker",
                                       fill=c["community_color"],font=(family,-title_size,"bold"))
            y = canvas.bbox(title)[3]+size
            label(16,y,t("acc_results_dashboard" if sim=="acc" else "evo_results_dashboard"),"muted",limit=w-32)
            summary = "      ".join(f"{t(k)}: {v}" for k,v in (("detected_servers",2),("imported_sessions",32),("tracks",2),("last_session","18:24")))
            label(16,y+2*size,summary,limit=w-32)
            y += 3.3*size
            tracks = ("Spa-Francorchamps","Monza")
            box(10,y,w-10,y+8*size)
            label(22,y+1.4*size,t("available_servers"),bold=True,limit=w-140)
            label(w-22,y+1.4*size,t("view_all"),"accent",anchor="e")
            for i in range(2):
                x = 20+i*(w-30)/2
                width = (w-50)/2
                box(x,y+2.6*size,x+width,y+7.3*size,"card2")
                label(x+9,y+3.9*size,samples[i],bold=True,limit=width-18)
                label(x+9,y+5.9*size,tracks[i],"accent",True,limit=width-18)
            y += 9*size
            box(10,y,w-10,y+8.5*size)
            label(22,y+1.4*size,t("latest_sessions"),bold=True,limit=w-140)
            label(w-22,y+1.4*size,t("view_all"),"accent",anchor="e")
            for i,row in enumerate([(t("date"),t("server"),t("track"),t("best_lap")),
                                    ("18:24",samples[0],tracks[0],"2:17.364"),
                                    ("17:52",samples[1],tracks[1],"1:47.280")]):
                baseline = y+(3.4+i*1.9)*size
                canvas.create_line(22,baseline+size,w-22,baseline+size,fill=c["line"])
                for text,pos,width in zip(row,(0,.15,.54,.81),(.15,.39,.27,.19)):
                    label(22+pos*(w-44),baseline,text,"muted" if not i else "text",not i,limit=width*(w-44)-6)
            canvas.configure(scrollregion=canvas.bbox("all"))

        def restore():
            placement.current(0)
            for key, var in values.items():
                var.set(defaults[key])

        for var in values.values():
            var.trace_add("write", refresh)
        self.community_var.trace_add("write", refresh)
        self.default_sim_var.trace_add("write", refresh)
        self.mode_var.trace_add("write", refresh)
        canvas.bind("<Configure>", draw)
        refresh()
        actions = ttk.Frame(tab)
        actions.grid(row=2, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(actions, text=t("theme_defaults", "Restore defaults"), command=restore).pack(side="left")
        ttk.Button(actions, text=t("desktop_save_theme", "Save theme"), command=self.save_settings).pack(side="right")

        
    def _build_logs_tab(self):
        self.log_text = tk.Text(self.tab_logs, wrap="word")
        self.log_text.pack(fill="both", expand=True)

    def _log(self, msg: str):
        if threading.get_ident() != self._ui_thread:
            self.root.after(0, self._log, msg)
            return
        self.log_text.insert("end", msg + "\n")
        self.log_text.see("end")

    def _load_sources_to_tree(self):
        self.sources_tree.clear()
        self.source_events.set("")
        events = {}
        for sim,raw in self.db.query("SELECT sim,settings FROM prequal_events WHERE enabled=1 ORDER BY id DESC"):
            event = json.loads(raw)
            for sid in event["sources"]:
                events.setdefault((sim,sid),[]).append(event["name"])
        paths = {(sim,Path(path)):names for sid,sim,path in self.db.query("SELECT id,sim,path FROM import_sources")
                 if (names:=events.get((sim,sid)))} if events else {}

        for idx, src in enumerate(self.cfg.get("sources", [])):

            names = paths.get((src.get("sim") or "evo",Path(src.get("path","")).resolve()),[]) if paths else []
            self.sources_tree.add(idx,src,names,is_live_leaderboard_enabled(src))
        self.sources_tree.refresh_view()

    def save_settings(self):
        self.cfg["tracker_mode"] = self.mode_var.get() if self.mode_var.get() in {"evo", "acc", "both"} else "evo"
        self.cfg["default_sim"] = self.default_sim_var.get() if self.default_sim_var.get() in {"evo", "acc"} else "evo"
        self.cfg["evo_manager_path"] = self.evo_manager_var.get().strip()
        self.cfg["accweb_path"] = self.accweb_var.get().strip()
        sync_managed_sources(self.cfg)
        self.cfg["community_name"] = self.community_var.get().strip() or "WOACC Tracker"
        self.cfg["port"] = int(self.port_var.get())
        self.cfg["remote_access"] = bool(self.remote_var.get())
        self.cfg["public_url"] = self.public_url_var.get().strip()
        self.cfg["base_path"] = self.base_path_var.get().strip()
        self.cfg["password_enabled"] = bool(self.password_enabled_var.get())
        self.cfg["woacc_api_enabled"] = bool(self.woacc_share_var.get())
        self.cfg["auto_start_tracker"] = bool(self.auto_start_tracker_var.get())
        self._sync_windows_autostart(self.cfg["auto_start_tracker"])
        self.cfg["woacc_api_key"] = (self.cfg.get("woacc_api_key") or DEFAULT_WOACC_API_KEY).strip() or DEFAULT_WOACC_API_KEY
        self.cfg["scan_interval_sec"] = int(self.scan_interval_var.get())
        self.cfg["language"] = self._language_from_display(self.language_var.get())
        self.cfg.setdefault("theme", {})
        for k, v in self.theme_vars.items():
            val = v.get().strip()
            if k == "community_size":
                try:
                    val = max(12, min(72, int(val)))
                except ValueError:
                    val = 34
                v.set(str(val))
            self.cfg["theme"][k] = int(val) if k == "font_size" and val.isdigit() else val
        if self.password_var.get():
            self.cfg["password_hash"] = hash_password(self.password_var.get())
            self.password_var.set("")
        if self.cfg["password_enabled"] and not self.cfg.get("password_hash"):
            messagebox.showwarning(self._t("desktop_missing_password", "Missing password"), self._t("desktop_missing_password_detail", "You enabled password protection, but no password is set."))
        self._persist_settings()
        self._update_urls()
        self._log(self._t("desktop_settings_saved", "Settings saved"))

    def _windows_autostart_command(self) -> str:
        if getattr(sys, "frozen", False):
            return f'"{Path(sys.executable).resolve()}"'
        python_path = Path(sys.executable).resolve()
        script_path = Path(__file__).resolve().parents[1] / "run_tracker.py"
        return f'"{python_path}" "{script_path}"'

    def _sync_windows_autostart(self, enabled: bool) -> None:
        if sys.platform != "win32":
            return
        if service_status() != "not_installed":
            enabled = False
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                WINDOWS_RUN_KEY,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                if enabled:
                    winreg.SetValueEx(key, WINDOWS_RUN_VALUE, 0, winreg.REG_SZ, self._windows_autostart_command())
                else:
                    try:
                        winreg.DeleteValue(key, WINDOWS_RUN_VALUE)
                    except FileNotFoundError:
                        pass
        except Exception as exc:
            self._log_safe(f"Windows autostart configuration error: {exc}")

    def _on_auto_start_toggle(self) -> None:
        enabled = bool(self.auto_start_tracker_var.get())
        self.cfg["auto_start_tracker"] = enabled
        self._sync_windows_autostart(enabled)
        self._persist_settings(notify_service=False)
        self._log(self._t("desktop_settings_saved", "Settings saved"))

    def add_source(self, sim="evo"):
        path = filedialog.askdirectory(title=f"Select {sim.upper()} results folder")
        if not path:
            return

        name = simpledialog.askstring(
            self._t("desktop_source_name", "Source name"),
            self._t("desktop_source_name_prompt", "Source name:"),
            initialvalue=Path(path).name
        ) or Path(path).name

        server_log_path = ""
        if sim == "evo":
            inferred = Path(path).parent / "serverConfig" / "Assetto Corsa EVO Server.txt"
            if inferred.is_file():
                server_log_path = str(inferred)
            else:
                server_log_path = filedialog.askopenfilename(
                    title=self._t("desktop_select_server_log_file", "Select Assetto Corsa EVO Server.txt"),
                    initialdir=str(Path(path).parent),
                    filetypes=[("Assetto Corsa EVO Server.txt", "Assetto Corsa EVO Server.txt"), ("Text files", "*.txt"), ("All files", "*.*")]
                )
        else:
            inferred = Path(path).parent / "log" / "server.log"
            if inferred.is_file():
                server_log_path = str(inferred)
            else:
                server_log_path = filedialog.askopenfilename(
                    title="Select ACC server.log",
                    initialdir=str(Path(path).parent),
                    filetypes=[("ACC server log", "*.log"), ("All files", "*.*")],
                )
        if sim == "evo" and server_log_path:
            self._offer_server_log_sync(server_log_path)

        self.cfg.setdefault("sources", []).append({
            "name": name,
            "sim": sim,
            "path": path,
            "enabled": True,
            "server_log_path": server_log_path or "",
            "live_leaderboard_enabled": sim == "acc" and bool(server_log_path),

            "announce_records": False,
            "announce_name": name,
            "discord_webhook_url": "",
            "record_window_started_at": "",

            "session_notify_enabled": False,
            "session_notify_webhook_url": "",
            "session_notify_mode": "simple",
            "session_notify_started_at": "",
            "license_enabled": False,
            "license_webhook_url": "",
            "license_started_at": "",
            "license_levels": []
        })

        self._persist_settings()
        self._load_sources_to_tree()

    def set_source_server_log(self):
        idx = self._selected_source_index()
        if idx is None:
            messagebox.showwarning(
                self._t("desktop_no_source_selected", "No server selected"),
                self._t("desktop_select_source_first", "Select a server/folder first.")
            )
            return
        current = self.cfg["sources"][idx].get("server_log_path") or ""
        initial_dir = str(Path(current).parent) if current else str(Path(self.cfg["sources"][idx].get("path", "")).parent)
        is_acc = self.cfg["sources"][idx].get("sim") == "acc"
        path = filedialog.askopenfilename(
            title="Select ACC server.log" if is_acc else self._t("desktop_select_server_log_file", "Select Assetto Corsa EVO Server.txt"),
            initialdir=initial_dir,
            filetypes=[("ACC server log", "*.log"), ("All files", "*.*")] if is_acc else
                      [("Assetto Corsa EVO Server.txt", "Assetto Corsa EVO Server.txt"), ("Text files", "*.txt"), ("All files", "*.*")]
        )
        if not path:
            return
        self.cfg["sources"][idx]["server_log_path"] = path
        self._persist_settings()
        self._load_sources_to_tree()
        self._log(self._t("desktop_server_log_saved", "Server log saved"))

    def _server_log_backup_path(self, path: Path) -> Path:
        for index in range(1, 10000):
            backup = path.with_name(f"{path.stem}_{index:03d}{path.suffix}")
            if not backup.exists():
                return backup
        raise RuntimeError(self._t("desktop_server_log_backup_limit", "Too many server log backup files."))

    def _sync_server_log_path(self, log_path: str) -> bool:
        path = Path(log_path)
        if not path.exists() or not path.is_file():
            messagebox.showwarning(
                self._t("desktop_server_log_missing", "Server log missing"),
                self._t("desktop_server_log_missing_detail", "The selected server log file does not exist.")
            )
            return False
        backup = self._server_log_backup_path(path)
        try:
            path.rename(backup)
            try:
                path.write_text("", encoding="utf-8")
            except Exception:
                if backup.exists() and not path.exists():
                    backup.rename(path)
                raise
        except Exception as exc:
            messagebox.showerror(
                self._t("desktop_server_log_sync_error", "Server log sync error"),
                self._t(
                    "desktop_server_log_sync_error_detail",
                    "Unable to sync the server log. Stop the dedicated server and try again.\n{exc}"
                ).format(exc=exc)
            )
            return False
        self._log(
            self._t(
                "desktop_server_log_synced",
                "Server log synced. Backup created: {file}"
            ).format(file=backup.name)
        )
        return True

    def _offer_server_log_sync(self, log_path: str) -> bool:
        if not Path(log_path).exists():
            return False
        if not messagebox.askyesno(
            self._t("desktop_server_log_sync_title", "Sync server log"),
            self._t(
                "desktop_server_log_sync_prompt",
                "The dedicated server must be stopped.\n\nThe current Assetto Corsa EVO Server.txt will be renamed with a progressive number and a new empty file will be created.\n\nContinue?"
            )
        ):
            return False
        return self._sync_server_log_path(log_path)

    def sync_source_server_log(self):
        idx = self._selected_source_index()
        if idx is None:
            messagebox.showwarning(
                self._t("desktop_no_source_selected", "No server selected"),
                self._t("desktop_select_source_first", "Select a server/folder first.")
            )
            return
        if self.cfg["sources"][idx].get("sim") == "acc":
            messagebox.showinfo("ACC", "ACCweb manages ACC logs. This action only applies to EVO logs.")
            return
        log_path = self.cfg["sources"][idx].get("server_log_path") or ""
        if not log_path:
            messagebox.showwarning(
                self._t("desktop_server_log_missing", "Server log missing"),
                self._t("desktop_select_server_log_before_sync", "Select Assetto Corsa EVO Server.txt before syncing the server log.")
            )
            return
        self._offer_server_log_sync(log_path)

    def _selected_source_index(self):
        sel = self.sources_tree.selection()
        return int(sel[0]) if sel else None

    def edit_source_name(self):
        idx = self._selected_source_index()
        if idx is None: return
        src = self.cfg["sources"][idx]
        name = simpledialog.askstring(self._t("desktop_source_name", "Source name"), self._t("desktop_new_name", "New name:"), initialvalue=src.get("name", ""))
        if name:
            src["name"] = name
            src.setdefault("announce_name", name)
            self._persist_settings()
            self._load_sources_to_tree()

    def remove_source(self):
        idx = self._selected_source_index()
        if idx is None: return
        if messagebox.askyesno(self._t("desktop_confirm", "Confirm"), self._t("desktop_remove_source_confirm", "Remove selected source?")):
            self.cfg["sources"].pop(idx)
            self._persist_settings()
            self._load_sources_to_tree()

    def toggle_source(self):
        idx = self._selected_source_index()
        if idx is None: return
        self.cfg["sources"][idx]["enabled"] = not self.cfg["sources"][idx].get("enabled", True)
        self._persist_settings()
        self._load_sources_to_tree()

    def toggle_source_live_leaderboard(self):
        idx = self._selected_source_index()
        if idx is None:
            messagebox.showwarning(
                self._t("desktop_no_source_selected", "No server selected"),
                self._t("desktop_select_source_first", "Select a server/folder first.")
            )
            return
        src = self.cfg["sources"][idx]
        if not src.get("server_log_path"):
            messagebox.showwarning(
                self._t("desktop_server_log_missing", "Server log missing"),
                "Select ACC server.log before enabling live leaderboard." if src.get("sim") == "acc" else
                self._t("desktop_select_server_log_before_live", "Select Assetto Corsa EVO Server.txt before enabling live leaderboard.")
            )
            return
        src["live_leaderboard_enabled"] = not is_live_leaderboard_enabled(src)
        self._persist_settings()
        self._load_sources_to_tree()
        state = self._t("desktop_enabled", "Enabled") if is_live_leaderboard_enabled(src) else self._t("desktop_disabled", "Disabled")
        self._log(self._t("desktop_live_leaderboard_status", "Live leaderboard: {state}").format(state=state))

    def configure_record_source(self):
        # Compatibilità con il vecchio pulsante/funzione.
        # Ora apre sempre la nuova finestra completa Setup Discord.
        return self.setup_discord_source()



    def setup_discord_source(self, *, license_source=None):
        idx = (self._selected_source_index() if license_source is None else
               next((i for i,s in enumerate(self.cfg["sources"]) if s is license_source),None))
        if idx is None:
            messagebox.showwarning(
                self._t("desktop_no_source_selected", "No server selected"),
                self._t("desktop_select_source_first", "Select a server/folder first.")
            )
            return

        src = self.cfg["sources"][idx]
        win = tk.Toplevel(self.root)
        win.title(self._t("desktop_setup_discord", "Setup Discord"))
        win.geometry("720x560")
        win.transient(self.root)
        win.grab_set()

        nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=10, pady=10)

        tab_records = ttk.Frame(nb, padding=12)
        tab_sessions = ttk.Frame(nb, padding=12)
        tab_license = ttk.Frame(nb, padding=12)
        nb.add(tab_records, text=self._t("discord_tab_records", "Record"))
        nb.add(tab_sessions, text=self._t("discord_tab_sessions", "Sessioni"))
        nb.add(tab_license, text=self._t("discord_tab_licenses", "Licenze"))

        record_enabled = tk.BooleanVar(value=bool(src.get("announce_records")))
        announce_name = tk.StringVar(value=src.get("announce_name") or src.get("name", ""))
        record_webhook = tk.StringVar(value=src.get("discord_webhook_url", ""))

        session_enabled = tk.BooleanVar(value=bool(src.get("session_notify_enabled")))
        session_webhook = tk.StringVar(value=src.get("session_notify_webhook_url", ""))
        session_mode = tk.StringVar(value=src.get("session_notify_mode") or "simple")

        license_enabled = tk.BooleanVar(value=bool(src.get("license_enabled")))
        license_webhook = tk.StringVar(value=src.get("license_webhook_url", ""))
        levels = list(src.get("license_levels") or [])
        while len(levels) < 3:
            levels.append({"name": "", "time_ms": ""})
        level_count = tk.IntVar(value=max(1, min(3, len([l for l in levels if l.get("name") and l.get("time_ms")]) or 3)))
        level_name_vars = []
        level_time_vars = []

        def ms_to_edit(ms):
            try:
                ms = int(ms)
                m = ms // 60000
                s2 = (ms % 60000) // 1000
                mil = ms % 1000
                return f"{m}:{s2:02d}.{mil:03d}" if m else f"{s2}.{mil:03d}"
            except Exception:
                return ""

        def parse_time(value):
            value = (value or "").strip().replace(",", ".")
            if not value:
                return 0
            try:
                if ":" in value:
                    m, rest = value.split(":", 1)
                    return int(float(m) * 60000 + float(rest) * 1000)
                return int(float(value) * 1000)
            except Exception:
                return 0

        # Record tab
        ttk.Checkbutton(tab_records, text=self._t("discord_enable_record_announcements", "Abilita annuncio record"), variable=record_enabled).grid(row=0, column=0, sticky="w", pady=6)
        ttk.Label(tab_records, text=self._t("discord_event_server_name", "Nome evento/server")).grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(tab_records, textvariable=announce_name, width=60).grid(row=1, column=1, sticky="w", pady=6)
        ttk.Label(tab_records, text=self._t("discord_record_webhook", "Webhook record")).grid(row=2, column=0, sticky="w", pady=6)
        ttk.Entry(tab_records, textvariable=record_webhook, width=72).grid(row=2, column=1, sticky="w", pady=6)
        ttk.Button(tab_records, text=self._t("discord_clear_saved_records", "Cancella record salvati"), command=lambda: self._reset_source_records(src)).grid(row=3, column=1, sticky="w", pady=10)

        # Sessions tab
        ttk.Checkbutton(tab_sessions, text=self._t("discord_enable_session_notifications", "Abilita notifica nuove sessioni"), variable=session_enabled).grid(row=0, column=0, sticky="w", pady=6)
        ttk.Label(tab_sessions, text=self._t("discord_sessions_webhook", "Webhook sessioni")).grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(tab_sessions, textvariable=session_webhook, width=72).grid(row=1, column=1, sticky="w", pady=6)
        ttk.Label(tab_sessions, text=self._t("discord_mode", "Modalità")).grid(row=2, column=0, sticky="w", pady=6)
        ttk.Radiobutton(tab_sessions, text=self._t("discord_session_mode_simple", "Semplice: solo sessione disponibile + link tracker"), variable=session_mode, value="simple").grid(row=2, column=1, sticky="w")
        ttk.Radiobutton(tab_sessions, text=self._t("discord_session_mode_detailed", "Dettagliata: Q/R con Top 3, Practice semplice"), variable=session_mode, value="detailed").grid(row=3, column=1, sticky="w")

        # Licenses tab
        ttk.Checkbutton(tab_license, text=self._t("discord_enable_license_mode", self._t("setup_enable_licenses")), variable=license_enabled).grid(row=0, column=0, sticky="w", pady=6)
        ttk.Label(tab_license, text=self._t("discord_license_webhook", self._t("setup_license_webhook"))).grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(tab_license, textvariable=license_webhook, width=60, show="*").grid(row=1, column=1, sticky="w", pady=6)
        ttk.Label(tab_license, text=self._t("discord_license_threshold_count", self._t("setup_threshold_count"))).grid(row=2, column=0, sticky="w", pady=6)
        ttk.Spinbox(tab_license, from_=1, to=3, textvariable=level_count, width=5).grid(row=2, column=1, sticky="w", pady=6)
        ttk.Label(tab_license, text=self._t("discord_license_help", "Inserisci tempi tipo 1:45.000 o 105.000. SteamID non sarà mai mostrato nella web UI.")).grid(row=3, column=0, columnspan=2, sticky="w", pady=6)
        for i in range(3):
            nvar = tk.StringVar(value=str(levels[i].get("name") or ""))
            tvar = tk.StringVar(value=ms_to_edit(levels[i].get("time_ms") or 0))
            level_name_vars.append(nvar)
            level_time_vars.append(tvar)
            ttk.Label(tab_license, text=self._t("discord_license_threshold_name", "Soglia {n} nome").format(n=i+1)).grid(row=4+i, column=0, sticky="w", pady=4)
            rowf = ttk.Frame(tab_license)
            rowf.grid(row=4+i, column=1, sticky="w", pady=4)
            ttk.Entry(rowf, textvariable=nvar, width=18).pack(side="left", padx=(0, 8))
            ttk.Label(rowf, text=self._t("time", self._t("setup_time"))).pack(side="left")
            ttk.Entry(rowf, textvariable=tvar, width=14).pack(side="left", padx=(6, 0))
        ttk.Button(tab_license, text=self._t("discord_clear_license_history", "Cancella storico licenze"), command=lambda: self._reset_source_licenses(src)).grid(row=8, column=1, sticky="w", pady=10)

        game = src.get("sim") or "evo"
        tracks = self.db.query("""SELECT DISTINCT track_name,coalesce(track_layout,'') FROM servers
                                 WHERE sim=? ORDER BY 1,2""",(game,))
        ttk.Label(tab_license,text=self._t("setup_track_thresholds")).grid(row=7,column=0,sticky="w")
        profile = ttk.Combobox(tab_license,state="readonly",width=48,
            values=[self._t("setup_server_defaults")]+[" / ".join(filter(None,r)) for r in tracks])
        profile.grid(row=7,column=1,sticky="w")
        profile.current(0)

        def load_profile(_):
            selected = levels
            if profile.current()>0:
                row = self.db.one("SELECT levels FROM license_track_levels WHERE sim=? AND track=? AND layout=?",
                                  (game,*tracks[profile.current()-1]))
                selected = json.loads(row[0]) if row else []
            level_count.set(sum(bool(item.get("name")) for item in selected) or 3)
            for i in range(3):
                item = selected[i] if i<len(selected) else {}
                level_name_vars[i].set(item.get("name",""))
                level_time_vars[i].set(ms_to_edit(item.get("time_ms")) if item.get("time_ms") else "")

        profile.bind("<<ComboboxSelected>>",load_profile)
        if license_source is not None:
            from .competition import guide
            nb.select(tab_license)
            win.title("Licenze - "+game.upper()+" | "+src["name"])
            win.geometry("760x620")

            def steps():
                def control(row, col=1):
                    return tab_license.grid_slaves(row=row,column=col)[0]
                items = [
                    (self._t("setup_enable_licenses"),self._t("setup_check_to_evaluate_valid_laps_here"),control(0,0)),
                    (self._t("setup_track_thresholds"),self._t("setup_use_server_defaults_or_select_a"),profile),
                    (self._t("setup_threshold_count"),self._t("setup_choose_1_to_3_levels_for"),control(2))]
                try:
                    count = max(1,min(3,level_count.get()))
                except tk.TclError:
                    count = 1
                for i in range(count):
                    name, _, time = control(4+i).winfo_children()
                    items.extend([
                        (self._t("guide_level")+f" {i+1}",self._t("setup_enter_a_unique_level_name_such"),name),
                        (self._t("guide_time")+f" {i+1}",self._t("setup_enter_the_lap_limit_e_g"),time)])
                return items + [
                    (self._t("setup_license_webhook"),self._t("setup_optional_discord_webhook_for_license_announcements"),control(1)),
                    (self._t("setup_save_settings"),self._t("setup_save_and_restart_the_service_if"),None)]
            guide(nb,self._t,steps)
        buttons = ttk.Frame(win, padding=10)
        buttons.pack(fill="x")

        def save_discord_setup():
            if license_source is not None and license_enabled.get():
                try:
                    count = level_count.get()
                except tk.TclError:
                    count = 0
                if count not in (1,2,3):
                    messagebox.showwarning("Licenze","Indica da 1 a 3 soglie.",parent=win)
                    return
                names = set()
                for i in range(count):
                    name = level_name_vars[i].get().strip().casefold()
                    if not name or name in names or parse_time(level_time_vars[i].get()) <= 0:
                        messagebox.showwarning("Licenze",f"Soglia {i+1}: inserisci un nome distinto e un tempo positivo, ad esempio 1:45.000.",parent=win)
                        return
                    names.add(name)
            if license_enabled.get():
                from .core.config import select_license_source
                sim = src.get("sim") or "evo"
                others = [s for s in self.cfg["sources"] if s is not src and s.get("license_enabled")
                          and (s.get("sim") or "evo")==sim]
                if others and not messagebox.askyesno("Licenze "+sim.upper(),
                        "Disattivare le licenze su "+", ".join(s["name"] for s in others)+
                        " e attivarle su "+src["name"]+"? Le licenze conseguite rimarranno valide.",parent=win):
                    return
                select_license_source(self.cfg["sources"],src)
            src["announce_records"] = bool(record_enabled.get())
            src["announce_name"] = announce_name.get().strip() or src.get("name", "")
            src["discord_webhook_url"] = record_webhook.get().strip()
            if src["announce_records"] and not src.get("record_window_started_at"):
                src["record_window_started_at"] = datetime.now().isoformat(timespec="seconds")
            if not src["announce_records"]:
                src["record_window_started_at"] = ""

            src["session_notify_enabled"] = bool(session_enabled.get())
            src["session_notify_webhook_url"] = session_webhook.get().strip()
            src["session_notify_mode"] = session_mode.get() or "simple"
            if src["session_notify_enabled"] and not src.get("session_notify_started_at"):
                src["session_notify_started_at"] = datetime.now().isoformat(timespec="seconds")
            if not src["session_notify_enabled"]:
                src["session_notify_started_at"] = ""

            src["license_enabled"] = bool(license_enabled.get())
            src["license_webhook_url"] = license_webhook.get().strip()
            src["license_started_at"] = src.get("license_started_at") or (datetime.now().isoformat(timespec="seconds") if src["license_enabled"] else "")
            if not src["license_enabled"]:
                src["license_started_at"] = ""
            count = max(1, min(3, int(level_count.get())))
            new_levels = []
            for i in range(count):
                nm = level_name_vars[i].get().strip()
                tm = parse_time(level_time_vars[i].get())
                if nm and tm > 0:
                    new_levels.append({"name": nm, "time_ms": tm})
            if profile.current()>0:
                params = (game,*tracks[profile.current()-1])
                if new_levels:
                    self.db.execute("INSERT OR REPLACE INTO license_track_levels VALUES(?,?,?,?)",
                                    (*params,json.dumps(new_levels)))
                else:
                    self.db.execute("DELETE FROM license_track_levels WHERE sim=? AND track=? AND layout=?",params)
            else:
                src["license_levels"] = new_levels

            self._persist_settings()
            self._load_sources_to_tree()
            self._log(self._t("desktop_discord_setup_saved", "Discord setup saved"))
            win.destroy()

        ttk.Button(buttons, text=self._t("save", "Salva"), command=save_discord_setup).pack(side="right", padx=5)
        ttk.Button(buttons, text=self._t("cancel", "Annulla"), command=win.destroy).pack(side="right", padx=5)

    def _source_id_for_path(self, src):
        row = self.db.one("SELECT id FROM import_sources WHERE path=?", (str(Path(src.get("path", "")).resolve()),))
        return int(row["id"]) if row else None

    def _reset_source_records(self, src):
        source_id = self._source_id_for_path(src)
        if not source_id:
            messagebox.showinfo("WOACC", self._t("discord_no_record_db", "Nessun record DB trovato per questa sorgente."))
            return
        if messagebox.askyesno(self._t("desktop_confirm", "Conferma"), self._t("discord_confirm_clear_records", "Cancellare record e recap salvati per questa sorgente?")):
            self.db.execute("DELETE FROM record_events WHERE source_id=?", (source_id,))
            self.db.execute("DELETE FROM record_windows WHERE source_id=?", (source_id,))
            self.db.execute("DELETE FROM record_weekly_recaps WHERE source_id=?", (source_id,))
            self._log(self._t("discord_source_records_deleted", "Record sorgente cancellati"))

    def _reset_source_licenses(self, src):
        source_id = self._source_id_for_path(src)
        if not source_id:
            messagebox.showinfo("WOACC", self._t("discord_no_license_db", "Nessuna licenza DB trovata per questa sorgente."))
            return
        if messagebox.askyesno(self._t("desktop_confirm", "Conferma"), self._t("discord_confirm_clear_licenses", "Cancellare lo storico licenze per questa sorgente?")):
            with self.db.transaction():
                self.db.execute("""INSERT INTO license_changes(source_id,steam_id,driver_name,action,updated_at)
                                 SELECT source_id,steam_id,driver_name,'reset',datetime('now','localtime')
                                 FROM license_controls WHERE source_id=?""", (source_id,))
                self.db.execute("DELETE FROM license_achievements WHERE source_id=?", (source_id,))
                self.db.execute("DELETE FROM notification_history WHERE source_id=? AND notification_type='license'", (source_id,))
            self._log(self._t("discord_source_licenses_deleted", "Licenze sorgente cancellate"))

    def edit_source_webhook(self):
        # La modifica webhook ora fa parte del Setup Discord completo.
        return self.setup_discord_source()


    def manage_community_records(self):
        from .community_panel import open_panel
        open_panel(self)

    def _update_weekly_recap_status(self):
        from .core.community_records import settings
        states = []
        for sim in ("evo","acc"):
            option = settings(self.cfg,sim,datetime.now())
            states.append(sim.upper()+": "+("ON" if option["enabled"] and option["webhook"] else "OFF"))
        self.weekly_recap_status_var.set(self._t("community_manage","Community records")+"  |  "+"  ·  ".join(states))

    def _update_urls(self):
        port = int(self.port_var.get()) if str(self.port_var.get()).isdigit() else self.cfg.get("port", 5055)
        local = f"http://127.0.0.1:{port}"
        lan = f"http://{self._get_lan_ip()}:{port}"
        public = self.public_url_var.get().strip() or "—"
        base = self.base_path_var.get().strip()
        self.urls_text.delete("1.0", "end")
        share_status = self._t("desktop_enabled", "Enabled") if self.cfg.get("woacc_api_enabled", True) else self._t("desktop_disabled", "Disabled")
        self.urls_text.insert("end", f"{self._t('desktop_local', 'Local')}: {local}\nLAN:    {lan}\nBase path: {base or '/'}\n{self._t('desktop_public_ddns', 'Public/DDNS')}: {public}\nWOACC Bridge API: {share_status}\n")

    def _get_lan_ip(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    def refresh_stats(self):
        row = self.db.one("SELECT (SELECT COUNT(*) FROM servers) servers, (SELECT COUNT(*) FROM sessions) sessions, (SELECT COUNT(*) FROM drivers) drivers, (SELECT COUNT(*) FROM laps) laps, (SELECT COUNT(*) FROM record_windows) records")
        self.stats_var.set(f"Server: {row['servers']} | {self._t('sessions', 'Sessions')}: {row['sessions']} | {self._t('drivers', 'Drivers')}: {row['drivers']} | {self._t('laps', 'Laps')}: {row['laps']} | {self._t('event_records', 'Event records')}: {row['records']}")

    def manual_import(self):
        if self._manual_import_running:
            return
        self.save_settings()
        self._manual_import_running = True
        threading.Thread(target=self._manual_import_worker, daemon=True).start()

    def _manual_import_worker(self):
        stats_total = {"found": 0, "imported": 0, "skipped": 0, "errors": 0}
        try:
            for src in list(self.cfg.get("sources", [])):
                if not src.get("enabled", True):
                    continue
                stats = self.importer.import_folder(Path(src["path"]), src.get("name") or Path(src["path"]).name, src)
                for key in stats_total:
                    stats_total[key] += stats[key]
                self._log(f"Import {src['path']}: {stats}")
            self.root.after(0, self._manual_import_done, stats_total)
        except Exception as exc:
            self._log(f"Import error: {exc}")
            self.root.after(0, self._manual_import_done, stats_total)

    def _manual_import_done(self, stats_total):
        self._manual_import_running = False
        self.refresh_stats()
        messagebox.showinfo(self._t("desktop_import_completed", "Import completed"), str(stats_total))

    def _auto_start_tracker_if_enabled(self):
        if service_status() not in {"not_installed", "unavailable"}:
            self._refresh_service_status()
            return
        if self.cfg.get("auto_start_tracker", False):
            self._log(self._t("desktop_auto_starting_tracker", "Automatic tracker startup enabled"))
            self.start_tracker(automatic=True)

    def start_tracker(self, automatic=False):
        if self._service_busy or self._local_stop_busy:
            return
        if service_status() not in {"not_installed", "unavailable"}:
            if not automatic:
                self._service_action("start")
            return
        if self.running:
            return
        self.save_settings()
        if not any(s.get("enabled", True) for s in self.cfg.get("sources", [])):
            if not automatic and not messagebox.askyesno(self._t("desktop_no_folder", "No folder"), self._t("desktop_no_active_folders_prompt", "There are no active folders. Start only the web app?")):
                return
        try:
            host = "0.0.0.0" if self.cfg.get("remote_access") else "127.0.0.1"
            port = int(self.cfg.get("port", 5055))
            self.runtime = TrackerRuntime(self.cfg, self._log_safe, self.db, self.importer)
            self.runtime.start()
            self.running = True
            self.status_var.set(self._t("desktop_status_active", "ACTIVE"))
            self._log(self._t("desktop_web_started", "Web app started on {host}:{port}").format(host=host, port=port))
            self.refresh_stats()
        except OSError as exc:
            message = self._t("desktop_start_error_detail", "Unable to start the web server. Port busy or invalid.\n{exc}").format(exc=exc)
            self._log(message)
            if not automatic:
                messagebox.showerror(self._t("desktop_start_error", "Startup error"), message)
        except Exception as exc:
            self._log(str(exc))
            if not automatic:
                messagebox.showerror(self._t("desktop_start_error", "Startup error"), str(exc))

    def stop_tracker(self):
        if self._service_busy or self._local_stop_busy:
            return
        if service_status() not in {"not_installed", "unavailable"} and not self.running:
            self._service_action("stop")
            return
        self._stop_local_tracker()

    def _stop_local_tracker(self, close_after=False):
        self._close_after_stop = self._close_after_stop or close_after
        if self._local_stop_busy:
            return
        if self.runtime is not None:
            self._local_stop_busy = True
            self.status_var.set(self._t("desktop_service_pending", "Operation in progress"))
            runtime = self.runtime
            self._local_stop_results = queue.SimpleQueue()
            def worker():
                error = None
                try:
                    runtime.stop()
                except Exception as exc:
                    error = str(exc)
                self._local_stop_results.put(error)
            threading.Thread(target=worker, daemon=True).start()
            self.root.after(100, self._poll_local_stop)
            return
        self._local_stop_done()

    def _poll_local_stop(self):
        try:
            error = self._local_stop_results.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll_local_stop)
            return
        self._local_stop_busy = False
        if error is not None:
            self._close_after_stop = False
            self._log(error)
            messagebox.showerror(self._t("desktop_start_error", "Tracker error"), error)
            return
        self.runtime = None
        self._local_stop_done()

    def _local_stop_done(self):
        self.running = False
        self.status_var.set(self._t("desktop_status_stopped", "STOPPED"))
        self._log(self._t("desktop_tracker_stopped", "Tracker stopped"))
        if self._close_after_stop:
            self.root.destroy()

    def _persist_settings(self, notify_service=True):
        save_config(self.cfg)
        if self.cfg == self._saved_settings:
            return
        self._saved_settings = deepcopy(self.cfg)
        self._settings_revision += 1
        if not notify_service or service_status() not in {"running", "starting"}:
            return
        try:
            if service_config_path() != CONFIG_PATH.resolve():
                return
        except OSError:
            return
        self._service_restart_required = True
        if hasattr(self, "_restart_banner"):
            self._refresh_restart_banner()

    def _refresh_restart_banner(self):
        if self._service_restart_required:
            self._restart_banner.pack(fill="x", padx=10, before=self._tab_bar)
            self._restart_button.state(["disabled"] if self._service_busy else ["!disabled"])
        else:
            self._restart_banner.pack_forget()

    def _refresh_service_status(self):
        state = service_status()
        labels = {"not_installed": self._t("desktop_service_absent", "Not installed"),
                  "running": self._t("desktop_status_active", "ACTIVE"),
                  "stopped": self._t("desktop_status_stopped", "STOPPED")}
        self.service_status_var.set(labels.get(state, state))
        if state not in {"not_installed", "unavailable"} and not self.running:
            self.status_var.set(labels.get(state, state))

    def _poll_service_status(self):
        if not self._service_busy and not self._local_stop_busy:
            self._refresh_service_status()
        self.root.after(5000, self._poll_service_status)

    def _service_action(self, action):
        if self._service_busy or self._local_stop_busy:
            return
        try:
            from .windows_service import engine_path
            engine_path()
            state = service_status()
            if action == "install" and state != "not_installed":
                raise RuntimeError(self._t("desktop_service_exists", "Service already installed"))
            if action != "install":
                if service_config_path() != CONFIG_PATH.resolve():
                    raise RuntimeError(self._t("desktop_service_other_config", "The service uses another configuration."))
                if action == "start" and state == "running":
                    self._refresh_service_status()
                    return
            if action in {"install", "remove"} and not messagebox.askyesno(
                self._t("desktop_windows_service", "Windows service"),
                self._t("desktop_service_confirm", "Administrator approval required. Continue?")):
                return
            self.save_settings()
            self._service_operation = (action, self._settings_revision)
            self._restore_local_after_service_failure = self.running
            self._service_busy = True
            self._refresh_restart_banner()
            self.service_status_var.set(self._t("desktop_service_pending", "Operation in progress"))
            runtime = self.runtime
            self._service_results = queue.SimpleQueue()
            def worker():
                error = None
                stopped = False
                restore = True
                try:
                    # Joining the monitor on the UI thread can deadlock its Tk logging.
                    if runtime is not None:
                        runtime.stop()
                    stopped = True
                    run_service_action(action, CONFIG_PATH.resolve())
                except Exception as exc:
                    error = str(exc)
                    restore = not isinstance(exc, TimeoutError)
                self._service_results.put((error, stopped, restore))
            threading.Thread(target=worker, daemon=True).start()
            self.root.after(100, self._poll_service_action)
        except Exception as exc:
            messagebox.showerror(self._t("desktop_windows_service", "Windows service"), str(exc))

    def _poll_service_action(self):
        try:
            error, stopped, restore = self._service_results.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll_service_action)
            return
        if stopped:
            self.runtime = None
            self.running = False
            self.status_var.set(self._t("desktop_status_stopped", "STOPPED"))
        self._service_action_done(error, restore=restore)

    def _service_action_done(self, error, restore=True):
        self._service_busy = False
        action, saved_revision = self._service_operation
        if not error and action in {"install", "start", "restart", "remove"} and saved_revision == self._settings_revision:
            self._service_restart_required = False
        self._refresh_restart_banner()
        self._refresh_service_status()
        self._sync_windows_autostart(bool(self.cfg.get("auto_start_tracker")))
        if error:
            messagebox.showerror(self._t("desktop_windows_service", "Windows service"), error)
            if restore and getattr(self, "_restore_local_after_service_failure", False) and service_status() == "not_installed":
                self.start_tracker(automatic=True)
        else:
            self._log(self._t("desktop_service_done", "Service operation completed"))

    def close(self):
        if self._service_busy:
            return
        # Closing the control panel must not stop the Windows service.
        self._stop_local_tracker(close_after=True)

    def open_woacc_community(self):
        public_url = (self.public_url_var.get() or self.cfg.get("public_url", "") or "").strip()
        if not public_url:
            messagebox.showwarning(
                self._t("desktop_public_url_missing_title", "Public URL missing"),
                self._t(
                    "desktop_public_url_missing_detail",
                    "Before requesting WOACC integration, set the Public URL in the desktop app.\n\n"
                    "Examples:\n"
                    "https://yourdomain.com/tracker\n"
                    "http://PUBLIC_IP:5055\n\n"
                    "How to find it:\n"
                    "1) If you use Caddy/DDNS, use the public HTTPS address, for example https://yourname.ddns.net/tracker.\n"
                    "2) If you expose the tracker directly, use http://YOUR_PUBLIC_IP:PORT.\n"
                    "3) Test it from a phone not connected to your Wi-Fi before sending the request.\n\n"
                    "The Public URL must be reachable from outside your local network."
                )
            )
            return
        port = int(self.cfg.get("port", 5055))
        webbrowser.open(f"http://127.0.0.1:{port}/woacc-community")

    def open_web(self):
        port = int(self.cfg.get("port", 5055))
        webbrowser.open(f"http://127.0.0.1:{port}")

    def open_logs(self):
        port = int(self.cfg.get("port", 5055))
        webbrowser.open(f"http://127.0.0.1:{port}/logs")


def main():
    root = tk.Tk()
    app = TrackerDesktop(root)
    root.protocol("WM_DELETE_WINDOW", app.close)
    root.mainloop()
