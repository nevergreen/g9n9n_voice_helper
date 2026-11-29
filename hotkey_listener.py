"""
跨平台全局快捷键监听入口 (Windows Win32 RegisterHotKey / macOS NSEvent Global Monitor)
"""

from __future__ import annotations

from platform_api import HOTKEY_PRESETS, PlatformGlobalHotkey as GlobalHotkeyListener

__all__ = ["HOTKEY_PRESETS", "GlobalHotkeyListener"]
