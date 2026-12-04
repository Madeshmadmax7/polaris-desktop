"""
LifeOS Desktop Tracker — Main Polling Loop
Windows only. Requires: pywin32, psutil, requests, python-dotenv

How it works:
  1. Every POLL_INTERVAL_SECONDS, sample the foreground window.
  2. Resolve the EXE → friendly name, classify it, read window title.
  3. Check Windows idle time via GetLastInputInfo.
  4. Accumulate time into the current "session" (same app + title = same session).
  5. When the app/title changes OR after FLUSH_INTERVAL_POLLS, flush to backend.
"""

import ctypes
import ctypes.wintypes
import json
import logging
import os
import signal
import sys
import time
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import psutil
import win32gui
import win32process

from api_client import LifeOSClient
from app_resolver import resolve as resolve_app_name
from classifier import classify, dynamic_cache, is_browser, save_cache
from config import (
    FLUSH_INTERVAL_POLLS,
    FOCUS_POLL_INTERVAL_SECONDS,
    IDLE_THRESHOLD_SECONDS,
    MIN_SESSION_SECONDS,
    POLL_INTERVAL_SECONDS,
    SETTINGS_DIR,
    load_settings,
    save_settings,
)

QUEUE_FILE = SETTINGS_DIR / "pending_batches.json"
MAX_PENDING_QUEUE = 500
SENSITIVE_EXES = {"1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "lastpass.exe", "dashlane.exe"}
SENSITIVE_TITLE_KEYWORDS = ("incognito", "inprivate", "password", "vault", "passkey")

# ── Logging Setup ────────────────────────────────────────────────────────────
def _setup_logging():
    log_handlers = [logging.StreamHandler(sys.stdout)]
    try:
        local_appdata = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
        log_dir = os.path.join(local_appdata, "POLARIS")
        os.makedirs(log_dir, exist_ok=True)
        log_file = os.path.join(log_dir, "desktop_tracker.log")
        log_handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    except Exception:
        pass  # Fallback to stdout only if file handler cannot be created

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        handlers=log_handlers,
    )

_setup_logging()
logger = logging.getLogger(__name__)


# ── Windows Idle Time via ctypes ─────────────────────────────────────────────

class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwTime", ctypes.c_ulong),
    ]


def get_idle_seconds() -> float:
    """
    Return the number of seconds since the user last moved the mouse or
    pressed a key, using the Windows GetLastInputInfo API.
    Requires no external libraries — ctypes is part of the Python stdlib.
    """
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii))
    millis_elapsed = ctypes.windll.kernel32.GetTickCount() - lii.dwTime
    return millis_elapsed / 1000.0


# ── Active Window Detection ──────────────────────────────────────────────────

@dataclass
class WindowSnapshot:
    """A point-in-time snapshot of the active window."""
    exe:          str           # Raw process name, e.g. "code.exe"
    application:  str           # Friendly name, e.g. "Visual Studio Code"
    window_title: str           # Full window title, e.g. "Polaris — App.jsx"
    category:     str           # "productive" | "distracting" | "neutral"
    is_browser:   bool          # True → Chrome extension handles it
    hwnd:         int = 0       # Foreground window handle
    pid:          int = 0       # Foreground process PID


def get_active_window() -> Optional[WindowSnapshot]:
    """
    Return a WindowSnapshot of the currently focused desktop window,
    or None if detection fails or the system is at the desktop.
    """
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None

        window_title = win32gui.GetWindowText(hwnd).strip()

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc = psutil.Process(pid)
        exe_name = proc.name()                      # e.g. "Code.exe"

        app_name = resolve_app_name(exe_name)       # "Visual Studio Code"
        category = classify(exe_name, window_title)
        browser = is_browser(exe_name)

        return WindowSnapshot(
            exe=exe_name,
            application=app_name,
            window_title=window_title,
            category=category,
            is_browser=browser,
            hwnd=hwnd,
            pid=pid,
        )
    except (psutil.NoSuchProcess, psutil.AccessDenied, Exception):
        return None


