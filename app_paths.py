"""
统一运行路径管理模块 (同时兼容 Windows 单文件 EXE、macOS .app 应用包与 Python 源码运行)
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


def is_frozen_exe() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> Path:
    """获取打包内嵌资源目录（如 assets/modern_theme.json 或预置离线模型）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    if IS_MAC and is_frozen_exe():
        # PyInstaller macOS .app: Contents/MacOS/<exe> -> Contents/Resources
        res_dir = Path(sys.executable).resolve().parent.parent / "Resources"
        if res_dir.exists():
            return res_dir
    return Path(__file__).resolve().parent


def get_exe_dir() -> Path:
    if is_frozen_exe():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_data_dir() -> Path:
    """持久化数据目录（存放 config.json、日志及下载的离线模型）。"""
    if IS_MAC:
        if is_frozen_exe():
            d = Path.home() / "Library" / "Application Support" / "G9N9NVoiceHelper"
            d.mkdir(parents=True, exist_ok=True)
            return d
        return Path(__file__).resolve().parent

    if is_frozen_exe():
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            d = Path(base) / "G9N9NVoiceHelper"
            d.mkdir(parents=True, exist_ok=True)
            return d
        return get_exe_dir()
    return Path(__file__).resolve().parent


def get_models_dir() -> Path:
    """优先查找安装包内嵌或同级目录下的离线模型，否则使用用户数据目录。"""
    for candidate_root in (get_bundle_dir(), get_exe_dir()):
        candidate = candidate_root / "models" / "sensevoice"
        if (candidate / "model.int8.onnx").exists():
            return candidate
    return get_data_dir() / "models" / "sensevoice"
