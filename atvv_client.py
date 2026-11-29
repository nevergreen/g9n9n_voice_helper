"""
Google ATVV (Android TV Voice over BLE) 协议与 IMA ADPCM 跨平台解码客户端
同时支持 Windows (WinRT GATT) 与 macOS (CoreBluetooth + Bleak)。
"""

from __future__ import annotations

import array
import asyncio
from dataclasses import dataclass
import math
import struct
import threading
import time
from typing import Callable, Optional

from g9n9n_protocol import (
    ATVV_AUDIO_UUID,
    ATVV_CONTROL_UUID,
    ATVV_SERVICE_UUID,
    ATVV_TX_UUID,
)
from platform_api import PlatformBleSession, discover_platform_atvv_remotes

__all__ = [
    "ATVV_SERVICE_UUID",
    "ATVV_TX_UUID",
    "ATVV_AUDIO_UUID",
    "ATVV_CONTROL_UUID",
    "ImaAdpcmDecoder",
    "RemoteDeviceInfo",
    "discover_atvv_remotes",
    "AtvvVoiceManager",
]

# Control Notification Opcodes (Remote -> Host on AB5E0004)
OPCODE_AUDIO_STOP = 0x00
OPCODE_AUDIO_START = 0x04
OPCODE_START_SEARCH = 0x08
OPCODE_AUDIO_SYNC = 0x0A
OPCODE_CAPABILITIES = 0x0B
OPCODE_MIC_REFUSED = 0x0C

# IMA / DVI ADPCM Tables
_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)
_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8)


class ImaAdpcmDecoder:
    """16-bit 单声道 IMA/DVI ADPCM 解码器（ATVV 标准高半字节优先）。"""

    def __init__(self, low_nibble_first: bool = False) -> None:
        self.predictor: int = 0
        self.step_index: int = 0
        self.low_nibble_first = low_nibble_first
        self._pending_sync: Optional[tuple[int, int]] = None

    def reset(self) -> None:
        self.predictor = 0
        self.step_index = 0
        self._pending_sync = None

    def queue_sync(self, predictor: int, step_index: int) -> None:
        self._pending_sync = (
            max(-32768, min(32767, int(predictor))),
            max(0, min(88, int(step_index))),
        )

    def decode_packet(self, data: bytes, v04_header: bool = False) -> array.array:
        """将一包 ADPCM 数据解码为 int16 PCM 数组。"""
        out = array.array("h")
        if not data:
            return out

        payload = data
        if v04_header and len(data) >= 6:
            pred = struct.unpack(">h", data[3:5])[0]
            s_idx = max(0, min(88, data[5]))
            self.predictor = pred
            self.step_index = s_idx
            payload = data[6:]
        elif self._pending_sync is not None:
            self.predictor, self.step_index = self._pending_sync
            self._pending_sync = None

        pred = self.predictor
        s_idx = self.step_index
        step_table = _STEP_TABLE
        idx_table = _INDEX_TABLE
        low_first = self.low_nibble_first
        append = out.append

        for b in payload:
            if low_first:
                n1 = b & 0x0F
                n2 = (b >> 4) & 0x0F
            else:
                n1 = (b >> 4) & 0x0F
                n2 = b & 0x0F

            for nib in (n1, n2):
                step = step_table[s_idx]
                diff = step >> 3
                if nib & 4:
                    diff += step
                if nib & 2:
                    diff += step >> 1
                if nib & 1:
                    diff += step >> 2

                if nib & 8:
                    pred -= diff
                else:
                    pred += diff

                if pred > 32767:
                    pred = 32767
                elif pred < -32768:
                    pred = -32768

                s_idx += idx_table[nib & 7]
                if s_idx < 0:
                    s_idx = 0
                elif s_idx > 88:
                    s_idx = 88

                append(pred)

        self.predictor = pred
        self.step_index = s_idx
        return out


@dataclass
class RemoteDeviceInfo:
    name: str
    address: int | str
    formatted_address: str
    is_connected: bool


