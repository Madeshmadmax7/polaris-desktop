"""
LifeOS Desktop Agent — Modal Dialogs
Server Endpoint Configuration & Blocked/Allowed Application Rules Manager.
"""

import threading
import tkinter as tk
import customtkinter as ctk

BG = "#000000"
PANEL = "#0a0a0a"
CARD = "#111111"
CARD_BORDER = "#1a1a1a"
ACCENT = "#ffffff"
TEXT_PRIMARY = "#ffffff"
TEXT_MUTED = "#a1a1aa"
TEXT_DIM = "#52525b"
GREEN = "#22c55e"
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
            tab_bar, text="FOCUS ALLOWLIST", height=34, corner_radius=12,
            font=(FONT_FAMILY, 10, "bold"), command=lambda: self._switch_tab("allowed"),
        )
        self.btn_tab_allowed.pack(side="left", padx=4, pady=11)

        self.btn_reset_allowed = ctk.CTkButton(
            tab_bar, text="RESET ESSENTIALS", height=30, width=120,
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
        if tab == "blocked":
            self.btn_tab_blocked.configure(fg_color=ACCENT, text_color=BG)
            self.btn_tab_allowed.configure(fg_color="#18181b", text_color=TEXT_MUTED)
            self.btn_reset_allowed.pack_forget()
            self.lbl_rules_header.configure(text="BLOCKED APPLICATIONS")
        else:
            self.btn_tab_allowed.configure(fg_color=ACCENT, text_color=BG)
            self.btn_tab_blocked.configure(fg_color="#18181b", text_color=TEXT_MUTED)
            self.btn_reset_allowed.pack(side="right", padx=16, pady=13)
            self.lbl_rules_header.configure(text="ALLOWED IN STRICT ALLOWLIST FOCUS MODE")

        self._render_rules()
        self._refresh_running()

    def _add_manual(self):
        val = self.entry_exe.get().strip()
        if not val:
            return
        if self.tab == "blocked":
            self.blocker.add_blocked_app(val)
        else:
            self.blocker.add_allowed_app(val)
        self.entry_exe.delete(0, "end")
        self._notify_and_render()

    def _reset_essentials(self):
        self.blocker.reset_allowed_to_defaults()
        self._notify_and_render()

    def _remove_rule(self, exe: str):
        if self.tab == "blocked":
            self.blocker.remove_blocked_app(exe)
        else:
            self.blocker.remove_allowed_app(exe)
        self._notify_and_render()

    def _quick_add_running(self, exe: str):
        if self.tab == "blocked":
            self.blocker.add_blocked_app(exe)
        else:
            self.blocker.add_allowed_app(exe)
        self._notify_and_render()

    def _notify_and_render(self):
        self._render_rules()
        self._refresh_running()
        if self.on_updated:
            self.on_updated()

    def _render_rules(self):
        for w in self.rules_frame.winfo_children():
            w.destroy()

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

        active_set = (
            set(self.blocker.get_blocked_list())
            if self.tab == "blocked"
            else set(self.blocker.get_allowed_list())
        )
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

            ctk.CTkButton(
                row,
                text="ADDED" if already else ("+ BLOCK" if self.tab == "blocked" else "+ ALLOW"),
                height=24, width=74,
                state="disabled" if already else "normal",
                fg_color="#27272a" if already else (RED if self.tab == "blocked" else GREEN),
                hover_color="#dc2626" if self.tab == "blocked" else "#16a34a",
                text_color=TEXT_DIM if already else (TEXT_PRIMARY if self.tab == "blocked" else BG),
                corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
                command=lambda target=exe: self._quick_add_running(target),
            ).pack(side="right", padx=8, pady=5)
