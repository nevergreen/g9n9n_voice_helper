"""
Windows 10/11 原生平台实现层 (platform_win.py)
包含：
- WinRT BluetoothLEDevice / GATT 语音流底层连接与发现
- BthPort ETW 遥控器全按键监听适配
- Win32 SendInput 文本注入、按键模拟、鼠标平滑滚轮与 Alt+Tab 选窗
- DWM 硬件圆角阴影合成器、系统托盘与全局热键
"""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Callable, Optional
import winsound

import pystray
from winrt.windows.devices.bluetooth import (
    BluetoothCacheMode,
    BluetoothConnectionStatus,
    BluetoothLEDevice,
)
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattClientCharacteristicConfigurationDescriptorValue,
    GattCommunicationStatus,
)
from winrt.windows.devices.enumeration import DeviceInformation
from winrt.windows.storage.streams import DataReader, DataWriter

from app_paths import get_exe_dir, is_frozen_exe
from bth_etw_listener import BthPortEtwButtonListener, is_running_as_admin
from g9n9n_protocol import (
    ATVV_AUDIO_UUID,
    ATVV_CONTROL_UUID,
    ATVV_SERVICE_UUID,
    ATVV_TX_UUID,
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

SPI_GETWORKAREA = 0x0030
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2
SW_RESTORE = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_WHEEL = 0x0800

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_V = 0x56
VK_Z = 0x5A
VK_LWIN = 0x5B
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
HOTKEY_ID = 0x4739

PERMISSION_PROMPT_BANNER = "🔑 点此授予管理员权限以启用遥控器实体键"
MODE_NOTE_DEFAULT = (
    "💡 提示：若电脑尚未重启过，所有非语音键暂统一触发【回车发送】；"
    "重启一次电脑后，上下左右/返回/专键独立功能将全部自动解锁！"
)
FILE_DIALOG_TYPES = [("可执行程序或快捷方式", "*.exe *.lnk"), ("所有文件", "*.*")]
BROWSE_BTN_TEXT = "📂 浏览选择 .exe"
DOCK_RESET_TEXT = "📍 重置输入栏到任务栏正上方"
PASTE_LABEL = "剪贴板 Ctrl+V 模拟粘贴 (强兼容)"
UNDO_SHORTCUT_LABEL = "系统撤销 (Ctrl+Z)"
MONO_FONT = "Consolas"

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

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


# ---------------- 权限与启动管理 ----------------

def has_input_permission() -> bool:
    return is_running_as_admin()


def request_input_permission(main_script_path: Optional[Path] = None) -> bool:
    """请求 UAC 管理员提权；若成功拉起新进程返回 True（调用方可退出旧进程）。"""
    if is_running_as_admin():
        return False
    if is_frozen_exe():
        exe_path = str(Path(sys.executable).resolve())
        res = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe_path, "", str(get_exe_dir()), 1
        )
    else:
        pyw = str(Path(sys.executable).with_name("pythonw.exe"))
        if not Path(pyw).exists():
            pyw = sys.executable
        target_py = main_script_path or (Path(__file__).resolve().parent / "app.py")
        script = f'"{target_py.resolve()}"'
        workdir = str(target_py.resolve().parent)
        res = ctypes.windll.shell32.ShellExecuteW(None, "runas", pyw, script, workdir, 1)
    return int(res) > 32


def close_previous_instances() -> None:
    try:
        old_hwnd = user32.FindWindowW(None, "G9N9N 语音输入栏")
        if old_hwnd:
            old_pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(old_hwnd, ctypes.byref(old_pid))
            if old_pid.value and old_pid.value != os.getpid():
                PROCESS_TERMINATE = 0x0001
                h_proc = kernel32.OpenProcess(PROCESS_TERMINATE, False, old_pid.value)
                if h_proc:
                    ctypes.windll.kernel32.TerminateProcess(h_proc, 0)
                    kernel32.CloseHandle(h_proc)
                    time.sleep(0.25)
    except Exception:
        pass


