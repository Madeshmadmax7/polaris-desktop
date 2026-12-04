"""
LifeOS Desktop Agent — Modal Dialogs
Server Endpoint Configuration & Blocked/Allowed Application Rules Manager.
"""

import threading
import tkinter as tk
import customtkinter as ctk
from config import has_pin, set_pin, verify_pin

BG = "#000000"
PANEL = "#0a0a0a"
CARD = "#111111"
CARD_BORDER = "#1a1a1a"
ACCENT = "#ffffff"
TEXT_PRIMARY = "#ffffff"
TEXT_MUTED = "#a1a1aa"
TEXT_DIM = "#52525b"
GREEN = "#22c55e"
AMBER = "#facc15"
RED = "#ef4444"
INPUT_BG = "#0d0d0d"
FONT_FAMILY = "Segoe UI"


class ServerConfigDialog(ctk.CTkToplevel):
    """Modal dialog to edit, test, and save the FastAPI backend URL."""

    def __init__(self, master, api_client, on_saved=None):
        super().__init__(master)
        self.client = api_client
        self.on_saved = on_saved

        self.title("POLARIS — Backend Server")
        self.geometry("440x320")
        self.resizable(False, False)
        self.configure(fg_color=BG)
        self.transient(master)
        self.grab_set()

        container = ctk.CTkFrame(
            self, fg_color=CARD, corner_radius=20, border_width=1, border_color=CARD_BORDER
        )
        container.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            container, text="BACKEND SERVER ENDPOINT",
            font=(FONT_FAMILY, 10, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(fill="x", padx=20, pady=(18, 4))

        ctk.CTkLabel(
            container,
            text="Change your API URL anytime (localhost, LAN IP, ngrok, or Render) without editing .env.",
            font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w", wraplength=360, justify="left",
        ).pack(fill="x", padx=20, pady=(0, 12))

        self.url_entry = ctk.CTkEntry(
            container, height=40, fg_color=INPUT_BG, border_color=CARD_BORDER,
            border_width=1, corner_radius=12, font=(FONT_FAMILY, 12),
            text_color=TEXT_PRIMARY, placeholder_text="http://localhost:8000/api",
        )
        self.url_entry.pack(fill="x", padx=20, pady=(0, 8))
        self.url_entry.insert(0, self.client.api_base_url)

        # Quick preset chips
        preset_row = ctk.CTkFrame(container, fg_color="transparent")
        preset_row.pack(fill="x", padx=20, pady=(0, 10))
        ctk.CTkButton(
            preset_row, text="localhost:8000", height=26, width=110,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            corner_radius=10, font=(FONT_FAMILY, 10),
            command=lambda: self._fill_url("http://localhost:8000/api"),
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            preset_row, text="127.0.0.1:8000", height=26, width=110,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            corner_radius=10, font=(FONT_FAMILY, 10),
            command=lambda: self._fill_url("http://127.0.0.1:8000/api"),
        ).pack(side="left")

        self.status_lbl = ctk.CTkLabel(
            container, text="", font=(FONT_FAMILY, 10, "bold"),
            text_color=TEXT_MUTED, anchor="w", wraplength=360,
        )
        self.status_lbl.pack(fill="x", padx=20, pady=(0, 10))

        btn_row = ctk.CTkFrame(container, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(4, 16))

        self.test_btn = ctk.CTkButton(
            btn_row, text="TEST CONNECTION", height=38, width=140,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            corner_radius=12, font=(FONT_FAMILY, 10, "bold"),
            command=self._run_test,
        )
        self.test_btn.pack(side="left")

        ctk.CTkButton(
            btn_row, text="SAVE & APPLY", height=38,
            fg_color=ACCENT, hover_color="#e4e4e7", text_color=BG,
            corner_radius=12, font=(FONT_FAMILY, 10, "bold"),
            command=self._save,
        ).pack(side="right", fill="x", expand=True, padx=(10, 0))

    def _fill_url(self, value: str):
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, value)
        self.status_lbl.configure(text="")

    def _run_test(self):
        raw = self.url_entry.get().strip()
        self.test_btn.configure(state="disabled", text="TESTING...")
        self.status_lbl.configure(text="Checking /health ...", text_color=TEXT_MUTED)

        def _worker():
            ok, msg = self.client.test_connection(raw)
            try:
                if self.winfo_exists():
                    self.after(0, self._on_test_done, ok, msg)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_test_done(self, ok: bool, msg: str):
        if not self.winfo_exists():
            return
        self.test_btn.configure(state="normal", text="TEST CONNECTION")
        self.status_lbl.configure(text=msg, text_color=GREEN if ok else RED)

    def _save(self):
        raw = self.url_entry.get().strip()
        normalized = self.client.set_api_base_url(raw, persist=True)
        if self.on_saved:
            self.on_saved(normalized)
        self.destroy()


