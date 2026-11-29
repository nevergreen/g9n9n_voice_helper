"""
跨平台遥控器扩展动作执行器（方案一 + 方案四，兼容 Windows 10/11 与 macOS）：
1. 左右键智能切换窗口 (Windows Alt+Tab / macOS Cmd+Tab)
2. 上下键模拟鼠标滚轮平滑上下翻页阅读
3. 返回键支持“整句撤回”、“单字退格”或“系统撤销 (Ctrl+Z / Cmd+Z)”
4. 主页 / YouTube / Netflix 键一键唤起或置顶指定 AI 客户端、浏览器或聊天软件
"""

from __future__ import annotations

import os
from typing import Optional

from app_paths import IS_MAC
from platform_api import (
    PlatformWindowSwitcher as AltTabSwitcher,
    focus_or_launch_app,
    perform_key_action,
    send_backspaces,
    send_mouse_wheel,
)

__all__ = [
    "AI_CLIENT_PRESETS",
    "AI_PRESET_CODE_TO_LABEL",
    "ACTION_CHOICES",
    "ACTION_CHOICES_REV",
    "AltTabSwitcher",
    "focus_or_launch_ai_client",
    "focus_or_launch_app",
    "perform_key_action",
    "send_backspaces",
    "send_mouse_wheel",
]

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
        ("cursor", "code", "visual studio code"),
        ("cursor", "visual studio code"),
        "",
    ),
    "Cherry Studio / Chatbox": (
        "cherry_chatbox",
        ("cherry studio", "cherrystudio", "chatbox"),
        ("cherry studio", "chatbox"),
        "",
    ),
    "自定义 AI 客户端 (程序路径/窗口名)": (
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

    _, exe_kws, title_kws, _ = AI_CLIENT_PRESETS["自动匹配已打开的 AI 客户端"]
    return focus_or_launch_app(
        exe_keywords=exe_kws,
        title_keywords=title_kws,
        fallback_launch=custom_clean,
        own_pid=own_pid,
    )


_SW_NEXT = "切换下一个窗口 (Cmd+Tab →)" if IS_MAC else "切换下一个窗口 (Alt+Tab →)"
_SW_PREV = "切换上一个窗口 (Cmd+Shift+Tab ←)" if IS_MAC else "切换上一个窗口 (Alt+Shift+Tab ←)"
_UNDO_TXT = "系统撤销操作 (Cmd+Z)" if IS_MAC else "系统撤销操作 (Ctrl+Z)"
_MISSION_TXT = "呼出调度中心 (Mission Control)" if IS_MAC else "呼出全局任务视图 (Win+Tab)"

ACTION_CHOICES: dict[str, str] = {
    "回车发送 (Enter)": "enter_send",
    "撤回刚说的整句话 (智能整句删除)": "undo_last_speech",
    "每次退格删除 1 个字 (Backspace)": "backspace_one",
    _UNDO_TXT: "ctrl_z",
    _SW_NEXT: "win_switch_next",
    _SW_PREV: "win_switch_prev",
    "鼠标滚轮向上翻页": "scroll_up",
    "鼠标滚轮向下翻页": "scroll_down",
    "切换右标签页 (Ctrl+Tab)": "tab_next",
    "切换左标签页 (Ctrl+Shift+Tab)": "tab_prev",
    _MISSION_TXT: "task_view",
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