def init_platform_process() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


# ---------------- 窗口外观、几何坐标与系统托盘 ----------------

def get_work_area() -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    w = user32.GetSystemMetrics(0)
    h = user32.GetSystemMetrics(1)
    return 0, 0, w, h - 48


def apply_window_chrome(tk_win, is_dark: bool, rounded_floating: bool = False) -> None:
    try:
        hwnd = user32.GetParent(tk_win.winfo_id()) or tk_win.winfo_id()
        if not hwnd:
            return
        dark_val = ctypes.c_int(1 if is_dark else 0)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
        )
        if rounded_floating:
            corner_val = ctypes.c_int(DWMWCP_ROUND)
            dwmapi.DwmSetWindowAttribute(
                hwnd,
                DWMWA_WINDOW_CORNER_PREFERENCE,
                ctypes.byref(corner_val),
                ctypes.sizeof(corner_val),
            )
            border_colorref = ctypes.c_uint32(0x00362B26 if is_dark else 0x00EBE6E4)
            dwmapi.DwmSetWindowAttribute(
                hwnd,
                DWMWA_BORDER_COLOR,
                ctypes.byref(border_colorref),
                ctypes.sizeof(border_colorref),
            )
    except Exception:
        pass


def ensure_bar_visible(tk_win, is_dark: bool) -> None:
    try:
        tk_win.deiconify()
        tk_win.update_idletasks()
        hwnd = user32.GetParent(tk_win.winfo_id()) or tk_win.winfo_id()
        user32.ShowWindow(hwnd, 5)
        apply_window_chrome(tk_win, is_dark=is_dark, rounded_floating=True)
        tk_win.attributes("-topmost", True)
        tk_win.lift()
    except Exception:
        pass


def focus_own_entry(tk_win, entry_widget) -> None:
    try:
        hwnd = user32.GetParent(tk_win.winfo_id()) or tk_win.winfo_id()
        user32.SetForegroundWindow(hwnd)
        tk_win.focus_force()
        entry_widget.focus_set()
    except Exception:
        pass


def play_wav_bytes(wav_bytes: bytes) -> None:
    winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)