class AppRulesDialog(ctk.CTkToplevel):
    """Manage Blocked Apps, Focus Allowlist Apps, and pick from running Windows apps."""

    def __init__(self, master, blocker, on_updated=None):
        super().__init__(master)
        self.blocker = blocker
        self.on_updated = on_updated
        self.tab = "blocked"  # "blocked" | "allowed"

        self.title("POLARIS — Manage App Rules")
        self.geometry("540x640")
        self.minsize(480, 560)
        self.configure(fg_color=BG)
        self.transient(master)
        self.grab_set()

        # Tab Header
        tab_bar = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=0, height=56)
        tab_bar.pack(fill="x")
        tab_bar.pack_propagate(False)

        self.btn_tab_blocked = ctk.CTkButton(
            tab_bar, text="BLOCKED APPS", height=34, corner_radius=12,
            font=(FONT_FAMILY, 10, "bold"), command=lambda: self._switch_tab("blocked"),
        )
        self.btn_tab_blocked.pack(side="left", padx=(16, 8), pady=11)

        self.btn_tab_allowed = ctk.CTkButton(
            tab_bar, text="ALLOWLIST", height=34, corner_radius=12,
            font=(FONT_FAMILY, 10, "bold"), command=lambda: self._switch_tab("allowed"),
        )
        self.btn_tab_allowed.pack(side="left", padx=4, pady=11)

        self.btn_tab_budgets = ctk.CTkButton(
            tab_bar, text="DAILY BUDGETS", height=34, corner_radius=12,
            font=(FONT_FAMILY, 10, "bold"), command=lambda: self._switch_tab("budgets"),
        )
        self.btn_tab_budgets.pack(side="left", padx=4, pady=11)

        self.btn_reset_allowed = ctk.CTkButton(
            tab_bar, text="RESET", height=30, width=70,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            corner_radius=10, font=(FONT_FAMILY, 9, "bold"),
            command=self._reset_essentials,
        )

        # Manual Add Bar
        add_row = ctk.CTkFrame(self, fg_color="transparent")
        add_row.pack(fill="x", padx=16, pady=(12, 8))

        self.entry_exe = ctk.CTkEntry(
            add_row, placeholder_text="Add executable (e.g. discord.exe or notion.exe)",
            height=36, fg_color=INPUT_BG, border_color=CARD_BORDER,
            border_width=1, corner_radius=12, font=(FONT_FAMILY, 11),
            text_color=TEXT_PRIMARY,
        )
        self.entry_exe.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.entry_exe.bind("<Return>", lambda e: self._add_manual())

        self.entry_budget_min = ctk.CTkEntry(
            add_row, placeholder_text="min", width=56, height=36,
            fg_color=INPUT_BG, border_color=CARD_BORDER, border_width=1,
            corner_radius=12, font=(FONT_FAMILY, 11), text_color=TEXT_PRIMARY,
        )
        self.entry_budget_min.insert(0, "30")

        self.btn_add = ctk.CTkButton(
            add_row, text="+ ADD", height=36, width=82,
            fg_color=ACCENT, hover_color="#e4e4e7", text_color=BG,
            corner_radius=12, font=(FONT_FAMILY, 10, "bold"),
            command=self._add_manual,
        )
        self.btn_add.pack(side="right")

        # Current Rules List
        self.lbl_rules_header = ctk.CTkLabel(
            self, text="CONFIGURED RULES", font=(FONT_FAMILY, 9, "bold"),
            text_color=TEXT_DIM, anchor="w",
        )
        self.lbl_rules_header.pack(fill="x", padx=20, pady=(4, 4))

        self.rules_frame = ctk.CTkScrollableFrame(
            self, fg_color=CARD, corner_radius=16, border_width=1,
            border_color=CARD_BORDER, height=190,
        )
        self.rules_frame.pack(fill="x", padx=16, pady=(0, 12))

        # Running Apps Picker Header
        picker_hdr = ctk.CTkFrame(self, fg_color="transparent")
        picker_hdr.pack(fill="x", padx=20, pady=(2, 6))

        ctk.CTkLabel(
            picker_hdr, text="PICK FROM RUNNING WINDOWS APPS",
            font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(side="left")

        ctk.CTkButton(
            picker_hdr, text="REFRESH", height=24, width=76,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
            command=self._refresh_running,
        ).pack(side="right")

        self.running_frame = ctk.CTkScrollableFrame(
            self, fg_color=CARD, corner_radius=16, border_width=1, border_color=CARD_BORDER
        )
        self.running_frame.pack(fill="both", expand=True, padx=16, pady=(0, 16))

        self._switch_tab("blocked")

    def _switch_tab(self, tab: str):
        self.tab = tab
        self.btn_tab_blocked.configure(
            fg_color=ACCENT if tab == "blocked" else "#18181b",
            text_color=BG if tab == "blocked" else TEXT_MUTED,
        )
        self.btn_tab_allowed.configure(
            fg_color=ACCENT if tab == "allowed" else "#18181b",
            text_color=BG if tab == "allowed" else TEXT_MUTED,
        )
        self.btn_tab_budgets.configure(
            fg_color=ACCENT if tab == "budgets" else "#18181b",
            text_color=BG if tab == "budgets" else TEXT_MUTED,
        )

        if tab == "allowed":
            self.btn_reset_allowed.pack(side="right", padx=12, pady=13)
        else:
            self.btn_reset_allowed.pack_forget()

        if tab == "budgets":
            self.entry_budget_min.pack(side="left", padx=(0, 8))
            self.lbl_rules_header.configure(text="PER-APP DAILY LIMITS (MIN/DAY · BLOCKS AT 100%)")
        else:
            self.entry_budget_min.pack_forget()
            self.lbl_rules_header.configure(
                text="BLOCKED APPLICATIONS"
                if tab == "blocked"
                else "ALLOWED IN STRICT ALLOWLIST FOCUS MODE"
            )

        self._render_rules()
        self._refresh_running()

    def _get_budget_minutes(self) -> int:
        try:
            return max(1, min(int(self.entry_budget_min.get().strip()), 720))
        except Exception:
            return 30

    def _add_manual(self):
        val = self.entry_exe.get().strip()
        if not val:
            return
        if self.tab == "blocked":
            self.blocker.add_blocked_app(val)
        elif self.tab == "allowed":
            self.blocker.add_allowed_app(val)
        else:
            self.blocker.set_daily_budget(val, self._get_budget_minutes())
        self.entry_exe.delete(0, "end")
        self._notify_and_render()

    def _reset_essentials(self):
        self.blocker.reset_allowed_to_defaults()
        self._notify_and_render()

    def _remove_rule(self, exe: str):
        if self.tab == "blocked":
            self.blocker.remove_blocked_app(exe)
        elif self.tab == "allowed":
            self.blocker.remove_allowed_app(exe)
        else:
            self.blocker.remove_daily_budget(exe)
        self._notify_and_render()

    def _quick_add_running(self, exe: str):
        if self.tab == "blocked":
            self.blocker.add_blocked_app(exe)
        elif self.tab == "allowed":
            self.blocker.add_allowed_app(exe)
        else:
            self.blocker.set_daily_budget(exe, self._get_budget_minutes())
        self._notify_and_render()

    def _notify_and_render(self):
        self._render_rules()
        self._refresh_running()
        if self.on_updated:
            self.on_updated()

    def _render_rules(self):
        for w in self.rules_frame.winfo_children():
            w.destroy()

        if self.tab == "budgets":
            budgets = self.blocker.get_daily_budgets()
            if not budgets:
                ctk.CTkLabel(
                    self.rules_frame,
                    text="No daily budgets configured. Set minutes & add an app above or below.",
                    font=(FONT_FAMILY, 11), text_color=TEXT_DIM,
                ).pack(pady=20)
                return
            for exe, info in budgets.items():
                used_min = info["used_seconds"] // 60
                limit_min = info["limit_minutes"]
                pct = info["pct"]
                row = ctk.CTkFrame(self.rules_frame, fg_color="#18181b", corner_radius=10)
                row.pack(fill="x", padx=6, pady=3)
                ctk.CTkLabel(
                    row,
                    text=f"{exe}   —   {used_min}m / {limit_min}m ({pct}%)",
                    font=(FONT_FAMILY, 11),
                    text_color=RED if pct >= 100 else (AMBER if pct >= 80 else TEXT_PRIMARY),
                    anchor="w",
                ).pack(side="left", padx=12, pady=7)
                ctk.CTkButton(
                    row, text="REMOVE", height=24, width=68,
                    fg_color="#27272a", hover_color=RED, text_color=TEXT_PRIMARY,
                    corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
                    command=lambda target=exe: self._remove_rule(target),
                ).pack(side="right", padx=8, pady=5)
            return

        if self.tab == "blocked":
            local_set = set(self.blocker.get_local_blocked_list())
            items = self.blocker.get_blocked_list()
        else:
            local_set = set(self.blocker.get_allowed_list())
            items = sorted(local_set)

        if not items:
            ctk.CTkLabel(
                self.rules_frame,
                text="No apps in this list yet. Add one above or pick below.",
                font=(FONT_FAMILY, 11), text_color=TEXT_DIM,
            ).pack(pady=20)
            return

        for exe in items:
            row = ctk.CTkFrame(self.rules_frame, fg_color="#18181b", corner_radius=10)
            row.pack(fill="x", padx=6, pady=3)
            ctk.CTkLabel(
                row, text=exe, font=(FONT_FAMILY, 11), text_color=TEXT_PRIMARY, anchor="w"
            ).pack(side="left", padx=12, pady=7)

            if self.tab == "blocked" and exe not in local_set:
                ctk.CTkLabel(
                    row, text="SYNCED", font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_DIM
                ).pack(side="right", padx=12)
            else:
                ctk.CTkButton(
                    row, text="REMOVE", height=24, width=68,
                    fg_color="#27272a", hover_color=RED, text_color=TEXT_PRIMARY,
                    corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
                    command=lambda target=exe: self._remove_rule(target),
                ).pack(side="right", padx=8, pady=5)

    def _refresh_running(self):
        for w in self.running_frame.winfo_children():
            w.destroy()

        if self.tab == "blocked":
            active_set = set(self.blocker.get_blocked_list())
        elif self.tab == "allowed":
            active_set = set(self.blocker.get_allowed_list())
        else:
            active_set = set(self.blocker.get_daily_budgets().keys())

        running = self.blocker.list_running_apps()
        if not running:
            ctk.CTkLabel(
                self.running_frame, text="No foreground user applications detected.",
                font=(FONT_FAMILY, 11), text_color=TEXT_DIM,
            ).pack(pady=20)
            return

        for item in running:
            exe = item["exe"]
            label = item["name"]
            already = exe in active_set

            row = ctk.CTkFrame(self.running_frame, fg_color="#161618", corner_radius=10)
            row.pack(fill="x", padx=6, pady=3)

            text_display = f"{label}  ({exe})" if label.lower() != exe else exe
            ctk.CTkLabel(
                row, text=text_display, font=(FONT_FAMILY, 11),
                text_color=TEXT_MUTED if already else TEXT_PRIMARY, anchor="w",
            ).pack(side="left", padx=12, pady=7)

            if self.tab == "budgets":
                btn_lbl = "SET" if already else f"+ {self._get_budget_minutes()}m"
                btn_fg = "#27272a" if already else AMBER
                btn_txt_clr = TEXT_DIM if already else BG
            elif self.tab == "blocked":
                btn_lbl = "ADDED" if already else "+ BLOCK"
                btn_fg = "#27272a" if already else RED
                btn_txt_clr = TEXT_DIM if already else TEXT_PRIMARY
            else:
                btn_lbl = "ADDED" if already else "+ ALLOW"
                btn_fg = "#27272a" if already else GREEN
                btn_txt_clr = TEXT_DIM if already else BG

            ctk.CTkButton(
                row,
                text=btn_lbl,
                height=24, width=74,
                state="disabled" if already else "normal",
                fg_color=btn_fg,
                hover_color="#dc2626" if self.tab == "blocked" else "#16a34a",
                text_color=btn_txt_clr,
                corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
                command=lambda target=exe: self._quick_add_running(target),
            ).pack(side="right", padx=8, pady=5)


class QuickLogDialog(ctk.CTkToplevel):
    """Log offline study/focus time manually or recover time upon returning from idle."""

    def __init__(
        self,
        master,
        engine,
        initial_minutes: int = 25,
        initial_label: str = "Offline Study",
        idle_context: tuple[int, str] | None = None,
        on_logged=None,
    ):
        super().__init__(master)
        self.engine = engine
        self.on_logged = on_logged
        self.category = "productive"

        self.title("POLARIS — Log Offline Focus")
        self.geometry("460x410" if idle_context else "460x365")
        self.resizable(False, False)
        self.configure(fg_color=BG)
        self.transient(master)
        self.grab_set()

        card = ctk.CTkFrame(
            self, fg_color=CARD, corner_radius=20, border_width=1, border_color=CARD_BORDER
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        heading = "WELCOME BACK · RECOVER OFFLINE TIME" if idle_context else "LOG OFFLINE FOCUS SESSION"
        ctk.CTkLabel(
            card, text=heading, font=(FONT_FAMILY, 10, "bold"),
            text_color=AMBER if idle_context else TEXT_DIM, anchor="w",
        ).pack(fill="x", padx=20, pady=(18, 4))

        if idle_context:
            idle_sec, last_app = idle_context
            idle_mins = max(1, round(idle_sec / 60))
            ctk.CTkLabel(
                card,
                text=f"You were away from keyboard for ~{idle_mins}m (last active: {last_app}). Were you studying or working offline?",
                font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w", wraplength=390, justify="left",
            ).pack(fill="x", padx=20, pady=(0, 10))
            initial_minutes = min(240, max(5, idle_mins))

        ctk.CTkLabel(
            card, text="ACTIVITY LABEL", font=(FONT_FAMILY, 9, "bold"),
            text_color=TEXT_DIM, anchor="w",
        ).pack(fill="x", padx=20, pady=(4, 4))

        self.label_entry = ctk.CTkEntry(
            card, height=38, fg_color=INPUT_BG, border_color=CARD_BORDER,
            border_width=1, corner_radius=10, font=(FONT_FAMILY, 12), text_color=TEXT_PRIMARY,
        )
        self.label_entry.pack(fill="x", padx=20, pady=(0, 8))
        self.label_entry.insert(0, initial_label or "Offline Study")

        presets = ctk.CTkFrame(card, fg_color="transparent")
        presets.pack(fill="x", padx=20, pady=(0, 10))
        for txt in ("Textbook Study", "Paper Notes", "Problem Solving"):
            ctk.CTkButton(
                presets, text=txt, height=24, width=108,
                fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
                corner_radius=8, font=(FONT_FAMILY, 10),
                command=lambda v=txt: self._set_label(v),
            ).pack(side="left", padx=(0, 6))

        dur_cat = ctk.CTkFrame(card, fg_color="transparent")
        dur_cat.pack(fill="x", padx=20, pady=(2, 10))

        ctk.CTkLabel(
            dur_cat, text="MINUTES", font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_DIM
        ).pack(side="left", padx=(0, 8))

        self.mins_entry = ctk.CTkEntry(
            dur_cat, width=70, height=32, fg_color=INPUT_BG, border_color=CARD_BORDER,
            border_width=1, corner_radius=10, font=(FONT_FAMILY, 12), text_color=TEXT_PRIMARY,
        )
        self.mins_entry.pack(side="left")
        self.mins_entry.insert(0, str(initial_minutes))

        self.btn_cat_neut = ctk.CTkButton(
            dur_cat, text="NEUTRAL", height=30, width=80, corner_radius=10,
            font=(FONT_FAMILY, 9, "bold"),
            command=lambda: self._set_cat("neutral"),
        )
        self.btn_cat_neut.pack(side="right", padx=(6, 0))

        self.btn_cat_prod = ctk.CTkButton(
            dur_cat, text="PRODUCTIVE", height=30, width=96, corner_radius=10,
            font=(FONT_FAMILY, 9, "bold"),
            command=lambda: self._set_cat("productive"),
        )
        self.btn_cat_prod.pack(side="right")
        self._set_cat("productive")

        self.err_lbl = ctk.CTkLabel(card, text="", font=(FONT_FAMILY, 10, "bold"), text_color=RED)
        self.err_lbl.pack(fill="x", padx=20)

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(6, 16))
        ctk.CTkButton(
            btn_row, text="DISCARD" if idle_context else "CANCEL", height=38, width=110,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            corner_radius=12, font=(FONT_FAMILY, 10, "bold"), command=self.destroy,
        ).pack(side="left")

        self.save_btn = ctk.CTkButton(
            btn_row, text="LOG ACTIVITY", height=38,
            fg_color=ACCENT, hover_color="#e4e4e7", text_color=BG,
            corner_radius=12, font=(FONT_FAMILY, 10, "bold"), command=self._submit,
        )
        self.save_btn.pack(side="right", fill="x", expand=True, padx=(10, 0))

    def _set_label(self, txt: str):
        self.label_entry.delete(0, "end")
        self.label_entry.insert(0, txt)

    def _set_cat(self, cat: str):
        self.category = cat
        if cat == "productive":
            self.btn_cat_prod.configure(fg_color=GREEN, text_color=BG)
            self.btn_cat_neut.configure(fg_color="#18181b", text_color=TEXT_MUTED)
        else:
            self.btn_cat_neut.configure(fg_color="#52525b", text_color=TEXT_PRIMARY)
            self.btn_cat_prod.configure(fg_color="#18181b", text_color=TEXT_MUTED)

    def _submit(self):
        raw_mins = self.mins_entry.get().strip()
        try:
            mins = int(raw_mins)
            if mins < 1 or mins > 480:
                raise ValueError()
        except ValueError:
            self.err_lbl.configure(text="Enter minutes between 1 and 480.")
            return

        label = self.label_entry.get().strip() or "Offline Study"
        cat = self.category
        self.save_btn.configure(state="disabled", text="SAVING...")

        def _worker():
            self.engine.log_offline_activity(label, mins, cat)
            try:
                if self.winfo_exists():
                    self.after(0, self._done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _done(self):
        if self.on_logged:
            self.on_logged()
        if self.winfo_exists():
            self.destroy()


class TodayInsightsDialog(ctk.CTkToplevel):
    """Displays cross-device Today activity breakdown fetched from `/productivity/dashboard-stats`."""

    def __init__(self, master, api_client):
        super().__init__(master)
        self.client = api_client
        self.stats_data: dict | None = None
        self.platform_filter = "all"  # all | desktop | web | mobile

        self.title("POLARIS — Today's Cross-Device Activity")
        self.geometry("560x620")
        self.minsize(480, 520)
        self.configure(fg_color=BG)
        self.transient(master)
        self.grab_set()

        hdr = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=0, height=62)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)

        self.lbl_total = ctk.CTkLabel(
            hdr, text="TODAY BREAKDOWN · LOADING...",
            font=(FONT_FAMILY, 12, "bold"), text_color=TEXT_PRIMARY, anchor="w",
        )
        self.lbl_total.pack(side="left", padx=20, pady=18)

        ctk.CTkButton(
            hdr, text="REFRESH", height=28, width=82,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            corner_radius=10, font=(FONT_FAMILY, 9, "bold"),
            command=self._load_async,
        ).pack(side="right", padx=16, pady=17)

        self.summary_lbl = ctk.CTkLabel(
            self, text="", font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w",
        )
        self.summary_lbl.pack(fill="x", padx=20, pady=(10, 6))

        tabs = ctk.CTkFrame(self, fg_color="transparent")
        tabs.pack(fill="x", padx=16, pady=(0, 8))
        self.filter_buttons: dict[str, ctk.CTkButton] = {}
        for key, label in (("all", "ALL"), ("desktop", "DESKTOP"), ("web", "WEB"), ("mobile", "MOBILE")):
            b = ctk.CTkButton(
                tabs, text=label, height=28, width=88, corner_radius=10,
                font=(FONT_FAMILY, 9, "bold"),
                command=lambda k=key: self._set_filter(k),
            )
            b.pack(side="left", padx=4)
            self.filter_buttons[key] = b

        self.list_frame = ctk.CTkScrollableFrame(
            self, fg_color=CARD, corner_radius=16, border_width=1, border_color=CARD_BORDER
        )
        self.list_frame.pack(fill="both", expand=True, padx=16, pady=(0, 16))

        self._update_filter_styles()
        self._load_async()

    def _update_filter_styles(self):
        for k, b in self.filter_buttons.items():
            active = k == self.platform_filter
            b.configure(
                fg_color=ACCENT if active else "#18181b",
                text_color=BG if active else TEXT_MUTED,
            )

    def _set_filter(self, key: str):
        self.platform_filter = key
        self._update_filter_styles()
        self._render()

    def _load_async(self):
        self.lbl_total.configure(text="TODAY BREAKDOWN · LOADING...")

        def _worker():
            data = self.client.get_dashboard_stats()
            try:
                if self.winfo_exists():
                    self.after(0, self._on_loaded, data)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_loaded(self, data: dict | None):
        if not self.winfo_exists():
            return
        self.stats_data = data
        if not data:
            self.lbl_total.configure(text="TODAY BREAKDOWN · OFFLINE")
            self.summary_lbl.configure(text="Could not fetch stats from backend.")
            self._render()
            return

        total_fmt = data.get("formatted_total_time", "0s")
        self.lbl_total.configure(text=f"TODAY TOTAL · {total_fmt.upper()}")
        cs = data.get("category_summary") or {}
        prod = cs.get("productive", {}).get("formatted_time", "0s")
        neut = cs.get("neutral", {}).get("formatted_time", "0s")
        dist = cs.get("distracting", {}).get("formatted_time", "0s")
        self.summary_lbl.configure(text=f"Productive: {prod}   ·   Neutral: {neut}   ·   Distracting: {dist}")
        self._render()

    def _render(self):
        for w in self.list_frame.winfo_children():
            w.destroy()

        sites = (self.stats_data or {}).get("sites") or []
        filtered = []
        for s in sites:
            dom = str(s.get("domain") or "")
            if self.platform_filter == "desktop" and not dom.startswith("desktop://"):
                continue
            if self.platform_filter == "mobile" and not dom.startswith("mobile://"):
                continue
            if self.platform_filter == "web" and (dom.startswith("desktop://") or dom.startswith("mobile://")):
                continue
            filtered.append(s)

        if not filtered:
            ctk.CTkLabel(
                self.list_frame, text="No recorded activity in this filter today.",
                font=(FONT_FAMILY, 11), text_color=TEXT_DIM,
            ).pack(pady=28)
            return

        cat_clr = {"productive": GREEN, "distracting": RED, "neutral": TEXT_MUTED}
        for s in filtered[:50]:
            dom = str(s.get("domain") or "")
            if dom.startswith("desktop://"):
                label = dom[len("desktop://"):]
                tag = "PC"
            elif dom.startswith("mobile://"):
                label = dom[len("mobile://"):]
                tag = "PHONE"
            else:
                label = dom
                tag = "WEB"

            cat = s.get("category") or "neutral"
            fmt = s.get("formatted_time") or f"{s.get('total_seconds', 0)}s"
            pct = s.get("percentage", 0)

            row = ctk.CTkFrame(self.list_frame, fg_color="#161618", corner_radius=12)
            row.pack(fill="x", padx=6, pady=3)

            ctk.CTkLabel(
                row, text=tag, width=48, font=(FONT_FAMILY, 8, "bold"),
                text_color=TEXT_DIM, fg_color="#222226", corner_radius=6,
            ).pack(side="left", padx=(10, 8), pady=8)

            ctk.CTkLabel(
                row, text=label[:42], font=(FONT_FAMILY, 11),
                text_color=TEXT_PRIMARY, anchor="w",
            ).pack(side="left", fill="x", expand=True)

            ctk.CTkLabel(
                row, text=cat.upper(), font=(FONT_FAMILY, 8, "bold"),
                text_color=cat_clr.get(cat, TEXT_MUTED),
            ).pack(side="right", padx=(8, 12))

            ctk.CTkLabel(
                row, text=f"{fmt} ({pct}%)", font=(FONT_FAMILY, 10, "bold"),
                text_color=TEXT_MUTED,
            ).pack(side="right", padx=4)


