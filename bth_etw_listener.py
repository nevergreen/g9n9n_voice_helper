"""
Windows 11 BthPort ETW 蓝牙底层全按键捕获模块 (支持 G9N9N 全套按键独立识别 + 免重启脉冲兼容)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import struct
import threading
import time
import winreg
from typing import Callable, Optional

advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
tdh = ctypes.WinDLL("tdh", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

ERROR_SUCCESS = 0
ERROR_ALREADY_EXISTS = 183
INVALID_PROCESSTRACE_HANDLE = 0xFFFFFFFFFFFFFFFF

WNODE_FLAG_TRACED_GUID = 0x00020000
PROCESS_TRACE_MODE_REAL_TIME = 0x00000100
PROCESS_TRACE_MODE_EVENT_RECORD = 0x10000000

EVENT_TRACE_CONTROL_STOP = 1
EVENT_TRACE_CONTROL_FLUSH = 3
EVENT_CONTROL_CODE_ENABLE_PROVIDER = 1
TRACE_LEVEL_INFORMATION = 4

HCIRAW_KEYWORD = 0x8000000000000000
EVENT_ID_HCI_RAW = 402
BIP_ACL_RECEIVED = 3

ETW_SESSION_NAME = "G9N9NVoiceBarBthEtw"
BTHPORT_REG_PATH = r"SYSTEM\CurrentControlSet\Services\BthPort\Parameters"
PACKET_LOG_PATH = Path(__file__).resolve().parent / "etw_packets.log"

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

# Consumer Control 16-bit Usage -> role
CONSUMER_USAGE_TO_ROLE: dict[int, str] = {
    0x0041: "ok",
    0x0080: "ok",
    0x0224: "back",
    0x0042: "up",
    0x0043: "down",
    0x0044: "left",
    0x0045: "right",
    0x0223: "home",
    0x0077: "youtube",
    0x0078: "netflix",
    0x00E2: "mute",
    0x00E9: "vol_up",
    0x00EA: "vol_down",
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
    # 5. 标准 8字节键盘报告兜底
    if n == 8 and val[0] == 0 and val[1] == 0:
        kc = val[2]
        kb_map = {
            0x28: "ok",
            0x58: "ok",
            0x29: "back",
            0x52: "up",
            0x51: "down",
            0x50: "left",
            0x4F: "right",
        }
        return kb_map.get(kc)
    return None


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


BTHPORT_PROVIDER_GUID = GUID(
    0x8A1F9517,
    0x3A8C,
    0x4A9E,
    (ctypes.c_ubyte * 8)(0xA0, 0x18, 0x4F, 0x17, 0xA2, 0x00, 0xF2, 0x77),
)


class WNODE_HEADER(ctypes.Structure):
    _fields_ = [
        ("BufferSize", wintypes.ULONG),
        ("ProviderId", wintypes.ULONG),
        ("HistoricalContext", ctypes.c_uint64),
        ("TimeStamp", ctypes.c_int64),
        ("Guid", GUID),
        ("ClientContext", wintypes.ULONG),
        ("Flags", wintypes.ULONG),
    ]


class EVENT_TRACE_PROPERTIES(ctypes.Structure):
    _fields_ = [
        ("Wnode", WNODE_HEADER),
        ("BufferSize", wintypes.ULONG),
        ("MinimumBuffers", wintypes.ULONG),
        ("MaximumBuffers", wintypes.ULONG),
        ("MaximumFileSize", wintypes.ULONG),
        ("LogFileMode", wintypes.ULONG),
        ("FlushTimer", wintypes.ULONG),
        ("EnableFlags", wintypes.ULONG),
        ("AgeLimit", wintypes.LONG),
        ("NumberOfBuffers", wintypes.ULONG),
        ("FreeBuffers", wintypes.ULONG),
        ("EventsLost", wintypes.ULONG),
        ("BuffersWritten", wintypes.ULONG),
        ("LogBuffersLost", wintypes.ULONG),
        ("RealTimeBuffersLost", wintypes.ULONG),
        ("LoggerThreadId", wintypes.HANDLE),
        ("LogFileNameOffset", wintypes.ULONG),
        ("LoggerNameOffset", wintypes.ULONG),
    ]


class EVENT_DESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("Id", wintypes.USHORT),
        ("Version", ctypes.c_ubyte),
        ("Channel", ctypes.c_ubyte),
        ("Level", wintypes.USHORT),
        ("Task", wintypes.USHORT),
        ("Keyword", ctypes.c_uint64),
    ]


class EVENT_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.USHORT),
        ("HeaderType", wintypes.USHORT),
        ("Flags", wintypes.USHORT),
        ("EventProperty", wintypes.USHORT),
        ("ThreadId", wintypes.ULONG),
        ("ProcessId", wintypes.ULONG),
        ("TimeStamp", ctypes.c_int64),
        ("ProviderId", GUID),
        ("EventDescriptor", EVENT_DESCRIPTOR),
        ("KernelTime", wintypes.ULONG),
        ("UserTime", wintypes.ULONG),
        ("ActivityId", GUID),
    ]


class ETW_BUFFER_CONTEXT(ctypes.Structure):
    _fields_ = [
        ("ProcessorNumber", ctypes.c_ubyte),
        ("Alignment", ctypes.c_ubyte),
        ("LoggerId", wintypes.USHORT),
    ]


class EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("EventHeader", EVENT_HEADER),
        ("BufferContext", ETW_BUFFER_CONTEXT),
        ("ExtendedDataCount", wintypes.USHORT),
        ("UserDataLength", wintypes.USHORT),
        ("ExtendedData", ctypes.c_void_p),
        ("UserData", ctypes.c_void_p),
        ("UserContext", ctypes.c_void_p),
    ]


class SYSTEMTIME(ctypes.Structure):
    _fields_ = [
        ("wYear", wintypes.WORD),
        ("wMonth", wintypes.WORD),
        ("wDayOfWeek", wintypes.WORD),
        ("wDay", wintypes.WORD),
        ("wHour", wintypes.WORD),
        ("wMinute", wintypes.WORD),
        ("wSecond", wintypes.WORD),
        ("wMilliseconds", wintypes.WORD),
    ]


class TIME_ZONE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Bias", wintypes.LONG),
        ("StandardName", wintypes.WCHAR * 32),
        ("StandardDate", SYSTEMTIME),
        ("StandardBias", wintypes.LONG),
        ("DaylightName", wintypes.WCHAR * 32),
        ("DaylightDate", SYSTEMTIME),
        ("DaylightBias", wintypes.LONG),
    ]


class TRACE_LOGFILE_HEADER(ctypes.Structure):
    _fields_ = [
        ("BufferSize", wintypes.ULONG),
        ("Version", wintypes.ULONG),
        ("ProviderVersion", wintypes.ULONG),
        ("NumberOfProcessors", wintypes.ULONG),
        ("EndTime", ctypes.c_int64),
        ("TimerResolution", wintypes.ULONG),
        ("MaximumFileSize", wintypes.ULONG),
        ("LogFileMode", wintypes.ULONG),
        ("BuffersWritten", wintypes.ULONG),
        ("StartBuffers", wintypes.ULONG),
        ("PointerSize", wintypes.ULONG),
        ("EventsLost", wintypes.ULONG),
        ("CpuSpeedInMHz", wintypes.ULONG),
        ("LoggerName", wintypes.LPWSTR),
        ("LogFileName", wintypes.LPWSTR),
        ("TimeZone", TIME_ZONE_INFORMATION),
        ("BootTime", ctypes.c_int64),
        ("PerfFreq", ctypes.c_int64),
        ("StartTime", ctypes.c_int64),
        ("ReservedFlags", wintypes.ULONG),
        ("BuffersLost", wintypes.ULONG),
    ]


class EVENT_TRACE_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.USHORT),
        ("FieldTypeFlags", wintypes.USHORT),
        ("Version", wintypes.ULONG),
        ("ThreadId", wintypes.ULONG),
        ("ProcessId", wintypes.ULONG),
        ("TimeStamp", ctypes.c_int64),
        ("Guid", GUID),
        ("KernelTime", wintypes.ULONG),
        ("UserTime", wintypes.ULONG),
    ]


class EVENT_TRACE(ctypes.Structure):
    _fields_ = [
        ("Header", EVENT_TRACE_HEADER),
        ("InstanceId", wintypes.ULONG),
        ("ParentInstanceId", wintypes.ULONG),
        ("ParentGuid", GUID),
        ("MofData", ctypes.c_void_p),
        ("MofLength", wintypes.ULONG),
        ("ClientContext", wintypes.ULONG),
    ]


EVENT_RECORD_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.POINTER(EVENT_RECORD))


class EVENT_TRACE_LOGFILEW(ctypes.Structure):
    _fields_ = [
        ("LogFileName", wintypes.LPWSTR),
        ("LoggerName", wintypes.LPWSTR),
        ("CurrentTime", ctypes.c_int64),
        ("BuffersRead", wintypes.ULONG),
        ("ProcessTraceMode", wintypes.ULONG),
        ("CurrentEvent", EVENT_TRACE),
        ("LogfileHeader", TRACE_LOGFILE_HEADER),
        ("BufferCallback", ctypes.c_void_p),
        ("BufferSize", wintypes.ULONG),
        ("Filled", wintypes.ULONG),
        ("EventsLost", wintypes.ULONG),
        ("EventRecordCallback", EVENT_RECORD_CALLBACK),
        ("IsKernelTrace", wintypes.ULONG),
        ("Context", ctypes.c_void_p),
    ]


class PROPERTY_DATA_DESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("PropertyName", ctypes.c_uint64),
        ("ArrayIndex", wintypes.ULONG),
        ("Reserved", wintypes.ULONG),
    ]


advapi32.StartTraceW.argtypes = [
    ctypes.POINTER(ctypes.c_uint64),
    wintypes.LPCWSTR,
    ctypes.c_void_p,
]
advapi32.StartTraceW.restype = wintypes.ULONG

advapi32.ControlTraceW.argtypes = [
    ctypes.c_uint64,
    wintypes.LPCWSTR,
    ctypes.c_void_p,
    wintypes.ULONG,
]
advapi32.ControlTraceW.restype = wintypes.ULONG

advapi32.EnableTraceEx2.argtypes = [
    ctypes.c_uint64,
    ctypes.POINTER(GUID),
    wintypes.ULONG,
    ctypes.c_ubyte,
    ctypes.c_uint64,
    ctypes.c_uint64,
    wintypes.ULONG,
    ctypes.c_void_p,
]
advapi32.EnableTraceEx2.restype = wintypes.ULONG

advapi32.OpenTraceW.argtypes = [ctypes.POINTER(EVENT_TRACE_LOGFILEW)]
advapi32.OpenTraceW.restype = ctypes.c_uint64

advapi32.ProcessTrace.argtypes = [
    ctypes.POINTER(ctypes.c_uint64),
    wintypes.ULONG,
    ctypes.c_void_p,
    ctypes.c_void_p,
]
advapi32.ProcessTrace.restype = wintypes.ULONG

advapi32.CloseTrace.argtypes = [ctypes.c_uint64]
advapi32.CloseTrace.restype = wintypes.ULONG

tdh.TdhGetPropertySize.argtypes = [
    ctypes.POINTER(EVENT_RECORD),
    wintypes.ULONG,
    ctypes.c_void_p,
    wintypes.ULONG,
    ctypes.POINTER(PROPERTY_DATA_DESCRIPTOR),
    ctypes.POINTER(wintypes.ULONG),
]
tdh.TdhGetPropertySize.restype = wintypes.ULONG

tdh.TdhGetProperty.argtypes = [
    ctypes.POINTER(EVENT_RECORD),
    wintypes.ULONG,
    ctypes.c_void_p,
    wintypes.ULONG,
    ctypes.POINTER(PROPERTY_DATA_DESCRIPTOR),
    wintypes.ULONG,
    ctypes.c_void_p,
]
tdh.TdhGetProperty.restype = wintypes.ULONG


def is_running_as_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_bthport_profile_configured() -> bool:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, BTHPORT_REG_PATH, 0, winreg.KEY_READ
        ) as key:
            v1, _ = winreg.QueryValueEx(key, "EtwLogSensitiveData")
            v2, _ = winreg.QueryValueEx(key, "MaxEtwBytes")
            v3, _ = winreg.QueryValueEx(key, "EtwDropLargeEvents")
            return int(v1) == 1 and int(v2) >= 1024 and int(v3) == 0
    except OSError:
        return False


def ensure_bthport_registry_written() -> bool:
    if not is_running_as_admin():
        return False
    try:
        if not is_bthport_profile_configured():
            with winreg.CreateKeyEx(
                winreg.HKEY_LOCAL_MACHINE,
                BTHPORT_REG_PATH,
                0,
                winreg.KEY_SET_VALUE | winreg.KEY_READ,
            ) as key:
                winreg.SetValueEx(key, "EtwLogSensitiveData", 0, winreg.REG_DWORD, 1)
                winreg.SetValueEx(key, "MaxEtwBytes", 0, winreg.REG_DWORD, 1024)
                winreg.SetValueEx(key, "EtwDropLargeEvents", 0, winreg.REG_DWORD, 0)
        return True
    except Exception:
        return False


def _alloc_trace_properties(session_name: str) -> ctypes.Array:
    name_bytes = (session_name + "\0").encode("utf-16-le")
    prop_size = ctypes.sizeof(EVENT_TRACE_PROPERTIES)
    total_size = prop_size + len(name_bytes)
    buf = ctypes.create_string_buffer(total_size)
    props = EVENT_TRACE_PROPERTIES.from_buffer(buf)
    props.Wnode.BufferSize = total_size
    props.Wnode.Flags = WNODE_FLAG_TRACED_GUID
    props.Wnode.ClientContext = 1
    props.BufferSize = 64
    props.MinimumBuffers = 4
    props.MaximumBuffers = 16
    props.LogFileMode = PROCESS_TRACE_MODE_REAL_TIME
    props.FlushTimer = 1
    props.LoggerNameOffset = prop_size
    props.LogFileNameOffset = 0
    ctypes.memmove(ctypes.addressof(buf) + prop_size, name_bytes, len(name_bytes))
    return buf


def _extract_bip_from_userdata(raw: bytes) -> Optional[tuple[int, bytes]]:
    n = len(raw)
    if n < 6:
        return None
    len_packed = struct.unpack_from("<I", raw, 1)[0]
    if 0 < len_packed <= n - 5 and (len_packed == n - 5 or len_packed == n - 6):
        return raw[0], raw[5 : 5 + len_packed]

    if n > 8:
        len_v0 = struct.unpack_from("<I", raw, 4)[0]
        if 0 < len_v0 <= n - 8:
            btype = raw[3] if raw[3] != 0 else raw[0]
            return btype, raw[8 : 8 + len_v0]

    return None


class BthPortEtwButtonListener:
    def __init__(
        self,
        on_button_pressed: Optional[Callable[[str], None]] = None,
        on_ok_pressed: Optional[Callable[[], None]] = None,
        on_back_pressed: Optional[Callable[[], None]] = None,
        on_status_change: Optional[Callable[[str, str], None]] = None,
        on_learned_key: Optional[Callable[[str, str], None]] = None,
        on_raw_key_detected: Optional[Callable[[str, str, bool], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        custom_key_sigs: Optional[dict[str, str]] = None,
    ) -> None:
        self.on_button_pressed = on_button_pressed
        self.on_ok_pressed = on_ok_pressed
        self.on_back_pressed = on_back_pressed
        self.on_status_change = on_status_change or (lambda st, msg: None)
        self.on_learned_key = on_learned_key or (lambda role, sig: None)
        self.on_raw_key_detected = on_raw_key_detected or (lambda sig, name, trunc: None)
        self.on_log = on_log or (lambda msg: None)

        self.custom_key_sigs: dict[str, str] = dict(custom_key_sigs or {})

        self._learning_role: str = ""
        self._learning_until: float = 0.0

        self._stop_event = threading.Event()
        self._session_handle = ctypes.c_uint64(0)
        self._trace_handle: int = INVALID_PROCESSTRACE_HANDLE
        self._thread: Optional[threading.Thread] = None
        self._flush_thread: Optional[threading.Thread] = None
        self._cb_ref: Optional[EVENT_RECORD_CALLBACK] = None
        self._logger_name_buf = ctypes.create_unicode_buffer(ETW_SESSION_NAME)

        self._prop_type_name = ctypes.create_unicode_buffer("BIP_Type")
        self._prop_len_name = ctypes.create_unicode_buffer("BIP_DataLen")
        self._prop_data_name = ctypes.create_unicode_buffer("BIP_Data")

        self._held_role: Optional[str] = None
        self._voice_streaming = False
        self._last_voice_ctl_ts: float = 0.0
        self._last_trunc_press_ts: float = 0.0
        self._remote_conn_handle: Optional[int] = None

    def start_learning_mode(self, role: str = "ok", duration_sec: float = 15.0) -> None:
        self._learning_role = role
        self._learning_until = time.monotonic() + duration_sec

    def cancel_learning_mode(self) -> None:
        self._learning_role = ""
        self._learning_until = 0.0

    def _dispatch_role(self, role: str) -> None:
        if self.on_button_pressed is not None:
            self.on_button_pressed(role)
        elif role == "ok" and self.on_ok_pressed is not None:
            self.on_ok_pressed()
        elif role == "back" and self.on_back_pressed is not None:
            self.on_back_pressed()

    def start(self) -> bool:
        if not is_running_as_admin():
            self.on_status_change("need_admin", "需要管理员权限以监听遥控器按键")
            return False

        ensure_bthport_registry_written()

        self._stop_event.clear()
        ready_ev = threading.Event()
        ok_box = [False]

        def _worker():
            prop_buf = _alloc_trace_properties(ETW_SESSION_NAME)
            sh = ctypes.c_uint64(0)
            st = advapi32.StartTraceW(ctypes.byref(sh), ETW_SESSION_NAME, prop_buf)
            if st == ERROR_ALREADY_EXISTS:
                stop_buf = _alloc_trace_properties(ETW_SESSION_NAME)
                advapi32.ControlTraceW(0, ETW_SESSION_NAME, stop_buf, EVENT_TRACE_CONTROL_STOP)
                prop_buf = _alloc_trace_properties(ETW_SESSION_NAME)
                st = advapi32.StartTraceW(ctypes.byref(sh), ETW_SESSION_NAME, prop_buf)

            if st != ERROR_SUCCESS:
                self.on_status_change("error", f"ETW 启动失败 ({st})")
                ready_ev.set()
                return

            self._session_handle = sh
            en = advapi32.EnableTraceEx2(
                sh.value,
                ctypes.byref(BTHPORT_PROVIDER_GUID),
                EVENT_CONTROL_CODE_ENABLE_PROVIDER,
                TRACE_LEVEL_INFORMATION,
                HCIRAW_KEYWORD,
                0,
                0,
                None,
            )
            if en != ERROR_SUCCESS:
                stop_buf = _alloc_trace_properties(ETW_SESSION_NAME)
                advapi32.ControlTraceW(sh.value, ETW_SESSION_NAME, stop_buf, EVENT_TRACE_CONTROL_STOP)
                ready_ev.set()
                return

            self._cb_ref = EVENT_RECORD_CALLBACK(self._on_event_record)
            logfile = EVENT_TRACE_LOGFILEW()
            logfile.LoggerName = ctypes.cast(self._logger_name_buf, wintypes.LPWSTR)
            logfile.ProcessTraceMode = (
                PROCESS_TRACE_MODE_REAL_TIME | PROCESS_TRACE_MODE_EVENT_RECORD
            )
            logfile.EventRecordCallback = self._cb_ref

            th = advapi32.OpenTraceW(ctypes.byref(logfile))
            if th == INVALID_PROCESSTRACE_HANDLE:
                stop_buf = _alloc_trace_properties(ETW_SESSION_NAME)
                advapi32.ControlTraceW(sh.value, ETW_SESSION_NAME, stop_buf, EVENT_TRACE_CONTROL_STOP)
                ready_ev.set()
                return

            self._trace_handle = th
            self._flush_thread = threading.Thread(
                target=self._flush_loop, daemon=True, name="BthEtwFlush"
            )
            self._flush_thread.start()

            ok_box[0] = True
            self.on_log("BthPort ETW 遥控器全按键监听已激活！")
            self.on_status_change("ready", "遥控器按键监听已就绪")
            ready_ev.set()

            handle_arr = (ctypes.c_uint64 * 1)(th)
            advapi32.ProcessTrace(handle_arr, 1, None, None)

            advapi32.CloseTrace(th)
            stop_buf = _alloc_trace_properties(ETW_SESSION_NAME)
            advapi32.ControlTraceW(sh.value, ETW_SESSION_NAME, stop_buf, EVENT_TRACE_CONTROL_STOP)

        self._thread = threading.Thread(target=_worker, daemon=True, name="BthEtwWorker")
        self._thread.start()
        ready_ev.wait(timeout=8.0)
        return ok_box[0]

    def _flush_loop(self) -> None:
        flush_buf = _alloc_trace_properties(ETW_SESSION_NAME)
        while not self._stop_event.is_set():
            time.sleep(0.06)
            if self._session_handle.value:
                advapi32.ControlTraceW(
                    self._session_handle.value,
                    None,
                    flush_buf,
                    EVENT_TRACE_CONTROL_FLUSH,
                )

    def stop(self) -> None:
        self._stop_event.set()
        if self._trace_handle != INVALID_PROCESSTRACE_HANDLE:
            try:
                advapi32.CloseTrace(self._trace_handle)
            except Exception:
                pass
            self._trace_handle = INVALID_PROCESSTRACE_HANDLE
        if self._session_handle.value:
            try:
                stop_buf = _alloc_trace_properties(ETW_SESSION_NAME)
                advapi32.ControlTraceW(
                    self._session_handle.value,
                    ETW_SESSION_NAME,
                    stop_buf,
                    EVENT_TRACE_CONTROL_STOP,
                )
            except Exception:
                pass
            self._session_handle = ctypes.c_uint64(0)

    def _get_tdh_bytes(
        self, rec_ptr: ctypes.POINTER(EVENT_RECORD), prop_wbuf: ctypes.Array
    ) -> Optional[bytes]:
        desc = PROPERTY_DATA_DESCRIPTOR(
            PropertyName=ctypes.addressof(prop_wbuf),
            ArrayIndex=0xFFFFFFFF,
            Reserved=0,
        )
        sz = wintypes.ULONG(0)
        if tdh.TdhGetPropertySize(rec_ptr, 0, None, 1, ctypes.byref(desc), ctypes.byref(sz)) != 0:
            return None
        if sz.value == 0 or sz.value > 65536:
            return None
        out = (ctypes.c_ubyte * sz.value)()
        if tdh.TdhGetProperty(rec_ptr, 0, None, 1, ctypes.byref(desc), sz.value, out) != 0:
            return None
        return bytes(out)

    def _handle_learning_if_active(self, sig: str) -> bool:
        now = time.monotonic()
        if self._learning_role and now < self._learning_until:
            role = self._learning_role
            self._learning_role = ""
            self._learning_until = 0.0
            if not sig.endswith(":PULSE"):
                # 确保同一硬件码只绑给一个动作角色
                for k in list(self.custom_key_sigs.keys()):
                    if self.custom_key_sigs[k] == sig:
                        del self.custom_key_sigs[k]
                self.custom_key_sigs[role] = sig
            self.on_learned_key(role, sig)
            return True
        return False

    def _resolve_role_from_sig_and_val(self, sig: str, val: bytes) -> Optional[str]:
        for role, bound_sig in self.custom_key_sigs.items():
            if bound_sig and not bound_sig.endswith(":PULSE") and bound_sig == sig:
                return role
        return decode_g9n9n_payload_role(val)

    def _on_event_record(self, rec_ptr: ctypes.POINTER(EVENT_RECORD)) -> None:
        if not rec_ptr:
            return
        try:
            rec = rec_ptr.contents
            if rec.EventHeader.EventDescriptor.Id != EVENT_ID_HCI_RAW:
                return
            hdr_guid = rec.EventHeader.ProviderId
            if hdr_guid.Data1 != 0x8A1F9517 or hdr_guid.Data2 != 0x3A8C:
                return

            bip_type: Optional[int] = None
            d_raw: Optional[bytes] = None

            if rec.UserData and rec.UserDataLength >= 6:
                u_bytes = ctypes.string_at(rec.UserData, rec.UserDataLength)
                parsed = _extract_bip_from_userdata(u_bytes)
                if parsed is not None:
                    bip_type, d_raw = parsed

            if d_raw is None:
                t_raw = self._get_tdh_bytes(rec_ptr, self._prop_type_name)
                b_raw = self._get_tdh_bytes(rec_ptr, self._prop_data_name)
                if t_raw and b_raw:
                    bip_type = t_raw[0]
                    l_raw = self._get_tdh_bytes(rec_ptr, self._prop_len_name)
                    if l_raw and len(l_raw) >= 4:
                        d_len = struct.unpack("<I", l_raw[:4])[0]
                        if d_len <= len(b_raw):
                            b_raw = b_raw[:d_len]
                    d_raw = b_raw

            if bip_type != BIP_ACL_RECEIVED or not d_raw or len(d_raw) < 11:
                return

            hci_hdr = struct.unpack("<H", d_raw[0:2])[0]
            conn_handle = hci_hdr & 0x0FFF
            if conn_handle > 0x0EFF or (hci_hdr & 0xD000) != 0:
                return
            acl_len = struct.unpack("<H", d_raw[2:4])[0]
            l2cap_len = struct.unpack("<H", d_raw[4:6])[0]
            cid = struct.unpack("<H", d_raw[6:8])[0]
            if cid != 4 or acl_len != l2cap_len + 4:
                return

            avail = len(d_raw) - 8
            att_hdr = d_raw[8:11]
            if att_hdr[0] not in (0x1B, 0x1D):
                return
            attr_handle = struct.unpack("<H", att_hdr[1:3])[0]
            now = time.monotonic()

            # === 分支 1：免重启脉冲兼容模式 (电脑尚未重启前，所有 0x002B 按键统一作为 OK 回车键使用) ===
            if avail < l2cap_len:
                if attr_handle in (0x0029, 0x002B):
                    if (
                        self._remote_conn_handle is not None
                        and conn_handle != self._remote_conn_handle
                    ):
                        return
                    if self._voice_streaming or (now - self._last_voice_ctl_ts < 0.40):
                        return
                    if now - self._last_trunc_press_ts < 0.38:
                        return
                    self._last_trunc_press_ts = now

                    sig = f"{attr_handle:04X}:PULSE"
                    label = "免重启脉冲信号 (重启一次电脑后即可区分上下左右各键)"
                    self.on_raw_key_detected(sig, label, True)

                    if self._handle_learning_if_active(sig):
                        return
                    self._dispatch_role("ok")
                return

            # === 分支 2：完整字节模式 (重启电脑后自动解锁全按键独立识别！) ===
            val = d_raw[11 : 8 + l2cap_len]

            if 0x004F <= attr_handle <= 0x0058:
                self._remote_conn_handle = conn_handle
                if len(val) <= 12:
                    self._last_voice_ctl_ts = now
                    if len(val) >= 1 and val[0] in (0x04, 0x08):
                        self._voice_streaming = True
                    elif len(val) >= 1 and val[0] == 0x00:
                        self._voice_streaming = False
                return

            if attr_handle not in (0x0029, 0x002B):
                return
            if (
                self._remote_conn_handle is not None
                and conn_handle != self._remote_conn_handle
            ):
                return

            # 松开报文
            if len(val) > 0 and (
                all(b == 0 for b in val)
                or (len(val) >= 2 and val[0] in (1, 2) and all(b == 0 for b in val[1:]))
            ):
                self._held_role = None
                return

            sig = f"{attr_handle:04X}:{val.hex()}"
            role = self._resolve_role_from_sig_and_val(sig, val)
            key_name = (
                ROLE_DISPLAY_NAMES.get(role, role)
                if role
                else f"未分配键 ({val.hex(' ').upper()})"
            )
            self.on_raw_key_detected(sig, key_name, False)

            if self._handle_learning_if_active(sig):
                self._held_role = role or "learned"
                return

            if role and self._held_role != role:
                self._held_role = role
                self._dispatch_role(role)

        except Exception:
            pass