def setup_system_tray(app, create_icon_fn):
    menu = pystray.Menu(
        pystray.MenuItem("显示/隐藏 任务栏语音输入条", app.toggle_bar_visibility, default=True),
        pystray.MenuItem("☀️/🌙 切换 浅色/深色 主题", lambda icon, item: app.after(0, app.toggle_light_dark)),
        pystray.MenuItem("🎮 遥控器全按键配置", lambda icon, item: app.after(0, app.open_key_binder_window)),
        pystray.MenuItem("📍 重置到任务栏正上方", lambda icon, item: app.after(0, app.dock_above_taskbar)),
        pystray.MenuItem("⚙️ 语音与偏好设置", lambda icon, item: app.after(0, app.toggle_settings_popup)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("彻底退出", app.quit_app),
    )
    tray_icon = pystray.Icon(
        "g9n9n_taskbar_voice",
        create_icon_fn(False, False),
        "G9N9N 任务栏语音助手",
        menu,
    )
    threading.Thread(target=tray_icon.run, daemon=True, name="TrayThread").start()
    return tray_icon


def refresh_system_tray(tray_obj, recording: bool, connected: bool, create_icon_fn) -> None:
    if tray_obj is not None:
        try:
            tray_obj.icon = create_icon_fn(recording, connected)
        except Exception:
            pass


def stop_system_tray(tray_obj) -> None:
    if tray_obj is not None:
        try:
            tray_obj.stop()
        except Exception:
            pass


# ---------------- 目标窗口追踪、键鼠模拟与文本注入 ----------------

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
        title = get_window_title(hwnd)
        if not title or cls in (
            "Shell_TrayWnd",
            "Shell_SecondaryTrayWnd",
            "Progman",
            "WorkerW",
            "NotifyIconOverflowWindow",
        ):
            return False
    return True


def get_foreground_target(own_pid: int) -> tuple[int, str]:
    fg = user32.GetForegroundWindow()
    if is_valid_external_target(fg, own_pid):
        return fg, get_window_title(fg)
    return 0, ""


def activate_window(hwnd: int) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.GetForegroundWindow() == hwnd:
        return True
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.keybd_event(0, 0, KEYEVENTF_KEYUP, 0)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    for _ in range(10):
        if user32.GetForegroundWindow() == hwnd:
            time.sleep(0.03)
            return True
        time.sleep(0.015)
    return user32.GetForegroundWindow() == hwnd


def ensure_external_focus(target_id: int, own_pid: int) -> None:
    cur_fg = user32.GetForegroundWindow()
    if target_id and not is_valid_external_target(cur_fg, own_pid):
        activate_window(target_id)
        time.sleep(0.03)


def _vk_event(vk: int, up: bool = False) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = KEYBDINPUT(
        wVk=vk,
        wScan=0,
        dwFlags=KEYEVENTF_KEYUP if up else 0,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def _unicode_event(code_unit: int, up: bool = False) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = KEYBDINPUT(
        wVk=0,
        wScan=code_unit,
        dwFlags=KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0),
        time=0,
        dwExtraInfo=0,
    )
    return inp


def _send_inputs(*items: INPUT) -> bool:
    if not items:
        return True
    arr = (INPUT * len(items))(*items)
    return user32.SendInput(len(items), arr, ctypes.sizeof(INPUT)) == len(items)


def tap_vk(vk: int) -> None:
    _send_inputs(_vk_event(vk, False), _vk_event(vk, True))


def tap_combo(*vks: int) -> None:
    downs = [_vk_event(k, False) for k in vks]
    ups = [_vk_event(k, True) for k in reversed(vks)]
    _send_inputs(*(downs + ups))


def send_unicode_text(text: str) -> bool:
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
            inputs[idx] = _unicode_event(cu, up=False)
            inputs[idx + 1] = _unicode_event(cu, up=True)
            idx += 2
        if user32.SendInput(len(inputs), inputs, ctypes.sizeof(INPUT)) == 0:
            return False
        if start + batch_size < len(code_units):
            time.sleep(0.01)
    return True


def send_paste_shortcut() -> bool:
    return _send_inputs(
        _vk_event(VK_CONTROL, False),
        _vk_event(VK_V, False),
        _vk_event(VK_V, True),
        _vk_event(VK_CONTROL, True),
    )


def send_enter_key() -> bool:
    return _send_inputs(_vk_event(VK_RETURN, False), _vk_event(VK_RETURN, True))


def send_backspaces(count: int, target_id: int = 0, own_pid: int = 0) -> None:
    if count <= 0:
        return
    ensure_external_focus(target_id, own_pid)
    batch = 32
    rem = count
    while rem > 0:
        n = min(batch, rem)
        evs: list[INPUT] = []
        for _ in range(n):
            evs.append(_vk_event(VK_BACK, False))
            evs.append(_vk_event(VK_BACK, True))
        _send_inputs(*evs)
        rem -= n
        if rem > 0:
            time.sleep(0.01)


def send_mouse_wheel(lines: int) -> None:
    delta = int(lines) * 120
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi = MOUSEINPUT(
        dx=0,
        dy=0,
        mouseData=ctypes.c_ulong(delta & 0xFFFFFFFF).value,
        dwFlags=MOUSEEVENTF_WHEEL,
        time=0,
        dwExtraInfo=0,
    )
    _send_inputs(inp)


def perform_key_action(action_name: str, target_id: int = 0, own_pid: int = 0) -> None:
    if action_name == "undo":
        ensure_external_focus(target_id, own_pid)
        tap_combo(VK_CONTROL, VK_Z)
    elif action_name == "tab_next":
        tap_combo(VK_CONTROL, VK_TAB)
    elif action_name == "tab_prev":
        tap_combo(VK_CONTROL, VK_SHIFT, VK_TAB)
    elif action_name == "task_view":
        tap_combo(VK_LWIN, VK_TAB)
    elif action_name == "arrow_left":
        tap_vk(VK_LEFT)
    elif action_name == "arrow_right":
        tap_vk(VK_RIGHT)
    elif action_name == "arrow_up":
        tap_vk(VK_UP)
    elif action_name == "arrow_down":
        tap_vk(VK_DOWN)
    elif action_name == "vol_mute":
        tap_vk(VK_VOLUME_MUTE)
    elif action_name == "vol_up":
        tap_vk(VK_VOLUME_UP)
    elif action_name == "vol_down":
        tap_vk(VK_VOLUME_DOWN)


# ---------------- 窗口切换器与应用唤起 ----------------

def _get_process_exe_name(pid: int) -> str:
    if not pid:
        return ""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        sz = wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h)
    return ""


