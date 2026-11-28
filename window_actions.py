"""
遥控器扩展动作执行器（方案一 + 方案四）：
1. 左右键智能切换窗口 (Alt+Tab 悬停预览选窗：支持连按左右挑窗口，按 OK 键或停顿 1.3s 自动确认切入)
2. 上下键模拟鼠标滚轮平滑上下翻页阅读
3. 返回键智能“整句撤回”刚输入的语音文字（无待撤回语音时退格删 1 个字）
4. 主页 / YouTube / Netflix 键一键唤起或置顶指定软件窗口（AI 助手 / 浏览器 / 微信等）
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import threading
import time
from typing import Callable, Optional

from text_injector import (
    INPUT,
    INPUT_KEYBOARD,
    KEYBDINPUT,
    KEYEVENTF_KEYUP,
    MOUSEINPUT,
    activate_window,
    get_window_pid,
    get_window_title,
    is_valid_external_target,
    user32,
)

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)

INPUT_MOUSE = 0
MOUSEEVENTF_WHEEL = 0x0800

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12      # Alt
VK_ESCAPE = 0x1B
VK_Z = 0x5A
VK_PRIOR = 0x21     # PageUp
VK_NEXT = 0x22      # PageDown
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_LWIN = 0x5B
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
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


# 主页键 (Home) 支持的 AI 客户端预设配置:
# 预设名 -> (代号, 进程名关键词元组, 窗口标题关键词元组, 默认备用启动地址/命令)
AI_CLIENT_PRESETS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...], str]] = {
    "自动匹配已打开的 AI 客户端": (
        "auto",
        ("antigravity", "doubao", "chatgpt", "claude", "yuanbao", "kimi", "cursor", "windsurf", "cherry studio", "chatbox"),
        ("antigravity", "豆包", "chatgpt", "claude", "元宝", "kimi", "deepseek", "cursor", "cherry studio", "chatbox"),
        "",
    ),
    "Antigravity": (
        "antigravity",
        ("antigravity",),
        ("antigravity",),
        "",
    ),
    "豆包 (Doubao)": (
        "doubao",
        ("doubao",),
        ("豆包", "doubao"),
        "https://www.doubao.com/chat/",
    ),
    "ChatGPT": (
        "chatgpt",
        ("chatgpt",),
        ("chatgpt",),
        "https://chatgpt.com",
    ),
    "Claude": (
        "claude",
        ("claude",),
        ("claude",),
        "https://claude.ai",
    ),
    "腾讯元宝": (
        "yuanbao",
        ("yuanbao",),
        ("腾讯元宝", "元宝"),
        "https://yuanbao.tencent.com",
    ),
    "Kimi 智能助手": (
        "kimi",
        ("kimi",),
        ("kimi",),
        "https://kimi.moonshot.cn",
    ),
    "DeepSeek": (
        "deepseek",
        ("deepseek",),
        ("deepseek", "深度求索"),
        "https://chat.deepseek.com",
    ),
    "Cursor / VS Code": (
        "cursor_vscode",
        ("cursor", "code"),
        ("cursor", "visual studio code"),
        "",
    ),
    "Cherry Studio / Chatbox": (
        "cherry_chatbox",
        ("cherry studio", "cherrystudio", "chatbox"),
        ("cherry studio", "chatbox"),
        "",
    ),
    "自定义 AI 客户端 (.exe路径/窗口名)": (
        "custom_ai",
        (),
        (),
        "",
    ),
}

AI_PRESET_CODE_TO_LABEL: dict[str, str] = {
    v[0]: k for k, v in AI_CLIENT_PRESETS.items()
}


def focus_or_launch_ai_client(
    preset_code: str,
    custom_ai_path: str = "",
    own_pid: int = 0,
) -> Optional[str]:
    """根据用户选择的 AI 客户端预设，精准置顶对应 AI 窗口；若未打开则尝试启动自定义路径或默认入口。"""
    custom_clean = (custom_ai_path or "").strip()

    if preset_code == "custom_ai" and custom_clean:
        stem = os.path.splitext(os.path.basename(custom_clean))[0].lower()
        kw = (stem,) if stem else (custom_clean.lower(),)
        return focus_or_launch_app(
            exe_keywords=kw,
            title_keywords=kw,
            fallback_launch=custom_clean,
            own_pid=own_pid,
        )

    for _label, (code, exe_kws, title_kws, default_fallback) in AI_CLIENT_PRESETS.items():
        if code == preset_code:
            launch_cmd = custom_clean if custom_clean else default_fallback
            # 如果用户额外指定了本地 .exe 路径，把该 .exe 文件名也加入进程匹配列表
            if custom_clean and os.path.exists(custom_clean):
                stem = os.path.splitext(os.path.basename(custom_clean))[0].lower()
                if stem and stem not in exe_kws:
                    exe_kws = (stem,) + exe_kws
            return focus_or_launch_app(
                exe_keywords=exe_kws,
                title_keywords=title_kws,
                fallback_launch=launch_cmd,
                own_pid=own_pid,
            )

    # 兜底使用 auto
    _, exe_kws, title_kws, _ = AI_CLIENT_PRESETS["自动匹配已打开的 AI 客户端"]
    return focus_or_launch_app(
        exe_keywords=exe_kws,
        title_keywords=title_kws,
        fallback_launch=custom_clean,
        own_pid=own_pid,
    )


# 可供界面下拉菜单选择的动作预设代号与中文名
ACTION_CHOICES: dict[str, str] = {
    "回车发送 (Enter)": "enter_send",
    "撤回刚说的整句话 (智能整句删除)": "undo_last_speech",
    "每次退格删除 1 个字 (Backspace)": "backspace_one",
    "系统撤销操作 (Ctrl+Z)": "ctrl_z",
    "切换下一个窗口 (Alt+Tab →)": "win_switch_next",
    "切换上一个窗口 (Alt+Shift+Tab ←)": "win_switch_prev",
    "鼠标滚轮向上翻页": "scroll_up",
    "鼠标滚轮向下翻页": "scroll_down",
    "切换右标签页 (Ctrl+Tab)": "tab_next",
    "切换左标签页 (Ctrl+Shift+Tab)": "tab_prev",
    "呼出全局任务视图 (Win+Tab)": "task_view",
    "光标左移 (←)": "arrow_left",
    "光标右移 (→)": "arrow_right",
    "光标上移 (↑)": "arrow_up",
    "光标下移 (↓)": "arrow_down",
    "一键唤起 AI 客户端 (按设置所选)": "focus_ai",
    "一键唤起 浏览器窗口": "focus_browser",
    "一键唤起 微信 / 聊天窗口": "focus_chat",
    "打开自定义目标 (关键词或路径)": "focus_custom",
    "系统静音开关": "vol_mute",
    "系统音量 +": "vol_up",
    "系统音量 -": "vol_down",
    "不执行动作 (禁用)": "none",
}
ACTION_CHOICES_REV: dict[str, str] = {v: k for k, v in ACTION_CHOICES.items()}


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


def send_mouse_wheel(delta: int) -> None:
    """发送鼠标滚轮事件 (正数向上滚，负数向下滚；一格标准为 120)。"""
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


def send_backspaces(count: int, target_hwnd: int = 0, own_pid: int = 0) -> None:
    if count <= 0:
        return
    cur_fg = user32.GetForegroundWindow()
    if target_hwnd and not is_valid_external_target(cur_fg, own_pid):
        activate_window(target_hwnd)
        time.sleep(0.02)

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
    """在当前桌面查找匹配进程名或标题的可见顶层窗口并置顶激活；若未找到且配置了启动命令则启动它。"""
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
        # 如果列表第一个已经是当前前台窗口且有多个匹配窗口，可轮换到下一个同组窗口！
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


class AltTabSwitcher:
    """
    智能单手 Alt+Tab 选窗控制器：
    按下遥控器左/右键时按住 Alt 并移动选框，1.35 秒无后续方向键（或按下 OK 键）时自动松开 Alt 切入选中窗口。
    """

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
        """如果当前正打开着 Alt+Tab 面板，立即松开 Alt 确认切入当前选中的窗口。"""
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
