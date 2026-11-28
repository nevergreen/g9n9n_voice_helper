"""
Windows 全局快捷键监听模块 (基于 Win32 RegisterHotKey，零第三方钩子冲突，低 CPU 占用)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading
from typing import Callable, Optional

user32 = ctypes.WinDLL("user32", use_last_error=True)

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

HOTKEY_ID = 0x4739  # 'G9'

HOTKEY_PRESETS: dict[str, tuple[int, int]] = {
    "F8": (MOD_NOREPEAT, 0x77),
    "F9": (MOD_NOREPEAT, 0x78),
    "F10": (MOD_NOREPEAT, 0x79),
    "Ctrl+Shift+Space": (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x20),
    "Alt+Space": (MOD_ALT | MOD_NOREPEAT, 0x20),
    "禁用": (0, 0),
}


class GlobalHotkeyListener:
    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self.on_trigger = on_trigger
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._current_spec: str = "禁用"

    def set_hotkey(self, spec: str) -> bool:
        self.stop()
        self._current_spec = spec
        mod, vk = HOTKEY_PRESETS.get(spec, (0, 0))
        if vk == 0:
            return True

        ready_ev = threading.Event()
        result_box = [False]

        def _worker():
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._thread_id = kernel32.GetCurrentThreadId()
            ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, mod, vk))
            result_box[0] = ok
            ready_ev.set()
            if not ok:
                return

            msg = wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                        try:
                            self.on_trigger()
                        except Exception:
                            pass
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                user32.UnregisterHotKey(None, HOTKEY_ID)

        self._thread = threading.Thread(target=_worker, daemon=True, name="GlobalHotkeyThread")
        self._thread.start()
        ready_ev.wait(timeout=1.5)
        return result_box[0]

    def stop(self) -> None:
        if self._thread and self._thread.is_alive() and self._thread_id is not None:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(timeout=1.0)
        self._thread = None
        self._thread_id = None