async def discover_atvv_remotes(cached_id: str = "") -> list[RemoteDeviceInfo]:
    """跨平台扫描系统中已配对或已连接的 G9N9N / ATVV 语音遥控器。"""
    raw_items = await discover_platform_atvv_remotes(cached_id=cached_id)
    return [
        RemoteDeviceInfo(
            name=item["name"],
            address=item["address"],
            formatted_address=item["formatted_address"],
            is_connected=bool(item["is_connected"]),
        )
        for item in raw_items
    ]


class AtvvVoiceManager:
    """
    后台异步管理 G9N9N 蓝牙连接、ATVV 会话控制与实时音频流录制。
    支持：
    - 遥控器语音键按住说话（Hold-to-Talk）
    - 遥控器语音键短按切换免提说话（Smart Toggle，可选）
    - 电脑界面按钮 / 全局热键主动唤醒遥控器麦克风
    - 自动断线重连
    """

    def __init__(
        self,
        on_log: Optional[Callable[[str], None]] = None,
        on_connection_change: Optional[Callable[[bool, str], None]] = None,
        on_recording_state: Optional[Callable[[bool, str], None]] = None,
        on_audio_level: Optional[Callable[[float], None]] = None,
        on_utterance_complete: Optional[Callable[[array.array, int, float], None]] = None,
        cached_device_id: str = "",
        on_device_remembered: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.on_log = on_log or (lambda msg: None)
        self.on_connection_change = on_connection_change or (lambda ok, info: None)
        self.on_recording_state = on_recording_state or (lambda rec, mode: None)
        self.on_audio_level = on_audio_level or (lambda lvl: None)
        self.on_utterance_complete = on_utterance_complete or (lambda pcm, sr, dur: None)
        self.cached_device_id = cached_device_id
        self.on_device_remembered = on_device_remembered or (lambda dev_id: None)

        self.smart_toggle_enabled: bool = True
        self.gain: float = 3.5

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()
        self._ble_session = PlatformBleSession(self.on_log)

        self.connected_device: Optional[RemoteDeviceInfo] = None
        self.sample_rate: int = 16000
        self.protocol_version: int = 0x0100

        # Recording session state
        self._recording: bool = False
        self._hands_free: bool = False
        self._awaiting_reopen: bool = False
        self._pc_initiated: bool = False
        self._pressed_at: float = 0.0
        self._started_at: float = 0.0
        self._last_trigger_at: float = 0.0
        self._last_keepalive_at: float = 0.0
        self._session_id: int = 0
        self._decoder = ImaAdpcmDecoder()
        self._pcm_buffer = array.array("h")
        self._packet_count: int = 0

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_flag.clear()
        self._thread = threading.Thread(target=self._run_thread, daemon=True, name="AtvvBleWorker")
        self._thread.start()

    def stop_background(self) -> None:
        self._stop_flag.set()
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._ble_session.close(), self._loop)

    def toggle_pc_recording(self) -> None:
        """由电脑按钮或全局快捷键触发开始/停止录音。"""
        if not self._loop or not self._loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(self._async_toggle_pc_recording(), self._loop)

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._supervisor_loop())
        finally:
            loop.close()

    async def _supervisor_loop(self) -> None:
        while not self._stop_flag.is_set():
            try:
                remotes = await discover_atvv_remotes(cached_id=self.cached_device_id)
                if not remotes:
                    self.on_connection_change(False, "未找到已配对的 G9N9N 遥控器")
                    await asyncio.sleep(3.0)
                    continue

                target = remotes[0]
                self.on_log(f"正在连接 {target.name} ({target.formatted_address}) ...")
                ok = await self._connect_device(target)
                if not ok:
                    self.on_connection_change(False, f"{target.name} 等待唤醒中...")
                    await asyncio.sleep(3.0)
                    continue

                self.connected_device = target
                dev_id_str = str(target.address)
                if dev_id_str != self.cached_device_id:
                    self.cached_device_id = dev_id_str
                    self.on_device_remembered(dev_id_str)

                self.on_connection_change(True, f"{target.name} ({target.formatted_address})")
                self.on_log(f"已连接 {target.name}，按遥控器【语音键】即可说话输入！")

                while not self._stop_flag.is_set():
                    await asyncio.sleep(1.0)
                    if not self._ble_session.is_alive():
                        self.on_log("遥控器蓝牙进入休眠或已断开，等待重连...")
                        if self._recording:
                            await self._finish_utterance(send_mic_close=False)
                        break

                    if self._recording:
                        now = time.monotonic()
                        if now - self._started_at > 120.0:
                            self.on_log("已达单次最长收音时间 (120秒)，自动结束并识别")
                            await self._finish_utterance(send_mic_close=True)
                        elif now - self._last_keepalive_at >= 18.0:
                            self._last_keepalive_at = now
                            await self._ble_session.write_tx(bytes([0x0E, self._session_id]))

            except Exception as exc:
                self.on_log(f"蓝牙守护异常: {exc}")
            finally:
                await self._ble_session.close()
                self.connected_device = None
                if not self._stop_flag.is_set():
                    self.on_connection_change(False, "等待遥控器唤醒重连...")
                    await asyncio.sleep(2.5)

    async def _connect_device(self, info: RemoteDeviceInfo) -> bool:
        loop = asyncio.get_running_loop()

        def _dispatch_ctl(data: bytes) -> None:
            loop.call_soon_threadsafe(
                lambda d=data: asyncio.create_task(self._on_ctl_packet(d))
            )

        def _dispatch_audio(data: bytes) -> None:
            loop.call_soon_threadsafe(self._on_audio_packet, data)

        ok = await self._ble_session.connect(
            address=info.address,
            on_ctl=_dispatch_ctl,
            on_audio=_dispatch_audio,
        )
        if not ok:
            return False

        # 发送 GET_CAPS 握手 (请求 ATVV v1.0, ADPCM 8k/16k, OnRequest+HTT)
        await self._ble_session.write_tx(bytes([0x0A, 0x01, 0x00, 0x00, 0x03, 0x03]))
        return True

    async def _async_toggle_pc_recording(self) -> None:
        if not self._ble_session.is_alive():
            self.on_log("遥控器当前未连接（请按一下遥控器任意键唤醒它）")
            return

        if self._recording:
            self.on_log("手动结束收音，正在识别...")
            await self._finish_utterance(send_mic_close=True)
        else:
            self._begin_new_buffer(pc_initiated=True)
            ok = await self._ble_session.write_tx(bytes([0x0C, 0x00]))
            if ok:
                self.on_log("电脑端已开启遥控器麦克风，请对着遥控器说话...")
                self.on_recording_state(True, "电脑触发收音中（再次点击结束）")
            else:
                self._recording = False
                self.on_log("开启遥控器麦克风失败（请先按遥控器按键唤醒连接）")

    def _begin_new_buffer(self, pc_initiated: bool) -> None:
        now = time.monotonic()
        self._recording = True
        self._hands_free = pc_initiated
        self._awaiting_reopen = False
        self._pc_initiated = pc_initiated
        self._pressed_at = now
        self._started_at = now
        self._last_keepalive_at = now
        self._session_id = 0
        self._packet_count = 0
        self._decoder.reset()
        self._pcm_buffer = array.array("h")

    async def _on_ctl_packet(self, data: bytes) -> None:
        op = data[0]

        if op == OPCODE_CAPABILITIES and len(data) >= 7:
            ver_major, ver_minor = data[1], data[2]
            codec = data[3]
            self.protocol_version = (ver_major << 8) | ver_minor
            self.sample_rate = 16000 if (codec & 0x02) else 8000
            self.on_log(
                f"ATVV 握手成功: v{ver_major}.{ver_minor}, 采样率 {self.sample_rate} Hz"
            )

        elif op == OPCODE_START_SEARCH:
            now = time.monotonic()
            if self._recording and (self._hands_free or self._awaiting_reopen or self._pc_initiated):
                if now - self._started_at > 0.35:
                    self.on_log("检测到语音键再次按下，结束收音并开始识别...")
                    await self._finish_utterance(send_mic_close=True)
                return

            if now - self._last_trigger_at < 0.55 or self._recording:
                return
            self._last_trigger_at = now

            self._begin_new_buffer(pc_initiated=False)
            ok = await self._ble_session.write_tx(bytes([0x0C, 0x00]))
            if ok:
                self.on_log("检测到遥控器【语音键】按下，正在收音...")
                self.on_recording_state(True, "按住说话中...")
            else:
                self._recording = False

        elif op == OPCODE_AUDIO_START and len(data) >= 4:
            codec = data[2]
            self._session_id = data[3]
            self.sample_rate = 16000 if codec == 0x02 else 8000
            if not self._recording:
                self._begin_new_buffer(pc_initiated=False)
            if self._awaiting_reopen:
                self._awaiting_reopen = False
                self._hands_free = True
                self.on_recording_state(True, "免提收音中（再按语音键结束）")
            self._last_keepalive_at = time.monotonic()

        elif op == OPCODE_AUDIO_SYNC and len(data) >= 7:
            predictor = struct.unpack(">h", data[4:6])[0]
            step_index = data[6]
            self._decoder.queue_sync(predictor, step_index)

        elif op == OPCODE_AUDIO_STOP:
            if not self._recording:
                return
            held_sec = time.monotonic() - self._pressed_at
            if (
                self.smart_toggle_enabled
                and not self._pc_initiated
                and not self._hands_free
                and not self._awaiting_reopen
                and held_sec < 0.65
            ):
                self._awaiting_reopen = True
                self.on_log("检测到短按语音键，切换为【免提连续收音】（再按一次结束）")
                ok = await self._ble_session.write_tx(bytes([0x0C, 0x00]))
                if ok:
                    self.on_recording_state(True, "免提收音中（再按语音键结束）")
                    return
            await self._finish_utterance(send_mic_close=False)

        elif op == OPCODE_MIC_REFUSED:
            self.on_log("遥控器拒绝开启麦克风（可能未唤醒或正在休眠）")
            if self._recording:
                self._recording = False
                self.on_recording_state(False, "待命")
                self.on_audio_level(0.0)

    def _on_audio_packet(self, data: bytes) -> None:
        if not self._recording:
            return
        self._packet_count += 1
        v04_hdr = self.protocol_version < 0x0100 and len(data) == 134
        decoded = self._decoder.decode_packet(data, v04_header=v04_hdr)
        if not decoded:
            return

        if self._packet_count <= 2 and all(s == 0 for s in decoded[:16]):
            return

        gain = self.gain
        if abs(gain - 1.0) > 0.05:
            amplified = array.array(
                "h",
                (
                    32767
                    if (v := int(s * gain)) > 32767
                    else (-32768 if v < -32768 else v)
                    for s in decoded
                ),
            )
        else:
            amplified = decoded

        self._pcm_buffer.extend(amplified)

        if len(amplified) > 0:
            sum_sq = sum(s * s for s in amplified)
            rms = math.sqrt(sum_sq / len(amplified)) / 32768.0
            level = min(1.0, rms * 4.5)
            self.on_audio_level(level)

    async def _finish_utterance(self, send_mic_close: bool) -> None:
        if not self._recording:
            return
        self._recording = False
        self._hands_free = False
        self._awaiting_reopen = False
        session_id = self._session_id

        if send_mic_close:
            await self._ble_session.write_tx(bytes([0x0D, session_id]))

        self.on_audio_level(0.0)
        pcm = self._pcm_buffer
        self._pcm_buffer = array.array("h")
        sr = self.sample_rate
        duration = len(pcm) / float(sr) if sr > 0 else 0.0

        if duration < 0.22 or len(pcm) < int(sr * 0.2):
            self.on_log(f"录音过短 ({duration:.2f}s)，已忽略")
            self.on_recording_state(False, "待命")
            return

        self.on_recording_state(False, "正在识别语音...")
        threading.Thread(
            target=self.on_utterance_complete,
            args=(pcm, sr, duration),
            daemon=True,
            name="SttWorker",
        ).start()