def focus_or_launch_app(
    exe_keywords: tuple[str, ...],
    title_keywords: tuple[str, ...],
    fallback_launch: str = "",
    own_pid: int = 0,
) -> Optional[str]:
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    matches: list[tuple[int, str]] = []

    def _cb(hwnd, _lp):
        if not is_valid_external_target(hwnd, own_pid):
            return True
        title = get_window_title(hwnd)
        if not title:
            return True
        pid = get_window_pid(hwnd)
        exe = _get_process_exe_name(pid)
        t_low = title.lower()
        if any(k in exe for k in exe_keywords) or any(k in t_low for k in title_keywords):
            matches.append((hwnd, title))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)

    if matches:
        cur_fg = user32.GetForegroundWindow()
        target_hwnd, target_title = matches[0]
        if len(matches) > 1 and matches[0][0] == cur_fg:
            target_hwnd, target_title = matches[1]
        activate_window(target_hwnd)
        return target_title

    if fallback_launch:
        try:
            os.startfile(fallback_launch)  # noqa: S606
            return fallback_launch
        except Exception:
            try:
                subprocess.Popen(fallback_launch, shell=True)  # noqa: S602
                return fallback_launch
            except Exception:
                pass
    return None


class PlatformWindowSwitcher:
    """Windows 单手 Alt+Tab 选窗控制器。"""

    def __init__(self, on_settled: Optional[Callable[[], None]] = None) -> None:
        self.on_settled = on_settled
        self._lock = threading.Lock()
        self._alt_held: bool = False
        self._release_deadline: float = 0.0
        self._timer_thread: Optional[threading.Thread] = None

    @property
    def is_active(self) -> bool:
        return self._alt_held

    def step(self, backward: bool = False) -> None:
        with self._lock:
            if not self._alt_held:
                self._alt_held = True
                _send_inputs(_vk_event(VK_MENU, False))
                time.sleep(0.015)

            if backward:
                _send_inputs(
                    _vk_event(VK_SHIFT, False),
                    _vk_event(VK_TAB, False),
                    _vk_event(VK_TAB, True),
                    _vk_event(VK_SHIFT, True),
                )
            else:
                _send_inputs(_vk_event(VK_TAB, False), _vk_event(VK_TAB, True))

            self._release_deadline = time.monotonic() + 1.35
            if self._timer_thread is None or not self._timer_thread.is_alive():
                self._timer_thread = threading.Thread(
                    target=self._auto_release_worker, daemon=True, name="AltTabRelease"
                )
                self._timer_thread.start()

    def confirm_now(self) -> bool:
        with self._lock:
            if not self._alt_held:
                return False
            self._alt_held = False
            _send_inputs(_vk_event(VK_MENU, True))
        if self.on_settled:
            self.on_settled()
        return True

    def cancel_or_release(self) -> None:
        with self._lock:
            if self._alt_held:
                self._alt_held = False
                _send_inputs(_vk_event(VK_MENU, True))

    def _auto_release_worker(self) -> None:
        while True:
            time.sleep(0.08)
            with self._lock:
                if not self._alt_held:
                    return
                if time.monotonic() >= self._release_deadline:
                    self._alt_held = False
                    _send_inputs(_vk_event(VK_MENU, True))
                    break
        if self.on_settled:
            self.on_settled()


