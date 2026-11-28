"""
Windows 11 目标窗口追踪与光标文本发射模块
支持：
1. 实时追踪用户最近激活的外部输入窗口 (跳过本程序输入栏与系统任务栏)
2. 发射文字时若焦点在本程序输入栏上，自动切回上一个外部目标窗口再注入文字
3. 支持 Win32 SendInput KEYEVENTF_UNICODE 直接注入 与 Ctrl+V 模拟粘贴
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time
import pyperclip

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

VK_RETURN = 0x0D
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_V = 0x56

SW_RESTORE = 9

ULONG_PTR = wintypes.WPARAM


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT


def get_window_title(hwnd: int) -> str:
    if not hwnd or not user32.IsWindow(hwnd):
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def get_window_class(hwnd: int) -> str:
    if not hwnd or not user32.IsWindow(hwnd):
        return ""
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def get_window_pid(hwnd: int) -> int:
    if not hwnd:
        return 0
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def is_valid_external_target(hwnd: int, own_pid: int) -> bool:
    """判断窗口是否是有效的用户外部输入目标窗口。"""
    if not hwnd or not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
        return False
    if get_window_pid(hwnd) == own_pid:
        return False
    cls = get_window_class(hwnd)
    if cls in (
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Progman",
        "WorkerW",
        "NotifyIconOverflowWindow",
        "Windows.UI.Core.CoreWindow",
    ):
        # CoreWindow 若是开始菜单/搜索栏不覆盖，普通应用保留标题判断
        title = get_window_title(hwnd)
        if not title or cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "NotifyIconOverflowWindow"):
            return False
    return True


def activate_window(hwnd: int) -> bool:
    """将焦点平滑切回目标外部窗口，使后续 SendInput 准确落入原光标处。"""
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    cur_fg = user32.GetForegroundWindow()
    if cur_fg == hwnd:
        return True

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    # 解锁 Windows 前台焦点切换限制（跨管理员/普通进程均有效）
    user32.keybd_event(0, 0, KEYEVENTF_KEYUP, 0)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)

    for _ in range(10):
        if user32.GetForegroundWindow() == hwnd:
            time.sleep(0.03)
            return True
        time.sleep(0.015)
    return user32.GetForegroundWindow() == hwnd


def _make_unicode_input(code_unit: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = KEYBDINPUT(
        wVk=0,
        wScan=code_unit,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def _make_vk_input(vk: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = KEYBDINPUT(
        wVk=vk,
        wScan=0,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def send_unicode_text(text: str) -> bool:
    """通过 Win32 SendInput KEYEVENTF_UNICODE 将任意中英文字符串直接输入到当前焦点光标处。"""
    if not text:
        return True

    utf16_bytes = text.encode("utf-16-le")
    code_units = [
        int.from_bytes(utf16_bytes[i : i + 2], "little")
        for i in range(0, len(utf16_bytes), 2)
    ]

    batch_size = 64
    for start in range(0, len(code_units), batch_size):
        chunk = code_units[start : start + batch_size]
        inputs = (INPUT * (len(chunk) * 2))()
        idx = 0
        for cu in chunk:
            inputs[idx] = _make_unicode_input(cu, key_up=False)
            inputs[idx + 1] = _make_unicode_input(cu, key_up=True)
            idx += 2
        sent = user32.SendInput(len(inputs), inputs, ctypes.sizeof(INPUT))
        if sent == 0:
            return False
        if start + batch_size < len(code_units):
            time.sleep(0.01)
    return True


def send_paste_shortcut() -> bool:
    inputs = (INPUT * 4)(
        _make_vk_input(VK_CONTROL, key_up=False),
        _make_vk_input(VK_V, key_up=False),
        _make_vk_input(VK_V, key_up=True),
        _make_vk_input(VK_CONTROL, key_up=True),
    )
    sent = user32.SendInput(4, inputs, ctypes.sizeof(INPUT))
    return sent == 4


def send_enter_key() -> bool:
    inputs = (INPUT * 2)(
        _make_vk_input(VK_RETURN, key_up=False),
        _make_vk_input(VK_RETURN, key_up=True),
    )
    sent = user32.SendInput(2, inputs, ctypes.sizeof(INPUT))
    return sent == 2


def send_enter_to_target(target_hwnd: int = 0, own_pid: int = 0) -> bool:
    """确保焦点位于外部目标输入框后，模拟按下一次键盘 Enter 回车键发送。"""
    cur_fg = user32.GetForegroundWindow()
    if target_hwnd and not is_valid_external_target(cur_fg, own_pid):
        activate_window(target_hwnd)
        time.sleep(0.03)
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
    将栏内文字发射到目标活动窗口。
    若当前焦点在本程序自身窗口上且记录有 target_hwnd，会先自动切回 target_hwnd 再注入文字！
    """
    if not text:
        return False

    if mode == "clipboard_only":
        pyperclip.copy(text)
        return True

    # 如果当前前台窗口不是有效的外部输入窗口（例如焦点在本输入栏或系统任务栏上），自动切回最近的目标窗口
    cur_fg = user32.GetForegroundWindow()
    if target_hwnd and not is_valid_external_target(cur_fg, own_pid):
        activate_window(target_hwnd)
        time.sleep(0.03)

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
