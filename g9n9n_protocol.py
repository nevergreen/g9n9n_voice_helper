"""
G9N9N 遥控器跨平台共享协议常量与 HID 原始载荷解码器 (Windows / macOS 通用)
"""

from __future__ import annotations

import struct
from typing import Optional
from uuid import UUID

# Google ATVV Vendor GATT UUIDs
ATVV_SERVICE_UUID = UUID("ab5e0001-5a21-4f05-bc7d-af01f617b664")
ATVV_TX_UUID = UUID("ab5e0002-5a21-4f05-bc7d-af01f617b664")
ATVV_AUDIO_UUID = UUID("ab5e0003-5a21-4f05-bc7d-af01f617b664")
ATVV_CONTROL_UUID = UUID("ab5e0004-5a21-4f05-bc7d-af01f617b664")

GOOGLE_VENDOR_ID = 0x18D1

ROLE_DISPLAY_NAMES: dict[str, str] = {
    "ok": "中间 OK 确定键",
    "back": "返回键 (←)",
    "up": "方向键 上 (↑)",
    "down": "方向键 下 (↓)",
    "left": "方向键 左 (←)",
    "right": "方向键 右 (→)",
    "home": "主页键 (🏠)",
    "youtube": "YouTube 专键",
    "netflix": "Netflix 专键",
    "mute": "静音键 (🔇)",
    "vol_up": "音量 +",
    "vol_down": "音量 -",
}

# Consumer Control (Usage Page 0x0C) 16-bit Usage -> role
CONSUMER_USAGE_TO_ROLE: dict[int, str] = {
    0x0041: "ok",       # Menu Pick
    0x0080: "ok",       # Selection
    0x0224: "back",     # AC Back
    0x0042: "up",       # Menu Up
    0x0043: "down",     # Menu Down
    0x0044: "left",     # Menu Left
    0x0045: "right",    # Menu Right
    0x0223: "home",     # AC Home
    0x0077: "youtube",  # G9N9N YouTube dedicated usage
    0x0078: "netflix",  # G9N9N Netflix dedicated usage
    0x00E2: "mute",     # Mute
    0x00E9: "vol_up",   # Volume Increment
    0x00EA: "vol_down", # Volume Decrement
}

# Keyboard / Keypad (Usage Page 0x07) -> role
KEYBOARD_USAGE_TO_ROLE: dict[int, str] = {
    0x28: "ok",     # Return (Enter)
    0x58: "ok",     # Keypad Enter
    0x29: "back",   # Escape
    0x2A: "back",   # Backspace
    0x52: "up",     # Up Arrow
    0x51: "down",   # Down Arrow
    0x50: "left",   # Left Arrow
    0x4F: "right",  # Right Arrow
    0x4A: "home",   # Home
    0x7F: "mute",   # Keyboard Mute
    0x80: "vol_up", # Keyboard Volume Up
    0x81: "vol_down",
}

# Generic Desktop D-Pad (Usage Page 0x01) -> role
GENERIC_DESKTOP_USAGE_TO_ROLE: dict[int, str] = {
    0x86: "ok",
    0x90: "up",
    0x91: "down",
    0x93: "left",
    0x92: "right",
}

# G9N9N 8-byte key index -> role
INDEX_TO_ROLE: dict[int, str] = {
    0x07: "ok",
    0x0B: "back",
    0x03: "up",
    0x04: "down",
    0x05: "left",
    0x06: "right",
    0x0A: "home",
    0x0E: "youtube",
    0x0F: "netflix",
    0x08: "mute",
    0x0C: "vol_up",
    0x0D: "vol_down",
}


def decode_hid_usage_role(usage_page: int, usage: int) -> Optional[str]:
    """根据标准 HID UsagePage + Usage 解码为统一的按键角色代号 (role)。"""
    if usage_page == 0x0C:
        return CONSUMER_USAGE_TO_ROLE.get(usage)
    if usage_page == 0x07:
        return KEYBOARD_USAGE_TO_ROLE.get(usage)
    if usage_page == 0x01:
        return GENERIC_DESKTOP_USAGE_TO_ROLE.get(usage)
    return None


def decode_g9n9n_payload_role(val: bytes) -> Optional[str]:
    """将 G9N9N 的各种 HID 原始字节报告解码为统一的按键角色代号 (role)。"""
    n = len(val)
    if n == 0:
        return None
    # 1. 8字节索引报告 [idx, 0, 0, 0, 0, 0, 0, 0]
    if n == 8 and all(b == 0 for b in val[1:]):
        return INDEX_TO_ROLE.get(val[0])
    # 2. 2字节 Consumer Usage 小端报告 [u_lo, u_hi]
    if n == 2:
        usage = struct.unpack("<H", val)[0]
        return CONSUMER_USAGE_TO_ROLE.get(usage)
    # 3. 3字节或4字节带 ReportID=2 的 Consumer Usage 报告 [0x02, u_lo, u_hi, ...]
    if n in (3, 4) and val[0] == 0x02:
        usage = struct.unpack("<H", val[1:3])[0]
        return CONSUMER_USAGE_TO_ROLE.get(usage)
    # 4. 3字节带 ReportID=1 的索引报告 [0x01, idx, 0x00]
    if n == 3 and val[0] == 0x01 and val[2] == 0x00:
        return INDEX_TO_ROLE.get(val[1])
    # 5. 9字节带 ReportID 的 8字节报告 [rid, idx, 0, ...]
    if n == 9 and all(b == 0 for b in val[2:]):
        return INDEX_TO_ROLE.get(val[1])
    # 6. 标准 8字节键盘报告兜底
    if n == 8 and val[0] == 0 and val[1] == 0:
        return KEYBOARD_USAGE_TO_ROLE.get(val[2])
    return None
