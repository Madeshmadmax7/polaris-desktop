"""
LifeOS Desktop Tracker — Configuration
All tunable parameters and persisted user settings live here.
"""

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

APP_VERSION: str = "1.1.0"

SETTINGS_DIR = Path(os.getenv("LOCALAPPDATA") or os.path.expanduser("~")) / "POLARIS"
SETTINGS_FILE = SETTINGS_DIR / "desktop_settings.json"


def normalize_api_url(raw_url: str) -> str:
    """
    Normalize a backend URL so bare hosts/origins automatically point to `/api`
    without trailing slashes.
    """
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        return "http://localhost:8000/api"
    if not cleaned.startswith(("http://", "https://")):
        host_part = cleaned.split("/", 1)[0]
        scheme = "http://" if (
            host_part.startswith(("localhost", "127.0.0.1", "10.", "192.168."))
            or ":" in host_part
        ) else "https://"
        cleaned = scheme + cleaned
    if not cleaned.endswith("/api"):
        cleaned = f"{cleaned}/api"
    return cleaned


def load_settings() -> dict:
    """Load persisted desktop settings JSON, returning {} on missing/corrupt file."""
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_settings(updates: dict) -> dict:
    """Merge updates into persisted desktop settings JSON and return full dict."""
    current = load_settings()
    current.update(updates)
    try:
        SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2)
    except Exception:
        pass
    return current


def has_pin() -> bool:
    """Return True if a parental/self-lock PIN hash is configured."""
    cfg = load_settings()
    return bool(cfg.get("pin_hash") and cfg.get("pin_salt"))


def set_pin(pin: str | None) -> None:
    """Persist a salted PBKDF2 hash for [pin], or clear PIN protection when None."""
    if not pin:
        save_settings({"pin_salt": "", "pin_hash": ""})
        return
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt), 100_000).hex()
    save_settings({"pin_salt": salt, "pin_hash": digest})


def verify_pin(pin: str) -> bool:
    """Constant-time verification of candidate PIN against saved hash."""
    cfg = load_settings()
    salt = cfg.get("pin_salt") or ""
    expected = cfg.get("pin_hash") or ""
    if not salt or not expected:
        return True
    try:
        actual = hashlib.pbkdf2_hmac("sha256", (pin or "").encode("utf-8"), bytes.fromhex(salt), 100_000).hex()
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


_saved_settings = load_settings()
_env_or_default_api = os.getenv("LIFEOS_API_URL", "http://localhost:8000/api")

# ── API ──────────────────────────────────────────────────────
API_BASE_URL: str = normalize_api_url(_saved_settings.get("api_base_url") or _env_or_default_api)
LIFEOS_EMAIL: str = os.getenv("LIFEOS_EMAIL", "")
LIFEOS_PASSWORD: str = os.getenv("LIFEOS_PASSWORD", "")

# ── Polling ──────────────────────────────────────────────────
POLL_INTERVAL_SECONDS: int = 5          # Standard foreground sample interval
FOCUS_POLL_INTERVAL_SECONDS: float = 1.5  # Tighter enforcement interval during Focus Mode
FLUSH_INTERVAL_POLLS: int = 6          # Flush every ~30s (= FLUSH_INTERVAL_POLLS * POLL_INTERVAL_SECONDS)

# ── Idle Detection ───────────────────────────────────────────
IDLE_THRESHOLD_SECONDS: int = 300      # 5 minutes — pause tracking beyond this

# ── Session Aggregation ──────────────────────────────────────
# Consecutive polls on the same (app + title) are merged into one session.
# A new session starts when app or title changes.
MIN_SESSION_SECONDS: int = 5           # Discard micro-sessions below this threshold
