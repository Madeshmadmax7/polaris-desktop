"""
LifeOS Desktop Agent — Real-Time WebSocket Client
Subscribes to `/ws?token=...` so Focus Mode starts/stops and parental blocked
rules sync immediately across Web, Mobile, and Desktop.
"""

import json
import logging
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

try:
    import websocket
    HAS_WEBSOCKET = True
except ImportError:
    HAS_WEBSOCKET = False


class PolarisWSClient:
    """Persistent reconnecting WebSocket listener running on a background thread."""

    def __init__(
        self,
        api_client,
        on_focus_start: Optional[Callable[[int, str, dict], None]] = None,
        on_focus_stop: Optional[Callable[[dict], None]] = None,
        on_blocked_sync: Optional[Callable[[list[str]], None]] = None,
        on_rules_changed: Optional[Callable[[], None]] = None,
    ):
        self._client = api_client
        self._on_focus_start = on_focus_start
        self._on_focus_stop = on_focus_stop
        self._on_blocked_sync = on_blocked_sync
        self._on_rules_changed = on_rules_changed

        self._ws = None
        self._running = False
        self._connected = False
        self._thread: Optional[threading.Thread] = None
        self._hb_thread: Optional[threading.Thread] = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    def start(self):
        if not HAS_WEBSOCKET:
            logger.info("websocket-client not installed; falling back to HTTP polling.")
            return
        if self._thread and self._thread.is_alive():
            return
        self._running = True
        self._thread = threading.Thread(target=self._connect_loop, daemon=True)
        self._thread.start()
        self._hb_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._hb_thread.start()

    def stop(self):
        self._running = False
        self._connected = False
        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

    def reconnect(self):
        """Force reconnect cleanly (e.g. after server URL or login change)."""
        self.stop()
        self.start()

    def _connect_loop(self):
        backoff = 2
        while self._running:
            ws_url = self._client.get_ws_url()
            if not ws_url:
                time.sleep(3)
                continue

            try:
                ws_app = websocket.WebSocketApp(
                    ws_url,
                    on_open=self._handle_open,
                    on_message=self._handle_message,
                    on_close=self._handle_close,
                    on_error=self._handle_error,
                )
                self._ws = ws_app
                ws_app.run_forever(ping_interval=30, ping_timeout=10)
            except Exception as e:
                logger.debug("WebSocket loop error: %s", e)
            finally:
                self._connected = False

            if not self._running:
                break
            time.sleep(backoff)
            backoff = min(backoff * 2, 20)

    def _heartbeat_loop(self):
        while self._running:
            time.sleep(25)
            if self._connected and self._ws:
                try:
                    self._ws.send(json.dumps({"type": "heartbeat"}))
                except Exception:
                    pass

    def _handle_open(self, ws):
        self._connected = True
        logger.info("Connected to LifeOS WebSocket stream.")

    def _handle_close(self, ws, close_status_code, close_msg):
        self._connected = False
        logger.debug("WebSocket closed (%s): %s", close_status_code, close_msg)

    def _handle_error(self, ws, error):
        self._connected = False
        logger.debug("WebSocket error: %s", error)

    def _handle_message(self, ws, raw_message: str):
        try:
            msg = json.loads(raw_message)
        except Exception:
            return

        msg_type = msg.get("type", "")
        data = msg.get("data") or {}

        if msg_type == "focus_session_start" and self._on_focus_start:
            duration = int(data.get("duration_minutes") or 25)
            preset_label = str(data.get("preset_label") or f"{duration} min")
            self._on_focus_start(duration, preset_label, data)
        elif msg_type == "focus_session_stop" and self._on_focus_stop:
            self._on_focus_stop(data)
        elif msg_type == "blocked_list_sync" and self._on_blocked_sync:
            domains = data.get("domains") or []
            if isinstance(domains, list):
                self._on_blocked_sync(domains)
        elif msg_type in ("site_blocked", "site_unblocked") and self._on_rules_changed:
            self._on_rules_changed()
