"""
macOS 原生平台实现层 (platform_mac.py)
包含：
- CoreBluetooth + Bleak 已连接 HID 外设检出与 ATVV v1.0 语音流订阅
- IOKit IOHIDManager 原生 G9N9N 全按键实时捕获（支持 Consumer 0x0C / 原始报告 / 自定义绑键）
- Quartz CGEvent Unicode 光标直输、Cmd+V 粘贴、平滑滚轮与 Cmd+Tab / NSWorkspace 选窗器
- AppKit NSWorkspace 目标应用焦点追踪、AI 客户端置顶唤起、菜单栏 NSStatusItem 托盘与隐私权限引导
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import io
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
from typing import Callable, Optional

import AppKit
from bleak import BleakClient, BleakScanner
import CoreBluetooth
import Foundation
import objc
import Quartz

from app_paths import get_data_dir
from g9n9n_protocol import (
    ATVV_AUDIO_UUID,
    ATVV_CONTROL_UUID,
    ATVV_SERVICE_UUID,
    ATVV_TX_UUID,
    GOOGLE_VENDOR_ID,
    ROLE_DISPLAY_NAMES,
    decode_g9n9n_payload_role,
    decode_hid_usage_role,
)

PERMISSION_PROMPT_BANNER = "🔐 点此在「系统设置→隐私」中开启【辅助功能】与【输入监控】"
MODE_NOTE_DEFAULT = (
    "💡 macOS 提示：首次使用请在「系统设置 → 隐私与安全性」中勾选【蓝牙】【辅助功能】【输入监控】，"
    "即可完整使用遥控器语音上屏与全部实体键！"
)
FILE_DIALOG_TYPES = [("macOS 应用程序", "*.app"), ("所有文件", "*.*")]
BROWSE_BTN_TEXT = "📂 浏览选择 .app"
DOCK_RESET_TEXT = "📍 重置输入栏到 Dock 正上方"
PASTE_LABEL = "剪贴板 Cmd+V 模拟粘贴 (强兼容)"
UNDO_SHORTCUT_LABEL = "系统撤销 (Cmd+Z)"
MONO_FONT = "Menlo"

# macOS Virtual Keycodes (Carbon Events.h)
KVK_ANSI_Z = 0x06
KVK_ANSI_V = 0x09
KVK_RETURN = 0x24
KVK_TAB = 0x30
KVK_SPACE = 0x31
KVK_DELETE = 0x33       # Backspace
KVK_ESCAPE = 0x35
KVK_COMMAND = 0x37
KVK_SHIFT = 0x38
KVK_OPTION = 0x3A
KVK_CONTROL = 0x3B
KVK_F8 = 0x64
KVK_F9 = 0x65
KVK_F10 = 0x6D
KVK_LEFT = 0x7B
KVK_RIGHT = 0x7C
KVK_DOWN = 0x7D
KVK_UP = 0x7E

# NX Media Key Subtypes
NX_KEYTYPE_SOUND_UP = 0
NX_KEYTYPE_SOUND_DOWN = 1
NX_KEYTYPE_MUTE = 7
NSSYSTEM_DEFINED = 14

# ---------------- CoreFoundation & IOKit C 绑定 (64-bit 安全签名) ----------------

_iokit = ctypes.cdll.LoadLibrary(
    ctypes.util.find_library("IOKit") or "/System/Library/Frameworks/IOKit.framework/IOKit"
)
_cf = ctypes.cdll.LoadLibrary(
    ctypes.util.find_library("CoreFoundation")
    or "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
)
_appservices = ctypes.cdll.LoadLibrary(
    ctypes.util.find_library("ApplicationServices")
    or "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
)

KCF_STRING_ENCODING_UTF8 = 0x08000100
KCF_NUMBER_SINT64_TYPE = 4
KIOHID_REQUEST_TYPE_LISTEN_EVENT = 1
KIOHID_ACCESS_TYPE_GRANTED = 0
KIOHID_ACCESS_TYPE_DENIED = 1

_cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
_cf.CFStringCreateWithCString.restype = ctypes.c_void_p

_cf.CFStringGetCString.argtypes = [
    ctypes.c_void_p,
    ctypes.c_char_p,
    ctypes.c_long,
    ctypes.c_uint32,
]
_cf.CFStringGetCString.restype = ctypes.c_bool

_cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
_cf.CFNumberGetValue.restype = ctypes.c_bool

_cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
_cf.CFGetTypeID.restype = ctypes.c_ulong
_cf.CFStringGetTypeID.argtypes = []
_cf.CFStringGetTypeID.restype = ctypes.c_ulong
_cf.CFNumberGetTypeID.argtypes = []
_cf.CFNumberGetTypeID.restype = ctypes.c_ulong

_cf.CFRelease.argtypes = [ctypes.c_void_p]
_cf.CFRelease.restype = None

_cf.CFRunLoopGetCurrent.argtypes = []
_cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p

_cf.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
_cf.CFRunLoopRunInMode.restype = ctypes.c_int32

_kCFRunLoopDefaultMode = ctypes.c_void_p.in_dll(_cf, "kCFRunLoopDefaultMode")

_appservices.AXIsProcessTrusted.argtypes = []
_appservices.AXIsProcessTrusted.restype = ctypes.c_bool

_has_iohid_access_api = hasattr(_iokit, "IOHIDCheckAccess")
if _has_iohid_access_api:
    _iokit.IOHIDCheckAccess.argtypes = [ctypes.c_uint32]
    _iokit.IOHIDCheckAccess.restype = ctypes.c_uint32
    _iokit.IOHIDRequestAccess.argtypes = [ctypes.c_uint32]
    _iokit.IOHIDRequestAccess.restype = ctypes.c_bool

IOHIDValueCallback = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p
)
IOHIDDeviceCallback = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p
)
IOHIDReportCallback = ctypes.CFUNCTYPE(
    None,
    ctypes.c_void_p,
    ctypes.c_int32,
    ctypes.c_void_p,
    ctypes.c_int32,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_uint8),
    ctypes.c_long,
)

_iokit.IOHIDManagerCreate.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_iokit.IOHIDManagerCreate.restype = ctypes.c_void_p
_iokit.IOHIDManagerSetDeviceMatching.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_iokit.IOHIDManagerSetDeviceMatching.restype = None
_iokit.IOHIDManagerRegisterInputValueCallback.argtypes = [
    ctypes.c_void_p,
    IOHIDValueCallback,
    ctypes.c_void_p,
]
_iokit.IOHIDManagerRegisterInputValueCallback.restype = None
_iokit.IOHIDManagerRegisterDeviceMatchingCallback.argtypes = [
    ctypes.c_void_p,
    IOHIDDeviceCallback,
    ctypes.c_void_p,
]
_iokit.IOHIDManagerRegisterDeviceMatchingCallback.restype = None
_iokit.IOHIDManagerScheduleWithRunLoop.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
]
_iokit.IOHIDManagerScheduleWithRunLoop.restype = None
_iokit.IOHIDManagerOpen.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_iokit.IOHIDManagerOpen.restype = ctypes.c_int32
_iokit.IOHIDManagerClose.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_iokit.IOHIDManagerClose.restype = ctypes.c_int32

_iokit.IOHIDDeviceGetProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_iokit.IOHIDDeviceGetProperty.restype = ctypes.c_void_p
_iokit.IOHIDDeviceRegisterInputReportCallback.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_long,
    IOHIDReportCallback,
    ctypes.c_void_p,
]
_iokit.IOHIDDeviceRegisterInputReportCallback.restype = None

_iokit.IOHIDValueGetElement.argtypes = [ctypes.c_void_p]
_iokit.IOHIDValueGetElement.restype = ctypes.c_void_p
_iokit.IOHIDValueGetIntegerValue.argtypes = [ctypes.c_void_p]
_iokit.IOHIDValueGetIntegerValue.restype = ctypes.c_long
_iokit.IOHIDValueGetLength.argtypes = [ctypes.c_void_p]
_iokit.IOHIDValueGetLength.restype = ctypes.c_long

_iokit.IOHIDElementGetDevice.argtypes = [ctypes.c_void_p]
_iokit.IOHIDElementGetDevice.restype = ctypes.c_void_p
_iokit.IOHIDElementGetUsagePage.argtypes = [ctypes.c_void_p]
_iokit.IOHIDElementGetUsagePage.restype = ctypes.c_uint32
_iokit.IOHIDElementGetUsage.argtypes = [ctypes.c_void_p]
_iokit.IOHIDElementGetUsage.restype = ctypes.c_uint32


def _cfstr(text: str) -> ctypes.c_void_p:
    return _cf.CFStringCreateWithCString(None, text.encode("utf-8"), KCF_STRING_ENCODING_UTF8)


def _hid_device_str_prop(dev_ref: int, prop_name: str) -> str:
    if not dev_ref:
        return ""
    key = _cfstr(prop_name)
    try:
        val = _iokit.IOHIDDeviceGetProperty(dev_ref, key)
        if not val or _cf.CFGetTypeID(val) != _cf.CFStringGetTypeID():
            return ""
        buf = ctypes.create_string_buffer(256)
        if _cf.CFStringGetCString(val, buf, 256, KCF_STRING_ENCODING_UTF8):
            return buf.value.decode("utf-8", errors="ignore").strip()
        return ""
    finally:
        if key:
            _cf.CFRelease(key)


def _hid_device_int_prop(dev_ref: int, prop_name: str) -> int:
    if not dev_ref:
        return 0
    key = _cfstr(prop_name)
    try:
        val = _iokit.IOHIDDeviceGetProperty(dev_ref, key)
        if not val or _cf.CFGetTypeID(val) != _cf.CFNumberGetTypeID():
            return 0
        out = ctypes.c_int64(0)
        if _cf.CFNumberGetValue(val, KCF_NUMBER_SINT64_TYPE, ctypes.byref(out)):
            return int(out.value)
        return 0
    finally:
        if key:
            _cf.CFRelease(key)


# ---------------- 权限与单实例管理 ----------------

def is_accessibility_trusted(prompt: bool = False) -> bool:
    if prompt:
        try:
            from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
            return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
        except Exception:
            pass
    return bool(_appservices.AXIsProcessTrusted())


def is_input_monitoring_granted() -> bool:
    if not _has_iohid_access_api:
        return True
    return _iokit.IOHIDCheckAccess(KIOHID_REQUEST_TYPE_LISTEN_EVENT) == KIOHID_ACCESS_TYPE_GRANTED


def has_input_permission() -> bool:
    return is_accessibility_trusted(prompt=False) and is_input_monitoring_granted()


def request_input_permission(main_script_path: Optional[Path] = None) -> bool:
    """触发 macOS 原生【辅助功能】与【输入监控】授权弹窗并跳转到系统隐私设置页（不退出当前进程）。"""
    ax_ok = is_accessibility_trusted(prompt=True)
    im_ok = is_input_monitoring_granted()
    if not im_ok and _has_iohid_access_api:
        try:
            _iokit.IOHIDRequestAccess(KIOHID_REQUEST_TYPE_LISTEN_EVENT)
        except Exception:
            pass

    if not ax_ok:
        subprocess.Popen(
            [
                "open",
                "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
            ]
        )
    elif not im_ok:
        subprocess.Popen(
            [
                "open",
                "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
            ]
        )
    return False


def close_previous_instances() -> None:
    pid_file = get_data_dir() / "app.pid"
    try:
        if pid_file.exists():
            old_pid = int(pid_file.read_text(encoding="utf-8").strip())
            if old_pid > 0 and old_pid != os.getpid():
                res = subprocess.run(
                    ["ps", "-p", str(old_pid), "-o", "command="],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                cmd_line = (res.stdout or "").lower()
                if "g9n9n" in cmd_line or "app.py" in cmd_line:
                    os.kill(old_pid, signal.SIGTERM)
                    time.sleep(0.25)
    except Exception:
        pass


def init_platform_process() -> None:
    try:
        pid_file = get_data_dir() / "app.pid"
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass


# ---------------- 屏幕工作区、原生窗口外观与菜单栏图标 ----------------

def get_work_area() -> tuple[int, int, int, int]:
    """返回排除顶部菜单栏与底部 Dock 栏后的可用屏幕坐标 (Tkinter 左上角原点坐标系)。"""
    try:
        screen = AppKit.NSScreen.mainScreen()
        if screen is not None:
            full = screen.frame()
            vis = screen.visibleFrame()
            full_h = float(full.size.height)
            left = int(vis.origin.x)
            top = int(full_h - (vis.origin.y + vis.size.height))
            right = int(vis.origin.x + vis.size.width)
            bottom = int(full_h - vis.origin.y)
            return left, top, right, bottom
    except Exception:
        pass
    return 0, 28, 1440, 820


def apply_window_chrome(tk_win, is_dark: bool, rounded_floating: bool = False) -> None:
    """在 macOS 上同步 NSWindow 明暗外观、投影与悬浮层级。"""
    try:
        app = AppKit.NSApplication.sharedApplication()
        appearance_name = (
            AppKit.NSAppearanceNameDarkAqua if is_dark else AppKit.NSAppearanceNameAqua
        )
        appearance = AppKit.NSAppearance.appearanceNamed_(appearance_name)
        win_title = tk_win.title()
        for nswin in app.windows():
            if nswin.title() == win_title or (rounded_floating and nswin.styleMask() == 0):
                if appearance is not None:
                    nswin.setAppearance_(appearance)
                nswin.setHasShadow_(True)
                if rounded_floating:
                    nswin.setLevel_(AppKit.NSFloatingWindowLevel)
                    content_view = nswin.contentView()
                    if content_view is not None:
                        content_view.setWantsLayer_(True)
                        layer = content_view.layer()
                        if layer is not None:
                            layer.setCornerRadius_(12.0)
                            layer.setMasksToBounds_(True)
    except Exception:
        pass


def ensure_bar_visible(tk_win, is_dark: bool) -> None:
    try:
        tk_win.deiconify()
        tk_win.update_idletasks()
        apply_window_chrome(tk_win, is_dark=is_dark, rounded_floating=True)
        tk_win.attributes("-topmost", True)
        tk_win.lift()
    except Exception:
        pass


def focus_own_entry(tk_win, entry_widget) -> None:
    try:
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        tk_win.focus_force()
        entry_widget.focus_set()
    except Exception:
        pass


def play_wav_bytes(wav_bytes: bytes) -> None:
    try:
        wav_path = get_data_dir() / "last_utterance.wav"
        wav_path.write_bytes(wav_bytes)
        subprocess.Popen(
            ["afplay", str(wav_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


class _MacMenuTarget(Foundation.NSObject):
    """桥接 macOS NSMenu 点击事件至 Tkinter 主线程。"""

    def initWithCallbacks_(self, callbacks):
        self = objc.super(_MacMenuTarget, self).init()
        if self is None:
            return None
        self._callbacks = callbacks
        return self

    @objc.typedSelector(b"v@:@")
    def onToggleBar_(self, _sender):
        self._callbacks["toggle_bar"]()

    @objc.typedSelector(b"v@:@")
    def onToggleTheme_(self, _sender):
        self._callbacks["toggle_theme"]()

    @objc.typedSelector(b"v@:@")
    def onOpenKeys_(self, _sender):
        self._callbacks["open_keys"]()

    @objc.typedSelector(b"v@:@")
    def onDockBar_(self, _sender):
        self._callbacks["dock_bar"]()

    @objc.typedSelector(b"v@:@")
    def onOpenSettings_(self, _sender):
        self._callbacks["open_settings"]()

    @objc.typedSelector(b"v@:@")
    def onQuit_(self, _sender):
        self._callbacks["quit"]()


class MacStatusBarTray:
    """基于原生 AppKit NSStatusBar 的菜单栏常驻图标（与 Tkinter 主线程共享 Cocoa RunLoop，零线程冲突）。"""

    def __init__(self, app, create_icon_fn) -> None:
        self.app = app
        self.create_icon_fn = create_icon_fn
        self.status_item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(
            AppKit.NSVariableStatusItemLength
        )
        self._target = _MacMenuTarget.alloc().initWithCallbacks_(
            {
                "toggle_bar": lambda: app.after(0, app.toggle_bar_visibility),
                "toggle_theme": lambda: app.after(0, app.toggle_light_dark),
                "open_keys": lambda: app.after(0, app.open_key_binder_window),
                "dock_bar": lambda: app.after(0, app.dock_above_taskbar),
                "open_settings": lambda: app.after(0, app.toggle_settings_popup),
                "quit": lambda: app.after(0, app.quit_app),
            }
        )
        menu = AppKit.NSMenu.alloc().init()
        items = [
            ("显示/隐藏 语音输入条", "onToggleBar_:"),
            ("☀️/🌙 切换 浅色/深色 主题", "onToggleTheme_:"),
            ("🎮 遥控器全按键配置", "onOpenKeys_:"),
            ("📍 重置到 Dock 正上方", "onDockBar_:"),
            ("⚙️ 语音与偏好设置", "onOpenSettings_:"),
            None,
            ("彻底退出", "onQuit_:"),
        ]
        for entry in items:
            if entry is None:
                menu.addItem_(AppKit.NSMenuItem.separatorItem())
            else:
                title, sel = entry
                mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    title, sel, ""
                )
                mi.setTarget_(self._target)
                menu.addItem_(mi)

        self.status_item.setMenu_(menu)
        self.update_icon(False, False)

    def update_icon(self, recording: bool, connected: bool) -> None:
        try:
            pil_img = self.create_icon_fn(recording, connected).resize((18, 18))
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            raw = buf.getvalue()
            ns_data = Foundation.NSData.dataWithBytes_length_(raw, len(raw))
            ns_img = AppKit.NSImage.alloc().initWithData_(ns_data)
            if ns_img is not None:
                ns_img.setSize_(Foundation.NSMakeSize(18, 18))
                self.status_item.button().setImage_(ns_img)
                return
        except Exception:
            pass
        btn = self.status_item.button()
        if btn is not None:
            btn.setTitle_("🔴" if recording else ("🎙️" if connected else "⚪"))

    def stop(self) -> None:
        try:
            AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(self.status_item)
        except Exception:
            pass


def setup_system_tray(app, create_icon_fn):
    try:
        return MacStatusBarTray(app, create_icon_fn)
    except Exception:
        return None


def refresh_system_tray(tray_obj, recording: bool, connected: bool, create_icon_fn) -> None:
    if tray_obj is not None:
        tray_obj.update_icon(recording, connected)


def stop_system_tray(tray_obj) -> None:
    if tray_obj is not None:
        tray_obj.stop()


# ---------------- 目标应用焦点追踪、Quartz CGEvent 注入与窗口切换 ----------------

def _get_window_title_for_pid(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        opts = (
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements
        )
        win_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
        for w in win_list:
            if int(w.get("kCGWindowOwnerPID", 0)) == pid and int(w.get("kCGWindowLayer", 0)) == 0:
                win_name = str(w.get("kCGWindowName") or "").strip()
                owner_name = str(w.get("kCGWindowOwnerName") or "").strip()
                if win_name and owner_name and owner_name.lower() not in win_name.lower():
                    return f"{owner_name} - {win_name}"
                if win_name:
                    return win_name
                if owner_name:
                    return owner_name
    except Exception:
        pass
    return ""


def is_valid_external_target(target_pid: int, own_pid: int) -> bool:
    if target_pid <= 0 or target_pid == own_pid:
        return False
    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(target_pid)
    if app is None or app.isTerminated():
        return False
    bid = str(app.bundleIdentifier() or "")
    if bid in ("com.apple.dock", "com.apple.WindowManager", "com.apple.controlcenter"):
        return False
    return True


def get_foreground_target(own_pid: int) -> tuple[int, str]:
    try:
        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is None:
            return 0, ""
        pid = int(front.processIdentifier())
        if not is_valid_external_target(pid, own_pid):
            return 0, ""
        title = _get_window_title_for_pid(pid) or str(front.localizedName() or "")
        return pid, title
    except Exception:
        return 0, ""


def activate_window(target_pid: int) -> bool:
    if target_pid <= 0:
        return False
    try:
        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is not None and int(front.processIdentifier()) == target_pid:
            return True
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(target_pid)
        if app is None:
            return False
        ok = bool(
            app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        )
        time.sleep(0.035)
        return ok
    except Exception:
        return False


def ensure_external_focus(target_id: int, own_pid: int) -> None:
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    cur_pid = int(front.processIdentifier()) if front is not None else 0
    if target_id and not is_valid_external_target(cur_pid, own_pid):
        activate_window(target_id)


def _post_key(keycode: int, down: bool, flags: int = 0) -> None:
    ev = Quartz.CGEventCreateKeyboardEvent(None, keycode, down)
    if flags:
        Quartz.CGEventSetFlags(ev, flags)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def tap_mac_key(keycode: int, flags: int = 0) -> None:
    _post_key(keycode, True, flags)
    _post_key(keycode, False, flags)


def _post_media_key(nx_key: int) -> None:
    for is_down in (True, False):
        flags = 0xA00 if is_down else 0xB00
        data1 = (nx_key << 16) | flags
        ns_ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            NSSYSTEM_DEFINED,
            Foundation.NSPoint(0, 0),
            flags,
            0,
            0,
            None,
            8,
            data1,
            -1,
        )
        if ns_ev is not None and ns_ev.CGEvent() is not None:
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ns_ev.CGEvent())


def send_unicode_text(text: str) -> bool:
    """使用 Quartz CGEventKeyboardSetUnicodeString 将任意中英文字符串直接打进当前光标处。"""
    if not text:
        return True
    try:
        chunk_size = 20
        for i in range(0, len(text), chunk_size):
            chunk = text[i : i + chunk_size]
            utf16_units = len(chunk.encode("utf-16-le")) // 2
            ev_down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
            Quartz.CGEventKeyboardSetUnicodeString(ev_down, utf16_units, chunk)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)

            ev_up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
            Quartz.CGEventKeyboardSetUnicodeString(ev_up, utf16_units, chunk)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)
            if i + chunk_size < len(text):
                time.sleep(0.01)
        return True
    except Exception:
        return False


def send_paste_shortcut() -> bool:
    try:
        tap_mac_key(KVK_ANSI_V, Quartz.kCGEventFlagMaskCommand)
        return True
    except Exception:
        return False


def send_enter_key() -> bool:
    try:
        tap_mac_key(KVK_RETURN)
        return True
    except Exception:
        return False


def send_backspaces(count: int, target_id: int = 0, own_pid: int = 0) -> None:
    if count <= 0:
        return
    ensure_external_focus(target_id, own_pid)
    for idx in range(count):
        tap_mac_key(KVK_DELETE)
        if (idx + 1) % 24 == 0:
            time.sleep(0.01)


def send_mouse_wheel(lines: int) -> None:
    try:
        ev = Quartz.CGEventCreateScrollWheelEvent(
            None, Quartz.kCGScrollEventUnitLine, 1, int(lines)
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    except Exception:
        pass


def perform_key_action(action_name: str, target_id: int = 0, own_pid: int = 0) -> None:
    if action_name == "undo":
        ensure_external_focus(target_id, own_pid)
        tap_mac_key(KVK_ANSI_Z, Quartz.kCGEventFlagMaskCommand)
    elif action_name == "tab_next":
        tap_mac_key(KVK_TAB, Quartz.kCGEventFlagMaskControl)
    elif action_name == "tab_prev":
        tap_mac_key(
            KVK_TAB,
            Quartz.kCGEventFlagMaskControl | Quartz.kCGEventFlagMaskShift,
        )
    elif action_name == "task_view":
        subprocess.Popen(["open", "-a", "Mission Control"])
    elif action_name == "arrow_left":
        tap_mac_key(KVK_LEFT)
    elif action_name == "arrow_right":
        tap_mac_key(KVK_RIGHT)
    elif action_name == "arrow_up":
        tap_mac_key(KVK_UP)
    elif action_name == "arrow_down":
        tap_mac_key(KVK_DOWN)
    elif action_name == "vol_mute":
        _post_media_key(NX_KEYTYPE_MUTE)
    elif action_name == "vol_up":
        _post_media_key(NX_KEYTYPE_SOUND_UP)
    elif action_name == "vol_down":
        _post_media_key(NX_KEYTYPE_SOUND_DOWN)


def focus_or_launch_app(
    exe_keywords: tuple[str, ...],
    title_keywords: tuple[str, ...],
    fallback_launch: str = "",
    own_pid: int = 0,
) -> Optional[str]:
    """在 macOS 中匹配正在运行的前台 GUI 应用（支持 Safari / Arc / 微信 / AI 客户端），未运行时自动打开 .app 或网址。"""
    ws = AppKit.NSWorkspace.sharedWorkspace()
    front = ws.frontmostApplication()
    front_pid = int(front.processIdentifier()) if front is not None else 0

    extra_mac_kws = list(exe_keywords)
    if "msedge" in exe_keywords or "chrome" in exe_keywords:
        extra_mac_kws.extend(["safari", "google chrome", "arc", "edge", "firefox", "brave"])

    matches: list[tuple[object, str, int]] = []
    for app in ws.runningApplications():
        try:
            pid = int(app.processIdentifier())
            if pid == own_pid or app.isTerminated():
                continue
            if int(app.activationPolicy()) != AppKit.NSApplicationActivationPolicyRegular:
                continue
            loc_name = str(app.localizedName() or "")
            bid = str(app.bundleIdentifier() or "")
            win_title = _get_window_title_for_pid(pid)
            haystack = f"{loc_name} {bid} {win_title}".lower()
            if any(k.lower() in haystack for k in extra_mac_kws) or any(
                k.lower() in haystack for k in title_keywords
            ):
                matches.append((app, win_title or loc_name, pid))
        except Exception:
            continue

    if matches:
        target_app, label, _pid = matches[0]
        if len(matches) > 1 and matches[0][2] == front_pid:
            target_app, label, _pid = matches[1]
        target_app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        return label

    # 若未运行，尝试在 /Applications 与 ~/Applications 中查找对应 .app
    app_dirs = [Path("/Applications"), Path.home() / "Applications"]
    for kw in extra_mac_kws + list(title_keywords):
        if not kw:
            continue
        for base in app_dirs:
            if not base.exists():
                continue
            for item in base.glob("*.app"):
                if kw.lower() in item.stem.lower():
                    subprocess.Popen(["open", str(item)])
                    return item.stem

    if fallback_launch:
        target = fallback_launch.strip()
        if target.startswith(("http://", "https://")) or target.endswith(".app") or os.path.exists(target):
            subprocess.Popen(["open", target])
            return target
        subprocess.Popen(["open", "-a", target])
        return target
    return None


class PlatformWindowSwitcher:
    """
    macOS 智能单手切换应用控制器：
    优先发送 Cmd+Tab 呼出 macOS 原生应用切换器面板（松手或按 OK 确认）；
    若未授予辅助功能导致按键未生效，则直接通过 NSWorkspace 轮换活跃桌面应用。
    """

    def __init__(self, on_settled: Optional[Callable[[], None]] = None) -> None:
        self.on_settled = on_settled
        self._lock = threading.Lock()
        self._cmd_held: bool = False
        self._release_deadline: float = 0.0
        self._timer_thread: Optional[threading.Thread] = None

    @property
    def is_active(self) -> bool:
        return self._cmd_held

    def step(self, backward: bool = False) -> None:
        if not is_accessibility_trusted(prompt=False):
            self._cycle_workspace_apps(backward=backward)
            return

        with self._lock:
            if not self._cmd_held:
                self._cmd_held = True
                _post_key(KVK_COMMAND, True, Quartz.kCGEventFlagMaskCommand)
                time.sleep(0.015)

            flags = Quartz.kCGEventFlagMaskCommand | (
                Quartz.kCGEventFlagMaskShift if backward else 0
            )
            tap_mac_key(KVK_TAB, flags)

            self._release_deadline = time.monotonic() + 1.35
            if self._timer_thread is None or not self._timer_thread.is_alive():
                self._timer_thread = threading.Thread(
                    target=self._auto_release_worker, daemon=True, name="CmdTabRelease"
                )
                self._timer_thread.start()

    def _cycle_workspace_apps(self, backward: bool = False) -> None:
        ws = AppKit.NSWorkspace.sharedWorkspace()
        own_pid = os.getpid()
        apps = [
            a
            for a in ws.runningApplications()
            if int(a.activationPolicy()) == AppKit.NSApplicationActivationPolicyRegular
            and int(a.processIdentifier()) != own_pid
            and not a.isTerminated()
        ]
        if not apps:
            return
        front = ws.frontmostApplication()
        front_pid = int(front.processIdentifier()) if front is not None else -1
        idx = next(
            (i for i, a in enumerate(apps) if int(a.processIdentifier()) == front_pid),
            0,
        )
        nxt = apps[(idx - 1) % len(apps)] if backward else apps[(idx + 1) % len(apps)]
        nxt.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        if self.on_settled:
            self.on_settled()

    def confirm_now(self) -> bool:
        with self._lock:
            if not self._cmd_held:
                return False
            self._cmd_held = False
            _post_key(KVK_COMMAND, False, 0)
        if self.on_settled:
            self.on_settled()
        return True

    def cancel_or_release(self) -> None:
        with self._lock:
            if self._cmd_held:
                self._cmd_held = False
                _post_key(KVK_COMMAND, False, 0)

    def _auto_release_worker(self) -> None:
        while True:
            time.sleep(0.08)
            with self._lock:
                if not self._cmd_held:
                    return
                if time.monotonic() >= self._release_deadline:
                    self._cmd_held = False
                    _post_key(KVK_COMMAND, False, 0)
                    break
        if self.on_settled:
            self.on_settled()


# ---------------- macOS 全局快捷键 (NSEvent Global Monitor) ----------------

HOTKEY_PRESETS: dict[str, tuple[int, int]] = {
    "F8": (0, KVK_F8),
    "F9": (0, KVK_F9),
    "F10": (0, KVK_F10),
    "Ctrl+Shift+Space": (
        int(AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagShift),
        KVK_SPACE,
    ),
    "Alt+Space": (int(AppKit.NSEventModifierFlagOption), KVK_SPACE),
    "禁用": (0, -1),
}


class PlatformGlobalHotkey:
    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self.on_trigger = on_trigger
        self._monitor = None

    def set_hotkey(self, spec: str) -> bool:
        self.stop()
        req_mods, req_kc = HOTKEY_PRESETS.get(spec, (0, -1))
        if req_kc < 0:
            return True

        mask_flags = int(
            AppKit.NSEventModifierFlagControl
            | AppKit.NSEventModifierFlagShift
            | AppKit.NSEventModifierFlagOption
            | AppKit.NSEventModifierFlagCommand
        )

        def _handler(ns_event):
            try:
                if int(ns_event.keyCode()) != req_kc:
                    return
                mods = int(ns_event.modifierFlags()) & mask_flags
                if mods == req_mods:
                    self.on_trigger()
            except Exception:
                pass

        try:
            self._monitor = AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                AppKit.NSEventMaskKeyDown, _handler
            )
            return self._monitor is not None
        except Exception:
            return False

    def stop(self) -> None:
        if self._monitor is not None:
            try:
                AppKit.NSEvent.removeMonitor_(self._monitor)
            except Exception:
                pass
            self._monitor = None


# ---------------- CoreBluetooth + Bleak 语音流底层传输 ----------------

async def discover_platform_atvv_remotes(cached_id: str = "") -> list[dict]:
    """
    在 macOS 上同时通过：
    1) CoreBluetooth `retrieveConnectedPeripheralsWithServices:` 检出已连接但不广播的系统 BLE HID 遥控器
    2) BleakScanner 短时广播扫描（检出刚唤醒广播中的遥控器）
    """
    candidates: dict[str, dict] = {}

    try:
        async with BleakScanner() as scanner:
            # 1. 直接利用已上电的底层 CBCentralManager 拉取系统已连接外设
            cb_mgr = getattr(getattr(scanner, "_backend", None), "_manager", None)
            central = getattr(cb_mgr, "central_manager", None)
            if central is not None:
                for svc_str in (str(ATVV_SERVICE_UUID), "1812", "180F", "180A"):
                    try:
                        cbuuid = CoreBluetooth.CBUUID.UUIDWithString_(svc_str)
                        arr = Foundation.NSArray.arrayWithObject_(cbuuid)
                        periphs = central.retrieveConnectedPeripheralsWithServices_(arr) or []
                        for p in periphs:
                            uid = str(p.identifier().UUIDString())
                            name = str(p.name() or "").strip()
                            is_atvv_query = svc_str == str(ATVV_SERVICE_UUID)
                            name_match = any(
                                kw in name.lower()
                                for kw in ("chromecast", "g9n9n", "google", "remote", "atv")
                            )
                            if is_atvv_query or name_match or (cached_id and uid == cached_id):
                                candidates[uid] = {
                                    "name": name or "Chromecast Remote",
                                    "address": uid,
                                    "formatted_address": uid[:8] + "…",
                                    "is_connected": True,
                                }
                    except Exception:
                        continue

                if cached_id and cached_id not in candidates:
                    try:
                        ns_uuid = Foundation.NSUUID.alloc().initWithUUIDString_(cached_id)
                        if ns_uuid is not None:
                            known = central.retrievePeripheralsWithIdentifiers_(
                                Foundation.NSArray.arrayWithObject_(ns_uuid)
                            ) or []
                            for p in known:
                                uid = str(p.identifier().UUIDString())
                                name = str(p.name() or "Chromecast Remote").strip()
                                candidates[uid] = {
                                    "name": name,
                                    "address": uid,
                                    "formatted_address": uid[:8] + "…",
                                    "is_connected": int(p.state()) == 2,
                                }
                    except Exception:
                        pass

            # 若未发现已连接的遥控器，短暂监听 1.2s BLE 广播包
            if not candidates:
                await asyncio.sleep(1.2)
                for d in scanner.discovered_devices:
                    name = (d.name or "").strip()
                    uuids = [str(u).lower() for u in (d.metadata.get("uuids") or [])]
                    if str(ATVV_SERVICE_UUID) in uuids or any(
                        kw in name.lower()
                        for kw in ("chromecast", "g9n9n", "google tv", "remote", "atv")
                    ):
                        candidates[d.address] = {
                            "name": name or "Chromecast Remote",
                            "address": d.address,
                            "formatted_address": str(d.address)[:8] + "…",
                            "is_connected": False,
                        }
    except Exception:
        pass

    result = list(candidates.values())
    result.sort(key=lambda d: (not d["is_connected"], d["name"]))
    return result


class PlatformBleSession:
    """macOS CoreBluetooth (via BleakClient) GATT 语音流会话封装。"""

    def __init__(self, on_log: Callable[[str], None]) -> None:
        self.on_log = on_log
        self._client: Optional[BleakClient] = None

    def is_alive(self) -> bool:
        return bool(self._client is not None and self._client.is_connected)

    async def connect(
        self,
        address: int | str,
        on_ctl: Callable[[bytes], None],
        on_audio: Callable[[bytes], None],
    ) -> bool:
        await self.close()
        client = BleakClient(str(address), timeout=8.0)
        try:
            await client.connect()
            if not client.is_connected:
                return False

            svc = client.services.get_service(str(ATVV_SERVICE_UUID))
            if svc is None:
                await client.disconnect()
                return False

            await client.start_notify(
                str(ATVV_CONTROL_UUID),
                lambda _c, data: on_ctl(bytes(data)),
            )
            await client.start_notify(
                str(ATVV_AUDIO_UUID),
                lambda _c, data: on_audio(bytes(data)),
            )
            self._client = client
            return True
        except Exception as exc:
            self.on_log(f"macOS CoreBluetooth 连接提示: {exc}")
            try:
                await client.disconnect()
            except Exception:
                pass
            return False

    async def write_tx(self, payload: bytes) -> bool:
        if self._client is None or not self._client.is_connected:
            return False
        try:
            await self._client.write_gatt_char(str(ATVV_TX_UUID), payload, response=True)
            return True
        except Exception as exc:
            self.on_log(f"ATVV 写入失败: {exc}")
            return False

    async def close(self) -> None:
        if self._client is not None:
            try:
                if self._client.is_connected:
                    await self._client.stop_notify(str(ATVV_CONTROL_UUID))
                    await self._client.stop_notify(str(ATVV_AUDIO_UUID))
                    await self._client.disconnect()
            except Exception:
                pass
            self._client = None


# ---------------- macOS IOHIDManager 遥控器全按键监听器 ----------------

class MacHidButtonListener:
    """
    通过 macOS IOKit IOHIDManager 监听 G9N9N 遥控器的全部 HID 按键（无需 root 权限）：
    - 精准识别 Google VendorID (0x18D1) 或名称包含 Chromecast / G9N9N / Remote 的蓝牙外设，绝不干扰 Mac 自带键盘
    - 双通道覆盖：同时解析 IOHIDValue (Consumer 0x0C / Keyboard 0x07) 与原始 HID Input Report 字节流
    - 完整支持界面【🎯 绑键】自学习与实时按键监测面板
    """

    def __init__(
        self,
        on_button_pressed: Callable[[str], None],
        on_status_change: Optional[Callable[[str, str], None]] = None,
        on_learned_key: Optional[Callable[[str, str], None]] = None,
        on_raw_key_detected: Optional[Callable[[str, str, bool], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        custom_key_sigs: Optional[dict[str, str]] = None,
    ) -> None:
        self.on_button_pressed = on_button_pressed
        self.on_status_change = on_status_change or (lambda st, msg: None)
        self.on_learned_key = on_learned_key or (lambda role, sig: None)
        self.on_raw_key_detected = on_raw_key_detected or (lambda sig, name, trunc: None)
        self.on_log = on_log or (lambda m: None)
        self.custom_key_sigs: dict[str, str] = (
            custom_key_sigs if custom_key_sigs is not None else {}
        )

        self._stop_event = threading.Event()
        self._learning_role: Optional[str] = None
        self._learning_until: float = 0.0
        self._last_emit_sig_ts: tuple[str, float] = ("", 0.0)
        self._device_buffers: dict[int, ctypes.Array] = {}
        self._known_remote_devs: set[int] = set()

        # 保持 ctypes 回调引用防止 GC 回收
        self._val_cb_ref = IOHIDValueCallback(self._on_hid_value)
        self._dev_cb_ref = IOHIDDeviceCallback(self._on_device_matched)
        self._rep_cb_ref = IOHIDReportCallback(self._on_hid_report)

    def start_learning_mode(self, role: str = "ok", duration_sec: float = 15.0) -> None:
        self._learning_role = role
        self._learning_until = time.monotonic() + duration_sec

    def cancel_learning_mode(self) -> None:
        self._learning_role = None
        self._learning_until = 0.0

    def stop(self) -> None:
        self._stop_event.set()

    def _is_target_remote(self, dev_ref: int) -> bool:
        if not dev_ref:
            return False
        if dev_ref in self._known_remote_devs:
            return True
        vid = _hid_device_int_prop(dev_ref, "VendorID")
        prod = _hid_device_str_prop(dev_ref, "Product").lower()
        transport = _hid_device_str_prop(dev_ref, "Transport").lower()

        if "apple" in prod or "internal" in prod:
            return False

        is_remote = (
            vid == GOOGLE_VENDOR_ID
            or any(kw in prod for kw in ("chromecast", "g9n9n", "google tv", "atv", "remote"))
        )
        if is_remote:
            self._known_remote_devs.add(dev_ref)
            self.on_log(
                f"IOHID 已锁定遥控器输入设备: {prod or 'Google Remote'} (VID=0x{vid:04X}, {transport})"
            )
            return True

        # 若当前正处于手动绑键学习窗口，放行外部蓝牙 HID 设备以便兼容第三方遥控器
        if self._learning_role and time.monotonic() <= self._learning_until:
            if "bluetooth" in transport or "ble" in transport:
                return True
        return False

    def _dispatch_signature(self, sig: str, fallback_role: Optional[str]) -> None:
        now = time.monotonic()
        prev_sig, prev_ts = self._last_emit_sig_ts
        if sig == prev_sig and (now - prev_ts) < 0.085:
            return
        self._last_emit_sig_ts = (sig, now)

        # 1. 检查是否正处于【🎯 绑键】学习模式
        if self._learning_role and now <= self._learning_until:
            role = self._learning_role
            self._learning_role = None
            self.custom_key_sigs[role] = sig
            self.on_learned_key(role, sig)
            role_cn = ROLE_DISPLAY_NAMES.get(role, role)
            self.on_raw_key_detected(sig, role_cn, False)
            self.on_button_pressed(role)
            return

        # 2. 优先匹配用户自定义绑定的键码签名
        matched_role: Optional[str] = None
        for r_key, saved_sig in self.custom_key_sigs.items():
            if saved_sig == sig:
                matched_role = r_key
                break
        if matched_role is None:
            matched_role = fallback_role

        key_cn = (
            ROLE_DISPLAY_NAMES.get(matched_role, matched_role)
            if matched_role
            else "未绑定按键"
        )
        self.on_raw_key_detected(sig, key_cn, False)
        if matched_role:
            self.on_button_pressed(matched_role)

    def _on_device_matched(self, _ctx, _res, _sender, dev_ref) -> None:
        try:
            if not dev_ref or not self._is_target_remote(dev_ref):
                return
            if dev_ref not in self._device_buffers:
                buf = (ctypes.c_uint8 * 64)()
                self._device_buffers[dev_ref] = buf
                _iokit.IOHIDDeviceRegisterInputReportCallback(
                    dev_ref,
                    ctypes.cast(buf, ctypes.c_void_p),
                    64,
                    self._rep_cb_ref,
                    None,
                )
        except Exception:
            pass

    def _on_hid_report(
        self, _ctx, _res, sender_dev, _rep_type, report_id, report_ptr, report_len
    ) -> None:
        try:
            if not sender_dev or report_len <= 0 or report_len > 64:
                return
            if not self._is_target_remote(sender_dev):
                return
            raw = bytes(report_ptr[i] for i in range(report_len))
            if all(b == 0 for b in raw):
                return
            # 去掉只含全 0 释放帧 (如 [0x02, 0x00, 0x00])
            if len(raw) >= 2 and raw[0] in (0x01, 0x02) and all(b == 0 for b in raw[1:]):
                return
            role = decode_g9n9n_payload_role(raw)
            sig = f"RPT{report_id:02X}:{raw.hex().upper()}"
            if role or (self._learning_role and time.monotonic() <= self._learning_until):
                self._dispatch_signature(sig, role)
        except Exception:
            pass

    def _on_hid_value(self, _ctx, _res, sender_dev, value_ref) -> None:
        try:
            if not value_ref:
                return
            elem = _iokit.IOHIDValueGetElement(value_ref)
            if not elem:
                return
            dev_ref = sender_dev or _iokit.IOHIDElementGetDevice(elem)
            if not self._is_target_remote(dev_ref):
                return

            byte_len = _iokit.IOHIDValueGetLength(value_ref)
            if byte_len <= 0 or byte_len > 8:
                return

            usage_page = int(_iokit.IOHIDElementGetUsagePage(elem))
            usage = int(_iokit.IOHIDElementGetUsage(elem))
            if usage in (0, 0xFFFFFFFF) or usage < 0:
                return

            int_val = int(_iokit.IOHIDValueGetIntegerValue(value_ref))
            if int_val == 0:
                return

            role = decode_hid_usage_role(usage_page, usage)
            sig = f"HID:{usage_page:04X}:{usage:04X}"
            if role or usage_page in (0x0C, 0x07, 0x01, 0xFF00):
                self._dispatch_signature(sig, role)
        except Exception:
            pass

    def start(self) -> None:
        self._stop_event.clear()
        if not has_input_permission():
            self.on_status_change("need_admin", PERMISSION_PROMPT_BANNER)
            self.on_log("等待授予 macOS【辅助功能】与【输入监控】权限...")

        mgr = _iokit.IOHIDManagerCreate(None, 0)
        if not mgr:
            self.on_log("创建 macOS IOHIDManager 失败")
            return

        try:
            _iokit.IOHIDManagerSetDeviceMatching(mgr, None)
            _iokit.IOHIDManagerRegisterDeviceMatchingCallback(mgr, self._dev_cb_ref, None)
            _iokit.IOHIDManagerRegisterInputValueCallback(mgr, self._val_cb_ref, None)
            run_loop = _cf.CFRunLoopGetCurrent()
            _iokit.IOHIDManagerScheduleWithRunLoop(mgr, run_loop, _kCFRunLoopDefaultMode)

            kr = _iokit.IOHIDManagerOpen(mgr, 0)
            if kr == 0 and has_input_permission():
                self.on_status_change("ready", "macOS IOHID 全按键监听已就绪")
                self.on_log("macOS IOHID 遥控器全按键监听已启动")
            else:
                self.on_status_change("need_admin", PERMISSION_PROMPT_BANNER)

            last_perm_ok = has_input_permission()
            while not self._stop_event.is_set():
                _cf.CFRunLoopRunInMode(_kCFRunLoopDefaultMode, 0.5, False)
                cur_perm_ok = has_input_permission()
                if cur_perm_ok and not last_perm_ok:
                    # 用户刚刚在系统设置里打开了权限开关，自动重新挂载！
                    last_perm_ok = True
                    _iokit.IOHIDManagerClose(mgr, 0)
                    if _iokit.IOHIDManagerOpen(mgr, 0) == 0:
                        self.on_status_change("ready", "macOS 权限已生效，全按键监听就绪")
                        self.on_log("检测到 macOS 隐私权限已开启，全按键控制已激活！")
        finally:
            try:
                _iokit.IOHIDManagerClose(mgr, 0)
                _cf.CFRelease(mgr)
            except Exception:
                pass
            self._device_buffers.clear()


def create_platform_button_listener(
    on_button_pressed: Callable[[str], None],
    on_status_change: Callable[[str, str], None],
    on_learned_key: Callable[[str, str], None],
    on_raw_key_detected: Callable[[str, str, bool], None],
    on_log: Callable[[str], None],
    custom_key_sigs: Optional[dict[str, str]] = None,
):
    return MacHidButtonListener(
        on_button_pressed=on_button_pressed,
        on_status_change=on_status_change,
        on_learned_key=on_learned_key,
        on_raw_key_detected=on_raw_key_detected,
        on_log=on_log,
        custom_key_sigs=custom_key_sigs,
    )