class PinDialog(ctk.CTkToplevel):
    """PIN prompt to verify, enable, change, or disable Parental / Self-Lock protection."""

    def __init__(self, master, mode: str = "verify", action_label: str = "", on_changed=None):
        super().__init__(master)
        self.mode = mode
        self.on_changed = on_changed
        self.verified = False

        self.title("POLARIS — PIN Protection")
        self.geometry("390x320" if mode == "set" and has_pin() else "390x265")
        self.resizable(False, False)
        self.configure(fg_color=BG)
        self.transient(master)
        self.grab_set()

        card = ctk.CTkFrame(
            self, fg_color=CARD, corner_radius=20, border_width=1, border_color=CARD_BORDER
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        if mode == "verify":
            ctk.CTkLabel(
                card, text="PIN REQUIRED", font=(FONT_FAMILY, 10, "bold"),
                text_color=AMBER, anchor="w",
            ).pack(fill="x", padx=20, pady=(18, 4))
            ctk.CTkLabel(
                card,
                text=f"Enter your PIN to {action_label or 'continue'}.",
                font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w", wraplength=320,
            ).pack(fill="x", padx=20, pady=(0, 10))
            self.pin_entry = ctk.CTkEntry(
                card, placeholder_text="Enter PIN", show="*", height=38,
                fg_color=INPUT_BG, border_color=CARD_BORDER, border_width=1,
                corner_radius=10, font=(FONT_FAMILY, 13), text_color=TEXT_PRIMARY,
            )
            self.pin_entry.pack(fill="x", padx=20, pady=(0, 8))
            self.pin_entry.bind("<Return>", lambda e: self._submit_verify())
            self.pin_entry.focus()

            self.err_lbl = ctk.CTkLabel(card, text="", font=(FONT_FAMILY, 10, "bold"), text_color=RED)
            self.err_lbl.pack(fill="x", padx=20)

            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=(8, 16))
            ctk.CTkButton(
                row, text="CANCEL", height=36, width=100,
                fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
                corner_radius=10, font=(FONT_FAMILY, 10, "bold"), command=self.destroy,
            ).pack(side="left")
            ctk.CTkButton(
                row, text="UNLOCK", height=36,
                fg_color=ACCENT, hover_color="#e4e4e7", text_color=BG,
                corner_radius=10, font=(FONT_FAMILY, 10, "bold"), command=self._submit_verify,
            ).pack(side="right", fill="x", expand=True, padx=(10, 0))
        else:
            existing = has_pin()
            ctk.CTkLabel(
                card, text="MANAGE PARENTAL / SELF-LOCK PIN",
                font=(FONT_FAMILY, 10, "bold"), text_color=TEXT_DIM, anchor="w",
            ).pack(fill="x", padx=20, pady=(16, 8))

            self.cur_entry = None
            if existing:
                self.cur_entry = ctk.CTkEntry(
                    card, placeholder_text="Current PIN", show="*", height=36,
                    fg_color=INPUT_BG, border_color=CARD_BORDER, border_width=1,
                    corner_radius=10, font=(FONT_FAMILY, 12), text_color=TEXT_PRIMARY,
                )
                self.cur_entry.pack(fill="x", padx=20, pady=(0, 8))

            self.new_entry = ctk.CTkEntry(
                card, placeholder_text="New PIN (4-8 digits)", show="*", height=36,
                fg_color=INPUT_BG, border_color=CARD_BORDER, border_width=1,
                corner_radius=10, font=(FONT_FAMILY, 12), text_color=TEXT_PRIMARY,
            )
            self.new_entry.pack(fill="x", padx=20, pady=(0, 8))

            self.err_lbl = ctk.CTkLabel(card, text="", font=(FONT_FAMILY, 10, "bold"), text_color=RED)
            self.err_lbl.pack(fill="x", padx=20)

            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=(8, 16))
            if existing:
                ctk.CTkButton(
                    row, text="DISABLE PIN", height=36, width=106,
                    fg_color="#27272a", hover_color=RED, text_color=TEXT_PRIMARY,
                    corner_radius=10, font=(FONT_FAMILY, 9, "bold"), command=self._disable_pin,
                ).pack(side="left")
            ctk.CTkButton(
                row, text="SAVE PIN", height=36,
                fg_color=ACCENT, hover_color="#e4e4e7", text_color=BG,
                corner_radius=10, font=(FONT_FAMILY, 10, "bold"), command=self._save_new_pin,
            ).pack(side="right", fill="x", expand=True, padx=(10 if existing else 0, 0))

    def _submit_verify(self):
        if verify_pin(self.pin_entry.get().strip()):
            self.verified = True
            self.destroy()
        else:
            self.err_lbl.configure(text="Incorrect PIN.")
            self.pin_entry.delete(0, "end")

    def _save_new_pin(self):
        if self.cur_entry is not None and not verify_pin(self.cur_entry.get().strip()):
            self.err_lbl.configure(text="Current PIN is incorrect.")
            return
        new_pin = self.new_entry.get().strip()
        if len(new_pin) < 4:
            self.err_lbl.configure(text="PIN must be at least 4 characters.")
            return
        set_pin(new_pin)
        if self.on_changed:
            self.on_changed()
        self.destroy()

    def _disable_pin(self):
        if self.cur_entry is not None and not verify_pin(self.cur_entry.get().strip()):
            self.err_lbl.configure(text="Enter current PIN first to disable.")
            return
        set_pin(None)
        if self.on_changed:
            self.on_changed()
        self.destroy()


def ask_pin(master, action_label: str) -> bool:
    """Blockingly prompt for PIN if configured; returns True when allowed."""
    if not has_pin():
        return True
    dlg = PinDialog(master, mode="verify", action_label=action_label)
    master.wait_window(dlg)
    return bool(dlg.verified)
