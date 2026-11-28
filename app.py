"""
G9N9N 蓝牙语音遥控器 · 任务栏常驻语音助手 (方案一 + 方案四完整版)
默认键位：
- 【语音键】：按住说话，松开直接输出文字到当前光标输入框
- 【OK 键】：回车发送 (Enter)；若正在 Alt+Tab 选窗则立即确认切入窗口
- 【左 / 右键】：Alt+Tab 前后可视化切换窗口
- 【上 / 下键】：模拟鼠标滚轮平滑上下翻页阅读
- 【返回键】：一键撤回刚说的整句语音（无待撤回整句时单字退格 Backspace）
- 【主页键】：一键唤起/切回 AI 助手或代码编辑器窗口
- 【YouTube 键】：一键唤起/切到浏览器窗口
- 【Netflix 键】：一键唤起/切到微信/聊天办公窗口
"""

from __future__ import annotations

import array
import ctypes
from ctypes import wintypes
from datetime import datetime
import os
from pathlib import Path
import queue
import sys
import threading
import time
from tkinter import filedialog
import winsound

import customtkinter as ctk
from PIL import Image, ImageDraw
import pyperclip
import pystray

from app_paths import get_bundle_dir, get_data_dir, get_exe_dir, is_frozen_exe
from atvv_client import AtvvVoiceManager
from bth_etw_listener import ROLE_DISPLAY_NAMES, is_running_as_admin
from config_store import DEFAULT_KEY_ACTIONS, AppSettings
from hotkey_listener import HOTKEY_PRESETS, GlobalHotkeyListener
from remote_buttons import G9N9NButtonListener
from stt_engine import SttEngineManager, pcm16_to_wav_bytes
from text_injector import (
    get_window_title,
    inject_text,
    is_valid_external_target,
    send_enter_to_target,
)
from window_actions import (
    ACTION_CHOICES,
    ACTION_CHOICES_REV,
    AI_CLIENT_PRESETS,
    AI_PRESET_CODE_TO_LABEL,
    AltTabSwitcher,
    VK_CONTROL,
    VK_DOWN,
    VK_LEFT,
    VK_LWIN,
    VK_RIGHT,
    VK_SHIFT,
    VK_TAB,
    VK_UP,
    VK_VOLUME_DOWN,
    VK_VOLUME_MUTE,
    VK_VOLUME_UP,
    VK_Z,
    focus_or_launch_ai_client,
    focus_or_launch_app,
    send_backspaces,
    send_mouse_wheel,
    tap_combo,
    tap_vk,
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
SPI_GETWORKAREA = 0x0030

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2


def apply_win11_window_chrome(hwnd: int, is_dark: bool, rounded_floating: bool = False) -> None:
    """调用 Windows 11 原生 DWM 合成器：开启硬件抗锯齿圆角、原生投影、1px 微边框与深浅色标题栏同步。"""
    if not hwnd:
        return
    try:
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
            # COLORREF 格式为 0x00BBGGRR: 浅色模式柔和银灰 #E4E6EB -> 0x00EBE6E4，深色模式 #362B26 -> #262B36 -> 0x00362B26
            border_colorref = ctypes.c_uint32(0x00362B26 if is_dark else 0x00EBE6E4)
            dwmapi.DwmSetWindowAttribute(
                hwnd,
                DWMWA_BORDER_COLOR,
                ctypes.byref(border_colorref),
                ctypes.sizeof(border_colorref),
            )
    except Exception:
        pass

ENGINE_LABELS = {
    "本地离线 SenseVoice (中/英/粤/日/韩)": "sensevoice",
    "Google 在线语音识别": "google_web",
    "OpenAI / SiliconFlow 兼容 API": "openai_api",
}
ENGINE_LABELS_REV = {v: k for k, v in ENGINE_LABELS.items()}

LANG_LABELS = {
    "中文优先 (支持中英混说·防杂音)": "zh",
    "自动多语种检测": "auto",
    "英语 (English)": "en",
    "粤语 (Cantonese)": "yue",
    "日语 (Japanese)": "ja",
    "韩语 (Korean)": "ko",
}
LANG_LABELS_REV = {v: k for k, v in LANG_LABELS.items()}

INJECT_LABELS = {
    "直接输入到光标处 (Unicode)": "unicode",
    "剪贴板 Ctrl+V 模拟粘贴 (强兼容)": "paste",
    "仅复制到剪贴板": "clipboard_only",
}
INJECT_LABELS_REV = {v: k for k, v in INJECT_LABELS.items()}

THEME_LABELS = {
    "☀️ 浅色模式 (Light)": "light",
    "🌙 深色模式 (Dark)": "dark",
    "💻 跟随系统 (System)": "system",
}
THEME_LABELS_REV = {v: k for k, v in THEME_LABELS.items()}

# 极简现代双主题自适应调色板 (Light 温润极简浅色, Dark 静谧深色)
CLR_ROOT_BG = ("#FCFCFD", "#181B22")
CLR_BAR_BG = ("#FCFCFD", "#181B22")
CLR_BAR_BORDER = ("#E6E8EC", "#262B36")
CLR_CARD_SUB = ("#F6F7F9", "#13161D")
CLR_ENTRY_BG = ("#F3F4F6", "#12151C")
CLR_ENTRY_BORDER = ("#E5E7EB", "#282E3B")
CLR_PRIMARY_BG = ("#3B6EF6", "#3B6EF6")
CLR_PRIMARY_HOVER = ("#2958D9", "#2958D9")
CLR_SOFT_ACCENT_BG = ("#EEF2FF", "#21293B")
CLR_SOFT_ACCENT_HOVER = ("#E0E7FF", "#2B354C")
CLR_SOFT_ACCENT_TEXT = ("#3730A3", "#93C5FD")
CLR_SEC_BTN_BG = ("#F3F4F6", "#232732")
CLR_SEC_BTN_HOVER = ("#E5E7EB", "#2E3442")
CLR_SEC_BTN_TEXT = ("#374151", "#E5E7EB")
CLR_TEXT_MUTED = ("#52525B", "#9CA3AF")
CLR_TEXT_SUBTLE = ("#71717A", "#6B7280")
CLR_GREEN = ("#059669", "#34D399")
CLR_AMBER = ("#D97706", "#FBBF24")
CLR_BLUE = ("#2563EB", "#60A5FA")
CLR_RED = ("#E11D48", "#FB7185")
CLR_LEVEL_TRACK = ("#F1F3F6", "#20242F")

CONFIGURABLE_ROLES: list[tuple[str, str]] = [
    ("ok", "⏺️ 中间 OK 确定键"),
    ("back", "↩️ 返回键 (Back)"),
    ("left", "⬅️ 方向键 左"),
    ("right", "➡️ 方向键 右"),
    ("up", "⬆️ 方向键 上"),
    ("down", "⬇️ 方向键 下"),
    ("home", "🏠 主页键 (Home)"),
    ("youtube", "▶️ YouTube 键"),
    ("netflix", "🎬 Netflix 键"),
    ("mute", "🔇 静音键 (Mute)"),
]


def get_work_area() -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    w = user32.GetSystemMetrics(0)
    h = user32.GetSystemMetrics(1)
    return 0, 0, w, h - 48


def create_tray_icon_image(recording: bool = False, connected: bool = True) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    bg = (
        (239, 68, 68, 255)
        if recording
        else ((16, 185, 129, 255) if connected else (107, 114, 128, 255))
    )
    draw.rounded_rectangle((4, 4, 60, 60), radius=16, fill=bg)
    draw.rounded_rectangle((24, 14, 40, 36), radius=8, fill=(255, 255, 255, 255))
    draw.arc((18, 20, 46, 44), start=0, end=180, fill=(255, 255, 255, 255), width=4)
    draw.line((32, 44, 32, 52), fill=(255, 255, 255, 255), width=4)
    draw.line((23, 52, 41, 52), fill=(255, 255, 255, 255), width=4)
    return img


class SettingsPopup(ctk.CTkToplevel):
    """全按键功能映射、实时按键探测与参数设置面板。"""

    def __init__(self, master: "TaskbarVoiceBarApp") -> None:
        super().__init__(master)
        self.app = master
        self.title("G9N9N 任务栏语音助手 · 全按键配置与设置")
        self.geometry("780x700")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self.withdraw)

        self.action_menus: dict[str, ctk.CTkOptionMenu] = {}
        self.sig_badges: dict[str, ctk.CTkLabel] = {}

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.tabs = ctk.CTkTabview(self, corner_radius=10)
        self.tabs.grid(row=0, column=0, padx=12, pady=10, sticky="nsew")

        self.tab_keys = self.tabs.add("🎮 遥控器按键配置")
        tab_cfg = self.tabs.add("⚙️ 语音与偏好")
        tab_hist = self.tabs.add("📝 输入历史")
        tab_log = self.tabs.add("📡 状态日志")
        tab_api = self.tabs.add("🔑 自定义 API")

        self._build_keys_tab(self.tab_keys)
        self._build_cfg_tab(tab_cfg)
        self._build_hist_log_api_tabs(tab_hist, tab_log, tab_api)

    def _build_keys_tab(self, parent) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)
        s = self.app.settings

        # 1. 顶部实时按键探测大屏
        monitor_card = ctk.CTkFrame(
            parent, corner_radius=10, fg_color=CLR_CARD_SUB, border_width=1, border_color=CLR_BAR_BORDER
        )
        monitor_card.grid(row=0, column=0, padx=8, pady=(6, 6), sticky="ew")
        monitor_card.grid_columnconfigure(0, weight=1)

        self.live_key_banner = ctk.CTkLabel(
            monitor_card,
            text="📡 按键实时检测：按下遥控器任意键可在此查看捕获结果...",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=CLR_BLUE,
        )
        self.live_key_banner.grid(row=0, column=0, padx=12, pady=(8, 2), sticky="w")

        self.mode_note_label = ctk.CTkLabel(
            monitor_card,
            text="💡 提示：若电脑尚未重启过，所有非语音键暂统一触发【回车发送】；重启一次电脑后，上下左右/返回/专键独立功能将全部自动解锁！",
            font=ctk.CTkFont(size=12),
            text_color=CLR_AMBER,
        )
        self.mode_note_label.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="w")

        # 2. 中部可滚动全按键功能映射表
        mapping_scroll = ctk.CTkScrollableFrame(
            parent, corner_radius=10, label_text="方案一 + 方案四 全按键动作分配（可自由修改或单独绑键）"
        )
        mapping_scroll.grid(row=1, column=0, padx=8, pady=4, sticky="nsew")
        mapping_scroll.grid_columnconfigure(1, weight=1)

        action_labels = list(ACTION_CHOICES.keys())
        for row_idx, (role, role_title) in enumerate(CONFIGURABLE_ROLES):
            ctk.CTkLabel(
                mapping_scroll,
                text=role_title,
                font=ctk.CTkFont(size=13, weight="bold"),
                width=145,
                anchor="w",
            ).grid(row=row_idx, column=0, padx=(8, 6), pady=5, sticky="w")

            cur_act_id = s.key_actions.get(role, DEFAULT_KEY_ACTIONS.get(role, "none"))
            menu = ctk.CTkOptionMenu(
                mapping_scroll,
                values=action_labels,
                command=lambda _v, r=role: self._on_role_action_changed(r),
            )
            menu.set(ACTION_CHOICES_REV.get(cur_act_id, action_labels[0]))
            menu.grid(row=row_idx, column=1, padx=6, pady=5, sticky="ew")
            self.action_menus[role] = menu

            bound_sig = s.custom_key_sigs.get(role, "")
            sig_lbl = ctk.CTkLabel(
                mapping_scroll,
                text=f"[{bound_sig}]" if bound_sig else "默认键码",
                font=ctk.CTkFont(family="Consolas", size=11),
                text_color=CLR_GREEN if bound_sig else CLR_TEXT_SUBTLE,
                width=95,
            )
            sig_lbl.grid(row=row_idx, column=2, padx=4, pady=5)
            self.sig_badges[role] = sig_lbl

            ctk.CTkButton(
                mapping_scroll,
                text="绑键",
                width=58,
                height=28,
                fg_color=CLR_SOFT_ACCENT_BG,
                hover_color=CLR_SOFT_ACCENT_HOVER,
                text_color=CLR_SOFT_ACCENT_TEXT,
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda r=role: self.app.start_key_learning(r),
            ).grid(row=row_idx, column=3, padx=(4, 8), pady=5)

        # 3. 底部 Home 键专属 AI 客户端选择 + 测试框栏
        bottom_bar = ctk.CTkFrame(parent, corner_radius=10)
        bottom_bar.grid(row=2, column=0, padx=8, pady=(4, 6), sticky="ew")
        bottom_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            bottom_bar, text="🏠 Home键唤起 AI:", font=ctk.CTkFont(weight="bold")
        ).grid(row=0, column=0, padx=(10, 6), pady=(8, 4), sticky="w")

        self.ai_client_menu = ctk.CTkOptionMenu(
            bottom_bar,
            values=list(AI_CLIENT_PRESETS.keys()),
            command=self._on_ai_client_changed,
        )
        self.ai_client_menu.set(
            AI_PRESET_CODE_TO_LABEL.get(
                s.preferred_ai_client, "自动匹配已打开的 AI 客户端"
            )
        )
        self.ai_client_menu.grid(row=0, column=1, padx=6, pady=(8, 4), sticky="ew")

        ctk.CTkButton(
            bottom_bar,
            text="↺ 恢复默认方案",
            width=116,
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=self.app.reset_key_bindings,
        ).grid(row=0, column=2, padx=(6, 10), pady=(8, 4))

        ctk.CTkLabel(bottom_bar, text="AI 程序路径(可选):").grid(
            row=1, column=0, padx=(10, 6), pady=4, sticky="w"
        )
        self.custom_ai_entry = ctk.CTkEntry(
            bottom_bar,
            placeholder_text="可选：指定该 AI 客户端的 .exe 路径（窗口未打开时按 Home 键将自动启动它）",
        )
        if s.custom_ai_path:
            self.custom_ai_entry.insert(0, s.custom_ai_path)
        self.custom_ai_entry.bind("<FocusOut>", lambda _e: self._on_ai_client_changed())
        self.custom_ai_entry.grid(row=1, column=1, padx=6, pady=4, sticky="ew")

        ctk.CTkButton(
            bottom_bar,
            text="📂 浏览选择 .exe",
            width=116,
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=self._browse_ai_exe,
        ).grid(row=1, column=2, padx=(6, 10), pady=4)

        ctk.CTkLabel(bottom_bar, text="其他自定义目标:").grid(
            row=2, column=0, padx=(10, 6), pady=4, sticky="w"
        )
        self.custom_target_entry = ctk.CTkEntry(
            bottom_bar,
            placeholder_text="用于“打开自定义目标”动作，可填软件路径或网址 (如 notepad.exe)",
        )
        self.custom_target_entry.insert(0, s.custom_app_target)
        self.custom_target_entry.bind("<FocusOut>", lambda _e: self._save())
        self.custom_target_entry.grid(row=2, column=1, columnspan=2, padx=(6, 10), pady=4, sticky="ew")

        self.sandbox_entry = ctk.CTkEntry(
            bottom_bar,
            height=34,
            font=ctk.CTkFont(size=13),
            placeholder_text="🧪 现场测试框：点此放置光标 -> 按【语音键】说话松手直接上屏 -> 按【返回键】撤回 / 按【OK键】回车发送",
        )
        self.sandbox_entry.grid(row=3, column=0, columnspan=3, padx=10, pady=(4, 8), sticky="ew")

    def _on_ai_client_changed(self, _choice: str = "") -> None:
        label = self.ai_client_menu.get()
        preset_tuple = AI_CLIENT_PRESETS.get(label)
        if preset_tuple:
            self.app.settings.preferred_ai_client = preset_tuple[0]
        self.app.settings.custom_ai_path = self.custom_ai_entry.get().strip()
        self.app.settings.save()

    def _browse_ai_exe(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="选择要通过 Home 键唤起/启动的 AI 客户端程序",
            filetypes=[("可执行程序或快捷方式", "*.exe *.lnk"), ("所有文件", "*.*")],
        )
        if chosen:
            self.custom_ai_entry.delete(0, "end")
            self.custom_ai_entry.insert(0, chosen)
            self._on_ai_client_changed()

    def _on_role_action_changed(self, role: str) -> None:
        menu = self.action_menus[role]
        act_id = ACTION_CHOICES.get(menu.get(), "none")
        self.app.settings.key_actions[role] = act_id
        if role == "back" and hasattr(self, "back_mode_menu"):
            if act_id == "backspace_one":
                self.back_mode_menu.set("每次退格删除 1 个字")
            elif act_id == "ctrl_z":
                self.back_mode_menu.set("系统撤销 (Ctrl+Z)")
            elif act_id == "undo_last_speech":
                self.back_mode_menu.set("撤回刚说的整句话")
        self.app.settings.custom_app_target = self.custom_target_entry.get().strip() or "notepad.exe"
        self.app.settings.save()

    def _on_back_mode_quick_change(self, choice: str) -> None:
        mapping = {
            "撤回刚说的整句话": "undo_last_speech",
            "每次退格删除 1 个字": "backspace_one",
            "系统撤销 (Ctrl+Z)": "ctrl_z",
        }
        act_id = mapping.get(choice, "undo_last_speech")
        self.app.settings.key_actions["back"] = act_id
        if "back" in self.action_menus:
            self.action_menus["back"].set(ACTION_CHOICES_REV[act_id])
        self.app.settings.save()

    def _build_cfg_tab(self, tab_cfg) -> None:
        tab_cfg.grid_columnconfigure((1, 3), weight=1)
        s = self.app.settings

        ctk.CTkLabel(tab_cfg, text="识别引擎:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        self.engine_menu = ctk.CTkOptionMenu(
            tab_cfg, values=list(ENGINE_LABELS.keys()), command=self._save
        )
        self.engine_menu.set(ENGINE_LABELS_REV.get(s.stt_engine, list(ENGINE_LABELS.keys())[0]))
        self.engine_menu.grid(row=0, column=1, padx=8, pady=10, sticky="ew")

        ctk.CTkLabel(tab_cfg, text="识别语言:").grid(row=0, column=2, padx=10, pady=10, sticky="w")
        self.lang_menu = ctk.CTkOptionMenu(
            tab_cfg, values=list(LANG_LABELS.keys()), command=self._save
        )
        self.lang_menu.set(LANG_LABELS_REV.get(s.language, list(LANG_LABELS.keys())[0]))
        self.lang_menu.grid(row=0, column=3, padx=8, pady=10, sticky="ew")

        ctk.CTkLabel(tab_cfg, text="文字输入方式:").grid(row=1, column=0, padx=10, pady=10, sticky="w")
        self.inject_menu = ctk.CTkOptionMenu(
            tab_cfg, values=list(INJECT_LABELS.keys()), command=self._save
        )
        self.inject_menu.set(INJECT_LABELS_REV.get(s.inject_mode, list(INJECT_LABELS.keys())[0]))
        self.inject_menu.grid(row=1, column=1, padx=8, pady=10, sticky="ew")

        ctk.CTkLabel(tab_cfg, text="电脑收音热键:").grid(row=1, column=2, padx=10, pady=10, sticky="w")
        self.hotkey_menu = ctk.CTkOptionMenu(
            tab_cfg, values=list(HOTKEY_PRESETS.keys()), command=self._on_hotkey
        )
        self.hotkey_menu.set(s.global_hotkey if s.global_hotkey in HOTKEY_PRESETS else "F8")
        self.hotkey_menu.grid(row=1, column=3, padx=8, pady=10, sticky="ew")

        ctk.CTkLabel(tab_cfg, text="麦克风增益:").grid(row=2, column=0, padx=10, pady=10, sticky="w")
        self.gain_slider = ctk.CTkSlider(
            tab_cfg, from_=1.0, to=8.0, number_of_steps=28, command=self._on_gain
        )
        self.gain_slider.set(s.mic_gain)
        self.gain_slider.grid(row=2, column=1, padx=8, pady=10, sticky="ew")
        self.gain_lbl = ctk.CTkLabel(tab_cfg, text=f"{s.mic_gain:.1f}x")
        self.gain_lbl.grid(row=2, column=2, padx=8, pady=10, sticky="w")

        ctk.CTkLabel(tab_cfg, text="上下键滚轮步幅:").grid(row=3, column=0, padx=10, pady=10, sticky="w")
        self.scroll_slider = ctk.CTkSlider(
            tab_cfg, from_=1, to=12, number_of_steps=11, command=self._on_scroll_step
        )
        self.scroll_slider.set(s.scroll_lines)
        self.scroll_slider.grid(row=3, column=1, padx=8, pady=10, sticky="ew")
        self.scroll_lbl = ctk.CTkLabel(tab_cfg, text=f"{s.scroll_lines} 行/次")
        self.scroll_lbl.grid(row=3, column=2, padx=8, pady=10, sticky="w")

        ctk.CTkLabel(tab_cfg, text="返回键撤回方式:").grid(row=4, column=0, padx=10, pady=10, sticky="w")
        self.back_mode_menu = ctk.CTkOptionMenu(
            tab_cfg,
            values=[
                "撤回刚说的整句话",
                "每次退格删除 1 个字",
                "系统撤销 (Ctrl+Z)",
            ],
            command=self._on_back_mode_quick_change,
        )
        cur_back_act = s.key_actions.get("back", "undo_last_speech")
        if cur_back_act == "backspace_one":
            self.back_mode_menu.set("每次退格删除 1 个字")
        elif cur_back_act == "ctrl_z":
            self.back_mode_menu.set("系统撤销 (Ctrl+Z)")
        else:
            self.back_mode_menu.set("撤回刚说的整句话")
        self.back_mode_menu.grid(row=4, column=1, padx=8, pady=10, sticky="ew")

        ctk.CTkLabel(tab_cfg, text="界面外观主题:").grid(row=4, column=2, padx=10, pady=10, sticky="w")
        self.theme_menu = ctk.CTkOptionMenu(
            tab_cfg,
            values=list(THEME_LABELS.keys()),
            command=self._on_theme_menu_changed,
        )
        self.theme_menu.set(
            THEME_LABELS_REV.get(s.appearance_mode, "☀️ 浅色模式 (Light)")
        )
        self.theme_menu.grid(row=4, column=3, padx=8, pady=10, sticky="ew")

        chk_frame = ctk.CTkFrame(tab_cfg, fg_color="transparent")
        chk_frame.grid(row=5, column=0, columnspan=4, padx=10, pady=8, sticky="ew")

        self.hold_until_ok_var = ctk.BooleanVar(value=s.hold_in_bar_until_ok)
        ctk.CTkCheckBox(
            chk_frame,
            text="暂存模式（不勾选 = 松开语音键立即把文字打进输入框，按 OK 键回车发送）",
            variable=self.hold_until_ok_var,
            command=self._save,
        ).pack(anchor="w", pady=5)

        self.smart_toggle_var = ctk.BooleanVar(value=s.smart_toggle)
        ctk.CTkCheckBox(
            chk_frame,
            text="短按语音键切换免提长句收音（不勾选 = 纯按住说话，松开立即上屏）",
            variable=self.smart_toggle_var,
            command=self._save,
        ).pack(anchor="w", pady=5)

        self.also_copy_var = ctk.BooleanVar(value=s.also_copy_clipboard)
        ctk.CTkCheckBox(
            chk_frame,
            text="识别文字同时写入系统剪贴板",
            variable=self.also_copy_var,
            command=self._save,
        ).pack(anchor="w", pady=5)

        btn_row = ctk.CTkFrame(tab_cfg, fg_color="transparent")
        btn_row.grid(row=6, column=0, columnspan=4, padx=10, pady=(12, 4), sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="📍 重置输入栏到任务栏正上方",
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=self.app.dock_above_taskbar,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            btn_row,
            text="🔊 回放最近一次录音",
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=self.app.play_last_audio,
        ).pack(side="left")
        ctk.CTkButton(
            btn_row,
            text="彻底退出程序",
            fg_color=("#FEE2E2", "#7F1D1D"),
            hover_color=("#FECACA", "#991B1B"),
            text_color=("#B91C1C", "#FCA5A5"),
            command=self.app.quit_app,
        ).pack(side="right")

    def _build_hist_log_api_tabs(self, tab_hist, tab_log, tab_api) -> None:
        s = self.app.settings
        tab_hist.grid_columnconfigure(0, weight=1)
        tab_hist.grid_rowconfigure(0, weight=1)
        self.history_box = ctk.CTkTextbox(tab_hist, font=ctk.CTkFont(size=13), wrap="word")
        self.history_box.grid(row=0, column=0, padx=8, pady=8, sticky="nsew")

        tab_log.grid_columnconfigure(0, weight=1)
        tab_log.grid_rowconfigure(0, weight=1)
        self.log_box = ctk.CTkTextbox(tab_log, font=ctk.CTkFont(family="Consolas", size=12))
        self.log_box.grid(row=0, column=0, padx=8, pady=8, sticky="nsew")

        tab_api.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(tab_api, text="API Base URL:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        self.api_url_entry = ctk.CTkEntry(tab_api)
        self.api_url_entry.insert(0, s.api_base_url)
        self.api_url_entry.grid(row=0, column=1, padx=10, pady=10, sticky="ew")

        ctk.CTkLabel(tab_api, text="API Key:").grid(row=1, column=0, padx=10, pady=10, sticky="w")
        self.api_key_entry = ctk.CTkEntry(tab_api, show="*")
        self.api_key_entry.insert(0, s.api_key)
        self.api_key_entry.grid(row=1, column=1, padx=10, pady=10, sticky="ew")

        ctk.CTkLabel(tab_api, text="Model 名称:").grid(row=2, column=0, padx=10, pady=10, sticky="w")
        self.api_model_entry = ctk.CTkEntry(tab_api)
        self.api_model_entry.insert(0, s.api_model)
        self.api_model_entry.grid(row=2, column=1, padx=10, pady=10, sticky="ew")

        ctk.CTkButton(tab_api, text="保存 API 设置", width=130, command=self._save).grid(
            row=3, column=1, padx=10, pady=10, sticky="e"
        )

    def _on_gain(self, val: float) -> None:
        v = round(float(val), 1)
        self.gain_lbl.configure(text=f"{v:.1f}x")
        self.app.settings.mic_gain = v
        self.app.ble.gain = v
        self.app.settings.save()

    def _on_scroll_step(self, val: float) -> None:
        lines = int(round(val))
        self.scroll_lbl.configure(text=f"{lines} 行/次")
        self.app.settings.scroll_lines = lines
        self.app.settings.save()

    def _on_theme_menu_changed(self, choice: str) -> None:
        mode = THEME_LABELS.get(choice, "light")
        self.app.apply_theme(mode)

    def _on_hotkey(self, choice: str) -> None:
        self.app.settings.global_hotkey = choice
        self.app.settings.save()
        self.app.hotkey.set_hotkey(choice)

    def _save(self, _=None) -> None:
        s = self.app.settings
        s.stt_engine = ENGINE_LABELS.get(self.engine_menu.get(), "sensevoice")
        s.language = LANG_LABELS.get(self.lang_menu.get(), "zh")
        s.inject_mode = INJECT_LABELS.get(self.inject_menu.get(), "unicode")
        s.hold_in_bar_until_ok = bool(self.hold_until_ok_var.get())
        s.smart_toggle = bool(self.smart_toggle_var.get())
        s.also_copy_clipboard = bool(self.also_copy_var.get())
        s.custom_app_target = self.custom_target_entry.get().strip() or "notepad.exe"
        s.api_base_url = self.api_url_entry.get().strip()
        s.api_key = self.api_key_entry.get().strip()
        s.api_model = self.api_model_entry.get().strip()
        self.app.ble.smart_toggle_enabled = s.smart_toggle
        s.save()


class TaskbarVoiceBarApp(ctk.CTk):
    BAR_WIDTH = 820
    BAR_HEIGHT = 66

    def __init__(self) -> None:
        self.settings = AppSettings.load()
        init_mode = (
            self.settings.appearance_mode
            if self.settings.appearance_mode in ("light", "dark", "system")
            else "light"
        )
        ctk.set_appearance_mode(init_mode)
        theme_file = get_bundle_dir() / "assets" / "modern_theme.json"
        if theme_file.exists():
            ctk.set_default_color_theme(str(theme_file))
        else:
            ctk.set_default_color_theme("blue")

        super().__init__()

        self.own_pid = os.getpid()
        self.ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()

        self.last_wav_bytes: bytes = b""
        self.last_target_hwnd: int = 0
        self.last_target_title: str = "请在目标窗口点击光标"
        # 记录最近一次语音自动上屏的字符长度，供【返回键】一键整句退格撤回！
        self.last_injected_len: int = 0
        self._is_connected: bool = False
        self._is_recording: bool = False
        self._fire_after_next_stt: bool = False
        self._quitting: bool = False
        self._drag_offset_x: int = 0
        self._drag_offset_y: int = 0
        self._tray_icon: pystray.Icon | None = None

        self.title("G9N9N 语音输入栏")
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(fg_color=CLR_ROOT_BG)

        self.alt_tab = AltTabSwitcher(
            on_settled=lambda: self.ui_queue.put(("alt_tab_done", None))
        )
        self.stt = SttEngineManager(on_log=self._post_log)
        self.ble = AtvvVoiceManager(
            on_log=self._post_log,
            on_connection_change=lambda ok, info: self.ui_queue.put(("conn", (ok, info))),
            on_recording_state=lambda rec, mode: self.ui_queue.put(("rec_state", (rec, mode))),
            on_audio_level=lambda lvl: self.ui_queue.put(("level", lvl)),
            on_utterance_complete=self._handle_utterance_worker,
        )
        self.ble.smart_toggle_enabled = self.settings.smart_toggle
        self.ble.gain = self.settings.mic_gain

        self.remote_keys = G9N9NButtonListener(
            on_button_pressed=lambda role: self.ui_queue.put(("remote_btn", role)),
            on_etw_status=lambda st, msg: self.ui_queue.put(("etw_status", (st, msg))),
            on_learned_key=lambda role, sig: self.ui_queue.put(("learned_key", (role, sig))),
            on_raw_key_detected=lambda sig, name, trunc: self.ui_queue.put(
                ("raw_key", (sig, name, trunc))
            ),
            on_log=self._post_log,
            custom_key_sigs=self.settings.custom_key_sigs,
        )
        self.hotkey = GlobalHotkeyListener(on_trigger=self.ble.toggle_pc_recording)

        self._build_bar_ui()
        self.settings_popup = SettingsPopup(self)
        self.settings_popup.withdraw()

        self._position_bar_initial()
        self._setup_tray()

        if self.settings.global_hotkey in HOTKEY_PRESETS:
            self.hotkey.set_hotkey(self.settings.global_hotkey)

        self.ble.start_background()
        self.remote_keys.start_async()
        threading.Thread(target=self._warmup_model_worker, daemon=True).start()

        self.after(35, self._poll_ui_queue)
        self.after(150, self._track_target_window)
        self.after(120, self._ensure_bar_visible)

    def _build_bar_ui(self) -> None:
        # 填充整个 DWM 原生圆角阴影窗口，避免双层框线与直角锯齿
        outer = ctk.CTkFrame(
            self,
            corner_radius=0,
            fg_color=CLR_BAR_BG,
            border_width=0,
        )
        outer.pack(fill="both", expand=True, padx=0, pady=0)
        outer.grid_columnconfigure(2, weight=1)

        top_strip = ctk.CTkFrame(outer, height=18, fg_color="transparent", border_width=0)
        top_strip.grid(row=0, column=0, columnspan=6, padx=14, pady=(5, 0), sticky="ew")
        top_strip.grid_columnconfigure(1, weight=1)

        self.conn_label = ctk.CTkLabel(
            top_strip,
            text="⠿ ● 搜索 G9N9N 中...",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=CLR_AMBER,
            cursor="fleur",
        )
        self.conn_label.grid(row=0, column=0, sticky="w")

        self.target_label = ctk.CTkLabel(
            top_strip,
            text="输出目标：请点击任意输入框",
            font=ctk.CTkFont(size=11),
            text_color=CLR_TEXT_MUTED,
            cursor="fleur",
        )
        self.target_label.grid(row=0, column=1, padx=12, sticky="w")

        self.hint_label = ctk.CTkLabel(
            top_strip,
            text="松开[语音键]上屏 · [OK]回车 · [←→]切窗 · [↑↓]滚轮",
            font=ctk.CTkFont(size=11),
            text_color=CLR_TEXT_SUBTLE,
            cursor="fleur",
        )
        self.hint_label.grid(row=0, column=2, sticky="e")

        for w in (top_strip, self.conn_label, self.target_label, self.hint_label):
            w.bind("<ButtonPress-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<ButtonRelease-1>", self._stop_drag)

        self.mic_btn = ctk.CTkButton(
            outer,
            text="🎙️ 说话",
            width=76,
            height=33,
            corner_radius=9,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color=CLR_PRIMARY_BG,
            hover_color=CLR_PRIMARY_HOVER,
            text_color="#FFFFFF",
            command=self.ble.toggle_pc_recording,
        )
        self.mic_btn.grid(row=1, column=0, padx=(12, 6), pady=(3, 4))

        self.bar_entry = ctk.CTkEntry(
            outer,
            height=33,
            corner_radius=9,
            fg_color=CLR_ENTRY_BG,
            border_color=CLR_ENTRY_BORDER,
            font=ctk.CTkFont(size=13),
            placeholder_text="按住【语音键】说话松手即上屏 · [OK]回车发送 · [返回]撤回 · [←→]切窗口",
        )
        self.bar_entry.grid(row=1, column=2, padx=4, pady=(3, 4), sticky="ew")
        self.bar_entry.bind("<Button-1>", self._focus_entry_for_edit, add="+")
        self.bar_entry.bind("<Return>", lambda e: self._trigger_enter_or_send())

        self.fire_btn = ctk.CTkButton(
            outer,
            text="⏎ 发送 (OK)",
            width=96,
            height=33,
            corner_radius=9,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=CLR_SOFT_ACCENT_BG,
            hover_color=CLR_SOFT_ACCENT_HOVER,
            text_color=CLR_SOFT_ACCENT_TEXT,
            command=self._trigger_enter_or_send,
        )
        self.fire_btn.grid(row=1, column=3, padx=(4, 3), pady=(3, 4))

        self.clear_btn = ctk.CTkButton(
            outer,
            text="⌫",
            width=32,
            height=33,
            corner_radius=9,
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=lambda: self._execute_remote_button("back"),
        )
        self.clear_btn.grid(row=1, column=4, padx=2, pady=(3, 4))

        ctl_box = ctk.CTkFrame(outer, fg_color="transparent", border_width=0)
        ctl_box.grid(row=1, column=5, padx=(2, 10), pady=(3, 4))

        ctk.CTkButton(
            ctl_box,
            text="按键",
            width=48,
            height=33,
            corner_radius=9,
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            font=ctk.CTkFont(size=12),
            command=self.open_key_binder_window,
        ).pack(side="left", padx=(0, 3))

        self.theme_btn = ctk.CTkButton(
            ctl_box,
            text="🌙" if ctk.get_appearance_mode().lower() == "light" else "☀️",
            width=30,
            height=33,
            corner_radius=9,
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=self.toggle_light_dark,
        )
        self.theme_btn.pack(side="left", padx=(0, 3))

        ctk.CTkButton(
            ctl_box,
            text="⚙",
            width=30,
            height=33,
            corner_radius=9,
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=self.toggle_settings_popup,
        ).pack(side="left", padx=(0, 3))

        ctk.CTkButton(
            ctl_box,
            text="—",
            width=28,
            height=33,
            corner_radius=9,
            fg_color=CLR_SEC_BTN_BG,
            hover_color=CLR_SEC_BTN_HOVER,
            text_color=CLR_SEC_BTN_TEXT,
            command=self.hide_bar_to_tray,
        ).pack(side="left")

        self.level_bar = ctk.CTkProgressBar(
            outer, height=2, corner_radius=1, fg_color=CLR_LEVEL_TRACK, progress_color="#3B6EF6"
        )
        self.level_bar.grid(row=2, column=0, columnspan=6, padx=14, pady=(0, 3), sticky="ew")
        self.level_bar.set(0.0)

    def _refresh_dwm_chrome(self) -> None:
        is_dark = ctk.get_appearance_mode().lower() == "dark"
        try:
            bar_hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            apply_win11_window_chrome(bar_hwnd, is_dark=is_dark, rounded_floating=True)
        except Exception:
            pass
        if hasattr(self, "settings_popup"):
            try:
                pop_hwnd = (
                    ctypes.windll.user32.GetParent(self.settings_popup.winfo_id())
                    or self.settings_popup.winfo_id()
                )
                apply_win11_window_chrome(pop_hwnd, is_dark=is_dark, rounded_floating=False)
            except Exception:
                pass

    def apply_theme(self, mode: str) -> None:
        """实时切换 Light / Dark / System 外观主题，无需重启程序。"""
        if self._quitting:
            return
        if mode not in ("light", "dark", "system"):
            mode = "light"
        self.settings.appearance_mode = mode
        self.settings.save()
        ctk.set_appearance_mode(mode)
        if self._quitting or not self.winfo_exists():
            return
        cur_effective = ctk.get_appearance_mode().lower()
        self.theme_btn.configure(text="🌙" if cur_effective == "light" else "☀️")
        if hasattr(self, "settings_popup") and hasattr(self.settings_popup, "theme_menu"):
            self.settings_popup.theme_menu.set(
                THEME_LABELS_REV.get(mode, "☀️ 浅色模式 (Light)")
            )
        self._refresh_dwm_chrome()

    def toggle_light_dark(self) -> None:
        cur_effective = ctk.get_appearance_mode().lower()
        next_mode = "dark" if cur_effective == "light" else "light"
        self.apply_theme(next_mode)

    def _position_bar_initial(self) -> None:
        if self.settings.bar_x is not None and self.settings.bar_y is not None:
            self.geometry(
                f"{self.BAR_WIDTH}x{self.BAR_HEIGHT}+{self.settings.bar_x}+{self.settings.bar_y}"
            )
        else:
            self.dock_above_taskbar()

    def dock_above_taskbar(self) -> None:
        left, top, right, bottom = get_work_area()
        x = left + ((right - left) - self.BAR_WIDTH) // 2
        y = bottom - self.BAR_HEIGHT - 6
        self.settings.bar_x = x
        self.settings.bar_y = y
        self.settings.save()
        self.geometry(f"{self.BAR_WIDTH}x{self.BAR_HEIGHT}+{x}+{y}")
        self.deiconify()
        self.attributes("-topmost", True)

    def _ensure_bar_visible(self) -> None:
        try:
            self.deiconify()
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            ctypes.windll.user32.ShowWindow(hwnd, 5)
            self._refresh_dwm_chrome()
            self.attributes("-topmost", True)
            self.lift()
        except Exception:
            pass

    def relaunch_as_admin(self, _event=None) -> None:
        if is_running_as_admin():
            return
        if is_frozen_exe():
            exe_path = str(Path(sys.executable).resolve())
            res = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", exe_path, "", str(get_exe_dir()), 1
            )
        else:
            pyw = str(Path(sys.executable).with_name("pythonw.exe"))
            if not Path(pyw).exists():
                pyw = sys.executable
            script = f'"{Path(__file__).resolve()}"'
            workdir = str(Path(__file__).resolve().parent)
            res = ctypes.windll.shell32.ShellExecuteW(None, "runas", pyw, script, workdir, 1)
        if int(res) > 32:
            self.quit_app()

    def open_key_binder_window(self) -> None:
        if not is_running_as_admin():
            self.relaunch_as_admin()
            return
        self.settings_popup.deiconify()
        self.settings_popup.update_idletasks()
        self._refresh_dwm_chrome()
        self.settings_popup.lift()
        self.settings_popup.tabs.set("🎮 遥控器按键配置")

    def start_key_learning(self, role: str = "ok") -> None:
        if not is_running_as_admin():
            self.relaunch_as_admin()
            return
        self.remote_keys.start_learning_mode(role=role, duration_sec=15.0)
        role_cn = ROLE_DISPLAY_NAMES.get(role, role)
        msg = f"👉 请在 15 秒内按下遥控器上的【{role_cn}】进行绑定..."
        self.hint_label.configure(text=msg, text_color=CLR_AMBER)
        self.settings_popup.live_key_banner.configure(text=msg, text_color=CLR_AMBER)
        self._post_log(msg)

    def reset_key_bindings(self) -> None:
        self.remote_keys.reset_bindings()
        self.settings.key_actions = dict(DEFAULT_KEY_ACTIONS)
        self.settings.custom_key_sigs.clear()
        self.settings.learned_ok_signature = ""
        self.settings.learned_back_signature = ""
        self.settings.save()
        for role, menu in self.settings_popup.action_menus.items():
            act_id = DEFAULT_KEY_ACTIONS.get(role, "none")
            menu.set(ACTION_CHOICES_REV.get(act_id, "不执行动作 (禁用)"))
        for badge in self.settings_popup.sig_badges.values():
            badge.configure(text="默认键码", text_color=CLR_TEXT_SUBTLE)
        self.settings_popup.live_key_banner.configure(
            text="✅ 已恢复默认【方案一 + 方案四】全套按键配置", text_color=CLR_GREEN
        )

    def _focus_entry_for_edit(self, _event=None) -> None:
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            ctypes.windll.user32.SetForegroundWindow(hwnd)
            self.focus_force()
            self.bar_entry.focus_set()
        except Exception:
            pass

    def _start_drag(self, event) -> None:
        self._drag_offset_x = event.x_root - self.winfo_x()
        self._drag_offset_y = event.y_root - self.winfo_y()

    def _on_drag(self, event) -> None:
        nx = event.x_root - self._drag_offset_x
        ny = event.y_root - self._drag_offset_y
        self.geometry(f"{self.BAR_WIDTH}x{self.BAR_HEIGHT}+{nx}+{ny}")

    def _stop_drag(self, _event) -> None:
        self.settings.bar_x = self.winfo_x()
        self.settings.bar_y = self.winfo_y()
        self.settings.save()

    def _track_target_window(self) -> None:
        try:
            if not self.alt_tab.is_active:
                fg = user32.GetForegroundWindow()
                if is_valid_external_target(fg, self.own_pid):
                    if fg != self.last_target_hwnd:
                        self.last_target_hwnd = fg
                    title = get_window_title(fg)
                    if title:
                        short = title if len(title) <= 22 else (title[:21] + "…")
                        if short != self.last_target_title:
                            self.last_target_title = short
                            self.target_label.configure(text=f"🎯 目标：{short}")
        except Exception:
            pass

        if not self._quitting:
            self.after(150, self._track_target_window)

    def _warmup_model_worker(self) -> None:
        if self.settings.stt_engine != "sensevoice":
            return
        try:
            if not self.stt.is_sensevoice_downloaded():
                self._post_log("正在下载本地 SenseVoice 离线模型...")
                self.stt.ensure_sensevoice_model()
            self.stt._get_sensevoice_recognizer(self.settings.language)
        except Exception as exc:
            self._post_log(f"模型加载提示: {exc}")

    def _handle_utterance_worker(
        self, pcm: array.array, sample_rate: int, duration: float
    ) -> None:
        self.last_wav_bytes = pcm16_to_wav_bytes(pcm, sample_rate)
        t0 = time.perf_counter()
        try:
            text = self.stt.transcribe(
                pcm=pcm,
                sample_rate=sample_rate,
                engine=self.settings.stt_engine,
                language=self.settings.language,
                api_base_url=self.settings.api_base_url,
                api_key=self.settings.api_key,
                api_model=self.settings.api_model,
            )
            cost = time.perf_counter() - t0
            if not text:
                self._fire_after_next_stt = False
                self._post_log(f"未识别到有效语音 ({duration:.1f}s)")
                self.ui_queue.put(("rec_state", (False, "未听清")))
                return

            self.ui_queue.put(("stt_ready", (text, duration, cost)))
        except Exception as exc:
            self._fire_after_next_stt = False
            self._post_log(f"识别失败: {exc}")
            self.ui_queue.put(("rec_state", (False, "识别失败")))

    def _is_sandbox_focused(self) -> bool:
        try:
            fw = self.focus_get()
            inner = getattr(self.settings_popup.sandbox_entry, "_entry", None)
            return fw in (self.settings_popup.sandbox_entry, inner)
        except Exception:
            return False

    def _trigger_enter_or_send(self) -> None:
        """执行【回车发送】动作。"""
        if self._is_recording:
            self._fire_after_next_stt = True
            self.ble.toggle_pc_recording()
            return

        if self._is_sandbox_focused():
            pending = self.bar_entry.get().strip()
            if pending:
                self.settings_popup.sandbox_entry.insert("insert", pending)
                self.bar_entry.delete(0, "end")
            sent_txt = self.settings_popup.sandbox_entry.get()
            self.settings_popup.sandbox_entry.delete(0, "end")
            self.last_injected_len = 0
            self.settings_popup.live_key_banner.configure(
                text=f"⏎ 测试框已回车发送：{sent_txt or '(空行回车)'}",
                text_color="#10B981",
            )
            self.hint_label.configure(text="⏎ 测试框已回车发送！", text_color="#10B981")
            return

        current_text = self.bar_entry.get().strip()
        if current_text:
            inject_text(
                text=current_text,
                mode=self.settings.inject_mode,
                also_copy=self.settings.also_copy_clipboard,
                auto_enter=True,
                target_hwnd=self.last_target_hwnd,
                own_pid=self.own_pid,
            )
            self.bar_entry.delete(0, "end")
            self.last_injected_len = 0
            self.hint_label.configure(text="⏎ 已输出并回车发送！", text_color="#10B981")
        else:
            ok = send_enter_to_target(
                target_hwnd=self.last_target_hwnd, own_pid=self.own_pid
            )
            self.last_injected_len = 0
            if ok:
                self.hint_label.configure(
                    text=f"⏎ 已在 [{self.last_target_title[:10]}] 回车发送！",
                    text_color="#10B981",
                )
                self._post_log(f"已向 [{self.last_target_title}] 发送 Enter 回车")

    def _undo_last_speech_or_clear(self) -> None:
        """执行方案一【返回键】：优先撤回刚语音上屏的整句话，否则单字退格。"""
        if self.bar_entry.get().strip():
            self.bar_entry.delete(0, "end")
            self.hint_label.configure(text="🗑️ 已清空栏内文字", text_color="#F59E0B")
            return

        if self._is_sandbox_focused():
            cur = self.settings_popup.sandbox_entry.get()
            n = self.last_injected_len if 0 < self.last_injected_len <= len(cur) else (1 if cur else 0)
            if n > 0:
                self.settings_popup.sandbox_entry.delete(len(cur) - n, "end")
            self.last_injected_len = 0
            self.hint_label.configure(text=f"⏪ 已撤回 {n} 个字", text_color="#F59E0B")
            return

        if self.last_injected_len > 0:
            n = self.last_injected_len
            self.last_injected_len = 0
            send_backspaces(n, target_hwnd=self.last_target_hwnd, own_pid=self.own_pid)
            self.hint_label.configure(text=f"⏪ 已整句撤回刚说的 {n} 个字！", text_color="#F59E0B")
            self._post_log(f"返回键触发：已整句退格撤回 {n} 个字符")
        else:
            send_backspaces(1, target_hwnd=self.last_target_hwnd, own_pid=self.own_pid)
            self.hint_label.configure(text="⌫ 退格删除 1 字", text_color="#94A3B8")

    def _backspace_single_char(self) -> None:
        """执行【每次退格删除 1 个字】模式。"""
        if self.bar_entry.get():
            cur = self.bar_entry.get()
            self.bar_entry.delete(len(cur) - 1, "end")
            self.hint_label.configure(text="⌫ 已删栏内 1 字", text_color="#94A3B8")
            return

        if self._is_sandbox_focused():
            cur = self.settings_popup.sandbox_entry.get()
            if cur:
                self.settings_popup.sandbox_entry.delete(len(cur) - 1, "end")
            if self.last_injected_len > 0:
                self.last_injected_len -= 1
            self.hint_label.configure(text="⌫ 测试框已删 1 字", text_color="#94A3B8")
            return

        send_backspaces(1, target_hwnd=self.last_target_hwnd, own_pid=self.own_pid)
        if self.last_injected_len > 0:
            self.last_injected_len -= 1
        self.hint_label.configure(text="⌫ 退格删除 1 字", text_color="#94A3B8")

    def _execute_remote_button(self, role: str) -> None:
        """根据方案一 + 方案四配置表执行对应遥控器按键动作。"""
        # 如果正处于 Alt+Tab 选窗悬停状态，按 OK 键直接确认落入选中窗口！
        if self.alt_tab.is_active:
            if role == "ok":
                self.alt_tab.confirm_now()
                self.hint_label.configure(text="🪟 已确认切入选中窗口！", text_color="#10B981")
                return
            if role == "back":
                self.alt_tab.cancel_or_release()
                self.hint_label.configure(text="已取消选窗", text_color="#94A3B8")
                return

        if role == "vol_up":
            tap_vk(VK_VOLUME_UP)
            return
        if role == "vol_down":
            tap_vk(VK_VOLUME_DOWN)
            return

        action_id = self.settings.key_actions.get(role, DEFAULT_KEY_ACTIONS.get(role, "none"))
        if action_id == "none":
            return

        if action_id == "enter_send":
            self._trigger_enter_or_send()
        elif action_id == "undo_last_speech":
            self._undo_last_speech_or_clear()
        elif action_id == "backspace_one":
            self._backspace_single_char()
        elif action_id == "ctrl_z":
            if not is_valid_external_target(user32.GetForegroundWindow(), self.own_pid) and self.last_target_hwnd:
                from text_injector import activate_window
                activate_window(self.last_target_hwnd)
                time.sleep(0.02)
            tap_combo(VK_CONTROL, VK_Z)
            self.last_injected_len = 0
            self.hint_label.configure(text="↩️ 已执行撤销 (Ctrl+Z)", text_color="#F59E0B")
        elif action_id == "win_switch_next":
            self.alt_tab.step(backward=False)
            self.hint_label.configure(
                text="🪟 切换窗口 → (连按左右挑窗口，按OK或停顿自动进入)", text_color="#60A5FA"
            )
        elif action_id == "win_switch_prev":
            self.alt_tab.step(backward=True)
            self.hint_label.configure(
                text="🪟 切换窗口 ← (连按左右挑窗口，按OK或停顿自动进入)", text_color="#60A5FA"
            )
        elif action_id == "scroll_up":
            send_mouse_wheel(120 * max(1, self.settings.scroll_lines))
            self.hint_label.configure(text="⬆️ 滚轮向上翻页", text_color="#94A3B8")
        elif action_id == "scroll_down":
            send_mouse_wheel(-120 * max(1, self.settings.scroll_lines))
            self.hint_label.configure(text="⬇️ 滚轮向下翻页", text_color="#94A3B8")
        elif action_id == "tab_next":
            tap_combo(VK_CONTROL, VK_TAB)
            self.hint_label.configure(text="📑 切换右标签页", text_color="#60A5FA")
        elif action_id == "tab_prev":
            tap_combo(VK_CONTROL, VK_SHIFT, VK_TAB)
            self.hint_label.configure(text="📑 切换左标签页", text_color="#60A5FA")
        elif action_id == "task_view":
            tap_combo(VK_LWIN, VK_TAB)
            self.hint_label.configure(text="🖥️ 已呼出全局任务视图", text_color="#60A5FA")
        elif action_id == "arrow_left":
            tap_vk(VK_LEFT)
        elif action_id == "arrow_right":
            tap_vk(VK_RIGHT)
        elif action_id == "arrow_up":
            tap_vk(VK_UP)
        elif action_id == "arrow_down":
            tap_vk(VK_DOWN)
        elif action_id == "focus_ai":
            self.settings.custom_ai_path = self.settings_popup.custom_ai_entry.get().strip()
            found = focus_or_launch_ai_client(
                preset_code=self.settings.preferred_ai_client,
                custom_ai_path=self.settings.custom_ai_path,
                own_pid=self.own_pid,
            )
            ai_name = AI_PRESET_CODE_TO_LABEL.get(self.settings.preferred_ai_client, "AI")
            self.hint_label.configure(
                text=f"🏠 已唤起 {ai_name[:10]}：{found[:12]}" if found else f"🏠 未找到已打开的 [{ai_name[:12]}] 窗口",
                text_color="#34D399" if found else "#F59E0B",
            )
        elif action_id == "focus_browser":
            found = focus_or_launch_app(
                exe_keywords=("msedge", "chrome", "firefox", "arc", "brave", "quark"),
                title_keywords=("edge", "chrome", "firefox"),
                fallback_launch="https://www.bing.com",
                own_pid=self.own_pid,
            )
            self.hint_label.configure(
                text=f"🌐 已唤起浏览器：{found[:12]}" if found else "🌐 正在打开浏览器...",
                text_color="#34D399",
            )
        elif action_id == "focus_chat":
            found = focus_or_launch_app(
                exe_keywords=("wechat", "weixin", "qq", "feishu", "lark", "dingtalk", "telegram"),
                title_keywords=("微信", "wechat", "飞书", "钉钉", "qq"),
                fallback_launch=self.settings.custom_app_target,
                own_pid=self.own_pid,
            )
            self.hint_label.configure(
                text=f"💬 已唤起聊天/常用：{found[:12]}" if found else "💬 未找到目标软件",
                text_color="#34D399" if found else "#F59E0B",
            )
        elif action_id == "focus_custom":
            kw = (self.settings.custom_app_target or "notepad.exe").strip()
            found = focus_or_launch_app(
                exe_keywords=(kw.lower().replace(".exe", ""),),
                title_keywords=(kw.lower(),),
                fallback_launch=kw,
                own_pid=self.own_pid,
            )
            self.hint_label.configure(text=f"🚀 已唤起：{found or kw}", text_color="#34D399")
        elif action_id == "vol_mute":
            tap_vk(VK_VOLUME_MUTE)
            self.hint_label.configure(text="🔇 静音切换", text_color="#94A3B8")

    def fire_bar_text(self) -> None:
        text = self.bar_entry.get()
        if not text.strip():
            return

        if self._is_sandbox_focused():
            self.settings_popup.sandbox_entry.insert("insert", text)
            if self.settings.also_copy_clipboard:
                try:
                    pyperclip.copy(text)
                except Exception:
                    pass
            self.last_injected_len = len(text)
            self.bar_entry.delete(0, "end")
            self.hint_label.configure(text=f"✅ 已上屏测试框：{text[:14]}", text_color="#10B981")
            return

        ok = inject_text(
            text=text,
            mode=self.settings.inject_mode,
            also_copy=self.settings.also_copy_clipboard,
            auto_enter=self.settings.auto_enter,
            target_hwnd=self.last_target_hwnd,
            own_pid=self.own_pid,
        )
        if ok:
            self.last_injected_len = len(text)
            self.bar_entry.delete(0, "end")
            ts = datetime.now().strftime("%H:%M:%S")
            self.settings_popup.history_box.insert(
                "end", f"[{ts}] 输入至 [{self.last_target_title}]:\n{text}\n\n"
            )
            self.settings_popup.history_box.see("end")
            self._post_log(f"已上屏至 [{self.last_target_title}]: {text}")
        else:
            self.hint_label.configure(text="❌ 输出失败，请先点击外部目标输入框", text_color="#EF4444")

    def _post_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        try:
            log_p = get_data_dir() / "app_debug.log"
            with open(log_p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        self.ui_queue.put(("log", line))

    def _poll_ui_queue(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self.settings_popup.log_box.insert("end", str(payload) + "\n")
                    self.settings_popup.log_box.see("end")

                elif kind == "conn":
                    ok, info = payload  # type: ignore[misc]
                    self._is_connected = bool(ok)
                    if ok:
                        self.conn_label.configure(
                            text="⠿ ● G9N9N 已就绪", text_color=CLR_GREEN
                        )
                    else:
                        self.conn_label.configure(
                            text=f"⠿ ● {info}", text_color=CLR_AMBER
                        )
                    self._refresh_tray_icon()

                elif kind == "rec_state":
                    rec, mode_text = payload  # type: ignore[misc]
                    self._is_recording = bool(rec)
                    if rec:
                        if self.alt_tab.is_active:
                            self.alt_tab.confirm_now()
                        self.deiconify()
                        self.attributes("-topmost", True)
                        self.mic_btn.configure(
                            text="🔴 收音中", fg_color="#DC2626", hover_color="#B91C1C"
                        )
                        self.level_bar.configure(progress_color="#EF4444")
                        self.hint_label.configure(text=f"🎙️ {mode_text}", text_color=CLR_RED)
                    else:
                        self.mic_btn.configure(
                            text="🎙️ 说话", fg_color="#2563EB", hover_color="#1D4ED8"
                        )
                        self.level_bar.configure(progress_color="#3B82F6")
                        self.level_bar.set(0.0)
                        if "正在识别" in str(mode_text):
                            self.hint_label.configure(text="⚡ 正在识别语音...", text_color=CLR_BLUE)
                    self._refresh_tray_icon()

                elif kind == "level":
                    self.level_bar.set(float(payload))  # type: ignore[arg-type]

                elif kind == "stt_ready":
                    text, dur, cost = payload  # type: ignore[misc]
                    self._post_log(f"识别完成 ({cost*1000:.0f}ms): {text}")

                    auto_send_enter = self._fire_after_next_stt or self.settings.auto_enter
                    self._fire_after_next_stt = False

                    if not self.settings.hold_in_bar_until_ok:
                        self.bar_entry.delete(0, "end")
                        self.bar_entry.insert(0, text)
                        orig_enter = self.settings.auto_enter
                        self.settings.auto_enter = auto_send_enter
                        try:
                            self.fire_bar_text()
                        finally:
                            self.settings.auto_enter = orig_enter
                        if auto_send_enter:
                            self.last_injected_len = 0
                        preview = text if len(text) <= 13 else (text[:12] + "…")
                        self.hint_label.configure(
                            text=f"✅ 已上屏：{preview} · [OK]回车 · [返回]撤回",
                            text_color=CLR_GREEN,
                        )
                    else:
                        self.bar_entry.insert("end", text)
                        self.deiconify()
                        self.attributes("-topmost", True)
                        self.hint_label.configure(
                            text=f"✨ 已暂存 ({cost*1000:.0f}ms) · 按【OK键】输出发送",
                            text_color=CLR_GREEN,
                        )

                elif kind == "raw_key":
                    sig, key_name, is_trunc = payload  # type: ignore[misc]
                    self.settings_popup.live_key_banner.configure(
                        text=f"🟢 捕获遥控器按键：{key_name}  [{sig}]",
                        text_color=CLR_GREEN,
                    )
                    if is_trunc:
                        self.settings_popup.mode_note_label.configure(
                            text="⚡ 当前处于免重启脉冲模式（按键统一触发回车发送）；重启一次 Windows 后将自动解锁上下左右/返回/专键独立功能！",
                            text_color=CLR_AMBER,
                        )
                    else:
                        self.settings_popup.mode_note_label.configure(
                            text="✅ 完整多按键模式已激活：上下滚轮、左右切窗、返回撤回、底部专键唤起软件已全部生效！",
                            text_color=CLR_GREEN,
                        )

                elif kind == "learned_key":
                    role, sig = payload  # type: ignore[misc]
                    if not sig.endswith(":PULSE"):
                        self.settings.custom_key_sigs[role] = sig
                        self.settings.save()
                        if role in self.settings_popup.sig_badges:
                            self.settings_popup.sig_badges[role].configure(
                                text=f"[{sig}]", text_color=CLR_GREEN
                            )
                    role_cn = ROLE_DISPLAY_NAMES.get(role, role)
                    ok_msg = f"✅ 已绑定【{role_cn}】-> [{sig}]"
                    self.hint_label.configure(text=ok_msg, text_color=CLR_GREEN)
                    self.settings_popup.live_key_banner.configure(text=ok_msg, text_color=CLR_GREEN)

                elif kind == "remote_btn":
                    self._execute_remote_button(str(payload))

                elif kind == "alt_tab_done":
                    self.after(80, self._track_target_window)
                    self.hint_label.configure(
                        text=f"🪟 已切入窗口：{self.last_target_title[:14]}", text_color=CLR_GREEN
                    )

                elif kind == "etw_status":
                    st, _msg = payload  # type: ignore[misc]
                    if st == "need_admin":
                        self.hint_label.configure(
                            text="🔑 点此授予管理员权限以启用遥控器实体键",
                            text_color=CLR_AMBER,
                            cursor="hand2",
                        )
                        self.hint_label.bind("<Button-1>", self.relaunch_as_admin)
                    elif st == "ready":
                        self.hint_label.configure(
                            text="✅ 松开[语音键]上屏 · [OK]回车 · [←→]切窗 · [↑↓]滚轮",
                            text_color=CLR_GREEN,
                        )

        except queue.Empty:
            pass

        if not self._quitting:
            self.after(35, self._poll_ui_queue)

    def toggle_settings_popup(self) -> None:
        if self.settings_popup.winfo_viewable():
            self.settings_popup.withdraw()
        else:
            self.settings_popup.deiconify()
            self.settings_popup.update_idletasks()
            self._refresh_dwm_chrome()
            self.settings_popup.lift()

    def play_last_audio(self) -> None:
        if not self.last_wav_bytes:
            self._post_log("暂无录音可回放")
            return
        winsound.PlaySound(self.last_wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)

    def _setup_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("显示/隐藏 任务栏语音输入条", self.toggle_bar_visibility, default=True),
            pystray.MenuItem("☀️/🌙 切换 浅色/深色 主题", lambda icon, item: self.after(0, self.toggle_light_dark)),
            pystray.MenuItem("🎮 遥控器全按键配置", lambda icon, item: self.after(0, self.open_key_binder_window)),
            pystray.MenuItem("📍 重置到任务栏正上方", lambda icon, item: self.after(0, self.dock_above_taskbar)),
            pystray.MenuItem("⚙️ 语音与偏好设置", lambda icon, item: self.after(0, self.toggle_settings_popup)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("彻底退出", self.quit_app),
        )
        self._tray_icon = pystray.Icon(
            "g9n9n_taskbar_voice",
            create_tray_icon_image(False, False),
            "G9N9N 任务栏语音助手 (方案一+方案四)",
            menu,
        )
        threading.Thread(target=self._tray_icon.run, daemon=True, name="TrayThread").start()

    def _refresh_tray_icon(self) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.icon = create_tray_icon_image(
                    self._is_recording, self._is_connected
                )
            except Exception:
                pass

    def toggle_bar_visibility(self, icon=None, item=None) -> None:
        def _do():
            if self.winfo_viewable():
                self.withdraw()
            else:
                self.deiconify()
                self.attributes("-topmost", True)
                self.lift()

        self.after(0, _do)

    def hide_bar_to_tray(self) -> None:
        self.withdraw()
        self._post_log("输入栏已收起至右下角任务栏托盘")

    def quit_app(self, icon=None, item=None) -> None:
        self._quitting = True
        self.alt_tab.cancel_or_release()
        self.hotkey.stop()
        self.remote_keys.stop()
        self.ble.stop_background()
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        self.after(0, self.destroy)


def _close_previous_instances() -> None:
    """启动前自动查找并关闭已有的旧实例窗口，兼容单文件 EXE 与源码模式，避免蓝牙双开冲突。"""
    try:
        old_hwnd = user32.FindWindowW(None, "G9N9N 语音输入栏")
        if old_hwnd:
            old_pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(old_hwnd, ctypes.byref(old_pid))
            if old_pid.value and old_pid.value != os.getpid():
                PROCESS_TERMINATE = 0x0001
                h_proc = ctypes.windll.kernel32.OpenProcess(
                    PROCESS_TERMINATE, False, old_pid.value
                )
                if h_proc:
                    ctypes.windll.kernel32.TerminateProcess(h_proc, 0)
                    ctypes.windll.kernel32.CloseHandle(h_proc)
                    time.sleep(0.25)
    except Exception:
        pass


def main() -> None:
    log_file = get_data_dir() / "app_runtime.log"
    if sys.stdout is None:
        sys.stdout = open(log_file, "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = sys.stdout

    _close_previous_instances()

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    app = TaskbarVoiceBarApp()
    app.mainloop()


if __name__ == "__main__":
    main()