# ── Session Accumulation ─────────────────────────────────────────────────────

@dataclass
class Session:
    """An ongoing or completed block of time spent in one app + window title."""
    application:  str
    process:      str
    window_title: str
    category:     str
    started_at:   datetime
    duration_seconds: int = 0      # Unflushed interval seconds
    active_seconds:   int = 0      # Excludes idle time
    total_seconds:    int = 0      # Continuous active time shown on dashboard
    is_active:    bool = True      # False once predominantly idle


def session_key(snap: WindowSnapshot) -> str:
    """Sessions are keyed by (app name, window title)."""
    return f"{snap.application}::{snap.window_title}"


# ── Graceful Shutdown ────────────────────────────────────────────────────────

_running = True


def _handle_shutdown(signum, frame):
    global _running
    logger.info("Shutdown signal received. Flushing remaining sessions...")
    _running = False


signal.signal(signal.SIGINT, _handle_shutdown)
signal.signal(signal.SIGTERM, _handle_shutdown)


# ── Tracking Engine (Thread-safe wrapper) ────────────────────────────────────

class TrackingEngine:
    """
    Wraps the polling loop in a background thread for GUI integration.

    Usage:
        engine = TrackingEngine(client)
        engine.start()         # Non-blocking
        engine.pause()
        engine.resume()
        engine.get_status()    # Dict with current app, category, duration
        engine.stop()
    """

    def __init__(
        self,
        client: LifeOSClient,
        blocker=None,
        on_flush: Optional[Callable[[], None]] = None,
        on_idle_return: Optional[Callable[[int, str], None]] = None,
    ):
        self._client = client
        self._blocker = blocker
        self._on_flush = on_flush
        self._on_idle_return = on_idle_return
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._paused = False
        self._redact_titles: bool = bool(load_settings().get("redact_titles", False))
        self._idle_recovery_prompt: bool = bool(load_settings().get("idle_recovery_prompt", True))
        self._queue_lock = threading.Lock()

        # Live status for GUI
        self._current_exe: str = ""
        self._current_app: str = ""
        self._current_category: str = ""
        self._current_title: str = ""
        self._session_duration: int = 0
        self._total_productive: int = 0
        self._total_distracting: int = 0
        self._total_neutral: int = 0
        self._apps_blocked: int = 0
        self._pending_batches: list[dict] = self._load_pending_queue()

    # ── Public API ───────────────────────────────────────────

    def start(self):
        """Start tracking in a background thread."""
        if self._thread and self._thread.is_alive():
            return
        self._running = True
        self._paused = False
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        logger.info("Tracking engine started in background thread.")

    def stop(self):
        """Stop the tracking loop."""
        self._running = False

    def pause(self):
        """Pause tracking (loop continues but skips data collection)."""
        self._paused = True
        logger.info("Tracking paused.")

    def resume(self):
        """Resume tracking."""
        self._paused = False
        logger.info("Tracking resumed.")

    @property
    def is_running(self) -> bool:
        return self._running and (self._thread is not None and self._thread.is_alive())

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def redact_titles(self) -> bool:
        return self._redact_titles

    @redact_titles.setter
    def redact_titles(self, enabled: bool):
        self._redact_titles = bool(enabled)
        save_settings({"redact_titles": self._redact_titles})

    @property
    def idle_recovery_prompt(self) -> bool:
        return self._idle_recovery_prompt

    @idle_recovery_prompt.setter
    def idle_recovery_prompt(self, enabled: bool):
        self._idle_recovery_prompt = bool(enabled)
        save_settings({"idle_recovery_prompt": self._idle_recovery_prompt})

    def log_offline_activity(self, label: str, duration_minutes: int, category: str = "productive") -> bool:
        """Manually log offline study/work time (synced or queued if offline)."""
        mins = max(1, min(int(duration_minutes), 480))
        cat = category if category in ("productive", "neutral", "distracting") else "productive"
        clean_label = (label or "Offline Focus").strip()[:80] or "Offline Focus"
        seconds = mins * 60

        record = {
            "application": f"Offline · {clean_label}",
            "process": "offline",
            "window_title": clean_label,
            "category": cat,
            "duration_seconds": seconds,
            "is_active": True,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self._update_stats(cat, seconds)
        return self._flush_with_queue([record])

    def override_current_category(self, category: str) -> Optional[str]:
        """Override classification of the active tracked app cleanly and return its app name."""
        if category not in ("productive", "neutral", "distracting") or not self._current_app:
            return None
        if self._current_exe:
            dynamic_cache[self._current_exe.strip().lower()] = category
            save_cache()
        self._current_category = category
        return self._current_app

    def get_status(self) -> dict:
        """Return current tracking status for the GUI dashboard."""
        return {
            "exe": self._current_exe,
            "app": self._current_app,
            "category": self._current_category,
            "title": self._current_title,
            "session_seconds": self._session_duration,
            "total_productive": self._total_productive,
            "total_distracting": self._total_distracting,
            "total_neutral": self._total_neutral,
            "apps_blocked": self._apps_blocked,
            "pending_sync": len(self._pending_batches),
            "is_running": self.is_running,
            "is_paused": self._paused,
        }

    # ── Offline Queue Helpers ────────────────────────────────

    @staticmethod
    def _load_pending_queue() -> list[dict]:
        if QUEUE_FILE.exists():
            try:
                with open(QUEUE_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data[-MAX_PENDING_QUEUE:]
            except Exception as e:
                logger.debug("Could not load pending batches: %s", e)
        return []

    def _save_pending_queue(self):
        try:
            SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
            trimmed = self._pending_batches[-MAX_PENDING_QUEUE:]
            with open(QUEUE_FILE, "w", encoding="utf-8") as f:
                json.dump(trimmed, f)
        except Exception as e:
            logger.debug("Could not persist pending batches: %s", e)

    def _sanitize_title(self, exe: str, title: str) -> Optional[str]:
        if not title:
            return None
        norm_exe = (exe or "").strip().lower()
        lower_title = title.lower()
        if (
            self._redact_titles
            or norm_exe in SENSITIVE_EXES
            or any(kw in lower_title for kw in SENSITIVE_TITLE_KEYWORDS)
        ):
            return None
        return title

    def _build_session_record(self, sess: Session, duration_seconds: int, is_active: bool = True, ts: Optional[datetime] = None) -> dict:
        timestamp = ts or sess.started_at
        return {
            "application": sess.application,
            "process": sess.process,
            "window_title": self._sanitize_title(sess.process, sess.window_title),
            "category": sess.category,
            "duration_seconds": int(duration_seconds),
            "is_active": is_active,
            "timestamp": timestamp.isoformat() if isinstance(timestamp, datetime) else str(timestamp),
        }

    def _flush_with_queue(self, new_sessions: list[dict]) -> bool:
        """Merge offline pending sessions with new ones and persist on network failure."""
        with self._queue_lock:
            if not self._pending_batches and not new_sessions:
                return True

            combined = self._pending_batches + new_sessions
            ok = self._client.flush_batch(combined)
            if ok:
                self._pending_batches = []
                self._save_pending_queue()
                if self._on_flush:
                    try:
                        self._on_flush()
                    except Exception:
                        pass
                return True

            self._pending_batches = combined[-MAX_PENDING_QUEUE:]
            self._save_pending_queue()
            logger.warning("Offline/server error — queued %d desktop sessions for retry.", len(self._pending_batches))
            return False

    # ── Core Loop ────────────────────────────────────────────

    def _run_loop(self):
        """The main polling loop — runs in a background thread."""
        logger.info("=" * 60)
        logger.info("LifeOS Desktop Tracker starting...")
        logger.info("Poll interval : %ds", POLL_INTERVAL_SECONDS)
        logger.info("Idle threshold: %ds (%d min)", IDLE_THRESHOLD_SECONDS, IDLE_THRESHOLD_SECONDS // 60)
        logger.info("Flush interval: every %d polls (%ds)", FLUSH_INTERVAL_POLLS, FLUSH_INTERVAL_POLLS * POLL_INTERVAL_SECONDS)
        logger.info("=" * 60)

        # State
        current_session: Optional[Session] = None
        current_key: Optional[str] = None
        completed_sessions: list[dict] = []
        poll_count: int = 0
        was_idle: bool = False
        idle_peak_seconds: int = 0
        pre_idle_app: str = "Desktop"
        flush_interval_seconds = FLUSH_INTERVAL_POLLS * POLL_INTERVAL_SECONDS
        last_tick_mono = time.monotonic()
        last_flush_mono = last_tick_mono

        while self._running:
            poll_count += 1
            now_mono = time.monotonic()
            elapsed_seconds = max(1, min(int(round(now_mono - last_tick_mono)), POLL_INTERVAL_SECONDS * 2))
            last_tick_mono = now_mono

            focus_active = bool(self._blocker and self._blocker.focus_mode)
            loop_sleep = FOCUS_POLL_INTERVAL_SECONDS if focus_active else POLL_INTERVAL_SECONDS

            # If paused, just sleep and continue
            if self._paused:
                time.sleep(loop_sleep)
                continue

            idle_seconds = get_idle_seconds()
            user_is_idle = idle_seconds >= IDLE_THRESHOLD_SECONDS
            if user_is_idle:
                if not was_idle:
                    was_idle = True
                    idle_peak_seconds = int(idle_seconds)
                    pre_idle_app = self._current_app or "Desktop"
                else:
                    idle_peak_seconds = max(idle_peak_seconds, int(idle_seconds))
            elif was_idle:
                recovered_seconds = idle_peak_seconds
                last_app = pre_idle_app
                was_idle = False
                idle_peak_seconds = 0
                if (
                    self._idle_recovery_prompt
                    and self._on_idle_return
                    and recovered_seconds >= IDLE_THRESHOLD_SECONDS
                ):
                    try:
                        self._on_idle_return(recovered_seconds, last_app)
                    except Exception:
                        pass

            snap = get_active_window()

            # NLP classification for unknown apps
            if snap and not snap.is_browser and snap.category == "unknown":
                logger.info("Unknown app '%s' detected, querying AI for classification...", snap.application)
                resolved_cat = self._client.classify_app(snap.application, snap.window_title)
                dynamic_cache[snap.exe.strip().lower()] = resolved_cat
                save_cache()
                snap.category = resolved_cat

            # ── Blocker check (foreground + periodic visible-window sweep) ──
            if snap and not snap.is_browser and self._blocker:
                try:
                    was_blocked = self._blocker.check_and_block(
                        exe_name=snap.exe,
                        app_name=snap.application,
                        category=snap.category,
                        pid=snap.pid,
                        hwnd=snap.hwnd,
                    )
                    if was_blocked:
                        self._apps_blocked += 1
                        snap = None  # Skip tracking this poll
                except Exception:
                    pass

            if self._blocker and (focus_active or poll_count % 3 == 0):
                try:
                    self._apps_blocked += self._blocker.sweep_visible_windows()
                except Exception:
                    pass

            # Update live status for GUI
            if snap and not snap.is_browser:
                self._current_exe = snap.exe
                self._current_app = snap.application
                self._current_category = snap.category
                self._current_title = snap.window_title

            if snap is None or snap.is_browser:
                if snap and snap.is_browser:
                    logger.debug("Skipping browser: %s", snap.application)
            elif user_is_idle:
                if current_session:
                    logger.info(
                        "Idle detected (%.0fs). Pausing session: %s",
                        idle_seconds, current_session.application,
                    )
                    if current_session.duration_seconds >= MIN_SESSION_SECONDS:
                        completed_sessions.append(
                            self._build_session_record(
                                current_session,
                                current_session.duration_seconds,
                                is_active=True,
                            )
                        )
                        self._update_stats(current_session.category, current_session.duration_seconds)
                    completed_sessions.append(
                        self._build_session_record(
                            current_session,
                            int(idle_seconds),
                            is_active=False,
                            ts=datetime.now(timezone.utc),
                        )
                    )
                    current_session = None
                    current_key = None
                    self._session_duration = 0
            else:
                key = session_key(snap)

                if key != current_key:
                    if current_session and current_session.duration_seconds >= MIN_SESSION_SECONDS:
                        completed_sessions.append(
                            self._build_session_record(
                                current_session,
                                current_session.duration_seconds,
                                is_active=True,
                            )
                        )
                        self._update_stats(current_session.category, current_session.duration_seconds)
                        logger.info(
                            "Session complete: [%s] %s -- %s | %ds",
                            current_session.category.upper(),
                            current_session.application,
                            current_session.window_title[:60],
                            current_session.total_seconds,
                        )

                    current_session = Session(
                        application=snap.application,
                        process=snap.exe,
                        window_title=snap.window_title,
                        category=snap.category,
                        started_at=datetime.now(timezone.utc),
                        duration_seconds=elapsed_seconds,
                        total_seconds=elapsed_seconds,
                    )
                    current_key = key
                    self._session_duration = elapsed_seconds
                    logger.info(
                        "Now tracking: [%s] %s -- %s",
                        snap.category.upper(),
                        snap.application,
                        snap.window_title[:70],
                    )
                else:
                    current_session.duration_seconds += elapsed_seconds
                    current_session.total_seconds += elapsed_seconds
                    self._session_duration = current_session.total_seconds
                    # Keep category synced if user manually overrode it from GUI
                    if self._current_exe == snap.exe and self._current_category:
                        current_session.category = self._current_category

                if self._blocker:
                    self._blocker.record_app_usage(snap.exe, snap.application, elapsed_seconds)

            # Flush to backend on consistent ~30s wall-clock intervals regardless of Focus poll rate
            if (now_mono - last_flush_mono) >= flush_interval_seconds:
                last_flush_mono = now_mono
                flush_list = list(completed_sessions)
                if current_session and current_session.duration_seconds >= MIN_SESSION_SECONDS:
                    flush_list.append(
                        self._build_session_record(
                            current_session,
                            current_session.duration_seconds,
                            is_active=True,
                        )
                    )
                    self._update_stats(current_session.category, current_session.duration_seconds)
                    current_session.started_at = datetime.now(timezone.utc)
                    current_session.duration_seconds = 0

                completed_sessions.clear()
                self._flush_with_queue(flush_list)
                if self._blocker:
                    self._blocker.flush_usage_stats()

            time.sleep(loop_sleep)

        # Shutdown flush
        if current_session and current_session.duration_seconds >= MIN_SESSION_SECONDS:
            completed_sessions.append(
                self._build_session_record(
                    current_session,
                    current_session.duration_seconds,
                    is_active=True,
                )
            )
            self._update_stats(current_session.category, current_session.duration_seconds)

        if completed_sessions or self._pending_batches:
            logger.info("Flushing %d sessions (+%d queued) before exit...", len(completed_sessions), len(self._pending_batches))
            self._flush_with_queue(completed_sessions)

        if self._blocker:
            self._blocker.flush_usage_stats()

        logger.info("Desktop Tracker stopped cleanly.")

    def _update_stats(self, category: str, seconds: int):
        """Accumulate time stats by category."""
        if category == "productive":
            self._total_productive += seconds
        elif category == "distracting":
            self._total_distracting += seconds
        else:
            self._total_neutral += seconds


# ── CLI Entry Point (backwards compatible) ───────────────────────────────────

def main():
    """Original CLI entry point — authenticate and run the tracking loop."""
    client = LifeOSClient()
    if not client.authenticate():
        logger.error("Cannot start: authentication failed. Check your .env credentials.")
        sys.exit(1)

    from blocker import AppBlocker
    blocker = AppBlocker(api_client=client)
    blocker.start_sync()

    engine = TrackingEngine(client, blocker=blocker)
    engine.start()

    # Block the main thread until shutdown signal
    try:
        while engine.is_running:
            time.sleep(1)
    except KeyboardInterrupt:
        engine.stop()


if __name__ == "__main__":
    main()

