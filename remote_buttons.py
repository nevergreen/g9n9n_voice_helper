"""
G9N9N 遥控器全按键跨平台监听分发器 (自动路由 Windows BthPort ETW 或 macOS IOHIDManager)
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from platform_api import create_platform_button_listener


class G9N9NButtonListener:
    def __init__(
        self,
        on_button_pressed: Callable[[str], None],
        on_etw_status: Optional[Callable[[str, str], None]] = None,
        on_learned_key: Optional[Callable[[str, str], None]] = None,
        on_raw_key_detected: Optional[Callable[[str, str, bool], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        custom_key_sigs: Optional[dict[str, str]] = None,
    ) -> None:
        self.on_button_pressed = on_button_pressed
        self.on_etw_status = on_etw_status or (lambda st, msg: None)
        self.on_learned_key = on_learned_key or (lambda role, sig: None)
        self.on_raw_key_detected = on_raw_key_detected or (lambda sig, name, trunc: None)
        self.on_log = on_log or (lambda m: None)

        self._last_role_ts: dict[str, float] = {}
        self._lock = threading.Lock()

        self._backend = create_platform_button_listener(
            on_button_pressed=self._emit_button,
            on_status_change=self.on_etw_status,
            on_learned_key=self.on_learned_key,
            on_raw_key_detected=self.on_raw_key_detected,
            on_log=self.on_log,
            custom_key_sigs=custom_key_sigs,
        )

    def start_async(self) -> None:
        threading.Thread(
            target=self._backend.start, daemon=True, name="G9N9NBtnBootstrap"
        ).start()

    def start_learning_mode(self, role: str = "ok", duration_sec: float = 15.0) -> None:
        self._backend.start_learning_mode(role=role, duration_sec=duration_sec)

    def reset_bindings(self) -> None:
        self._backend.cancel_learning_mode()
        self._backend.custom_key_sigs.clear()

    def stop(self) -> None:
        self._backend.stop()

    def _emit_button(self, role: str) -> None:
        with self._lock:
            now = time.monotonic()
            cooldown = (
                0.11
                if role in ("up", "down", "left", "right", "back", "vol_up", "vol_down")
                else 0.24
            )
            if now - self._last_role_ts.get(role, 0.0) < cooldown:
                return
            self._last_role_ts[role] = now
        try:
            self.on_button_pressed(role)
        except Exception as exc:
            self.on_log(f"处理按键 [{role}] 异常: {exc}")
