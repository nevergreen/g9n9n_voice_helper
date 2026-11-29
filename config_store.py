"""
持久化应用配置存储模块
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json

from app_paths import IS_MAC, get_data_dir

CONFIG_PATH = get_data_dir() / "config.json"
DEFAULT_CUSTOM_TARGET = "TextEdit" if IS_MAC else "notepad.exe"

# 默认遥控器按键功能分配（方案一 + 方案四）
DEFAULT_KEY_ACTIONS: dict[str, str] = {
    "ok": "enter_send",          # 中间 OK 键：回车发送
    "back": "undo_last_speech",  # 返回键：撤回刚说的整句话 / 退格删字
    "up": "scroll_up",           # 上键：鼠标滚轮向上翻页
    "down": "scroll_down",       # 下键：鼠标滚轮向下翻页
    "left": "win_switch_prev",   # 左键：切换上一个窗口 (Alt+Shift+Tab)
    "right": "win_switch_next",  # 右键：切换下一个窗口 (Alt+Tab)
    "home": "focus_ai",          # 主页键：一键唤起 AI / 编辑器窗口
    "youtube": "focus_browser",  # YouTube 键：一键唤起浏览器
    "netflix": "focus_chat",     # Netflix 键：一键唤起微信 / 聊天软件
    "mute": "vol_mute",          # 静音键
}


@dataclass
class AppSettings:
    # 界面外观主题: "light" (默认浅色) | "dark" (深色) | "system" (跟随系统)
    appearance_mode: str = "light"
    stt_engine: str = "sensevoice"
    language: str = "zh"
    inject_mode: str = "unicode"
    hold_in_bar_until_ok: bool = False
    ok_key_sends_enter: bool = True
    back_key_clears_bar: bool = True
    also_copy_clipboard: bool = True
    auto_enter: bool = False
    smart_toggle: bool = False
    mic_gain: float = 3.5
    scroll_lines: int = 4  # 每次按上下键滚动格数 (1格=120 wheel delta)
    global_hotkey: str = "F8"
    always_on_top: bool = True
    bar_x: int | None = None
    bar_y: int | None = None
    # 按键功能映射表 (role -> action_id)
    key_actions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_KEY_ACTIONS))
    # 用户通过“🎯绑键”自定义的按键硬件特征覆盖 (role -> "002B:xxxx")
    custom_key_sigs: dict[str, str] = field(default_factory=dict)
    # 方案四自定义窗口关键词或启动路径（可选补充）
    custom_app_target: str = DEFAULT_CUSTOM_TARGET
    # 主页键 (Home) 指定唤起的 AI 客户端预设代号 (如 "auto", "antigravity", "doubao", "chatgpt", "claude", "yuanbao", "kimi", "deepseek", "cursor_vscode", "custom_ai")
    preferred_ai_client: str = "auto"
    # 用户可选指定的 AI 客户端 .exe / .app 路径或专属启动网址（未运行该客户端时可自动启动它）
    custom_ai_path: str = ""
    # 缓存最近成功连接的 G9N9N 蓝牙标识符（加速 macOS CoreBluetooth / Windows 休眠唤醒重连）
    last_ble_device_id: str = ""
    # 兼容旧字段
    learned_ok_signature: str = ""
    learned_back_signature: str = ""
    api_base_url: str = "https://api.siliconflow.cn/v1"
    api_key: str = ""
    api_model: str = "FunAudioLLM/SenseVoiceSmall"

    @classmethod
    def load(cls) -> "AppSettings":
        if CONFIG_PATH.exists():
            try:
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
                filtered = {k: v for k, v in raw.items() if k in valid_keys}
                merged_actions = dict(DEFAULT_KEY_ACTIONS)
                if isinstance(filtered.get("key_actions"), dict):
                    merged_actions.update(filtered["key_actions"])
                filtered["key_actions"] = merged_actions
                if not isinstance(filtered.get("custom_key_sigs"), dict):
                    filtered["custom_key_sigs"] = {}
                inst = cls(**filtered)
                # 迁移旧版单键绑定
                if inst.learned_ok_signature and "ok" not in inst.custom_key_sigs:
                    inst.custom_key_sigs["ok"] = inst.learned_ok_signature
                if inst.learned_back_signature and "back" not in inst.custom_key_sigs:
                    inst.custom_key_sigs["back"] = inst.learned_back_signature
                return inst
            except Exception:
                pass
        settings = cls()
        settings.save()
        return settings

    def save(self) -> None:
        try:
            CONFIG_PATH.write_text(
                json.dumps(asdict(self), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
