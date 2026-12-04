"""
LifeOS Desktop Agent — App Blocker & Focus Shield
Supports both blocklist blocking and strict allowlist Focus Mode.

Features:
  1. Persistent local rules (`%LOCALAPPDATA%\\POLARIS\\blocker_rules.json`)
  2. Remote parental blocked list synced from backend / WebSocket
  3. Focus Mode timer with countdown & automatic expiry notification
  4. Safe enforcement (`minimize` window cleanly by default, or `kill` PID)
  5. Strict Allowlist mode (during Focus, only essential/allowed apps stay open)
"""

import json
import logging
import os
import threading
import time
from datetime import date
from typing import Callable, Optional

import psutil
import win32con
import win32gui
import win32process
from winotify import Notification, audio

from app_resolver import resolve as resolve_app_name
from block_overlay import show_block_overlay
from classifier import DISTRACTING_APPS, classify, is_browser
from config import SETTINGS_DIR

logger = logging.getLogger(__name__)

# How often to re-fetch the blocked list from backend (seconds)
BLOCKED_LIST_REFRESH_INTERVAL = 60
RULES_FILE = SETTINGS_DIR / "blocker_rules.json"

# Never block or minimize Polaris itself or critical Windows OS shell processes
ALWAYS_SAFE_PROCESSES: set[str] = {
    "explorer.exe",
    "taskmgr.exe",
    "dwm.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "searchhost.exe",
    "searchapp.exe",
    "lockapp.exe",
    "applicationframehost.exe",
    "systemsettings.exe",
    "credentialuibroker.exe",
    "consent.exe",
    "conhost.exe",
    "textinputhost.exe",
    "lifeos_tracker.exe",
}

SYSTEM_NOISE_PROCESSES: set[str] = ALWAYS_SAFE_PROCESSES | {
    "system",
    "system idle process",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "fontdrvhost.exe",
    "winlogon.exe",
    "sihost.exe",
    "ctfmon.exe",
    "runtimebroker.exe",
    "dllhost.exe",
    "taskhostw.exe",
    "spoolsv.exe",
    "audiodg.exe",
    "memory compression",
    "wudfhost.exe",
    "dashost.exe",
    "searchindexer.exe",
    "securityhealthservice.exe",
    "msmpeng.exe",
    "nissrv.exe",
    "smartscreen.exe",
    "widgetservice.exe",
    "widgets.exe",
    "phoneexperiencehost.exe",
}

DEFAULT_ESSENTIAL_ALLOWLIST: set[str] = {
    "code.exe",
    "code - insiders.exe",
    "cursor.exe",
    "pycharm64.exe",
    "idea64.exe",
    "devenv.exe",
    "wt.exe",
    "windowsterminal.exe",
    "powershell.exe",
    "windowspowershell.exe",
    "cmd.exe",
    "winword.exe",
    "excel.exe",
    "powerpnt.exe",
    "onenote.exe",
    "teams.exe",
    "ms-teams.exe",
    "zoom.exe",
    "notion.exe",
    "obsidian.exe",
    "whatsapp.exe",
    "whatsapp.root.exe",
    # Keep browsers governed by Chrome Extension's educational Focus filter
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
}


