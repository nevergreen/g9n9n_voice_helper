"""
一键打包生成独立 macOS 应用程序包 (G9N9N语音助手.app) 与安装镜像 (G9N9N语音助手-macOS.dmg)
特性：
- 自动绘制高清 Retina 多尺寸 macOS 圆角图标并生成 .icns
- 支持内嵌 SenseVoiceSmall 离线语音模型 (--bundle-model)，用户拖入 Applications 即开即用免下载
- 自动注入完整 macOS TCC 隐私权限声明 (蓝牙 / 输入监控 / 辅助功能 / AppleEvents) 至 Info.plist
- 自动执行 ad-hoc 深度重签名 (codesign --force --deep --sign -)，兼容 Apple Silicon 与 Intel Mac
- 自动封装带 Applications 拖拽快捷方式与首次运行说明的 .dmg 安装包
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
ASSETS_DIR = ROOT / "assets"
ICNS_PATH = ASSETS_DIR / "app_icon.icns"
APP_NAME = "G9N9N语音助手"
BUNDLE_ID = "com.nevergreen.g9n9n-voice-helper"


def _draw_master_icon(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(size * 0.08)
    rad = int(size * 0.22)
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad), radius=rad, fill=(15, 23, 42, 255)
    )
    in_pad = int(size * 0.105)
    draw.rounded_rectangle(
        (in_pad, in_pad, size - in_pad, size - in_pad),
        radius=int(size * 0.20),
        outline=(59, 110, 246, 255),
        width=max(4, int(size * 0.028)),
    )

    # 白色麦克风胶囊主体
    mx1, my1 = int(size * 0.375), int(size * 0.21)
    mx2, my2 = int(size * 0.625), int(size * 0.555)
    draw.rounded_rectangle(
        (mx1, my1, mx2, my2), radius=int(size * 0.125), fill=(255, 255, 255, 255)
    )
    stroke = max(4, int(size * 0.055))
    draw.arc(
        (int(size * 0.275), int(size * 0.305), int(size * 0.725), int(size * 0.68)),
        start=0,
        end=180,
        fill=(96, 165, 250, 255),
        width=stroke,
    )
    cx = size // 2
    draw.line(
        (cx, int(size * 0.68), cx, int(size * 0.795)),
        fill=(96, 165, 250, 255),
        width=stroke,
    )
    draw.line(
        (int(size * 0.36), int(size * 0.795), int(size * 0.64), int(size * 0.795)),
        fill=(255, 255, 255, 255),
        width=stroke,
    )
    return img


def generate_icns() -> Path:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    master = _draw_master_icon(1024)

    iconset_dir = ROOT / "build" / "app_icon.iconset"
    if iconset_dir.exists():
        shutil.rmtree(iconset_dir)
    iconset_dir.mkdir(parents=True, exist_ok=True)

    spec_sizes = [16, 32, 128, 256, 512]
    for sz in spec_sizes:
        master.resize((sz, sz), Image.Resampling.LANCZOS).save(
            iconset_dir / f"icon_{sz}x{sz}.png"
        )
        master.resize((sz * 2, sz * 2), Image.Resampling.LANCZOS).save(
            iconset_dir / f"icon_{sz}x{sz}@2x.png"
        )

    if shutil.which("iconutil"):
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset_dir), "-o", str(ICNS_PATH)],
            check=True,
        )
    else:
        master.save(ICNS_PATH, format="ICNS")

    print(f"[1/4] 已生成 macOS 高清图标: {ICNS_PATH}")
    return ICNS_PATH


def patch_info_plist_and_codesign(app_bundle: Path) -> None:
    plist_path = app_bundle / "Contents" / "Info.plist"
    if not plist_path.exists():
        raise FileNotFoundError(f"未找到 Info.plist: {plist_path}")

    with open(plist_path, "rb") as f:
        info = plistlib.load(f)

    info.update(
        {
            "CFBundleName": APP_NAME,
            "CFBundleDisplayName": APP_NAME,
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleShortVersionString": "1.2.0",
            "CFBundleVersion": "1.2.0",
            "LSMinimumSystemVersion": "12.0",
            "NSHighResolutionCapable": True,
            "NSBluetoothAlwaysUsageDescription": (
                "G9N9N语音助手需要蓝牙权限以连接 Chromecast Remote (G9N9N) 语音遥控器并接收实时麦克风音频。"
            ),
            "NSBluetoothPeripheralUsageDescription": (
                "G9N9N语音助手需要蓝牙权限以连接 Chromecast Remote 语音遥控器。"
            ),
            "NSInputMonitoringUsageDescription": (
                "G9N9N语音助手需要输入监控权限以响应遥控器的 OK、返回、方向与主页按键。"
            ),
            "NSAppleEventsUsageDescription": (
                "G9N9N语音助手用于一键唤起或切换指定的 AI 客户端与桌面应用窗口。"
            ),
            "NSMicrophoneUsageDescription": (
                "G9N9N语音助手用于接收蓝牙遥控器语音流并在本地离线识别为文字。"
            ),
        }
    )

    with open(plist_path, "wb") as f:
        plistlib.dump(info, f)

    if shutil.which("codesign"):
        subprocess.run(
            ["codesign", "--force", "--deep", "--sign", "-", str(app_bundle)],
            check=True,
        )
    print(f"[3/4] 已写入 macOS 隐私权限清单并完成重签名: {app_bundle.name}")


def package_dmg(app_bundle: Path, arch_suffix: str = "") -> Path:
    stage_dir = ROOT / "build" / "dmg_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    dst_app = stage_dir / app_bundle.name
    shutil.copytree(app_bundle, dst_app, symlinks=True)
    os.symlink("/Applications", stage_dir / "Applications")

    readme_txt = stage_dir / "首次打开说明 (必读).txt"
    readme_txt.write_text(
        "【G9N9N 语音助手 macOS 版 · 快速上手指南】\n\n"
        "1. 安装：将「G9N9N语音助手.app」拖入右侧「Applications (应用程序)」文件夹。\n\n"
        "2. 首次打开若提示“无法验证开发者”或“已损坏”：\n"
        "   （由于开源软件未使用付费苹果企业签名，macOS Gatekeeper 会拦截首次下载的包）\n"
        "   打开「终端 (Terminal)」粘贴执行下面一行命令即可永久放行：\n"
        "   sudo xattr -rd com.apple.quarantine \"/Applications/G9N9N语音助手.app\"\n\n"
        "3. 蓝牙配对遥控器：\n"
        "   同时按住 G9N9N 遥控器的【返回键 + 主页键】3~5 秒至白灯闪烁，在 macOS「系统设置 -> 蓝牙」连接 Chromecast Remote。\n\n"
        "4. 开启 3 项系统隐私权限（仅首次需要）：\n"
        "   打开软件后根据提示在「系统设置 -> 隐私与安全性」中勾选允许：\n"
        "   - 蓝牙 (Bluetooth)：接收遥控器 16kHz 语音流\n"
        "   - 辅助功能 (Accessibility)：将识别文字直接打入光标处、回车发送与切窗\n"
        "   - 输入监控 (Input Monitoring)：监听遥控器 OK / 返回 / 上下左右 / Home 键\n",
        encoding="utf-8",
    )

    suffix = f"-{arch_suffix}" if arch_suffix else ""
    dmg_out = ROOT / "dist" / f"{APP_NAME}-macOS{suffix}.dmg"
    if dmg_out.exists():
        dmg_out.unlink()

    subprocess.run(
        [
            "hdiutil",
            "create",
            "-volname",
            APP_NAME,
            "-srcfolder",
            str(stage_dir),
            "-ov",
            "-format",
            "UDZO",
            str(dmg_out),
        ],
        check=True,
    )
    size_mb = dmg_out.stat().st_size / (1024 * 1024)
    print(f"[4/4] macOS 安装镜像构建完成: {dmg_out} ({size_mb:.1f} MB)")
    return dmg_out


def build(bundle_model: bool = False, arch_label: str = "") -> Path:
    if sys.platform != "darwin":
        raise RuntimeError("build_mac.py 需在 macOS 系统（或 GitHub Actions macOS Runner）上运行")

    icns = generate_icns()
    models_src = ROOT / "models" / "sensevoice"
    if bundle_model and not (models_src / "model.int8.onnx").exists():
        print("[1.5/4] 正在下载 SenseVoiceSmall 离线语音模型以便内嵌进 .app ...")
        from stt_engine import SttEngineManager

        if not SttEngineManager(on_log=print).ensure_sensevoice_model():
            raise RuntimeError("离线语音模型下载失败")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        APP_NAME,
        "--icon",
        str(icns),
        "--osx-bundle-identifier",
        BUNDLE_ID,
        "--add-data",
        f"{ASSETS_DIR}{os.pathsep}assets",
        "--collect-all",
        "customtkinter",
        "--collect-all",
        "sherpa_onnx",
        "--collect-submodules",
        "bleak",
        "--hidden-import",
        "PIL._tkinter_finder",
        "--hidden-import",
        "objc",
        "--hidden-import",
        "Foundation",
        "--hidden-import",
        "AppKit",
        "--hidden-import",
        "Quartz",
        "--hidden-import",
        "CoreBluetooth",
        "--hidden-import",
        "ApplicationServices",
    ]

    if (models_src / "model.int8.onnx").exists():
        print(f"[2/4] 检测到本地离线语音模型，将内嵌至 .app 包内: {models_src}")
        cmd.extend(["--add-data", f"{models_src}{os.pathsep}models/sensevoice"])
    else:
        print("[2/4] 未内嵌离线模型（首次打开 App 时将自动下载至 ~/Library/Application Support）")

    cmd.append(str(ROOT / "app.py"))
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    app_bundle = ROOT / "dist" / f"{APP_NAME}.app"
    if not app_bundle.exists():
        raise FileNotFoundError(f"未生成目标 .app 包: {app_bundle}")

    patch_info_plist_and_codesign(app_bundle)

    detected_arch = arch_label or ("AppleSilicon" if platform.machine() == "arm64" else "Intel")
    return package_dmg(app_bundle, arch_suffix=detected_arch)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建 G9N9N语音助手 macOS .app 与 .dmg")
    parser.add_argument(
        "--bundle-model",
        action="store_true",
        help="自动下载并将 SenseVoiceSmall 离线语音模型内嵌进 .app（免首次联网下载）",
    )
    parser.add_argument(
        "--arch-label",
        default="",
        help="输出的 DMG 架构后缀标签（如 AppleSilicon 或 Intel）",
    )
    args = parser.parse_args()
    build(bundle_model=args.bundle_model, arch_label=args.arch_label)
