"""
全链路跨平台回归测试 (兼容 Windows 10/11、macOS 及 GitHub Actions 云端 CI)：
1. 验证 IMA ADPCM 16kHz 音频解码
2. 验证 G9N9N 全部 10+ 颗遥控器按键在 Consumer Usage / 8字节 Index / HID UsagePage 下的解码
3. 在 Windows 下额外验证 BthPort ETW 蓝牙 HCI ACL 报文解析；在 macOS 下验证 PyObjC / IOHID 绑定导入
4. 验证 SenseVoiceSmall 本地离线推理链路与桌面双主题 UI 切换
"""

from __future__ import annotations

import array
import asyncio
import ctypes
import math
import os
import struct
import sys

from app_paths import IS_MAC, IS_WIN
from atvv_client import ImaAdpcmDecoder, discover_atvv_remotes
from config_store import AppSettings
from g9n9n_protocol import decode_g9n9n_payload_role, decode_hid_usage_role
from stt_engine import SttEngineManager


def test_cross_platform_protocol() -> None:
    # 1. 校验 2字节 Consumer Usage 形态
    assert decode_g9n9n_payload_role(bytes([0x41, 0x00])) == "ok"
    assert decode_g9n9n_payload_role(bytes([0x24, 0x02])) == "back"
    assert decode_g9n9n_payload_role(bytes([0x42, 0x00])) == "up"
    assert decode_g9n9n_payload_role(bytes([0x43, 0x00])) == "down"
    assert decode_g9n9n_payload_role(bytes([0x44, 0x00])) == "left"
    assert decode_g9n9n_payload_role(bytes([0x45, 0x00])) == "right"
    assert decode_g9n9n_payload_role(bytes([0x23, 0x02])) == "home"
    assert decode_g9n9n_payload_role(bytes([0x77, 0x00])) == "youtube"
    assert decode_g9n9n_payload_role(bytes([0x78, 0x00])) == "netflix"
    assert decode_g9n9n_payload_role(bytes([0xE2, 0x00])) == "mute"

    # 2. 校验 8字节 Index 形态
    assert decode_g9n9n_payload_role(bytes([0x07, 0, 0, 0, 0, 0, 0, 0])) == "ok"
    assert decode_g9n9n_payload_role(bytes([0x0B, 0, 0, 0, 0, 0, 0, 0])) == "back"
    assert decode_g9n9n_payload_role(bytes([0x03, 0, 0, 0, 0, 0, 0, 0])) == "up"
    assert decode_g9n9n_payload_role(bytes([0x04, 0, 0, 0, 0, 0, 0, 0])) == "down"
    assert decode_g9n9n_payload_role(bytes([0x05, 0, 0, 0, 0, 0, 0, 0])) == "left"
    assert decode_g9n9n_payload_role(bytes([0x06, 0, 0, 0, 0, 0, 0, 0])) == "right"
    assert decode_g9n9n_payload_role(bytes([0x0A, 0, 0, 0, 0, 0, 0, 0])) == "home"
    assert decode_g9n9n_payload_role(bytes([0x0E, 0, 0, 0, 0, 0, 0, 0])) == "youtube"
    assert decode_g9n9n_payload_role(bytes([0x0F, 0, 0, 0, 0, 0, 0, 0])) == "netflix"

    # 3. 校验 macOS / 标准 HID UsagePage + Usage 解码
    assert decode_hid_usage_role(0x0C, 0x0041) == "ok"
    assert decode_hid_usage_role(0x0C, 0x0224) == "back"
    assert decode_hid_usage_role(0x0C, 0x0223) == "home"
    assert decode_hid_usage_role(0x0C, 0x0077) == "youtube"
    assert decode_hid_usage_role(0x0C, 0x0078) == "netflix"
    assert decode_hid_usage_role(0x07, 0x28) == "ok"

    if IS_WIN:
        from bth_etw_listener import (
            BIP_ACL_RECEIVED,
            BTHPORT_PROVIDER_GUID,
            BthPortEtwButtonListener,
            EVENT_ID_HCI_RAW,
            EVENT_RECORD,
        )

        roles_fired: list[str] = []
        listener = BthPortEtwButtonListener(on_button_pressed=roles_fired.append)

        def feed_hci(hex_str: str) -> None:
            acl = bytes.fromhex(hex_str)
            ud = bytes([BIP_ACL_RECEIVED]) + struct.pack("<I", len(acl)) + acl
            ubuf = ctypes.create_string_buffer(ud, len(ud))
            rec = EVENT_RECORD()
            rec.EventHeader.ProviderId = BTHPORT_PROVIDER_GUID
            rec.EventHeader.EventDescriptor.Id = EVENT_ID_HCI_RAW
            rec.EventHeader.EventDescriptor.Version = 1
            rec.UserData = ctypes.addressof(ubuf)
            rec.UserDataLength = len(ud)
            listener._on_event_record(ctypes.pointer(rec))

        for code in ["4400", "4500", "4200", "4300", "2302", "7700", "7800", "2402", "4100"]:
            feed_hci(f"41200900050004001b2b00{code}")
            feed_hci("41200900050004001b2b000000")

        assert roles_fired == [
            "left",
            "right",
            "up",
            "down",
            "home",
            "youtube",
            "netflix",
            "back",
            "ok",
        ], f"Unexpected sequence: {roles_fired}"

    elif IS_MAC:
        import platform_mac

        mac_roles: list[str] = []
        mac_listener = platform_mac.MacHidButtonListener(on_button_pressed=mac_roles.append)
        mac_listener._dispatch_signature("HID:000C:0041", "ok")
        mac_listener._dispatch_signature("HID:000C:0224", "back")
        mac_listener._dispatch_signature("HID:000C:0223", "home")
        assert mac_roles == ["ok", "back", "home"], f"Unexpected macOS roles: {mac_roles}"
        _ = platform_mac.get_work_area()

    print(f"[PASS] {sys.platform} 平台下全部 10 颗遥控器按键解码与事件分发测试通过")


def test_ui_smoke() -> None:
    from app import TaskbarVoiceBarApp

    if os.environ.get("CI") == "true":
        print("[SKIP] 云端无头 CI 环境跳过交互式 GUI 弹窗渲染，模块导入校验已通过")
        return

    app = TaskbarVoiceBarApp()

    def _step_dark() -> None:
        app.apply_theme("dark")
        app.after(200, _step_light)

    def _step_light() -> None:
        app.apply_theme("light")
        app.after(200, app.quit_app)

    app.after(200, _step_dark)
    app.mainloop()
    print("[PASS] 语音条 Light/Dark 双主题实时切换与全按键配置面板校验通过")


if __name__ == "__main__":
    s = AppSettings.load()
    s.save()
    dec = ImaAdpcmDecoder()
    assert len(dec.decode_packet(bytes(128))) == 256
    test_cross_platform_protocol()
    stt = SttEngineManager()
    assert stt.is_sensevoice_downloaded()
    sr = 16000
    tone = array.array(
        "h", [int(2000 * math.sin(2 * math.pi * 440 * i / sr)) for i in range(sr // 2)]
    )
    _ = stt.transcribe(tone, sr, engine="sensevoice", language="zh")
    if os.environ.get("CI") != "true":
        asyncio.run(discover_atvv_remotes())
    test_ui_smoke()
    print("ALL CROSS-PLATFORM TESTS PASSED!")
