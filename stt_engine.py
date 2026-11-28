"""
多引擎语音转文字模块 (Speech-to-Text Engine)
默认引擎：本地离线阿里 SenseVoiceSmall (int8 ONNX, 基于 sherpa-onnx)
  - 毫秒级识别中文、英文、中英混说、粤语、日语、韩语，自带标点与数字规范化 (ITN)
  - 完全本地运行，无需联网或 API Key
备选引擎 1：Google Web Speech (在线免配置)
备选引擎 2：兼容 OpenAI / SiliconFlow / Groq 的 `/v1/audio/transcriptions` 接口
"""

from __future__ import annotations

import array
import inspect
import io
import json
import os
from pathlib import Path
import threading
import urllib.request
import uuid
import wave
from typing import Callable, Optional

from app_paths import get_models_dir

MODELS_DIR = get_models_dir()
MODEL_ONNX_URL = (
    "https://huggingface.co/csukuangfj/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx"
)
TOKENS_URL = (
    "https://huggingface.co/csukuangfj/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt"
)


def pcm16_to_wav_bytes(pcm: array.array, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def normalize_pcm16_float(pcm: array.array) -> list[float]:
    """将 int16 PCM 转为 [-1.0, 1.0] 浮点采样，并对偏小音量做自适应峰值归一化。"""
    if not pcm:
        return []
    peak = max(abs(x) for x in pcm)
    if peak == 0:
        return [0.0] * len(pcm)

    # 若峰值偏低 (< 0.35 满量程) 且高于底噪 (> 400)，自动拉升至 0.75 满量程以提升识别率
    scale = 1.0 / 32768.0
    if 400 < peak < 11500:
        boost = min(4.0, (0.75 * 32768.0) / float(peak))
        scale *= boost

    return [max(-1.0, min(1.0, s * scale)) for s in pcm]


class SttEngineManager:
    def __init__(self, on_log: Optional[Callable[[str], None]] = None) -> None:
        self.on_log = on_log or (lambda msg: None)
        self._lock = threading.Lock()
        self._recognizer = None
        self._loaded_lang: Optional[str] = None
        self._downloading = False

    def is_sensevoice_downloaded(self) -> bool:
        model_file = MODELS_DIR / "model.int8.onnx"
        tokens_file = MODELS_DIR / "tokens.txt"
        return (
            model_file.exists()
            and model_file.stat().st_size > 100_000_000
            and tokens_file.exists()
            and tokens_file.stat().st_size > 1_000
        )

    def ensure_sensevoice_model(
        self, on_progress: Optional[Callable[[float, str], None]] = None
    ) -> bool:
        if self.is_sensevoice_downloaded():
            return True
        if self._downloading:
            return False

        self._downloading = True
        try:
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            for filename, url in [
                ("tokens.txt", TOKENS_URL),
                ("model.int8.onnx", MODEL_ONNX_URL),
            ]:
                dest = MODELS_DIR / filename
                tmp = MODELS_DIR / (filename + ".part")
                if dest.exists() and (
                    filename == "tokens.txt" or dest.stat().st_size > 100_000_000
                ):
                    continue

                self.on_log(f"正在下载离线语音识别模型文件: {filename} ...")
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
                    total = int(resp.headers.get("Content-Length") or 0)
                    downloaded = 0
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if on_progress and total > 0:
                            pct = downloaded / total
                            mb_done = downloaded / (1024 * 1024)
                            mb_tot = total / (1024 * 1024)
                            on_progress(
                                pct, f"下载 {filename}: {mb_done:.1f} / {mb_tot:.1f} MB"
                            )
                tmp.replace(dest)

            self.on_log("SenseVoice 离线语音模型下载完成！")
            return True
        except Exception as exc:
            self.on_log(f"离线模型下载失败: {exc}")
            return False
        finally:
            self._downloading = False

    def _get_sensevoice_recognizer(self, language: str = "auto"):
        lang_arg = "" if language == "auto" else language
        with self._lock:
            if self._recognizer is not None and self._loaded_lang == lang_arg:
                return self._recognizer

            if not self.is_sensevoice_downloaded():
                ok = self.ensure_sensevoice_model()
                if not ok:
                    raise RuntimeError("SenseVoice 离线模型尚未就绪")

            import sherpa_onnx

            model_path = str(MODELS_DIR / "model.int8.onnx")
            tokens_path = str(MODELS_DIR / "tokens.txt")
            threads = max(2, min(6, (os.cpu_count() or 4) // 2))

            sig = inspect.signature(sherpa_onnx.OfflineRecognizer.from_sense_voice)
            kwargs: dict[str, object] = {}
            if "sense_voice" in sig.parameters:
                kwargs["sense_voice"] = model_path
            elif "model" in sig.parameters:
                kwargs["model"] = model_path
            kwargs["tokens"] = tokens_path
            if "num_threads" in sig.parameters:
                kwargs["num_threads"] = threads
            if "use_itn" in sig.parameters:
                kwargs["use_itn"] = True
            if "language" in sig.parameters:
                kwargs["language"] = lang_arg

            self.on_log("正在加载本地 SenseVoice 离线语音引擎...")
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(**kwargs)
            self._loaded_lang = lang_arg
            self.on_log("本地 SenseVoice 离线语音引擎就绪（支持中/英/粤/日/韩自动标点）")
            return self._recognizer

    def transcribe(
        self,
        pcm: array.array,
        sample_rate: int,
        engine: str = "sensevoice",
        language: str = "auto",
        api_base_url: str = "",
        api_key: str = "",
        api_model: str = "",
    ) -> str:
        if engine == "openai_api":
            return self._transcribe_openai_api(
                pcm, sample_rate, language, api_base_url, api_key, api_model
            )
        if engine == "google_web":
            return self._transcribe_google_web(pcm, sample_rate, language)
        return self._transcribe_sensevoice(pcm, sample_rate, language)

    def _transcribe_sensevoice(
        self, pcm: array.array, sample_rate: int, language: str
    ) -> str:
        recognizer = self._get_sensevoice_recognizer(language)
        samples = normalize_pcm16_float(pcm)
        stream = recognizer.create_stream()
        stream.accept_waveform(sample_rate, samples)
        recognizer.decode_stream(stream)
        text = (stream.result.text or "").strip()
        return text

    def _transcribe_google_web(
        self, pcm: array.array, sample_rate: int, language: str
    ) -> str:
        import speech_recognition as sr

        rec = sr.Recognizer()
        wav_bytes = pcm16_to_wav_bytes(pcm, sample_rate)
        with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
            audio_data = rec.record(source)
        lang_map = {
            "auto": "zh-CN",
            "zh": "zh-CN",
            "en": "en-US",
            "yue": "yue-Hant-HK",
            "ja": "ja-JP",
            "ko": "ko-KR",
        }
        target_lang = lang_map.get(language, "zh-CN")
        return rec.recognize_google(audio_data, language=target_lang).strip()

    def _transcribe_openai_api(
        self,
        pcm: array.array,
        sample_rate: int,
        language: str,
        api_base_url: str,
        api_key: str,
        api_model: str,
    ) -> str:
        if not api_key:
            raise ValueError("请先在设置中填写 API Key")
        base = (api_base_url or "https://api.openai.com/v1").rstrip("/")
        url = f"{base}/audio/transcriptions"
        wav_bytes = pcm16_to_wav_bytes(pcm, sample_rate)
        boundary = f"----AntigravityFormBoundary{uuid.uuid4().hex}"

        parts: list[bytes] = []

        def add_field(name: str, val: str) -> None:
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{val}\r\n".encode("utf-8")
            )

        add_field("model", api_model or "whisper-1")
        if language and language != "auto":
            add_field("language", language)

        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
            f"Content-Type: audio/wav\r\n\r\n".encode("utf-8")
        )
        parts.append(wav_bytes)
        parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)

        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "G9N9N-VoiceInput/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return str(payload.get("text", "")).strip()