# ---------------- 全局快捷键 ----------------

HOTKEY_PRESETS: dict[str, tuple[int, int]] = {
    "F8": (MOD_NOREPEAT, 0x77),
    "F9": (MOD_NOREPEAT, 0x78),
    "F10": (MOD_NOREPEAT, 0x79),
    "Ctrl+Shift+Space": (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x20),
    "Alt+Space": (MOD_ALT | MOD_NOREPEAT, 0x20),
    "禁用": (0, 0),
}


class PlatformGlobalHotkey:
    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self.on_trigger = on_trigger
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None

    def set_hotkey(self, spec: str) -> bool:
        self.stop()
        mod, vk = HOTKEY_PRESETS.get(spec, (0, 0))
        if vk == 0:
            return True

        ready_ev = threading.Event()
        result_box = [False]

        def _worker():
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


# ---------------- WinRT 蓝牙 ATVV 底层传输 ----------------

def _format_bt_address(address: int) -> str:
    hex_str = f"{address:012X}"
    return ":".join(hex_str[i : i + 2] for i in range(0, 12, 2))


def _read_ibuffer(buf) -> bytes:
    reader = DataReader.from_buffer(buf)
    length = reader.unconsumed_buffer_length
    if length == 0:
        return b""
    raw = bytearray(length)
    reader.read_bytes(raw)
    return bytes(raw)


def _make_ibuffer(data: bytes):
    writer = DataWriter()
    writer.write_bytes(data)
    return writer.detach_buffer()


async def discover_platform_atvv_remotes(cached_id: str = "") -> list[dict]:
    selector = BluetoothLEDevice.get_device_selector_from_pairing_state(True)
    infos = await DeviceInformation.find_all_async_aqs_filter(selector)
    candidates: dict[int, dict] = {}

    for info in infos:
        try:
            dev = await BluetoothLEDevice.from_id_async(info.id)
            if dev is None:
                continue
            addr = dev.bluetooth_address
            if addr == 0:
                continue
            name = (info.name or dev.name or "").strip()
            connected = dev.connection_status == BluetoothConnectionStatus.CONNECTED

            is_match = any(
                kw in name.lower()
                for kw in ("chromecast", "g9n9n", "google tv", "remote", "atv")
            )
            if not is_match:
                res = await dev.get_gatt_services_for_uuid_with_cache_mode_async(
                    ATVV_SERVICE_UUID, BluetoothCacheMode.CACHED
                )
                if res.status == GattCommunicationStatus.SUCCESS and len(res.services) > 0:
                    is_match = True

            if is_match:
                prev = candidates.get(addr)
                if prev is None or (connected and not prev["is_connected"]):
                    candidates[addr] = {
                        "name": name or "ATVV Voice Remote",
                        "address": addr,
                        "formatted_address": _format_bt_address(addr),
                        "is_connected": connected,
                    }
        except Exception:
            continue

    result = list(candidates.values())
    result.sort(key=lambda d: (not d["is_connected"], d["name"]))
    return result


