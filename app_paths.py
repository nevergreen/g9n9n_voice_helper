"""
统一运行路径管理模块 (同时兼容 Python 源码运行与 PyInstaller 单文件 EXE 运行)
当打包为单文件 EXE 时，配置与离线语音模型默认保存在 %LOCALAPPDATA%\\G9N9NVoiceHelper 下，
这样用户把单个 EXE 拖到桌面或任意文件夹都能直接运行，不会丢失配置或重复下载模型。
"""

from __future__ import annotations

import os
from pathlib import Path
import sys


def is_frozen_exe() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_exe_dir() -> Path:
    if is_frozen_exe():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_data_dir() -> Path:
    """持久化数据目录（存放 config.json、日志及离线模型）。"""
    if is_frozen_exe():
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            d = Path(base) / "G9N9NVoiceHelper"
            d.mkdir(parents=True, exist_ok=True)
            return d
        return get_exe_dir()
    return Path(__file__).resolve().parent


def get_models_dir() -> Path:
    """优先查找 EXE 同级目录下的 models/sensevoice，其次使用 %LOCALAPPDATA%\\G9N9NVoiceHelper\\models\\sensevoice。"""
    local_candidate = get_exe_dir() / "models" / "sensevoice"
    if (local_candidate / "model.int8.onnx").exists():
        return local_candidate
    data_models = get_data_dir() / "models" / "sensevoice"
    return data_models