class AppBlocker:
    """
    Monitors and enforces desktop app rules during regular use & Focus Mode.
    """

    def __init__(self, api_client=None, on_focus_change: Optional[Callable[[bool], None]] = None):
        self._api_client = api_client
        self._on_focus_change = on_focus_change
        self._own_pid = os.getpid()

        self._local_blocked_apps: set[str] = set()
        self._remote_blocked_apps: set[str] = set()
        self._allowed_apps: set[str] = set(DEFAULT_ESSENTIAL_ALLOWLIST)
        self._daily_budgets: dict[str, int] = {}         # exe -> max minutes/day
        self._daily_usage_date: str = date.today().isoformat()
        self._daily_usage_seconds: dict[str, int] = {}   # exe -> seconds used today
        self._warned_budget_today: set[str] = set()
        self._usage_dirty: bool = False

        self._focus_mode: bool = False
        self._focus_end_ts: Optional[float] = None
        self._focus_duration_minutes: int = 25
        self._focus_started_locally_at: float = 0.0
        self._break_end_ts: Optional[float] = None
        self._break_minutes: int = 5

        self._focus_shield_mode: str = "blocklist"   # "blocklist" | "allowlist"
        self._enforcement_mode: str = "minimize"     # "minimize" | "kill"
        self._distraction_blocker_enabled: bool = False
        self._strict_lock: bool = False

        self._sync_thread: Optional[threading.Thread] = None
        self._running = True

        # Track recently blocked to avoid spamming notifications
        self._recently_blocked: dict[str, float] = {}
        self._cooldown_seconds = 15

        self._load_rules()

    # ── Persistence ──────────────────────────────────────────

    def _load_rules(self):
        if not RULES_FILE.exists():
            return
        try:
            with open(RULES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("blocked_apps"), list):
                self._local_blocked_apps = {self._norm_exe(a) for a in data["blocked_apps"] if a}
            if isinstance(data.get("allowed_apps"), list):
                self._allowed_apps = {self._norm_exe(a) for a in data["allowed_apps"] if a}
            if data.get("focus_shield_mode") in ("blocklist", "allowlist"):
                self._focus_shield_mode = data["focus_shield_mode"]
            if data.get("enforcement_mode") in ("minimize", "kill"):
                self._enforcement_mode = data["enforcement_mode"]
            if isinstance(data.get("distraction_blocker_enabled"), bool):
                self._distraction_blocker_enabled = data["distraction_blocker_enabled"]
            if isinstance(data.get("strict_lock"), bool):
                self._strict_lock = data["strict_lock"]
            if isinstance(data.get("daily_budgets"), dict):
                self._daily_budgets = {
                    self._norm_exe(k): max(1, int(v))
                    for k, v in data["daily_budgets"].items()
                    if k and int(v) > 0
                }
            today_str = date.today().isoformat()
            if data.get("daily_usage_date") == today_str and isinstance(data.get("daily_usage_seconds"), dict):
                self._daily_usage_date = today_str
                self._daily_usage_seconds = {
                    self._norm_exe(k): max(0, int(v))
                    for k, v in data["daily_usage_seconds"].items()
                    if k
                }
            if isinstance(data.get("focus_duration_minutes"), int) and data["focus_duration_minutes"] > 0:
                self._focus_duration_minutes = data["focus_duration_minutes"]
            saved_end = data.get("focus_end_ts")
            if isinstance(saved_end, (int, float)) and saved_end > time.time():
                self._focus_end_ts = float(saved_end)
                self._focus_mode = True
                logger.info("Restored active Focus timer from disk (%ds left)", self.focus_remaining_seconds)
        except Exception as e:
            logger.debug("Could not load blocker rules: %s", e)

    def _save_rules(self):
        try:
            SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
            with open(RULES_FILE, "w", encoding="utf-8") as f:
                json.dump({
                    "blocked_apps": sorted(self._local_blocked_apps),
                    "allowed_apps": sorted(self._allowed_apps),
                    "focus_shield_mode": self._focus_shield_mode,
                    "enforcement_mode": self._enforcement_mode,
                    "distraction_blocker_enabled": self._distraction_blocker_enabled,
                    "strict_lock": self._strict_lock,
                    "daily_budgets": self._daily_budgets,
                    "daily_usage_date": self._daily_usage_date,
                    "daily_usage_seconds": self._daily_usage_seconds,
                    "focus_duration_minutes": self._focus_duration_minutes,
                    "focus_end_ts": self._focus_end_ts if self._focus_mode else None,
                }, f, indent=2)
            self._usage_dirty = False
        except Exception as e:
            logger.debug("Could not save blocker rules: %s", e)

    @staticmethod
    def _norm_exe(name: str) -> str:
        cleaned = (name or "").strip().lower()
        if cleaned and not cleaned.endswith(".exe"):
            cleaned += ".exe"
        return cleaned

    # ── Properties & Modes ───────────────────────────────────

    @property
    def focus_mode(self) -> bool:
        if self._focus_mode and self._focus_end_ts and time.time() >= self._focus_end_ts:
            self._expire_focus_timer()
        return self._focus_mode

    @focus_mode.setter
    def focus_mode(self, enabled: bool):
        self._focus_mode = bool(enabled)
        if not self._focus_mode:
            self._focus_end_ts = None
        else:
            self._focus_started_locally_at = time.time()
        logger.info("Focus mode %s", "ENABLED" if enabled else "DISABLED")

    @property
    def focus_remaining_seconds(self) -> int:
        if not self.focus_mode or not self._focus_end_ts:
            return 0
        return max(0, int(self._focus_end_ts - time.time()))

    @property
    def focus_duration_minutes(self) -> int:
        return self._focus_duration_minutes

    @property
    def focus_shield_mode(self) -> str:
        return self._focus_shield_mode

    @focus_shield_mode.setter
    def focus_shield_mode(self, mode: str):
        if mode in ("blocklist", "allowlist"):
            self._focus_shield_mode = mode
            self._save_rules()
            logger.info("Focus shield mode set to %s", mode.upper())

    @property
    def enforcement_mode(self) -> str:
        return self._enforcement_mode

    @enforcement_mode.setter
    def enforcement_mode(self, mode: str):
        if mode in ("minimize", "kill"):
            self._enforcement_mode = mode
            self._save_rules()
            logger.info("Blocker enforcement set to %s", mode.upper())

    @property
    def distraction_blocker_enabled(self) -> bool:
        return self._distraction_blocker_enabled

    @distraction_blocker_enabled.setter
    def distraction_blocker_enabled(self, enabled: bool):
        self._distraction_blocker_enabled = bool(enabled)
        self._save_rules()
        logger.info("Distraction blocker %s", "ENABLED" if enabled else "DISABLED")

    @property
    def strict_lock(self) -> bool:
        return self._strict_lock

    @strict_lock.setter
    def strict_lock(self, enabled: bool):
        self._strict_lock = bool(enabled)
        self._save_rules()
        logger.info("Strict Focus Lock %s", "ENABLED" if enabled else "DISABLED")

    def can_stop_focus_early(self) -> bool:
        """Returns False when Strict Lock prevents stopping an active timed session early."""
        return not (self._strict_lock and self.focus_mode and self.focus_remaining_seconds > 0)

    @property
    def blocked_count(self) -> int:
        return len(self._local_blocked_apps | self._remote_blocked_apps)

    @property
    def allowed_count(self) -> int:
        return len(self._allowed_apps)

    def start_focus_timer(self, duration_minutes: int = 25, from_remote: bool = False):
        """Activate Focus Mode with a persisted wall-clock countdown timer."""
        mins = max(1, int(duration_minutes))
        self._focus_duration_minutes = mins
        self._focus_end_ts = time.time() + (mins * 60)
        self._focus_mode = True
        self._break_end_ts = None
        if not from_remote:
            self._focus_started_locally_at = time.time()
        self._save_rules()
        logger.info("Focus timer started for %d min (mode=%s)", mins, self._focus_shield_mode)
        if self._on_focus_change:
            try:
                self._on_focus_change(True)
            except Exception:
                pass

    def stop_focus_timer(self, force: bool = False) -> bool:
        """Stop an active Focus Mode timer cleanly unless Strict Lock blocks early stop."""
        if not force and not self.can_stop_focus_early():
            logger.info("Stop blocked by Strict Focus Lock (%ds remaining).", self.focus_remaining_seconds)
            return False
        self._focus_mode = False
        self._focus_end_ts = None
        self._save_rules()
        logger.info("Focus timer stopped.")
        if self._on_focus_change:
            try:
                self._on_focus_change(False)
            except Exception:
                pass
        return True

    @property
    def break_remaining_seconds(self) -> int:
        if not self._break_end_ts:
            return 0
        rem = int(self._break_end_ts - time.time())
        if rem <= 0:
            self._break_end_ts = None
            return 0
        return rem

    def dismiss_break(self):
        self._break_end_ts = None

    def _expire_focus_timer(self):
        self._focus_mode = False
        self._focus_end_ts = None
        self._break_end_ts = time.time() + (self._break_minutes * 60)
        self._save_rules()
        logger.info("Focus session timer completed!")
        self._show_notification(
            "Focus Session Complete",
            f"Great work — enjoy a {self._break_minutes} min break before your next sprint.",
        )
        if self._on_focus_change:
            try:
                self._on_focus_change(False)
            except Exception:
                pass

    # ── Block & Allow List Management ────────────────────────

    def add_blocked_app(self, exe_name: str):
        """Add an app to the persisted local blocked list."""
        name = self._norm_exe(exe_name)
        if name:
            self._local_blocked_apps.add(name)
            self._allowed_apps.discard(name)
            self._save_rules()
            logger.info("Added to blocklist: %s", name)

    def remove_blocked_app(self, exe_name: str):
        """Remove an app from the local blocked list."""
        name = self._norm_exe(exe_name)
        self._local_blocked_apps.discard(name)
        self._save_rules()
        logger.info("Removed from blocklist: %s", name)

    def get_blocked_list(self) -> list[str]:
        """Return merged local + remote blocked app executables."""
        return sorted(self._local_blocked_apps | self._remote_blocked_apps)

    def get_local_blocked_list(self) -> list[str]:
        return sorted(self._local_blocked_apps)

    def add_allowed_app(self, exe_name: str):
        """Allow an app during Strict Allowlist Focus Mode."""
        name = self._norm_exe(exe_name)
        if name:
            self._allowed_apps.add(name)
            self._local_blocked_apps.discard(name)
            self._save_rules()
            logger.info("Added to focus allowlist: %s", name)

    def remove_allowed_app(self, exe_name: str):
        """Remove an app from the Focus Allowlist."""
        name = self._norm_exe(exe_name)
        self._allowed_apps.discard(name)
        self._save_rules()
        logger.info("Removed from focus allowlist: %s", name)

    def get_allowed_list(self) -> list[str]:
        return sorted(self._allowed_apps)

    def reset_allowed_to_defaults(self):
        self._allowed_apps = set(DEFAULT_ESSENTIAL_ALLOWLIST)
        self._save_rules()

    # ── Per-App Daily Budgets ────────────────────────────────

    def _rollover_daily_usage_if_needed(self):
        today_str = date.today().isoformat()
        if self._daily_usage_date != today_str:
            self._daily_usage_date = today_str
            self._daily_usage_seconds = {}
            self._warned_budget_today = set()
            self._usage_dirty = True

    def set_daily_budget(self, exe_name: str, minutes: int):
        name = self._norm_exe(exe_name)
        if name and minutes > 0:
            self._daily_budgets[name] = max(1, min(int(minutes), 720))
            self._save_rules()
            logger.info("Set daily budget for %s: %dm", name, self._daily_budgets[name])

    def remove_daily_budget(self, exe_name: str):
        name = self._norm_exe(exe_name)
        if name in self._daily_budgets:
            del self._daily_budgets[name]
            self._warned_budget_today.discard(name)
            self._save_rules()
            logger.info("Removed daily budget for %s", name)

    def get_daily_budgets(self) -> dict[str, dict]:
        self._rollover_daily_usage_if_needed()
        out: dict[str, dict] = {}
        for exe in sorted(self._daily_budgets.keys()):
            limit_min = self._daily_budgets[exe]
            used_sec = self._daily_usage_seconds.get(exe, 0)
            pct = min(100, round((used_sec / (limit_min * 60)) * 100)) if limit_min > 0 else 0
            out[exe] = {
                "limit_minutes": limit_min,
                "used_seconds": used_sec,
                "pct": pct,
            }
        return out

    def record_app_usage(self, exe_name: str, app_name: str, seconds: int):
        """Accumulate today's usage per executable and warn at 80% of configured budget."""
        norm = (exe_name or "").strip().lower()
        if not norm or seconds <= 0:
            return
        self._rollover_daily_usage_if_needed()
        used = self._daily_usage_seconds.get(norm, 0) + int(seconds)
        self._daily_usage_seconds[norm] = used
        self._usage_dirty = True

        limit_min = self._daily_budgets.get(norm)
        if limit_min:
            limit_sec = limit_min * 60
            if used >= int(limit_sec * 0.8) and used < limit_sec and norm not in self._warned_budget_today:
                self._warned_budget_today.add(norm)
                self._show_notification(
                    f"{app_name} · 80% Daily Limit",
                    f"Used {used // 60}m of your {limit_min}m daily budget.",
                )

    def flush_usage_stats(self):
        if self._usage_dirty:
            self._save_rules()

    def apply_remote_blocked_sync(self, domains: list[str]):
        """Update remote blocked executables cleanly from WebSocket or HTTP sync."""
        parsed: set[str] = set()
        for raw in domains:
            item = (raw or "").strip().lower()
            if not item:
                continue
            if item.endswith(".exe"):
                parsed.add(item)
            elif "." not in item:
                parsed.add(f"{item}.exe")
            # Web domains (e.g. instagram.com) are enforced by the browser extension
        self._remote_blocked_apps = parsed

    @staticmethod
    def list_running_apps() -> list[dict]:
        """Return deduplicated list of currently running desktop apps for the UI picker."""
        apps: dict[str, str] = {}
        try:
            for proc in psutil.process_iter(["pid", "name"]):
                raw_name = proc.info.get("name") or ""
                norm = raw_name.strip().lower()
                if not norm or norm in SYSTEM_NOISE_PROCESSES or proc.info.get("pid") == os.getpid():
                    continue
                if norm not in apps:
                    apps[norm] = resolve_app_name(raw_name)
        except Exception as e:
            logger.debug("Error listing running apps: %s", e)

        return [
            {"exe": exe, "name": label}
            for exe, label in sorted(apps.items(), key=lambda kv: kv[1].lower())
        ]

    # ── Enforcement Engine ───────────────────────────────────

    def _format_remaining(self) -> Optional[str]:
        rem = self.focus_remaining_seconds
        if rem <= 0:
            return None
        m, s = divmod(rem, 60)
        h, m = divmod(m, 60)
        return f"Focus timer: {h:02d}:{m:02d}:{s:02d} left" if h else f"Focus timer: {m:02d}:{s:02d} left"

    def check_and_block(self, exe_name: str, app_name: str, category: str, pid: int, hwnd: int = 0) -> bool:
        """
        Check if the foreground app should be blocked under current rules.
        Never blocks Polaris itself (`self._own_pid`) or essential Windows OS processes.
        """
        normalized = (exe_name or "").strip().lower()
        if not normalized or pid == self._own_pid or normalized in ALWAYS_SAFE_PROCESSES:
            return False

        # Never lock out local python dev script running Polaris GUI itself
        if normalized in ("python.exe", "pythonw.exe") and pid == self._own_pid:
            return False

        in_focus = self.focus_mode
        all_blocked = self._local_blocked_apps | self._remote_blocked_apps

        should_block = False
        reason = ""

        # Rule 1: Explicit blocklist (always enforced)
        if normalized in all_blocked:
            should_block = True
            reason = f"{app_name} is in your blocked applications list."

        # Rule 2: Per-app daily time budget exceeded
        elif normalized in self._daily_budgets:
            self._rollover_daily_usage_if_needed()
            limit_min = self._daily_budgets[normalized]
            used_sec = self._daily_usage_seconds.get(normalized, 0)
            if used_sec >= limit_min * 60:
                should_block = True
                reason = f"Daily limit of {limit_min}m for {app_name} reached today."

        # Rule 3: Strict Allowlist mode during active Focus Session
        if not should_block and in_focus and self._focus_shield_mode == "allowlist":
            if normalized not in self._allowed_apps:
                should_block = True
                reason = f"Strict Focus Mode: only allowlisted study/work apps are accessible ({app_name} locked)."

        # Rule 4: Blocklist Distraction Filter (when Focus Mode OR Distraction Blocker is ON)
        elif not should_block and (in_focus or self._distraction_blocker_enabled) and (
            category == "distracting" or normalized in DISTRACTING_APPS
        ):
            should_block = True
            reason = f"{app_name} is classified as distracting."

        if not should_block:
            return False

        # Enforce window/process action immediately every poll
        self._enforce_block(pid, hwnd, app_name)

        # Cooldown check — avoid repeating fullscreen overlay & toast every 5 seconds
        now = time.time()
        last_blocked = self._recently_blocked.get(normalized, 0)
        if now - last_blocked < self._cooldown_seconds:
            return True

        self._recently_blocked[normalized] = now
        show_block_overlay(
            app_name,
            reason,
            auto_dismiss_seconds=5,
            remaining_text=self._format_remaining(),
        )
        self._show_notification(f"{app_name} Blocked", reason)

        logger.info("BLOCKED [%s]: %s (PID %d) — %s", self._enforcement_mode, app_name, pid, reason)
        return True

    def sweep_visible_windows(self) -> int:
        """
        Inspect all visible, non-minimized top-level windows (covers secondary monitors
        & background open distractions) and enforce active rules. Returns count blocked.
        """
        all_blocked = self._local_blocked_apps | self._remote_blocked_apps
        if not (self.focus_mode or self._distraction_blocker_enabled or all_blocked):
            return 0

        blocked_hits = 0

        def _visit(hwnd, _param):
            nonlocal blocked_hits
            try:
                if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                    return True
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                if not title:
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if not pid or pid == self._own_pid:
                    return True
                exe = psutil.Process(pid).name()
                norm_exe = exe.strip().lower()
                if is_browser(norm_exe) and norm_exe not in all_blocked:
                    return True
                app_name = resolve_app_name(exe)
                cat = classify(exe, title)
                if self.check_and_block(exe, app_name, cat, pid, hwnd=hwnd):
                    blocked_hits += 1
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(_visit, None)
        except Exception as e:
            logger.debug("Window sweep skipped: %s", e)
        return blocked_hits

    def _enforce_block(self, pid: int, hwnd: int, app_name: str):
        if self._enforcement_mode == "minimize" and hwnd:
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
                return
            except Exception as e:
                logger.debug("Could not minimize %s (hwnd=%s): %s", app_name, hwnd, e)

        self._kill_process(pid, app_name)

    # ── Background Sync ──────────────────────────────────────

    def start_sync(self):
        """Start background thread to periodically sync blocked list from backend."""
        if self._sync_thread and self._sync_thread.is_alive():
            return
        self._running = True
        self._sync_thread = threading.Thread(target=self._sync_loop, daemon=True)
        self._sync_thread.start()
        logger.info("App blocker sync started.")

    def stop_sync(self):
        """Stop the background sync thread."""
        self._running = False

    def _sync_loop(self):
        """Periodically fetch the blocked app list from the backend."""
        while self._running:
            try:
                self._fetch_blocked_list()
            except Exception as e:
                logger.error("Failed to sync blocked list: %s", e)
            time.sleep(BLOCKED_LIST_REFRESH_INTERVAL)

    def _fetch_blocked_list(self):
        """Fetch blocked apps/sites and focus state from the backend API."""
        if not self._api_client:
            return

        try:
            blocked, focus_active = self._api_client.get_blocked_apps()
            if blocked is not None:
                self.apply_remote_blocked_sync(blocked)

            # Reconcile backend focus flag without clobbering a brand-new local start
            recently_started = (time.time() - self._focus_started_locally_at) < 12
            if focus_active and not self._focus_mode:
                self.start_focus_timer(self._focus_duration_minutes, from_remote=True)
            elif not focus_active and self._focus_mode and not recently_started:
                self.stop_focus_timer()
        except Exception as e:
            logger.debug("Blocked list sync error: %s", e)

    # ── Process Killing ──────────────────────────────────────

    @staticmethod
    def _kill_process(pid: int, app_name: str):
        """Forcefully terminate a process by PID."""
        try:
            proc = psutil.Process(pid)
            proc.kill()
            logger.info("Killed process: %s (PID %d)", app_name, pid)
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            logger.warning("Access denied killing %s (PID %d). Run as admin.", app_name, pid)
        except Exception as e:
            logger.error("Error killing %s: %s", app_name, e)

    # ── Windows Toast Notification ───────────────────────────

    @staticmethod
    def _show_notification(title: str, msg: str):
        """Show a native Windows toast notification."""
        try:
            toast = Notification(
                app_id="POLARIS Desktop Agent",
                title=title,
                msg=msg,
                duration="short",
            )
            toast.set_audio(audio.Default, loop=False)
            toast.show()
        except Exception as e:
            logger.debug("Toast notification failed: %s", e)