class PlatformBleSession:
    """Windows WinRT GATT 会话封装。"""

    def __init__(self, on_log: Callable[[str], None]) -> None:
        self.on_log = on_log
        self._device: Optional[BluetoothLEDevice] = None
        self._service = None
        self._session = None
        self._tx_char = None
        self._tokens: list[tuple[object, int]] = []

    def is_alive(self) -> bool:
        if self._device is None:
            return False
        try:
            return self._device.connection_status == BluetoothConnectionStatus.CONNECTED
        except Exception:
            return False

    async def connect(
        self,
        address: int | str,
        on_ctl: Callable[[bytes], None],
        on_audio: Callable[[bytes], None],
    ) -> bool:
        await self.close()
        addr_int = int(address) if isinstance(address, int) else int(str(address), 0)
        dev = await BluetoothLEDevice.from_bluetooth_address_async(addr_int)
        if dev is None:
            return False

        res = await dev.get_gatt_services_for_uuid_with_cache_mode_async(
            ATVV_SERVICE_UUID, BluetoothCacheMode.CACHED
        )
        if res.status != GattCommunicationStatus.SUCCESS or len(res.services) == 0:
            res = await dev.get_gatt_services_for_uuid_with_cache_mode_async(
                ATVV_SERVICE_UUID, BluetoothCacheMode.UNCACHED
            )
        if res.status != GattCommunicationStatus.SUCCESS or len(res.services) == 0:
            return False

        svc = res.services[0]
        session = svc.session
        try:
            if session.can_maintain_connection:
                session.maintain_connection = True
        except Exception:
            pass

        cres = await svc.get_characteristics_async()
        if cres.status != GattCommunicationStatus.SUCCESS:
            return False

        chars = {c.uuid: c for c in cres.characteristics}
        tx = chars.get(ATVV_TX_UUID)
        audio = chars.get(ATVV_AUDIO_UUID)
        ctl = chars.get(ATVV_CONTROL_UUID)
        if not (tx and audio and ctl):
            return False

        loop = asyncio.get_running_loop()

        def _ctl_cb(sender, args):
            try:
                data = _read_ibuffer(args.characteristic_value)
                if data:
                    loop.call_soon_threadsafe(on_ctl, data)
            except Exception:
                pass

        def _audio_cb(sender, args):
            try:
                data = _read_ibuffer(args.characteristic_value)
                if data:
                    loop.call_soon_threadsafe(on_audio, data)
            except Exception:
                pass

        tok_ctl = ctl.add_value_changed(_ctl_cb)
        tok_aud = audio.add_value_changed(_audio_cb)
        self._tokens = [(ctl, tok_ctl), (audio, tok_aud)]

        s1 = await ctl.write_client_characteristic_configuration_descriptor_async(
            GattClientCharacteristicConfigurationDescriptorValue.NOTIFY
        )
        s2 = await audio.write_client_characteristic_configuration_descriptor_async(
            GattClientCharacteristicConfigurationDescriptorValue.NOTIFY
        )
        if s1 != GattCommunicationStatus.SUCCESS or s2 != GattCommunicationStatus.SUCCESS:
            await self.close()
            return False

        self._device = dev
        self._service = svc
        self._session = session
        self._tx_char = tx
        return True

    async def write_tx(self, payload: bytes) -> bool:
        if self._tx_char is None:
            return False
        try:
            res = await self._tx_char.write_value_with_result_async(_make_ibuffer(payload))
            return res.status == GattCommunicationStatus.SUCCESS
        except Exception as exc:
            self.on_log(f"ATVV 写入失败: {exc}")
            return False

    async def close(self) -> None:
        for ch, tok in self._tokens:
            try:
                ch.remove_value_changed(tok)
            except Exception:
                pass
        self._tokens.clear()

        if self._session is not None:
            try:
                if self._session.can_maintain_connection:
                    self._session.maintain_connection = False
            except Exception:
                pass
            try:
                self._session.close()
            except Exception:
                pass

        for obj in (self._service, self._device):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass

        self._tx_char = None
        self._session = None
        self._service = None
        self._device = None


def create_platform_button_listener(
    on_button_pressed: Callable[[str], None],
    on_status_change: Callable[[str, str], None],
    on_learned_key: Callable[[str, str], None],
    on_raw_key_detected: Callable[[str, str, bool], None],
    on_log: Callable[[str], None],
    custom_key_sigs: Optional[dict[str, str]] = None,
):
    return BthPortEtwButtonListener(
        on_button_pressed=on_button_pressed,
        on_status_change=on_status_change,
        on_learned_key=on_learned_key,
        on_raw_key_detected=on_raw_key_detected,
        on_log=on_log,
        custom_key_sigs=custom_key_sigs,
    )
