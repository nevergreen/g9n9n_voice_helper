"""
Google ATVV (Android TV Voice over BLE) 协议与 IMA ADPCM 解码客户端
专为 Windows 11 + Chromecast with Google TV 语音遥控器 (Model G9N9N) 设计。
底层直接调用 Windows WinRT BluetoothLEDevice / GATT 接口，无需第三方蓝牙驱动。
"""

from __future__ import annotations

import array
import asyncio
import math
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional
from uuid import UUID

from winrt.windows.devices.bluetooth import (
    BluetoothCacheMode,
    BluetoothConnectionStatus,
    BluetoothLEDevice,
)
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattClientCharacteristicConfigurationDescriptorValue,
    GattCommunicationStatus,
)
from winrt.windows.devices.enumeration import DeviceInformation
from winrt.windows.storage.streams import DataReader, DataWriter

# Google ATVV Vendor GATT UUIDs
ATVV_SERVICE_UUID = UUID("ab5e0001-5a21-4f05-bc7d-af01f617b664")
ATVV_TX_UUID = UUID("ab5e0002-5a21-4f05-bc7d-af01f617b664")
ATVV_AUDIO_UUID = UUID("ab5e0003-5a21-4f05-bc7d-af01f617b664")
ATVV_CONTROL_UUID = UUID("ab5e0004-5a21-4f05-bc7d-af01f617b664")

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
    address: int
    formatted_address: str
    is_connected: bool


def format_bt_address(address: int) -> str:
    hex_str = f"{address:012X}"
    return ":".join(hex_str[i : i + 2] for i in range(0, 12, 2))


def _read_ibuffer(buf) -> bytes:
    reader = DataReader.from_buffer(buf)
    length = reader.unconsumed_buffer_length
    if length == 0:
        return b""
    raw = bytearray(length)
    reader.read_bytes(raw)
    return bytes(raw)


def _make_ibuffer(data: bytes):
    writer = DataWriter()
    writer.write_bytes(data)
    return writer.detach_buffer()


