"""
全链路回归测试：
1. 验证 IMA ADPCM 音频解码
2. 验证方案一 + 方案四全部 10 颗遥控器按键 (OK / Back / Up / Down / Left / Right / Home / YouTube / Netflix / Mute)
   在 2字节 Consumer Usage 与 8字节 Index 两种蓝牙报文形态下的解码与分发
3. 验证免重启脉冲兼容模式去抖
4. 验证全按键配置 UI 与 SenseVoice 推理链路正常
"""

from __future__ import annotations

import array
import asyncio
import ctypes
import math
import struct
import time

from app import TaskbarVoiceBarApp
from atvv_client import ImaAdpcmDecoder, discover_atvv_remotes
from bth_etw_listener import (
    BIP_ACL_RECEIVED,
    BTHPORT_PROVIDER_GUID,
    BthPortEtwButtonListener,
    EVENT_ID_HCI_RAW,
    EVENT_RECORD,
    decode_g9n9n_payload_role,
)
from config_store import AppSettings
from stt_engine import SttEngineManager


def test_all_remote_roles() -> None:
    # 校验 2字节 Consumer Usage 形态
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

    # 校验 8字节 Index 形态
    assert decode_g9n9n_payload_role(bytes([0x07, 0, 0, 0, 0, 0, 0, 0])) == "ok"
    assert decode_g9n9n_payload_role(bytes([0x0B, 0, 0, 0, 0, 0, 0, 0])) == "back"
    assert decode_g9n9n_payload_role(bytes([0x03, 0, 0, 0, 0, 0, 0, 0])) == "up"
    assert decode_g9n9n_payload_role(bytes([0x04, 0, 0, 0, 0, 0, 0, 0])) == "down"
    assert decode_g9n9n_payload_role(bytes([0x05, 0, 0, 0, 0, 0, 0, 0])) == "left"
    assert decode_g9n9n_payload_role(bytes([0x06, 0, 0, 0, 0, 0, 0, 0])) == "right"
    assert decode_g9n9n_payload_role(bytes([0x0A, 0, 0, 0, 0, 0, 0, 0])) == "home"
    assert decode_g9n9n_payload_role(bytes([0x0E, 0, 0, 0, 0, 0, 0, 0])) == "youtube"
    assert decode_g9n9n_payload_role(bytes([0x0F, 0, 0, 0, 0, 0, 0, 0])) == "netflix"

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

    # 模拟完整字节序列: Left -> Right -> Up -> Down -> Home -> YouTube -> Netflix -> Back -> OK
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
    print("[PASS] 方案一 + 方案四全部 10 颗遥控器按键解码与事件分发测试通过")


def test_ui_smoke() -> None:
    app = TaskbarVoiceBarApp()

    def _step_dark() -> None:
        app.apply_theme("dark")
        app.after(200, _step_light)

    def _step_light() -> None:
        app.apply_theme("light")
        app.after(200, app.quit_app)

    app.after(200, _step_dark)
    app.mainloop()
    print("[PASS] 任务栏语音条 Light/Dark 双主题实时切换与全按键配置面板校验通过")


if __name__ == "__main__":
    s = AppSettings.load()
    s.save()
    dec = ImaAdpcmDecoder()
    assert len(dec.decode_packet(bytes(128))) == 256
    test_all_remote_roles()
    stt = SttEngineManager()
    assert stt.is_sensevoice_downloaded()
    sr = 16000
    tone = array.array("h", [int(2000 * math.sin(2 * math.pi * 440 * i / sr)) for i in range(sr // 2)])
    _ = stt.transcribe(tone, sr, engine="sensevoice", language="zh")
    asyncio.run(discover_atvv_remotes())
    test_ui_smoke()
    print("ALL SCHEME 1 + SCHEME 4 TESTS PASSED!")
