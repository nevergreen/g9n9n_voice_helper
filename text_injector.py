"""
跨平台目标窗口追踪与光标文本发射模块 (Windows SendInput / macOS Quartz CGEvent)
"""

from __future__ import annotations

import time
import pyperclip

from platform_api import (
    activate_window,
    ensure_external_focus,
    get_foreground_target,
    is_valid_external_target,
    send_enter_key,
    send_paste_shortcut,
    send_unicode_text,
)

__all__ = [
    "activate_window",
    "get_foreground_target",
    "is_valid_external_target",
    "send_enter_to_target",
    "inject_text",
]


def send_enter_to_target(target_hwnd: int = 0, own_pid: int = 0) -> bool:
    """确保焦点位于外部目标输入框后，模拟按下一次键盘 Enter / Return 回车键发送。"""
    ensure_external_focus(target_hwnd, own_pid)
    return send_enter_key()


def inject_text(
    text: str,
    mode: str = "unicode",
    also_copy: bool = True,
    auto_enter: bool = False,
    target_hwnd: int = 0,
    own_pid: int = 0,
) -> bool:
    """
    将文字发射到目标活动窗口光标处。
    若当前焦点在本程序自身窗口上且记录有 target_hwnd，会先自动切回目标应用再注入文字。
    """
    if not text:
        return False

    if mode == "clipboard_only":
        pyperclip.copy(text)
        return True

    ensure_external_focus(target_hwnd, own_pid)

    if mode == "paste":
        pyperclip.copy(text)
        time.sleep(0.03)
        ok = send_paste_shortcut()
    else:
        if also_copy:
            try:
                pyperclip.copy(text)
            except Exception:
                pass
        ok = send_unicode_text(text)

    if ok and auto_enter:
        time.sleep(0.04)
        send_enter_key()

    return ok