async def discover_atvv_remotes() -> list[RemoteDeviceInfo]:
    """扫描系统中已配对且包含 ATVV 语音服务或名为 Chromecast Remote 的 BLE 设备。"""
    selector = BluetoothLEDevice.get_device_selector_from_pairing_state(True)
    infos = await DeviceInformation.find_all_async_aqs_filter(selector)
    candidates: dict[int, RemoteDeviceInfo] = {}

    for info in infos:
        try:
            dev = await BluetoothLEDevice.from_id_async(info.id)
            if dev is None:
                continue
            addr = dev.bluetooth_address
            if addr == 0:
                continue
            name = (info.name or dev.name or "").strip()
            connected = dev.connection_status == BluetoothConnectionStatus.CONNECTED

            # 检查名称或缓存的 ATVV GATT 服务
            is_match = any(
                kw in name.lower()
                for kw in ("chromecast", "g9n9n", "google tv", "remote", "atv")
            )
            if not is_match:
                res = await dev.get_gatt_services_for_uuid_with_cache_mode_async(
                    ATVV_SERVICE_UUID, BluetoothCacheMode.CACHED
                )
                if res.status == GattCommunicationStatus.SUCCESS and len(res.services) > 0:
                    is_match = True

            if is_match:
                prev = candidates.get(addr)
                if prev is None or (connected and not prev.is_connected):
                    candidates[addr] = RemoteDeviceInfo(
                        name=name or "ATVV Voice Remote",
                        address=addr,
                        formatted_address=format_bt_address(addr),
                        is_connected=connected,
                    )
        except Exception:
            continue

    result = list(candidates.values())
    result.sort(key=lambda d: (not d.is_connected, d.name))
    return result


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
    ) -> None:
        self.on_log = on_log or (lambda msg: None)
        self.on_connection_change = on_connection_change or (lambda ok, info: None)
        self.on_recording_state = on_recording_state or (lambda rec, mode: None)
        self.on_audio_level = on_audio_level or (lambda lvl: None)
        self.on_utterance_complete = on_utterance_complete or (lambda pcm, sr, dur: None)

        self.smart_toggle_enabled: bool = True
        self.gain: float = 3.5

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()

        self._device: Optional[BluetoothLEDevice] = None
        self._service = None
        self._session = None
        self._tx_char = None
        self._audio_char = None
        self._ctl_char = None
        self._tokens: list[tuple[object, int]] = []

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
            asyncio.run_coroutine_threadsafe(self._cleanup_ble(), self._loop)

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
                remotes = await discover_atvv_remotes()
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
                self.on_connection_change(True, f"{target.name} ({target.formatted_address})")
                self.on_log(f"已连接 {target.name}，按遥控器【语音键】即可说话输入！")

                # 监控连接与保活
                while not self._stop_flag.is_set():
                    await asyncio.sleep(1.0)
                    if not self._is_ble_alive():
                        self.on_log("遥控器蓝牙进入休眠或已断开，等待重连...")
                        if self._recording:
                            await self._finish_utterance(send_mic_close=False)
                        break

                    if self._recording:
                        now = time.monotonic()
                        # 最长单次录音保护 (120秒)
                        if now - self._started_at > 120.0:
                            self.on_log("已达单次最长收音时间 (120秒)，自动结束并识别")
                            await self._finish_utterance(send_mic_close=True)
                        elif now - self._last_keepalive_at >= 18.0:
                            self._last_keepalive_at = now
                            await self._write_tx(bytes([0x0E, self._session_id]))

            except Exception as exc:
                self.on_log(f"蓝牙守护异常: {exc}")
            finally:
                await self._cleanup_ble()
                self.connected_device = None
                if not self._stop_flag.is_set():
                    self.on_connection_change(False, "等待遥控器唤醒重连...")
                    await asyncio.sleep(2.5)

    def _is_ble_alive(self) -> bool:
        if self._device is None:
            return False
        try:
            return self._device.connection_status == BluetoothConnectionStatus.CONNECTED
        except Exception:
            return False

    async def _connect_device(self, info: RemoteDeviceInfo) -> bool:
        await self._cleanup_ble()
        dev = await BluetoothLEDevice.from_bluetooth_address_async(info.address)
        if dev is None:
            return False

        # 先尝试 Cached 快速发现，若失败再用 Uncached
        res = await dev.get_gatt_services_for_uuid_with_cache_mode_async(
            ATVV_SERVICE_UUID, BluetoothCacheMode.CACHED
        )
        if res.status != GattCommunicationStatus.SUCCESS or len(res.services) == 0:
            res = await dev.get_gatt_services_for_uuid_with_cache_mode_async(
                ATVV_SERVICE_UUID, BluetoothCacheMode.UNCACHED
            )
        if res.status != GattCommunicationStatus.SUCCESS or len(res.services) == 0:
            return False

        svc = res.services[0]
        session = svc.session
        try:
            if session.can_maintain_connection:
                session.maintain_connection = True
        except Exception:
            pass

        cres = await svc.get_characteristics_async()
        if cres.status != GattCommunicationStatus.SUCCESS:
            return False

        chars = {c.uuid: c for c in cres.characteristics}
        tx = chars.get(ATVV_TX_UUID)
        audio = chars.get(ATVV_AUDIO_UUID)
        ctl = chars.get(ATVV_CONTROL_UUID)
        if not (tx and audio and ctl):
            return False

        loop = asyncio.get_running_loop()

        def _ctl_cb(sender, args):
            try:
                data = _read_ibuffer(args.characteristic_value)
                if data:
                    loop.call_soon_threadsafe(
                        lambda d=data: asyncio.create_task(self._on_ctl_packet(d))
                    )
            except Exception:
                pass

        def _audio_cb(sender, args):
            try:
                data = _read_ibuffer(args.characteristic_value)
                if data:
                    loop.call_soon_threadsafe(self._on_audio_packet, data)
            except Exception:
                pass

        tok_ctl = ctl.add_value_changed(_ctl_cb)
        tok_aud = audio.add_value_changed(_audio_cb)
        self._tokens = [(ctl, tok_ctl), (audio, tok_aud)]

        s1 = await ctl.write_client_characteristic_configuration_descriptor_async(
            GattClientCharacteristicConfigurationDescriptorValue.NOTIFY
        )
        s2 = await audio.write_client_characteristic_configuration_descriptor_async(
            GattClientCharacteristicConfigurationDescriptorValue.NOTIFY
        )
        if s1 != GattCommunicationStatus.SUCCESS or s2 != GattCommunicationStatus.SUCCESS:
            await self._cleanup_ble()
            return False

        self._device = dev
        self._service = svc
        self._session = session
        self._tx_char = tx
        self._audio_char = audio
        self._ctl_char = ctl

        # 发送 GET_CAPS 握手 (请求 ATVV v1.0, ADPCM 8k/16k, OnRequest+HTT)
        await self._write_tx(bytes([0x0A, 0x01, 0x00, 0x00, 0x03, 0x03]))
        return True

    async def _write_tx(self, payload: bytes) -> bool:
        if self._tx_char is None:
            return False
        try:
            res = await self._tx_char.write_value_with_result_async(_make_ibuffer(payload))
            return res.status == GattCommunicationStatus.SUCCESS
        except Exception as exc:
            self.on_log(f"ATVV 写入失败: {exc}")
            return False

    async def _cleanup_ble(self) -> None:
        for ch, tok in self._tokens:
            try:
                ch.remove_value_changed(tok)
            except Exception:
                pass
        self._tokens.clear()

        if self._session is not None:
            try:
                if self._session.can_maintain_connection:
                    self._session.maintain_connection = False
            except Exception:
                pass
            try:
                self._session.close()
            except Exception:
                pass

        for obj in (self._service, self._device):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass

        self._tx_char = None
        self._audio_char = None
        self._ctl_char = None
        self._session = None
        self._service = None
        self._device = None

    async def _async_toggle_pc_recording(self) -> None:
        if self._tx_char is None or not self._is_ble_alive():
            self.on_log("遥控器当前未连接（请按一下遥控器任意键唤醒它）")
            return

        if self._recording:
            self.on_log("手动结束收音，正在识别...")
            await self._finish_utterance(send_mic_close=True)
        else:
            self._begin_new_buffer(pc_initiated=True)
            ok = await self._write_tx(bytes([0x0C, 0x00]))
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
            # 如果已经在免提/电脑开启收音中，再次按下语音键 = 停止收音并识别！
            if self._recording and (self._hands_free or self._awaiting_reopen or self._pc_initiated):
                if now - self._started_at > 0.35:
                    self.on_log("检测到语音键再次按下，结束收音并开始识别...")
                    await self._finish_utterance(send_mic_close=True)
                return

            if now - self._last_trigger_at < 0.55 or self._recording:
                return
            self._last_trigger_at = now

            self._begin_new_buffer(pc_initiated=False)
            ok = await self._write_tx(bytes([0x0C, 0x00]))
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
            # 智能短按切换免提：若按下不到 0.65s 就松开，自动重开麦克风进入免提长句模式
            if (
                self.smart_toggle_enabled
                and not self._pc_initiated
                and not self._hands_free
                and not self._awaiting_reopen
                and held_sec < 0.65
            ):
                self._awaiting_reopen = True
                self.on_log("检测到短按语音键，切换为【免提连续收音】（再按一次结束）")
                ok = await self._write_tx(bytes([0x0C, 0x00]))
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

        # 丢弃麦克风刚通电前 2 包 (约 32ms) 的静音/上电瞬态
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

        # 计算实时音量包络供 UI 波形条展示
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
            await self._write_tx(bytes([0x0D, session_id]))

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
        # 在独立线程中执行语音识别与文本注入，避免阻塞 BLE 循环
        threading.Thread(
            target=self.on_utterance_complete,
            args=(pcm, sr, duration),
            daemon=True,
            name="SttWorker",
        ).start()
