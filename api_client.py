"""
LifeOS Desktop Tracker — API Client
Handles authentication, batch log submission, focus session sync, and
stats queries against the FastAPI backend.
Automatically re-authenticates if the token expires (HTTP 401) when
.env credentials are configured.
"""

import base64
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

import requests

from config import (
    API_BASE_URL,
    LIFEOS_EMAIL,
    LIFEOS_PASSWORD,
    normalize_api_url,
    save_settings,
)

logger = logging.getLogger(__name__)

SESSION_FILE = os.path.join(os.path.expanduser("~"), ".lifeos_desktop_session.json")


class LifeOSClient:
    """
    Lightweight HTTP client for the LifeOS FastAPI backend.

    Usage:
        client = LifeOSClient()
        client.authenticate()
        client.flush_batch(sessions)
    """

    def __init__(self):
        self._token: Optional[str] = None
        self._user_info: dict = {}      # {"username": ..., "email": ...}
        self._user_id: Optional[str] = None
        self._logged_out_explicitly: bool = False
        self._api_base_url: str = normalize_api_url(API_BASE_URL)
        self._session = requests.Session()
        self._session.headers.update({
            "Content-Type": "application/json",
            "User-Agent": "LifeOS-Desktop-Tracker/1.1",
        })
        self._load_session()

    # ── Server Endpoint Management ───────────────────────────

    @property
    def api_base_url(self) -> str:
        return self._api_base_url

    @property
    def origin_url(self) -> str:
        return self._api_base_url[:-4] if self._api_base_url.endswith("/api") else self._api_base_url

    def set_api_base_url(self, raw_url: str, persist: bool = True) -> str:
        """Update target FastAPI backend `/api` URL dynamically without restarting."""
        normalized = normalize_api_url(raw_url)
        self._api_base_url = normalized
        if persist:
            save_settings({"api_base_url": normalized})
        logger.info("Backend API endpoint updated to %s", normalized)
        return normalized

    def get_ws_url(self) -> Optional[str]:
        """Build WebSocket URL (`/ws?token=...`) from active `api_base_url`."""
        if not self._token:
            return None
        origin = self.origin_url
        if origin.startswith("https://"):
            ws_origin = "wss://" + origin[len("https://"):]
        elif origin.startswith("http://"):
            ws_origin = "ws://" + origin[len("http://"):]
        else:
            ws_origin = f"ws://{origin}"
        return f"{ws_origin}/ws?token={self._token}"

    def test_connection(self, raw_url: Optional[str] = None) -> tuple[bool, str]:
        """Ping `/health` on target server and return `(ok, status_message)`."""
        target_api = normalize_api_url(raw_url) if raw_url else self._api_base_url
        origin = target_api[:-4] if target_api.endswith("/api") else target_api
        try:
            resp = self._session.get(f"{origin}/health", timeout=4)
            if resp.status_code == 200:
                return True, f"Connected ({int(resp.elapsed.total_seconds() * 1000)}ms)"
            return False, f"HTTP {resp.status_code} from server"
        except requests.Timeout:
            return False, "Connection timed out — verify backend is running"
        except requests.RequestException as e:
            return False, f"Unreachable: {e}"

    # ── Session Persistence ──────────────────────────────────

    def _load_session(self):
        """Load saved session token from disk if it exists."""
        if os.path.exists(SESSION_FILE):
            try:
                with open(SESSION_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._token = data.get("access_token")
                    self._user_info = data.get("user_info", {})
                    self._user_id = data.get("user_id")
                    if self._token:
                        self._session.headers.update({"Authorization": f"Bearer {self._token}"})
            except Exception as e:
                logger.error("Failed to load session: %s", e)

    def _save_session(self):
        """Save current session token to disk."""
        if self._token:
            try:
                with open(SESSION_FILE, "w", encoding="utf-8") as f:
                    json.dump({
                        "access_token": self._token,
                        "user_info": self._user_info,
                        "user_id": self._user_id,
                    }, f)
            except Exception as e:
                logger.error("Failed to save session: %s", e)

    def logout(self):
        """Clear current session and delete saved session file."""
        self._logged_out_explicitly = True
        self._token = None
        self._user_info = {}
        self._user_id = None
        if "Authorization" in self._session.headers:
            del self._session.headers["Authorization"]
        if os.path.exists(SESSION_FILE):
            try:
                os.remove(SESSION_FILE)
            except OSError:
                pass

    # ── Auth ─────────────────────────────────────────────────

    def authenticate(self) -> bool:
        """
        Login to the LifeOS backend using `.env` credentials and store the JWT token.
        Returns True on success, False on failure.
        """
        if self._logged_out_explicitly or not LIFEOS_EMAIL or not LIFEOS_PASSWORD:
            logger.debug("Skipping auto-auth: signed out or .env credentials not set.")
            return False

        try:
            resp = self._session.post(
                f"{self._api_base_url}/auth/login",
                json={"email": LIFEOS_EMAIL, "password": LIFEOS_PASSWORD},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            self._token = data.get("access_token")
            if not self._token:
                logger.error("Login succeeded but no access_token in response: %s", data)
                return False
            self._session.headers.update({"Authorization": f"Bearer {self._token}"})
            self._user_info = data.get("user", {})
            self._user_id = self._extract_user_id()
            self._save_session()
            logger.info(
                "[OK] Authenticated as %s (%s)",
                self._user_info.get("username", "unknown"),
                self._user_info.get("email", ""),
            )
            return True
        except requests.HTTPError as e:
            logger.error("Authentication failed: %s", e.response.text if e.response else e)
            return False
        except requests.RequestException as e:
            logger.error("Network error during authentication: %s", e)
            return False

    def _ensure_authenticated(self) -> bool:
        """Re-authenticate if we don't have a token yet."""
        if not self._token:
            return self.authenticate()
        return True

    def _auth_request(self, method: str, path: str, timeout: int = 10, **kwargs) -> Optional[requests.Response]:
        """Execute an authenticated API request and retry once on 401 if .env auth succeeds."""
        if not self._ensure_authenticated():
            return None

        url = f"{self._api_base_url}{path}"
        headers = {"Authorization": f"Bearer {self._token}"}
        resp = self._session.request(method, url, headers=headers, timeout=timeout, **kwargs)
        if resp.status_code == 401 and LIFEOS_EMAIL and LIFEOS_PASSWORD:
            logger.warning("Token expired (401) on %s, attempting re-auth...", path)
            self._token = None
            if not self.authenticate():
                return resp
            headers = {"Authorization": f"Bearer {self._token}"}
            resp = self._session.request(method, url, headers=headers, timeout=timeout, **kwargs)
        return resp

    # ── GUI-facing Methods ───────────────────────────────────

    def login_with_credentials(self, email: str, password: str) -> tuple[bool, str]:
        """
        Authenticate with explicit credentials (from GUI login form).
        Returns (success: bool, message: str).
        """
        try:
            resp = self._session.post(
                f"{self._api_base_url}/auth/login",
                json={"email": email, "password": password},
                timeout=10,
            )
            if resp.status_code == 401:
                return False, "Invalid email or password."
            resp.raise_for_status()
            data = resp.json()
            self._token = data.get("access_token")
            if not self._token:
                return False, "Login succeeded but no token received."
            self._logged_out_explicitly = False
            self._session.headers.update({"Authorization": f"Bearer {self._token}"})
            self._user_info = data.get("user", {})
            self._user_id = self._extract_user_id()
            self._save_session()
            return True, f"Welcome, {self._user_info.get('username', 'User')}!"
        except requests.ConnectionError:
            return False, f"Cannot reach {self._api_base_url}. Is the backend running?"
        except requests.RequestException as e:
            return False, f"Login failed: {e}"

    def check_session_status(self) -> str:
        """
        Check saved JWT against `/auth/me`.
        Returns `'valid'`, `'unauthorized'` (clears stored session), or `'offline'`.
        """
        if not self._token:
            return "unauthorized"

        try:
            resp = self._session.get(
                f"{self._api_base_url}/auth/me",
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=4,
            )
            if resp.status_code == 200:
                self._user_info = resp.json()
                self._save_session()
                return "valid"
            if resp.status_code in (401, 403):
                self.logout()
                return "unauthorized"
            return "offline"
        except requests.RequestException:
            return "offline"

    def verify_session(self) -> bool:
        """
        Verify if the currently loaded session token is valid by pinging /auth/me.
        Only clears saved credentials on explicit 401/403 (keeps token when server is offline).
        """
        return self.check_session_status() == "valid"

    @property
    def user_info(self) -> dict:
        """Return user info dict: {username, email, ...}"""
        return self._user_info

    @property
    def user_id(self) -> Optional[str]:
        """Return the authenticated user's ID."""
        return self._user_id

    @property
    def is_authenticated(self) -> bool:
        return self._token is not None

    def _extract_user_id(self) -> Optional[str]:
        """Extract user_id from the JWT token payload."""
        if not self._token:
            return None
        try:
            payload_b64 = self._token.split(".")[1]
            payload_b64 += "=" * (4 - len(payload_b64) % 4)
            payload = json.loads(base64.b64decode(payload_b64))
            return payload.get("sub")
        except Exception as e:
            logger.error("Failed to extract user_id from token: %s", e)
            return None

    def get_blocked_apps(self) -> tuple[Optional[list[str]], bool]:
        """
        Fetch blocked apps and focus status for the current user from the backend.
        Returns (blocked_list, is_focus_mode), or (None, False) on failure.
        """
        if not self._ensure_authenticated() or not self._user_id:
            return None, False

        try:
            resp = self._auth_request("GET", "/tracking/blocked-apps", timeout=5)
            if resp is None:
                return None, False
            resp.raise_for_status()
            data = resp.json()
            return data.get("blocked_apps", []), bool(data.get("focus_mode_active", False))
        except Exception as e:
            logger.debug("Failed to fetch blocked apps: %s", e)
            return None, False

    def start_focus_session(self, duration_minutes: int, preset_label: Optional[str] = None) -> bool:
        """Start a focus session of given duration on the backend."""
        payload = {
            "duration_minutes": duration_minutes,
            "preset_label": preset_label or f"{duration_minutes} min",
        }
        try:
            resp = self._auth_request("POST", "/productivity/focus-session/start", timeout=10, json=payload)
            if resp is None:
                return False
            resp.raise_for_status()
            logger.info("Started focus session for %d minutes", duration_minutes)
            return True
        except Exception as e:
            logger.error("Failed to start focus session: %s", e)
            return False

    def stop_focus_session(self) -> bool:
        """Stop an active focus session on the backend."""
        try:
            resp = self._auth_request("POST", "/productivity/focus-session/stop", timeout=10)
            if resp is None:
                return False
            resp.raise_for_status()
            logger.info("Stopped focus session")
            return True
        except Exception as e:
            logger.error("Failed to stop focus session: %s", e)
            return False

    def _get_json(self, path: str, params: Optional[dict] = None, timeout: int = 6) -> Any:
        """Execute an authenticated GET request returning parsed JSON or None."""
        try:
            resp = self._auth_request("GET", path, timeout=timeout, params=params)
            if resp is None:
                return None
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.debug("GET %s failed: %s", path, e)
            return None

    def get_today_summary(self) -> Optional[dict]:
        """Fetch today's combined cross-device productivity summary."""
        return self._get_json("/productivity/today")

    def get_streak(self) -> Optional[dict]:
        """Fetch current learning/focus streak from backend."""
        return self._get_json("/productivity/streak")

    def get_dashboard_stats(self, start: Optional[str] = None, end: Optional[str] = None) -> Optional[dict]:
        """Fetch detailed today per-site / per-app breakdown from `/productivity/dashboard-stats`."""
        params = {}
        if start:
            params["start"] = start
        if end:
            params["end"] = end
        return self._get_json("/productivity/dashboard-stats", params=params or None, timeout=8)

    def get_study_plans(self) -> list[dict]:
        """Fetch the authenticated user's study plans."""
        data = self._get_json("/ai/study-plans", timeout=8)
        return data if isinstance(data, list) else []

    def get_study_plan_progress(self, plan_id: str) -> Optional[dict]:
        """Fetch chapter-by-chapter completion progress for a study plan."""
        if not plan_id:
            return None
        data = self._get_json(f"/ai/study-plan/{plan_id}/progress", timeout=8)
        return data if isinstance(data, dict) else None

    def get_quests(self) -> list[dict]:
        """Fetch today's daily quests and live progress for the user."""
        data = self._get_json("/gamification/quests", timeout=8)
        return data if isinstance(data, list) else []

    def get_gamification_profile(self) -> Optional[dict]:
        """Fetch XP, level, badge count, and completed chapter totals."""
        data = self._get_json("/gamification/profile", timeout=6)
        return data if isinstance(data, dict) else None

    def get_notifications(self, limit: int = 20) -> Optional[dict]:
        """Fetch recent notifications and unread count for desktop toast relay."""
        data = self._get_json("/notifications", params={"limit": limit}, timeout=6)
        return data if isinstance(data, dict) else None

    def mark_notification_read(self, notification_id: str) -> bool:
        """Mark a single notification as read on the backend."""
        if not notification_id:
            return False
        try:
            resp = self._auth_request(
                "POST", f"/notifications/{notification_id}/read", timeout=6
            )
            if resp is None:
                return False
            resp.raise_for_status()
            return True
        except Exception as e:
            logger.debug("Failed to mark notification '%s' read: %s", notification_id, e)
            return False

    def set_app_category(self, app_name: str, category: str) -> bool:
        """Persist a custom app classification override (`productive|neutral|distracting`)."""
        if category not in ("productive", "neutral", "distracting"):
            return False
        payload = {
            "domain_pattern": f"desktop://{app_name}",
            "category": category,
        }
        try:
            resp = self._auth_request("POST", "/tracking/categories", timeout=6, json=payload)
            if resp is None:
                return False
            resp.raise_for_status()
            logger.info("Updated category for %s -> %s", app_name, category)
            return True
        except Exception as e:
            logger.error("Failed to update category for '%s': %s", app_name, e)
            return False

    # ── Batch Submission ─────────────────────────────────────

    def flush_batch(self, sessions: list[dict]) -> bool:
        """
        Submit a batch of completed desktop sessions to the backend.

        Each session dict must have:
          - application (str):    Friendly name, e.g. "Visual Studio Code"
          - process (str):        Raw EXE, e.g. "code.exe"
          - window_title (str):   Active window title
          - duration_seconds (int)
          - is_active (bool):     False if user was idle during this session
          - category (str):       "productive" | "distracting" | "neutral"
          - timestamp (datetime | ISO str): UTC start time of the session

        Returns True if the batch was accepted, False otherwise.
        """
        if not sessions:
            return True

        logs = []
        for s in sessions:
            app_name = s.get("application", s.get("process", "Unknown"))
            domain = f"desktop://{app_name}"
            ts_val = s.get("timestamp")
            if isinstance(ts_val, datetime):
                ts_iso = ts_val.isoformat()
            elif isinstance(ts_val, str) and ts_val:
                ts_iso = ts_val
            else:
                ts_iso = datetime.now(timezone.utc).isoformat()

            logs.append({
                "domain": domain,
                "page_title": s.get("window_title") or None,
                "duration_seconds": max(int(s.get("duration_seconds", 0)), 0),
                "tab_switches": 0,
                "scroll_depth": 0.0,
                "is_active": bool(s.get("is_active", True)),
                # yt_classification is repurposed to pre-classify desktop apps,
                # bypassing the backend's domain-based category lookup.
                "yt_classification": s.get("category", "neutral"),
                "timestamp": ts_iso,
            })

        payload = {"logs": logs}

        try:
            resp = self._auth_request("POST", "/tracking/batch", timeout=15, json=payload)
            if resp is None:
                return False
            resp.raise_for_status()
            result = resp.json()
            ingested = result.get("ingested", 0)
            total = result.get("total", len(logs))
            logger.info("[OK] Flushed %d/%d desktop sessions to backend.", ingested, total)
            return True

        except requests.HTTPError as e:
            body = e.response.text if e.response else "(no body)"
            logger.error("Failed to flush batch: HTTP %s — %s", e.response.status_code if e.response else "?", body)
            return False
        except requests.RequestException as e:
            logger.error("Network error flushing batch: %s", e)
            return False

    def classify_app(self, app_name: str, window_title: str) -> str:
        """
        Dynamically classify an unknown application via the AI backend.
        Returns: "productive", "distracting", or "neutral"
        """
        payload = {
            "app_name": app_name,
            "window_title": window_title,
        }
        try:
            resp = self._auth_request("POST", "/tracking/classify-app", timeout=5, json=payload)
            if resp is None:
                return "neutral"
            resp.raise_for_status()
            return resp.json().get("category", "neutral")
        except Exception as e:
            logger.error("Failed to dynamically classify app '%s': %s", app_name, e)
            return "neutral"
