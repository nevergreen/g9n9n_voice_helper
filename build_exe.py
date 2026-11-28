"""
一键打包生成独立 Windows 单文件可执行程序 (G9N9N语音助手.exe)
- 自动绘制高清多尺寸应用图标 (assets/app_icon.ico)
- 内嵌 Windows UAC 管理员清单 (--uac-admin)，双击直接运行无需任何脚本或命令行黑框
- 自动将本地已下载好的离线语音模型同步至 %LOCALAPPDATA%\\G9N9NVoiceHelper\\models\\sensevoice，
  确保生成的单个 EXE 无论放到桌面还是任意目录都无需重新下载模型
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
ASSETS_DIR = ROOT / "assets"
ICON_PATH = ASSETS_DIR / "app_icon.ico"


def generate_icon() -> Path:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 深邃科技蓝绿渐变感圆角底板
    draw.rounded_rectangle((16, 16, 240, 240), radius=56, fill=(15, 23, 42, 255))
    draw.rounded_rectangle((22, 22, 234, 234), radius=52, outline=(16, 185, 129, 255), width=8)

    # 白色麦克风主体
    draw.rounded_rectangle((96, 54, 160, 142), radius=32, fill=(255, 255, 255, 255))
    draw.arc((70, 78, 186, 174), start=0, end=180, fill=(52, 211, 153, 255), width=14)
    draw.line((128, 174, 128, 204), fill=(52, 211, 153, 255), width=14)
    draw.line((92, 204, 164, 204), fill=(255, 255, 255, 255), width=14)

    img.save(
        ICON_PATH,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"[1/3] 已生成高清图标: {ICON_PATH}")
    return ICON_PATH


def sync_local_model_and_config() -> None:
    """将当前目录下已有的离线语音模型与配置同步到 %LOCALAPPDATA%\\G9N9NVoiceHelper，使 EXE 随处即开即用。"""
    local_appdata = os.environ.get("LOCALAPPDATA")
    if not local_appdata:
        return
    target_root = Path(local_appdata) / "G9N9NVoiceHelper"
    target_models = target_root / "models" / "sensevoice"
    src_models = ROOT / "models" / "sensevoice"

    if (src_models / "model.int8.onnx").exists() and not (target_models / "model.int8.onnx").exists():
        target_models.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_models / "model.int8.onnx", target_models / "model.int8.onnx")
        shutil.copy2(src_models / "tokens.txt", target_models / "tokens.txt")
        print(f"[2/3] 已同步离线语音模型至用户目录: {target_models}")
    else:
        print("[2/3] 离线语音模型已就绪")

    src_cfg = ROOT / "config.json"
    dst_cfg = target_root / "config.json"
    if src_cfg.exists() and not dst_cfg.exists():
        target_root.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_cfg, dst_cfg)


def build() -> Path:
    icon = generate_icon()
    sync_local_model_and_config()

    print("[3/3] 正在调用 PyInstaller 编译单文件 G9N9N语音助手.exe ...")
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--uac-admin",
        "--name",
        "G9N9N语音助手",
        "--icon",
        str(icon),
        "--add-data",
        f"{ASSETS_DIR};assets",
        "--collect-all",
        "customtkinter",
        "--collect-all",
        "sherpa_onnx",
        "--collect-all",
        "winrt",
        "--hidden-import",
        "pystray._win32",
        "--hidden-import",
        "PIL._tkinter_finder",
        str(ROOT / "app.py"),
    ]
    subprocess.run(cmd, cwd=str(ROOT), check=True)
    exe_out = ROOT / "dist" / "G9N9N语音助手.exe"
    if not exe_out.exists():
        raise FileNotFoundError(f"打包未生成目标文件: {exe_out}")
    size_mb = exe_out.stat().st_size / (1024 * 1024)
    print(f"构建成功！输出文件: {exe_out} ({size_mb:.1f} MB)")
    return exe_out


if __name__ == "__main__":
    build()
