"""
LifeOS Desktop Agent — GUI Application
Dark-themed desktop companion matching the POLARIS web & mobile ecosystem.
Built with CustomTkinter, system tray controls, WebSocket sync, and Focus Shield.
"""

import ctypes
import os
import sys
import threading
from tkinter import messagebox
import webbrowser
import winreg
import customtkinter as ctk
from PIL import Image, ImageDraw
import keyboard
import win32api
import win32con
import win32event
import win32gui
import winerror

from api_client import LifeOSClient
from block_overlay import set_app_root
from blocker import AppBlocker
from command_dock import CommandDock
from config import APP_VERSION, has_pin, load_settings, save_settings
from dialogs import AppRulesDialog, PinDialog, QuickLogDialog, ServerConfigDialog, TodayInsightsDialog, ask_pin
from main import TrackingEngine
from tray import SystemTray
from ws_client import PolarisWSClient

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

BG = "#000000"
PANEL = "#0a0a0a"
CARD = "#111111"
CARD_BORDER = "#1a1a1a"
ACCENT = "#ffffff"
TEXT_PRIMARY = "#ffffff"
TEXT_MUTED = "#71717a"
TEXT_DIM = "#52525b"
GREEN = "#22c55e"
AMBER = "#facc15"
RED = "#ef4444"
NEUTRAL_CLR = "#71717a"
INPUT_BG = "#0d0d0d"
INPUT_BORDER = "#1a1a1a"

FONT_FAMILY = "Segoe UI"
WINDOW_TITLE = "POLARIS — Desktop Agent"
MUTEX_NAME = "Local\\POLARISDesktopAgentSingleInstanceMutex"
STARTUP_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APP_NAME = "POLARISDesktopAgent"
CATEGORY_ORDER = ["productive", "neutral", "distracting"]

_INSTANCE_MUTEX = None


def acquire_single_instance_mutex() -> bool:
    """
    Create a named Windows mutex so launching a second copy restores the running
    instance instead of spawning duplicate tray icons and tracking loops.
    """
    global _INSTANCE_MUTEX
    try:
        handle = win32event.CreateMutex(None, False, MUTEX_NAME)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            if handle:
                win32api.CloseHandle(handle)
            _focus_existing_window()
            return False
        _INSTANCE_MUTEX = handle
    except Exception:
        pass
    return True


def _focus_existing_window():
    try:
        hwnd = win32gui.FindWindow(None, WINDOW_TITLE)
        if hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


def release_single_instance_mutex():
    global _INSTANCE_MUTEX
    if _INSTANCE_MUTEX:
        try:
            win32api.CloseHandle(_INSTANCE_MUTEX)
        except Exception:
            pass
        _INSTANCE_MUTEX = None


def _make_round_icon(size=128):
    """Create a round LifeOS icon for the window."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([4, 4, size - 4, size - 4], fill=(10, 10, 26))
    draw.ellipse([16, 16, size - 16, size - 16], outline=(255, 255, 255), width=2)
    return img


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" "{os.path.abspath(__file__)}"'


def _is_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, STARTUP_APP_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def _set_startup_enabled(enabled: bool) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, STARTUP_APP_NAME, 0, winreg.REG_SZ, _startup_command())
            else:
                try:
                    winreg.DeleteValue(key, STARTUP_APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════
#  MAIN APPLICATION
# ══════════════════════════════════════════════════════════════

class LifeOSApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title(WINDOW_TITLE)
        self.geometry("580x880")
        self.minsize(520, 760)
        self.resizable(True, True)
        self.protocol("WM_DELETE_WINDOW", self._hide_to_tray)

        icon = _make_round_icon()
        self._photo = ctk.CTkImage(light_image=icon, dark_image=icon, size=(32, 32))

        self.client = LifeOSClient()
        self.blocker = AppBlocker(
            api_client=self.client,
            on_focus_change=self._on_blocker_focus_change,
        )
        self.engine = TrackingEngine(
            client=self.client,
            blocker=self.blocker,
            on_flush=self._schedule_today_refresh,
            on_idle_return=self._on_idle_return,
        )
        self.ws_client = PolarisWSClient(
            api_client=self.client,
            on_focus_start=self._on_ws_focus_start,
            on_focus_stop=self._on_ws_focus_stop,
            on_blocked_sync=lambda domains: self.blocker.apply_remote_blocked_sync(domains),
            on_rules_changed=lambda: self.blocker._fetch_blocked_list(),
        )
        self.tray = SystemTray(
            on_open=self._show_window,
            on_pause=self._pause_from_external,
            on_resume=self._resume_from_external,
            on_quit=self._quit,
            on_focus_start=lambda mins: self.after(0, lambda: self.start_focus(mins)),
            on_focus_stop=lambda: self.after(0, self.stop_focus),
            on_open_web=self._open_web_app,
        )

        self._current_frame = None
        self.today_summary: dict | None = None
        self.streak_info: dict | None = None
        self.active_plan_summary: dict | None = None
        self.daily_quests: list[dict] = []
        self.gamification_profile: dict | None = None
        self._idle_dialog: QuickLogDialog | None = None
        self._notif_stop_event = threading.Event()
        self._notif_thread: threading.Thread | None = None
        self._notif_lock = threading.Lock()
        self._seen_notification_ids: list[str] = list(
            load_settings().get("seen_notification_ids") or []
        )[-100:]

        set_app_root(self)
        self.command_dock = CommandDock(self, self._handle_dock_command)

        try:
            keyboard.add_hotkey("alt+space", self._on_hotkey)
        except Exception as e:
            print("Warning: Failed to bind alt+space hotkey:", e)

        try:
            keyboard.add_hotkey("ctrl+alt+f", self._on_focus_hotkey)
        except Exception as e:
            print("Warning: Failed to bind ctrl+alt+f hotkey:", e)

        # Verify session in background so window appears instantly
        self._show_loading()
        threading.Thread(target=self._bootstrap_session, daemon=True).start()

    def _safe_after(self, fn):
        try:
            if self.winfo_exists():
                self.after(0, fn)
        except Exception:
            pass

    def _bootstrap_session(self):
        status = self.client.check_session_status()
        self._safe_after(lambda: self._on_bootstrap_result(status))

    def _on_bootstrap_result(self, status: str):
        if not self.winfo_exists():
            return
        if status == "valid":
            self._check_admin_and_proceed()
        elif status == "offline" and self.client.is_authenticated:
            self._switch(LoginScreen, offline_session=True)
        else:
            self._show_login()

    def _on_hotkey(self):
        if self.client.is_authenticated:
            self.after(0, self.command_dock.toggle)

    def _on_focus_hotkey(self):
        if self.client.is_authenticated:
            self._safe_after(self._toggle_focus_shortcut)

    def _toggle_focus_shortcut(self):
        if not self.client.is_authenticated:
            return
        if self.blocker.focus_mode:
            self.stop_focus()
        else:
            mins = (
                self._current_frame.selected_duration
                if isinstance(self._current_frame, DashboardScreen) and self._current_frame.winfo_exists()
                else 25
            )
            self.start_focus(mins)

    # ── Shared Focus & Tracking Actions ──────────────────────

    def start_focus(self, duration_minutes: int = 25):
        if not self.client.is_authenticated:
            self._show_window()
            return
        mins = max(1, min(int(duration_minutes), 180))
        self.blocker.start_focus_timer(mins)
        self._sync_dashboard_switches()

        def _sync():
            self.blocker.sweep_visible_windows()
            self.client.start_focus_session(mins, f"{mins} min")

        threading.Thread(target=_sync, daemon=True).start()

    def _on_idle_return(self, idle_seconds: int, last_app: str):
        def _open_recovery():
            if not self.winfo_exists():
                return
            if self._idle_dialog is not None:
                try:
                    if self._idle_dialog.winfo_exists():
                        return
                except Exception:
                    pass
            self._idle_dialog = QuickLogDialog(
                self,
                self.engine,
                idle_context=(idle_seconds, last_app),
                on_logged=self._schedule_today_refresh,
            )

        self._safe_after(_open_recovery)

    def stop_focus(self, from_remote: bool = False) -> bool:
        if not from_remote and not self.blocker.can_stop_focus_early():
            rem = self.blocker.focus_remaining_seconds
            rm, rs = divmod(rem, 60)
            messagebox.showinfo(
                "Strict Focus Lock Active",
                f"Strict Lock prevents ending Focus Mode early ({rm}m {rs:02d}s remaining).",
            )
            self._sync_dashboard_switches()
            return False

        if not from_remote and self.blocker.focus_mode and not ask_pin(self, "stop Focus Mode"):
            self._sync_dashboard_switches()
            return False

        self.blocker.stop_focus_timer(force=from_remote)
        self._sync_dashboard_switches()

        if not from_remote:
            def _sync():
                self.client.stop_focus_session()

            threading.Thread(target=_sync, daemon=True).start()
        return True

    def _on_blocker_focus_change(self, active: bool):
        self._safe_after(self._sync_dashboard_switches)

    def _on_ws_focus_start(self, duration_minutes: int, preset_label: str, data: dict):
        def _apply():
            self.blocker.start_focus_timer(duration_minutes, from_remote=True)
            domains = data.get("blocked_domains") or []
            if domains:
                self.blocker.apply_remote_blocked_sync(domains)
            self._sync_dashboard_switches()

        self._safe_after(_apply)

    def _on_ws_focus_stop(self, data: dict):
        def _apply():
            self.blocker.stop_focus_timer(force=True)
            domains = data.get("default_blocked") or []
            self.blocker.apply_remote_blocked_sync(domains)
            self._sync_dashboard_switches()

        self._safe_after(_apply)

    def _sync_dashboard_switches(self):
        if isinstance(self._current_frame, DashboardScreen) and self._current_frame.winfo_exists():
            self._current_frame.sync_control_states()

    def _pause_from_external(self):
        self.engine.pause()
        self._safe_after(self._sync_dashboard_switches)

    def _resume_from_external(self):
        self.engine.resume()
        self._safe_after(self._sync_dashboard_switches)

    def _handle_dock_command(self, action: str):
        if not self.client.is_authenticated and action != "stats":
            self._show_window()
            return

        if action == "focus-25":
            self.start_focus(25)
        elif action == "focus-50":
            self.start_focus(50)
        elif action == "focus-stop":
            self.stop_focus()
        elif action == "block":
            self.blocker.distraction_blocker_enabled = True
            self._sync_dashboard_switches()
        elif action == "unblock":
            self.blocker.distraction_blocker_enabled = False
            self._sync_dashboard_switches()
        elif action == "pause":
            self.engine.pause()
            self.tray.update_status("paused")
            self._sync_dashboard_switches()
        elif action == "resume":
            self.engine.resume()
            self.tray.update_status("active")
            self._sync_dashboard_switches()
        elif action == "stats":
            self._show_window()

    def _schedule_today_refresh(self):
        threading.Thread(target=self._fetch_today_metrics, daemon=True).start()

    def _fetch_today_metrics(self):
        today = self.client.get_today_summary()
        streak = self.client.get_streak()
        plans = self.client.get_study_plans()
        quests = self.client.get_quests()
        profile = self.client.get_gamification_profile()

        plan_summary = None
        if plans:
            active_plan = plans[0]
            plan_id = str(active_plan.get("id") or "")
            progress = self.client.get_study_plan_progress(plan_id) if plan_id else None
            chapters = (active_plan.get("plan_data") or {}).get("chapters") or []
            prog_chapters = (progress or {}).get("chapters") or []
            total_ch = int((progress or {}).get("total_chapters") or len(chapters))
            completed_ch = int((progress or {}).get("completed_chapters") or 0)
            next_chapter = None
            for ch in prog_chapters:
                if not ch.get("is_completed"):
                    next_chapter = ch.get("chapter_title") or ch.get("youtube_title")
                    break
            if not next_chapter and chapters:
                idx = min(completed_ch, len(chapters) - 1)
                ch_obj = chapters[idx] if isinstance(chapters[idx], dict) else {}
                next_chapter = ch_obj.get("title") or ch_obj.get("topic") or active_plan.get("goal")
            plan_summary = {
                "id": plan_id,
                "title": active_plan.get("title") or active_plan.get("goal") or "Active Study Plan",
                "completed_chapters": completed_ch,
                "total_chapters": total_ch,
                "next_chapter": next_chapter or "",
                "quiz_unlocked": bool((progress or {}).get("quiz_unlocked") or active_plan.get("quiz_unlocked")),
            }

        self.today_summary = today
        self.streak_info = streak
        self.active_plan_summary = plan_summary
        self.daily_quests = quests or []
        self.gamification_profile = profile
        self._safe_after(self._apply_today_metrics)

    def _apply_today_metrics(self):
        if isinstance(self._current_frame, DashboardScreen) and self._current_frame.winfo_exists():
            self._current_frame.update_remote_metrics(
                self.today_summary,
                self.streak_info,
                self.active_plan_summary,
                self.daily_quests,
                self.gamification_profile,
            )

    def _start_notification_poller(self):
        if self._notif_thread and self._notif_thread.is_alive():
            return
        self._notif_stop_event.clear()
        self._notif_thread = threading.Thread(target=self._notification_poll_loop, daemon=True)
        self._notif_thread.start()

    def _stop_notification_poller(self):
        self._notif_stop_event.set()
        self._notif_thread = None

    def _notification_poll_loop(self):
        # Short initial delay so login UI finishes settling first
        if self._notif_stop_event.wait(3):
            return
        while not self._notif_stop_event.is_set():
            if self.client.is_authenticated:
                try:
                    self._poll_notifications_once()
                except Exception:
                    pass
            if self._notif_stop_event.wait(60):
                break

    def _poll_notifications_once(self):
        payload = self.client.get_notifications(limit=20)
        if not payload:
            return
        items = payload.get("notifications") or []
        to_notify: list[tuple[str, str]] = []
        changed = False
        with self._notif_lock:
            seen_set = set(self._seen_notification_ids)
            for item in items:
                nid = str(item.get("id") or "")
                if not nid or nid in seen_set:
                    continue
                self._seen_notification_ids.append(nid)
                seen_set.add(nid)
                changed = True
                if not item.get("is_read") and len(to_notify) < 3:
                    to_notify.append((
                        str(item.get("title") or "POLARIS Notification"),
                        str(item.get("message") or ""),
                    ))
            if changed:
                self._seen_notification_ids = self._seen_notification_ids[-100:]
                cfg = load_settings()
                cfg["seen_notification_ids"] = list(self._seen_notification_ids)
                save_settings(cfg)
        for title, msg in to_notify:
            AppBlocker._show_notification(title, msg)

    @staticmethod
    def _open_web_app():
        web_url = load_settings().get("web_url") or "http://localhost:5173"
        webbrowser.open(web_url)

    # ── Window Management ────────────────────────────────────

    def _hide_to_tray(self):
        self.withdraw()
        self.tray.start()

    def _show_window(self):
        self.after(0, self.deiconify)
        self.after(0, self.lift)
        self.after(0, self.focus_force)

    def logout_user(self):
        if not ask_pin(self, "sign out"):
            return
        self._stop_notification_poller()
        self.engine.stop()
        self.blocker.stop_sync()
        self.ws_client.stop()
        self.client.logout()
        self.today_summary = None
        self.streak_info = None
        self.active_plan_summary = None
        self.daily_quests = []
        self.gamification_profile = None
        self._show_login()

    def _quit(self):
        self._stop_notification_poller()
        self.engine.stop()
        self.blocker.stop_sync()
        self.ws_client.stop()
        self.tray.stop()
        release_single_instance_mutex()
        self.destroy()
        os._exit(0)

    # ── Screen Navigation ────────────────────────────────────

    def _switch(self, frame_cls, **kwargs):
        if self._current_frame:
            self._current_frame.destroy()
        self._current_frame = frame_cls(self, **kwargs)
        self._current_frame.pack(fill="both", expand=True)

    def _show_loading(self):
        self._switch(LoadingScreen)

    def _show_login(self):
        self._switch(LoginScreen, offline_session=False)

    def _check_admin_and_proceed(self):
        """Elevate to administrator if needed (optional fallback to standard mode if denied)."""
        try:
            is_admin = ctypes.windll.shell32.IsUserAnAdmin()
        except Exception:
            is_admin = False

        if is_admin or "--no-elevate" in sys.argv:
            self._show_dashboard()
        else:
            if getattr(sys, "frozen", False):
                executable = sys.executable
                args = " ".join(sys.argv[1:])
            else:
                executable = sys.executable
                args = f'"{os.path.abspath(sys.argv[0])}" ' + " ".join(sys.argv[1:])

            release_single_instance_mutex()
            ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, args, None, 1)
            if ret > 32:
                sys.exit(0)
            else:
                acquire_single_instance_mutex()
                self._show_dashboard()

    def _show_dashboard(self):
        self._switch(DashboardScreen)
        if not self.engine.is_running:
            self.engine.start()
        self.blocker.start_sync()
        self.ws_client.start()
        self.tray.start()
        self._schedule_today_refresh()
        self._start_notification_poller()


# ══════════════════════════════════════════════════════════════
#  LOADING SCREEN
# ══════════════════════════════════════════════════════════════

class LoadingScreen(ctk.CTkFrame):
    def __init__(self, master: LifeOSApp):
        super().__init__(master, fg_color=BG)
        center = ctk.CTkFrame(self, fg_color="transparent")
        center.place(relx=0.5, rely=0.45, anchor="center")
        ctk.CTkLabel(
            center, text="POLARIS", font=(FONT_FAMILY, 36, "normal"), text_color=TEXT_PRIMARY
        ).pack(pady=(0, 8))
        ctk.CTkLabel(
            center, text="CHECKING SESSION...", font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_DIM
        ).pack()


# ══════════════════════════════════════════════════════════════
#  LOGIN SCREEN
# ══════════════════════════════════════════════════════════════

class LoginScreen(ctk.CTkFrame):
    def __init__(self, master: LifeOSApp, offline_session: bool = False):
        super().__init__(master, fg_color=BG)
        self.app = master

        ctk.CTkLabel(self, text="", height=56, fg_color=BG).pack()

        ctk.CTkLabel(
            self, text="POLARIS",
            font=(FONT_FAMILY, 36, "normal"), text_color=TEXT_PRIMARY,
        ).pack(pady=(0, 4))

        ctk.CTkLabel(
            self, text="ACCESS PORTAL",
            font=(FONT_FAMILY, 18, "normal"), text_color=TEXT_PRIMARY,
        ).pack(pady=(0, 4))

        ctk.CTkLabel(
            self, text="INITIALIZE AUTHENTICATED SESSION",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM,
        ).pack(pady=(0, 28))

        self.error_frame = ctk.CTkFrame(self, fg_color=BG, height=0)
        self.error_frame.pack(fill="x", padx=50)
        self.error_label = ctk.CTkLabel(
            self.error_frame, text="",
            font=(FONT_FAMILY, 9, "bold"),
            text_color=BG, fg_color=ACCENT, corner_radius=16, height=38, wraplength=380,
        )

        # Email field
        ctk.CTkLabel(
            self, text="IDENTIFIER",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(fill="x", padx=55, pady=(0, 4))

        self.email_entry = ctk.CTkEntry(
            self, placeholder_text="entity@neural-link.com",
            width=360, height=48, fg_color=INPUT_BG, border_color=INPUT_BORDER,
            border_width=1, corner_radius=18, font=(FONT_FAMILY, 12),
            text_color=TEXT_PRIMARY, placeholder_text_color=TEXT_DIM,
        )
        self.email_entry.pack(padx=50, pady=(0, 14))

        # Password field
        ctk.CTkLabel(
            self, text="SECURITY KEY",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(fill="x", padx=55, pady=(0, 4))

        self.pass_entry = ctk.CTkEntry(
            self, placeholder_text="\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022",
            width=360, height=48, show="*", fg_color=INPUT_BG, border_color=INPUT_BORDER,
            border_width=1, corner_radius=18, font=(FONT_FAMILY, 12),
            text_color=TEXT_PRIMARY, placeholder_text_color=TEXT_DIM,
        )
        self.pass_entry.pack(padx=50, pady=(0, 24))
        self.pass_entry.bind("<Return>", lambda e: self._do_login())

        self.login_btn = ctk.CTkButton(
            self, text="AUTHORIZE SESSION    \u2192",
            width=360, height=52, fg_color=ACCENT, text_color=BG,
            hover_color="#e4e4e7", corner_radius=26, font=(FONT_FAMILY, 11, "bold"),
            command=self._do_login,
        )
        self.login_btn.pack(padx=50)

        # If a saved token exists while server was offline, allow retrying or continuing offline
        if offline_session:
            offline_row = ctk.CTkFrame(self, fg_color="transparent")
            offline_row.pack(fill="x", padx=64, pady=(14, 0))
            ctk.CTkButton(
                offline_row, text="RETRY SAVED SESSION", height=36,
                fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
                corner_radius=12, font=(FONT_FAMILY, 10, "bold"),
                command=self._retry_saved,
            ).pack(side="left", fill="x", expand=True, padx=(0, 6))
            ctk.CTkButton(
                offline_row, text="CONTINUE OFFLINE", height=36,
                fg_color="#18181b", hover_color="#27272a", text_color=GREEN,
                corner_radius=12, font=(FONT_FAMILY, 10, "bold"),
                command=self.app._check_admin_and_proceed,
            ).pack(side="right", fill="x", expand=True, padx=(6, 0))
            self._show_error(f"SERVER UNREACHABLE ({self.app.client.api_base_url}) — SESSION PRESERVED")

        # Server Endpoint Pill
        srv_card = ctk.CTkFrame(
            self, fg_color=CARD, corner_radius=14, border_width=1, border_color=CARD_BORDER
        )
        srv_card.pack(fill="x", padx=64, pady=(26, 0))

        self.lbl_server = ctk.CTkLabel(
            srv_card, text=f"Server: {self.app.client.api_base_url}",
            font=(FONT_FAMILY, 10), text_color=TEXT_MUTED, anchor="w",
        )
        self.lbl_server.pack(side="left", padx=12, pady=10, fill="x", expand=True)

        ctk.CTkButton(
            srv_card, text="CHANGE", height=26, width=72,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
            command=self._open_server_dialog,
        ).pack(side="right", padx=10, pady=8)

        ctk.CTkFrame(self, fg_color=INPUT_BORDER, height=1).pack(fill="x", padx=50, pady=(26, 0))
        ctk.CTkLabel(
            self, text=f"POLARIS DESKTOP AGENT v{APP_VERSION}",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM,
        ).pack(pady=(12, 0))

    def _open_server_dialog(self):
        ServerConfigDialog(
            self.app,
            self.app.client,
            on_saved=lambda url: self.lbl_server.configure(text=f"Server: {url}"),
        )

    def _retry_saved(self):
        threading.Thread(target=self.app._bootstrap_session, daemon=True).start()

    def _do_login(self):
        email = self.email_entry.get().strip()
        pwd = self.pass_entry.get().strip()
        if not email or not pwd:
            self._show_error("IDENTIFIER AND SECURITY KEY REQUIRED")
            return

        self.login_btn.configure(state="disabled", text="DECRYPTING...")
        self.update()

        def _task():
            ok, msg = self.app.client.login_with_credentials(email, pwd)
            self.app.after(0, self._on_result, ok, msg)

        threading.Thread(target=_task, daemon=True).start()

    def _on_result(self, ok, msg):
        if not self.winfo_exists():
            return
        self.login_btn.configure(state="normal", text="AUTHORIZE SESSION    \u2192")
        if ok:
            self.app._check_admin_and_proceed()
        else:
            self._show_error(f"CORE FAULT: {msg.upper()}")

    def _show_error(self, text):
        self.error_label.configure(text=f"  {text}  ")
        self.error_label.pack(fill="x", padx=0, pady=(0, 14))


# ══════════════════════════════════════════════════════════════
#  DASHBOARD SCREEN — Live tracking, Focus Shield & Today stats
# ══════════════════════════════════════════════════════════════

class DashboardScreen(ctk.CTkFrame):
    def __init__(self, master: LifeOSApp):
        super().__init__(master, fg_color=BG)
        self.app = master
        self.selected_duration = master.blocker.focus_duration_minutes or 25

        # ── Header bar ───
        header = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=0, height=68)
        header.pack(fill="x")
        header.pack_propagate(False)

        username = self.app.client.user_info.get("username", "Entity")
        ctk.CTkLabel(
            header, text="POLA", font=(FONT_FAMILY, 18, "normal"), text_color=TEXT_PRIMARY,
        ).pack(side="left", padx=(20, 0), pady=20)
        ctk.CTkLabel(
            header, text="RIS", font=(FONT_FAMILY, 18, "bold"), text_color=TEXT_PRIMARY,
        ).pack(side="left", pady=20)

        ctk.CTkButton(
            header, text="SIGN OUT", height=28, width=76,
            fg_color="#18181b", hover_color=RED, text_color=TEXT_MUTED,
            corner_radius=10, font=(FONT_FAMILY, 9, "bold"),
            command=self.app.logout_user,
        ).pack(side="right", padx=(6, 16), pady=20)

        self.track_var = ctk.StringVar(value="off" if self.app.engine.is_paused else "on")
        self.toggle = ctk.CTkSwitch(
            header, text="", variable=self.track_var, onvalue="on", offvalue="off",
            command=self._toggle_tracking, progress_color=GREEN, width=46,
        )
        self.toggle.pack(side="right", padx=(8, 6), pady=20)

        self.status_pill = ctk.CTkLabel(
            header, text="ACTIVE", font=(FONT_FAMILY, 8, "bold"), text_color=GREEN,
        )
        self.status_pill.pack(side="right", pady=20)

        # ── Scrollable content ───
        content = ctk.CTkScrollableFrame(self, fg_color=BG, corner_radius=0)
        content.pack(fill="both", expand=True)

        ctk.CTkLabel(
            content, text="NEURAL / DESKTOP / LIVE",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(fill="x", padx=24, pady=(18, 2))

        ctk.CTkLabel(
            content, text=f"Welcome back, {username}",
            font=(FONT_FAMILY, 22, "normal"), text_color=TEXT_PRIMARY, anchor="w",
        ).pack(fill="x", padx=24, pady=(0, 16))

        # ── Current Activity Card ───
        activity_card = ctk.CTkFrame(
            content, fg_color=CARD, corner_radius=24, border_width=1, border_color=CARD_BORDER
        )
        activity_card.pack(fill="x", padx=20, pady=(0, 12))

        top_act = ctk.CTkFrame(activity_card, fg_color="transparent")
        top_act.pack(fill="x", padx=24, pady=(18, 0))
        ctk.CTkLabel(
            top_act, text="CURRENTLY TRACKING",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(side="left")

        self.lbl_queue = ctk.CTkLabel(
            top_act, text="", font=(FONT_FAMILY, 8, "bold"), text_color=AMBER, anchor="e"
        )
        self.lbl_queue.pack(side="right")

        self.lbl_app = ctk.CTkLabel(
            activity_card, text="Initializing...",
            font=(FONT_FAMILY, 26, "normal"), text_color=TEXT_PRIMARY, anchor="w",
        )
        self.lbl_app.pack(fill="x", padx=24, pady=(4, 0))

        self.lbl_title = ctk.CTkLabel(
            activity_card, text="Waiting for window detection...",
            font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w", wraplength=440,
        )
        self.lbl_title.pack(fill="x", padx=24, pady=(2, 0))

        self.lbl_timer = ctk.CTkLabel(
            activity_card, text="00:00",
            font=(FONT_FAMILY, 44, "normal"), text_color=TEXT_PRIMARY, anchor="w",
        )
        self.lbl_timer.pack(fill="x", padx=24, pady=(6, 4))

        cat_row = ctk.CTkFrame(activity_card, fg_color="transparent")
        cat_row.pack(fill="x", padx=24, pady=(0, 18))

        self.btn_cat = ctk.CTkButton(
            cat_row, text="NEUTRAL", height=26, width=106,
            font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_PRIMARY,
            fg_color=NEUTRAL_CLR, hover_color="#52525b", corner_radius=12,
            command=self._cycle_current_category,
        )
        self.btn_cat.pack(side="left")

        ctk.CTkLabel(
            cat_row, text="Click badge to reclassify app",
            font=(FONT_FAMILY, 9), text_color=TEXT_DIM,
        ).pack(side="left", padx=10)

        # ── Focus Shield Card ───
        focus_card = ctk.CTkFrame(
            content, fg_color=CARD, corner_radius=24, border_width=1, border_color=CARD_BORDER
        )
        focus_card.pack(fill="x", padx=20, pady=(0, 12))

        focus_inner = ctk.CTkFrame(focus_card, fg_color="transparent")
        focus_inner.pack(fill="x", padx=24, pady=(16, 6))

        ctk.CTkLabel(
            focus_inner, text="FOCUS SHIELD",
            font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_PRIMARY, anchor="w",
        ).pack(side="left")

        self.lbl_focus_countdown = ctk.CTkLabel(
            focus_inner, text="", font=(FONT_FAMILY, 11, "bold"), text_color=GREEN
        )
        self.lbl_focus_countdown.pack(side="left", padx=12)

        self.focus_var = ctk.StringVar(value="on" if self.app.blocker.focus_mode else "off")
        self.focus_switch = ctk.CTkSwitch(
            focus_inner, text="", variable=self.focus_var, onvalue="on", offvalue="off",
            command=self._toggle_focus, progress_color=GREEN, width=48,
        )
        self.focus_switch.pack(side="right")

        # Duration presets + custom minutes input
        dur_row = ctk.CTkFrame(focus_card, fg_color="transparent")
        dur_row.pack(fill="x", padx=24, pady=(4, 8))
        ctk.CTkLabel(
            dur_row, text="DURATION", font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM
        ).pack(side="left", padx=(0, 8))
        self.dur_buttons: dict[int, ctk.CTkButton] = {}
        for mins in (25, 50, 90):
            b = ctk.CTkButton(
                dur_row, text=f"{mins}m", height=26, width=44, corner_radius=10,
                font=(FONT_FAMILY, 10, "bold"),
                command=lambda m=mins: self._select_duration(m),
            )
            b.pack(side="left", padx=2)
            self.dur_buttons[mins] = b

        self.custom_dur_entry = ctk.CTkEntry(
            dur_row, placeholder_text="min", width=46, height=26,
            fg_color=INPUT_BG, border_color=INPUT_BORDER, border_width=1,
            corner_radius=8, font=(FONT_FAMILY, 10), text_color=TEXT_PRIMARY,
        )
        self.custom_dur_entry.pack(side="left", padx=(6, 4))
        self.custom_dur_entry.bind("<Return>", lambda e: self._apply_custom_duration())
        ctk.CTkButton(
            dur_row, text="SET", height=26, width=42, corner_radius=8,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            font=(FONT_FAMILY, 9, "bold"), command=self._apply_custom_duration,
        ).pack(side="left")

        self.break_bar = ctk.CTkFrame(focus_card, fg_color="#18181b", corner_radius=10)
        self.lbl_break = ctk.CTkLabel(
            self.break_bar, text="", font=(FONT_FAMILY, 10, "bold"), text_color=AMBER
        )
        self.lbl_break.pack(side="left", padx=12, pady=5)
        ctk.CTkButton(
            self.break_bar, text="DISMISS", height=22, width=64, corner_radius=8,
            fg_color="#27272a", hover_color="#3f3f46", text_color=TEXT_MUTED,
            font=(FONT_FAMILY, 8, "bold"), command=self.app.blocker.dismiss_break,
        ).pack(side="right", padx=8, pady=4)

        # Mode & Enforcement toggles
        self.opt_row = ctk.CTkFrame(focus_card, fg_color="transparent")
        self.opt_row.pack(fill="x", padx=24, pady=(2, 8))

        self.btn_shield_mode = ctk.CTkButton(
            self.opt_row, text="", height=28, corner_radius=10, font=(FONT_FAMILY, 9, "bold"),
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            command=self._toggle_shield_mode,
        )
        self.btn_shield_mode.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_enforce_mode = ctk.CTkButton(
            self.opt_row, text="", height=28, corner_radius=10, font=(FONT_FAMILY, 9, "bold"),
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            command=self._toggle_enforcement_mode,
        )
        self.btn_enforce_mode.pack(side="right", fill="x", expand=True, padx=(6, 0))

        # Always-on Distraction Blocker + Strict Focus Lock Switches
        strict_inner = ctk.CTkFrame(focus_card, fg_color="transparent")
        strict_inner.pack(fill="x", padx=24, pady=(4, 6))
        ctk.CTkLabel(
            strict_inner, text="STRICT FOCUS LOCK (NO EARLY STOP)",
            font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_MUTED, anchor="w",
        ).pack(side="left")
        self.strict_lock_var = ctk.StringVar(
            value="on" if self.app.blocker.strict_lock else "off"
        )
        ctk.CTkSwitch(
            strict_inner, text="", variable=self.strict_lock_var, onvalue="on", offvalue="off",
            command=self._toggle_strict_lock, progress_color=AMBER, width=48,
        ).pack(side="right")

        dist_inner = ctk.CTkFrame(focus_card, fg_color="transparent")
        dist_inner.pack(fill="x", padx=24, pady=(6, 8))
        ctk.CTkLabel(
            dist_inner, text="ALWAYS-ON DISTRACTION BLOCKER",
            font=(FONT_FAMILY, 9, "bold"), text_color=TEXT_MUTED, anchor="w",
        ).pack(side="left")
        self.dist_blocker_var = ctk.StringVar(
            value="on" if self.app.blocker.distraction_blocker_enabled else "off"
        )
        ctk.CTkSwitch(
            dist_inner, text="", variable=self.dist_blocker_var, onvalue="on", offvalue="off",
            command=self._toggle_distraction_blocker, progress_color=GREEN, width=48,
        ).pack(side="right")

        # Quick add bar + Manage Rules button
        add_frame = ctk.CTkFrame(focus_card, fg_color="transparent")
        add_frame.pack(fill="x", padx=24, pady=(2, 8))
        self.add_app_entry = ctk.CTkEntry(
            add_frame, placeholder_text="Quick block .exe (e.g. steam.exe)",
            height=34, fg_color=INPUT_BG, border_color=INPUT_BORDER,
            border_width=1, corner_radius=10, font=(FONT_FAMILY, 10), text_color=TEXT_PRIMARY,
        )
        self.add_app_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.add_app_entry.bind("<Return>", lambda e: self._add_custom_block())

        ctk.CTkButton(
            add_frame, text="BLOCK", height=34, width=72,
            fg_color=ACCENT, text_color=BG, hover_color="#e4e4e7",
            corner_radius=10, font=(FONT_FAMILY, 9, "bold"),
            command=self._add_custom_block,
        ).pack(side="right")

        rules_bar = ctk.CTkFrame(focus_card, fg_color="transparent")
        rules_bar.pack(fill="x", padx=24, pady=(2, 16))
        self.lbl_blocked = ctk.CTkLabel(
            rules_bar, text="RULES: 0  |  BLOCKED: 0",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_MUTED, anchor="w",
        )
        self.lbl_blocked.pack(side="left")

        ctk.CTkButton(
            rules_bar, text="MANAGE APPS & PICK RUNNING", height=28,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            corner_radius=10, font=(FONT_FAMILY, 9, "bold"),
            command=self._open_rules_dialog,
        ).pack(side="right")

        # ── Cross-Device Today Summary ───
        today_hdr = ctk.CTkFrame(content, fg_color="transparent")
        today_hdr.pack(fill="x", padx=24, pady=(8, 6))
        ctk.CTkLabel(
            today_hdr, text="TODAY ACROSS ALL DEVICES",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(side="left")
        ctk.CTkButton(
            today_hdr, text="TODAY DETAILS", height=24, width=100,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
            command=self._open_insights_dialog,
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            today_hdr, text="+ LOG OFFLINE", height=24, width=96,
            fg_color="#18181b", hover_color="#27272a", text_color=GREEN,
            corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
            command=self._open_quick_log_dialog,
        ).pack(side="right")

        today_grid = ctk.CTkFrame(content, fg_color="transparent")
        today_grid.pack(fill="x", padx=20)
        for col in range(3):
            today_grid.columnconfigure(col, weight=1)

        self.today_score_lbl = self._make_stat_card(today_grid, "SCORE", "--%", TEXT_PRIMARY, 0)
        self.today_prod_lbl = self._make_stat_card(today_grid, "TOTAL PROD", "--m", GREEN, 1)
        self.today_streak_lbl = self._make_stat_card(today_grid, "STREAK", "--d", AMBER, 2)

        # ── Desktop Session Metrics ───
        ctk.CTkLabel(
            content, text="THIS DESKTOP SESSION",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(fill="x", padx=24, pady=(12, 6))

        stats_grid = ctk.CTkFrame(content, fg_color="transparent")
        stats_grid.pack(fill="x", padx=20)
        for col in range(3):
            stats_grid.columnconfigure(col, weight=1)

        self.stat_prod = self._make_stat_card(stats_grid, "PRODUCTIVE", "0m", GREEN, 0)
        self.stat_dist = self._make_stat_card(stats_grid, "DISTRACTING", "0m", RED, 1)
        self.stat_neut = self._make_stat_card(stats_grid, "NEUTRAL", "0m", NEUTRAL_CLR, 2)

        # ── Active Study Plan & Daily Quests Card ───
        learn_card = ctk.CTkFrame(
            content, fg_color=CARD, corner_radius=20, border_width=1, border_color=CARD_BORDER
        )
        learn_card.pack(fill="x", padx=20, pady=(14, 0))

        learn_hdr = ctk.CTkFrame(learn_card, fg_color="transparent")
        learn_hdr.pack(fill="x", padx=20, pady=(14, 4))
        ctk.CTkLabel(
            learn_hdr, text="STUDY PLAN & QUESTS",
            font=(FONT_FAMILY, 8, "bold"), text_color=TEXT_DIM, anchor="w",
        ).pack(side="left")
        ctk.CTkButton(
            learn_hdr, text="REFRESH", height=22, width=62,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_MUTED,
            corner_radius=8, font=(FONT_FAMILY, 8, "bold"),
            command=self.app._schedule_today_refresh,
        ).pack(side="right", padx=(6, 0))
        self.lbl_xp_badge = ctk.CTkLabel(
            learn_hdr, text="LVL -- · -- XP",
            font=(FONT_FAMILY, 9, "bold"), text_color=AMBER, anchor="e",
        )
        self.lbl_xp_badge.pack(side="right")

        self.lbl_study_title = ctk.CTkLabel(
            learn_card, text="Loading active study plan...",
            font=(FONT_FAMILY, 12, "bold"), text_color=TEXT_PRIMARY, anchor="w",
            wraplength=330, justify="left",
        )
        self.lbl_study_title.pack(fill="x", padx=20, pady=(2, 2))

        self.lbl_study_sub = ctk.CTkLabel(
            learn_card, text="Syncing chapters from Polaris",
            font=(FONT_FAMILY, 10), text_color=TEXT_MUTED, anchor="w",
            wraplength=330, justify="left",
        )
        self.lbl_study_sub.pack(fill="x", padx=20, pady=(0, 6))

        self.study_progress_bar = ctk.CTkProgressBar(
            learn_card, height=5, corner_radius=3,
            fg_color="#18181b", progress_color=GREEN,
        )
        self.study_progress_bar.pack(fill="x", padx=20, pady=(0, 8))
        self.study_progress_bar.set(0)

        self.quests_list_frame = ctk.CTkFrame(learn_card, fg_color="transparent")
        self.quests_list_frame.pack(fill="x", padx=20, pady=(0, 12))

        # ── Preferences & Endpoint Card ───
        prefs_card = ctk.CTkFrame(
            content, fg_color=CARD, corner_radius=20, border_width=1, border_color=CARD_BORDER
        )
        prefs_card.pack(fill="x", padx=20, pady=(14, 10))

        red_row = ctk.CTkFrame(prefs_card, fg_color="transparent")
        red_row.pack(fill="x", padx=20, pady=(14, 6))
        ctk.CTkLabel(
            red_row, text="Redact Window Titles (Privacy)",
            font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w",
        ).pack(side="left")
        self.redact_var = ctk.StringVar(value="on" if self.app.engine.redact_titles else "off")
        ctk.CTkSwitch(
            red_row, text="", variable=self.redact_var, onvalue="on", offvalue="off",
            command=self._toggle_redact, progress_color=GREEN, width=44,
        ).pack(side="right")

        win_row = ctk.CTkFrame(prefs_card, fg_color="transparent")
        win_row.pack(fill="x", padx=20, pady=(4, 6))
        ctk.CTkLabel(
            win_row, text="Launch on Windows Startup",
            font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w",
        ).pack(side="left")
        self.startup_var = ctk.StringVar(value="on" if _is_startup_enabled() else "off")
        ctk.CTkSwitch(
            win_row, text="", variable=self.startup_var, onvalue="on", offvalue="off",
            command=self._toggle_startup, progress_color=GREEN, width=44,
        ).pack(side="right")

        idle_row = ctk.CTkFrame(prefs_card, fg_color="transparent")
        idle_row.pack(fill="x", padx=20, pady=(4, 8))
        ctk.CTkLabel(
            idle_row, text="Idle Return Recovery Prompt",
            font=(FONT_FAMILY, 11), text_color=TEXT_MUTED, anchor="w",
        ).pack(side="left")
        self.idle_prompt_var = ctk.StringVar(
            value="on" if self.app.engine.idle_recovery_prompt else "off"
        )
        ctk.CTkSwitch(
            idle_row, text="", variable=self.idle_prompt_var, onvalue="on", offvalue="off",
            command=self._toggle_idle_prompt, progress_color=GREEN, width=44,
        ).pack(side="right")

        srv_row = ctk.CTkFrame(prefs_card, fg_color="transparent")
        srv_row.pack(fill="x", padx=20, pady=(4, 6))
        self.lbl_endpoint = ctk.CTkLabel(
            srv_row, text=self.app.client.api_base_url,
            font=(FONT_FAMILY, 10), text_color=TEXT_DIM, anchor="w",
        )
        self.lbl_endpoint.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            srv_row, text="SERVER", height=26, width=68,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
            command=self._open_server_dialog,
        ).pack(side="right")

        pin_row = ctk.CTkFrame(prefs_card, fg_color="transparent")
        pin_row.pack(fill="x", padx=20, pady=(2, 14))
        self.lbl_pin_status = ctk.CTkLabel(
            pin_row, text="", font=(FONT_FAMILY, 10), text_color=TEXT_MUTED, anchor="w"
        )
        self.lbl_pin_status.pack(side="left", fill="x", expand=True)
        self.btn_pin = ctk.CTkButton(
            pin_row, text="SET PIN", height=26, width=96,
            fg_color="#18181b", hover_color="#27272a", text_color=TEXT_PRIMARY,
            corner_radius=8, font=(FONT_FAMILY, 9, "bold"),
            command=self._open_pin_dialog,
        )
        self.btn_pin.pack(side="right")

        ctk.CTkLabel(
            content, text=f"POLARIS DESKTOP AGENT v{APP_VERSION} · ALT+SPACE DOCK · CTRL+ALT+F FOCUS",
            font=(FONT_FAMILY, 7, "bold"), text_color=TEXT_DIM,
        ).pack(pady=(6, 14))

        self.sync_control_states()
        self.update_remote_metrics(
            self.app.today_summary,
            self.app.streak_info,
            self.app.active_plan_summary,
            self.app.daily_quests,
            self.app.gamification_profile,
        )
        self._tick()

    def _make_stat_card(self, parent, title, value, color, col):
        card = ctk.CTkFrame(
            parent, fg_color=CARD, corner_radius=20, border_width=1, border_color=CARD_BORDER
        )
        card.grid(row=0, column=col, padx=4, pady=4, sticky="nsew")
        ctk.CTkLabel(
            card, text=title, font=(FONT_FAMILY, 7, "bold"), text_color=TEXT_DIM,
        ).pack(pady=(12, 2))
        lbl = ctk.CTkLabel(
            card, text=value, font=(FONT_FAMILY, 19, "normal"), text_color=color,
        )
        lbl.pack(pady=(0, 12))
        return lbl

    def sync_control_states(self):
        self.track_var.set("off" if self.app.engine.is_paused else "on")
        if self.app.engine.is_paused:
            self.status_pill.configure(text="PAUSED", text_color=AMBER)
        else:
            self.status_pill.configure(text="ACTIVE", text_color=GREEN)

        self.focus_var.set("on" if self.app.blocker.focus_mode else "off")
        locked = not self.app.blocker.can_stop_focus_early()
        self.focus_switch.configure(state="disabled" if locked else "normal")
        self.strict_lock_var.set("on" if self.app.blocker.strict_lock else "off")
        self.dist_blocker_var.set("on" if self.app.blocker.distraction_blocker_enabled else "off")

        for mins, btn in self.dur_buttons.items():
            active = mins == self.selected_duration
            btn.configure(
                fg_color=ACCENT if active else "#18181b",
                text_color=BG if active else TEXT_MUTED,
            )

        mode_label = (
            "MODE: ALLOWLIST (STRICT)"
            if self.app.blocker.focus_shield_mode == "allowlist"
            else "MODE: BLOCKLIST"
        )
        self.btn_shield_mode.configure(text=mode_label)

        action_label = (
            "ON BLOCK: MINIMIZE (SAFE)"
            if self.app.blocker.enforcement_mode == "minimize"
            else "ON BLOCK: CLOSE APP"
        )
        self.btn_enforce_mode.configure(text=action_label)
        if has_pin():
            self.lbl_pin_status.configure(text="Parental / Self-Lock PIN: Enabled", text_color=GREEN)
            self.btn_pin.configure(text="MANAGE PIN")
        else:
            self.lbl_pin_status.configure(text="Parental / Self-Lock PIN: Off", text_color=TEXT_DIM)
            self.btn_pin.configure(text="ENABLE PIN")

    def update_remote_metrics(
        self,
        today: dict | None,
        streak: dict | None,
        study_plan: dict | None = None,
        quests: list[dict] | None = None,
        profile: dict | None = None,
    ):
        if today:
            score = today.get("productivity_score")
            prod_min = today.get("productive_minutes")
            if score is not None:
                self.today_score_lbl.configure(text=f"{round(float(score))}%")
            if prod_min is not None:
                self.today_prod_lbl.configure(text=f"{round(float(prod_min))}m")
        if streak:
            cur = streak.get("current_streak")
            if cur is not None:
                self.today_streak_lbl.configure(text=f"{int(cur)}d")

        if profile:
            lvl = int(profile.get("level") or 1)
            xp = int(profile.get("total_xp") or 0)
            self.lbl_xp_badge.configure(text=f"LVL {lvl} · {xp} XP")
        else:
            self.lbl_xp_badge.configure(text="LVL -- · -- XP")

        if study_plan:
            done = int(study_plan.get("completed_chapters") or 0)
            total = int(study_plan.get("total_chapters") or 0)
            ratio = min(1.0, done / total) if total > 0 else 0.0
            self.lbl_study_title.configure(text=study_plan.get("title") or "Active Study Plan")
            next_ch = study_plan.get("next_chapter") or ""
            if study_plan.get("quiz_unlocked") or (total > 0 and done >= total):
                sub = f"{done}/{total} chapters · All complete! Quiz unlocked"
            elif next_ch:
                sub = f"{done}/{total} chapters · Next: {next_ch}"
            else:
                sub = f"{done}/{total} chapters completed"
            self.lbl_study_sub.configure(text=sub)
            self.study_progress_bar.set(ratio)
        else:
            self.lbl_study_title.configure(text="No active study plan")
            self.lbl_study_sub.configure(text="Create a roadmap on Polaris Web to track chapters here.")
            self.study_progress_bar.set(0)

        for w in self.quests_list_frame.winfo_children():
            w.destroy()
        quest_items = quests or []
        if not quest_items:
            ctk.CTkLabel(
                self.quests_list_frame, text="No daily quests synced yet.",
                font=(FONT_FAMILY, 9), text_color=TEXT_DIM, anchor="w",
            ).pack(fill="x", pady=1)
        else:
            for q in quest_items[:3]:
                done = bool(q.get("is_completed"))
                cur_val = int(q.get("current_value") or 0)
                tgt_val = max(1, int(q.get("target_value") or 1))
                xp_rew = int(q.get("xp_reward") or 0)
                prefix = "[DONE]" if done else f"[{cur_val}/{tgt_val}]"
                txt = f"{prefix} {q.get('title', 'Quest')} (+{xp_rew} XP)"
                ctk.CTkLabel(
                    self.quests_list_frame, text=txt,
                    font=(FONT_FAMILY, 9, "bold" if done else "normal"),
                    text_color=GREEN if done else TEXT_MUTED,
                    anchor="w",
                ).pack(fill="x", pady=1)

    def _select_duration(self, mins: int):
        self.selected_duration = mins
        if self.app.blocker.focus_mode:
            self.app.start_focus(mins)
        self.sync_control_states()

    def _apply_custom_duration(self):
        raw = self.custom_dur_entry.get().strip()
        if not raw:
            return
        try:
            mins = max(1, min(int(raw), 180))
        except ValueError:
            return
        self.custom_dur_entry.delete(0, "end")
        self._select_duration(mins)

    def _toggle_shield_mode(self):
        next_mode = "allowlist" if self.app.blocker.focus_shield_mode == "blocklist" else "blocklist"
        self.app.blocker.focus_shield_mode = next_mode
        self.sync_control_states()

    def _toggle_enforcement_mode(self):
        next_action = "kill" if self.app.blocker.enforcement_mode == "minimize" else "minimize"
        self.app.blocker.enforcement_mode = next_action
        self.sync_control_states()

    def _toggle_tracking(self):
        if self.track_var.get() == "on":
            self.app.engine.resume()
            self.app.tray.update_status("active")
        else:
            self.app.engine.pause()
            self.app.tray.update_status("paused")
        self.sync_control_states()

    def _toggle_focus(self):
        if self.focus_var.get() == "on":
            self.app.start_focus(self.selected_duration)
        else:
            rem = self.app.blocker.focus_remaining_seconds
            if rem > 0:
                rm, rs = divmod(rem, 60)
                if not messagebox.askyesno(
                    "Stop Focus Early?",
                    f"{rm}m {rs:02d}s remaining on your Focus Shield. Stop early?",
                ):
                    self.focus_var.set("on")
                    return
            self.app.stop_focus()

    def _toggle_distraction_blocker(self):
        next_val = (self.dist_blocker_var.get() == "on")
        if not next_val and not ask_pin(self.app, "disable Distraction Blocker"):
            self.dist_blocker_var.set("on")
            return
        self.app.blocker.distraction_blocker_enabled = next_val

    def _toggle_strict_lock(self):
        next_val = (self.strict_lock_var.get() == "on")
        if not next_val and self.app.blocker.focus_mode and not ask_pin(self.app, "disable Strict Lock"):
            self.strict_lock_var.set("on")
            return
        self.app.blocker.strict_lock = next_val
        self.sync_control_states()

    def _toggle_redact(self):
        self.app.engine.redact_titles = (self.redact_var.get() == "on")

    def _toggle_idle_prompt(self):
        self.app.engine.idle_recovery_prompt = (self.idle_prompt_var.get() == "on")

    def _open_quick_log_dialog(self):
        QuickLogDialog(self.app, self.app.engine, on_logged=self.app._schedule_today_refresh)

    def _open_insights_dialog(self):
        TodayInsightsDialog(self.app, self.app.client)

    def _toggle_startup(self):
        ok = _set_startup_enabled(self.startup_var.get() == "on")
        if not ok:
            self.startup_var.set("on" if _is_startup_enabled() else "off")

    def _add_custom_block(self):
        app_exe = self.add_app_entry.get().strip()
        if app_exe:
            self.app.blocker.add_blocked_app(app_exe)
            self.add_app_entry.delete(0, "end")

    def _open_rules_dialog(self):
        if not ask_pin(self.app, "edit App Rules & Budgets"):
            return
        AppRulesDialog(self.app, self.app.blocker, on_updated=self.sync_control_states)

    def _open_pin_dialog(self):
        PinDialog(self.app, mode="set", on_changed=self.sync_control_states)

    def _open_server_dialog(self):
        def _on_saved(url: str):
            self.lbl_endpoint.configure(text=url)
            self.app.ws_client.reconnect()
            self.app._schedule_today_refresh()

        ServerConfigDialog(self.app, self.app.client, on_saved=_on_saved)

    def _cycle_current_category(self):
        s = self.app.engine.get_status()
        cur_cat = s.get("category") or "neutral"
        if cur_cat not in CATEGORY_ORDER:
            cur_cat = "neutral"
        next_cat = CATEGORY_ORDER[(CATEGORY_ORDER.index(cur_cat) + 1) % len(CATEGORY_ORDER)]
        updated_app = self.app.engine.override_current_category(next_cat)
        if updated_app:
            threading.Thread(
                target=self.app.client.set_app_category,
                args=(updated_app, next_cat),
                daemon=True,
            ).start()

    def _tick(self):
        """Update dashboard every second with live tracking & Focus countdown."""
        if not self.winfo_exists():
            return
        s = self.app.engine.get_status()

        app_name = s["app"] or "Desktop"
        cat = s["category"] or "neutral"
        title = s["title"] or "No active window"

        cat_colors = {"productive": GREEN, "distracting": RED, "neutral": NEUTRAL_CLR}
        cat_color = cat_colors.get(cat, NEUTRAL_CLR)

        if s["is_paused"]:
            self.lbl_app.configure(text="TRACKING PAUSED", text_color=TEXT_MUTED)
            self.lbl_title.configure(text="Resume tracking to continue monitoring.")
        else:
            self.lbl_app.configure(text=app_name, text_color=TEXT_PRIMARY)
            self.lbl_title.configure(text=title[:80])

        pending = s.get("pending_sync", 0)
        self.lbl_queue.configure(text=f"QUEUED OFFLINE: {pending}" if pending else "")

        m, sec = divmod(s["session_seconds"], 60)
        h, m = divmod(m, 60)
        self.lbl_timer.configure(text=f"{h:02d}:{m:02d}:{sec:02d}" if h > 0 else f"{m:02d}:{sec:02d}")

        self.btn_cat.configure(
            text=cat.upper(),
            fg_color=cat_color,
            text_color=BG if cat != "neutral" else TEXT_PRIMARY,
        )

        # Live Focus countdown, break banner & tray tooltip
        if self.app.blocker.focus_mode:
            if self.break_bar.winfo_ismapped():
                self.break_bar.pack_forget()
            rem = self.app.blocker.focus_remaining_seconds
            fm, fs = divmod(rem, 60)
            fh, fm = divmod(fm, 60)
            cd_txt = f"{fh:02d}:{fm:02d}:{fs:02d} left" if fh else f"{fm:02d}:{fs:02d} left"
            self.lbl_focus_countdown.configure(text=cd_txt if rem > 0 else "ACTIVE")
            self.app.tray.update_tooltip(f"POLARIS — Focus {cd_txt}" if rem > 0 else "POLARIS — Focus Active")
        else:
            self.lbl_focus_countdown.configure(text="")
            b_rem = self.app.blocker.break_remaining_seconds
            if b_rem > 0:
                bm, bs = divmod(b_rem, 60)
                self.lbl_break.configure(text=f"BREAK TIMER: {bm:02d}:{bs:02d} left")
                if not self.break_bar.winfo_ismapped():
                    self.break_bar.pack(fill="x", padx=24, pady=(0, 8), before=self.opt_row)
            elif self.break_bar.winfo_ismapped():
                self.break_bar.pack_forget()
            self.app.tray.update_tooltip("POLARIS — Paused" if s["is_paused"] else "POLARIS — Active")

        self.stat_prod.configure(text=f"{s['total_productive'] // 60}m")
        self.stat_dist.configure(text=f"{s['total_distracting'] // 60}m")
        self.stat_neut.configure(text=f"{s['total_neutral'] // 60}m")

        rules_summary = (
            f"BLOCKED RULES: {self.app.blocker.blocked_count} · "
            f"ALLOWED: {self.app.blocker.allowed_count}  |  EVENTS: {s['apps_blocked']}"
        )
        self.lbl_blocked.configure(text=rules_summary)

        self.after(1000, self._tick)


# ══════════════════════════════════════════════════════════════
#  ENTRY POINT
# ══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    if not acquire_single_instance_mutex():
        sys.exit(0)
    app = LifeOSApp()
    app.mainloop()
