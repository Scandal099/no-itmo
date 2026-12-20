"""Нативный захват звука Windows через WASAPI Loopback / Микрофон (чистый ctypes + numpy, без FFmpeg)."""

from __future__ import annotations

import ctypes
import io
import logging
import math
import struct
import threading
import time
import wave
from dataclasses import dataclass
from typing import Literal

import numpy as np

from .winapi import IS_MACOS, IS_WINDOWS

log = logging.getLogger("v4.audio")

AudioSource = Literal["system", "mic", "both"]

TARGET_SAMPLE_RATE = 16000
MAX_RECORD_SECONDS = 120.0
SIGNAL_RMS_THRESHOLD = 1e-4

AUDIO_SOURCE_LABELS: dict[str, str] = {
    "system": "Системный звук ПК (аудирование / видео)",
    "mic": "Микрофон (устный вопрос / лекция)",
    "both": "ПК + Микрофон одновременно",
}


class AudioCaptureError(Exception):
    """Понятная ошибка инициализации или записи аудио."""


@dataclass(frozen=True)
class AudioRecording:
    wav_bytes: bytes
    duration_sec: float
    sample_rate: int
    peak_rms: float
    source: str

    @property
    def has_signal(self) -> bool:
        return self.peak_rms >= SIGNAL_RMS_THRESHOLD


# ------------------------------------------------------------------ Win32 WASAPI COM definitions

if IS_WINDOWS:
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    def _make_guid(guid_str: str) -> _GUID:
        clean = guid_str.strip("{}").replace("-", "")
        d1 = int(clean[0:8], 16)
        d2 = int(clean[8:12], 16)
        d3 = int(clean[12:16], 16)
        d4 = (ctypes.c_ubyte * 8)(*[int(clean[16 + i * 2 : 18 + i * 2], 16) for i in range(8)])
        return _GUID(d1, d2, d3, d4)

    class _WAVEFORMATEX(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("wFormatTag", wintypes.WORD),
            ("nChannels", wintypes.WORD),
            ("nSamplesPerSec", wintypes.DWORD),
            ("nAvgBytesPerSec", wintypes.DWORD),
            ("nBlockAlign", wintypes.WORD),
            ("wBitsPerSample", wintypes.WORD),
            ("cbSize", wintypes.WORD),
        ]

    class _WAVEFORMATEXTENSIBLE(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("Format", _WAVEFORMATEX),
            ("wValidBitsPerSample", wintypes.WORD),
            ("dwChannelMask", wintypes.DWORD),
            ("SubFormat", _GUID),
        ]

    _CLSID_MMDeviceEnumerator = _make_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    _IID_IMMDeviceEnumerator = _make_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _IID_IAudioClient = _make_guid("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
    _IID_IAudioCaptureClient = _make_guid("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _SUBTYPE_PCM = _make_guid("{00000001-0000-0010-8000-00AA00389B71}")
    _SUBTYPE_IEEE_FLOAT = _make_guid("{00000003-0000-0010-8000-00AA00389B71}")

    _COINIT_MULTITHREADED = 0x0
    _CLSCTX_ALL = 23
    _ERENDER = 0
    _ECAPTURE = 1
    _ECONSOLE = 0
    _AUDCLNT_SHAREMODE_SHARED = 0
    _AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
    _AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002
    _WAVE_FORMAT_PCM = 1
    _WAVE_FORMAT_IEEE_FLOAT = 3
    _WAVE_FORMAT_EXTENSIBLE = 0xFFFE

    _ole32 = ctypes.WinDLL("ole32")
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.CoTaskMemFree.restype = None

    def _vtable_fn(obj_ptr: int, index: int, restype, *argtypes):
        vtable_ptr = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.c_void_p))[0]
        fn_addr = ctypes.cast(vtable_ptr, ctypes.POINTER(ctypes.c_void_p))[index]
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)

    def _com_release(ptr: int | None) -> None:
        if not ptr:
            return
        try:
            rel = _vtable_fn(ptr, 2, ctypes.c_ulong)
            rel(ptr)
        except Exception:
            pass

    def _guid_eq(a: _GUID, b: _GUID) -> bool:
        return bytes(a) == bytes(b)


# ------------------------------------------------------------------ DSP helpers (pure numpy + stdlib wave)


def _decode_pcm_chunk(
    raw: bytes,
    frames: int,
    channels: int,
    bits: int,
    is_float: bool,
) -> np.ndarray:
    """Преобразовать сырой буфер WASAPI в моно float32 [-1.0, 1.0]."""
    if frames <= 0 or not raw:
        return np.zeros(0, dtype=np.float32)
    ch = max(1, int(channels))
    if is_float and bits == 32:
        arr = np.frombuffer(raw, dtype=np.float32, count=frames * ch)
    elif (not is_float) and bits == 16:
        arr = np.frombuffer(raw, dtype=np.int16, count=frames * ch).astype(np.float32) / 32768.0
    elif (not is_float) and bits == 32:
        arr = np.frombuffer(raw, dtype=np.int32, count=frames * ch).astype(np.float32) / 2147483648.0
    elif (not is_float) and bits == 24:
        u8 = np.frombuffer(raw, dtype=np.uint8, count=frames * ch * 3).reshape(-1, 3)
        i32 = (u8[:, 0].astype(np.int32) << 8) | (u8[:, 1].astype(np.int32) << 16) | (u8[:, 2].astype(np.int32) << 24)
        arr = i32.astype(np.float32) / 2147483648.0
    else:
        return np.zeros(frames, dtype=np.float32)

    if ch > 1:
        mono = arr.reshape(frames, ch).mean(axis=1, dtype=np.float32)
    else:
        mono = arr.astype(np.float32, copy=False)
    return np.clip(mono, -1.0, 1.0)


def resample_mono_f32(samples: np.ndarray, src_sr: int, dst_sr: int = TARGET_SAMPLE_RATE) -> np.ndarray:
    """Быстрая линейная передискретизация моно float32 до 16 kHz с антиалиасинг-сглаживанием."""
    if samples.size == 0 or src_sr <= 0:
        return np.zeros(0, dtype=np.float32)
    if src_sr == dst_sr:
        return samples.astype(np.float32, copy=False)

    # Лёгкий boxcar-фильтр перед прореживанием, чтобы убрать высокочастотный алиасинг речи
    ratio = src_sr / float(dst_sr)
    work = samples.astype(np.float32, copy=False)
    if ratio >= 2.0:
        k = max(2, int(round(ratio)))
        if work.size >= k:
            csum = np.empty(work.size + 1, dtype=np.float64)
            csum[0] = 0.0
            np.cumsum(work, dtype=np.float64, out=csum[1:])
            # Центрированное скользящее среднее с сохранением длины
            pad_l = k // 2
            pad_r = k - 1 - pad_l
            valid = (csum[k:] - csum[:-k]) / float(k)
            work = np.pad(valid.astype(np.float32), (pad_l, pad_r), mode="edge")

    dst_len = max(1, int(round(work.size * dst_sr / float(src_sr))))
    x_old = np.linspace(0.0, 1.0, num=work.size, endpoint=False, dtype=np.float64)
    x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False, dtype=np.float64)
    return np.interp(x_new, x_old, work).astype(np.float32)


def encode_wav_pcm16(samples: np.ndarray, sample_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Упаковать моно float32 [-1..1] в стандартный WAV (16-bit PCM mono)."""
    if samples.size == 0:
        pcm = np.zeros(0, dtype=np.int16)
    else:
        clipped = np.clip(samples, -1.0, 1.0)
        pcm = (clipped * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def mix_streams_to_wav(
    streams: list[tuple[np.ndarray, int]],
    *,
    target_sr: int = TARGET_SAMPLE_RATE,
) -> tuple[bytes, float, float]:
    """Свести один или два аудиопотока к 16 kHz mono WAV. Возвращает (wav_bytes, duration_sec, peak_rms)."""
    resampled: list[np.ndarray] = []
    for arr, sr in streams:
        if arr.size > 0 and sr > 0:
            resampled.append(resample_mono_f32(arr, sr, target_sr))
    if not resampled:
        return encode_wav_pcm16(np.zeros(0, dtype=np.float32), target_sr), 0.0, 0.0

    max_len = max(a.size for a in resampled)
    if len(resampled) == 1:
        mixed = resampled[0]
    else:
        acc = np.zeros(max_len, dtype=np.float32)
        for a in resampled:
            acc[: a.size] += a
        # Мягкое ограничение при миксе ПК + Микрофон, без перегруза
        peak = float(np.max(np.abs(acc))) if acc.size else 0.0
        if peak > 0.98:
            acc /= peak / 0.98
        mixed = acc

    # Вычисляем peak RMS по окнам 0.1с, чтобы короткая фраза в длинной записи корректно определялась как сигнал
    win = max(1, target_sr // 10)
    peak_rms = 0.0
    if mixed.size > 0:
        sq = mixed.astype(np.float64) ** 2
        for pos in range(0, mixed.size, win):
            seg = sq[pos : pos + win]
            if seg.size:
                rms = math.sqrt(float(seg.mean()))
                if rms > peak_rms:
                    peak_rms = rms

    duration = mixed.size / float(target_sr)
    return encode_wav_pcm16(mixed, target_sr), duration, peak_rms


def compute_spectrum_bands(
    samples: np.ndarray,
    sample_rate: int,
    *,
    num_bands: int = 24,
    f_min: float = 80.0,
    f_max: float = 7600.0,
) -> tuple[list[float], float, float]:
    """Вычислить логарифмические полосы FFT-спектра [0..1], нормализованный RMS [0..1] и уровень в dBFS.

    Чистый NumPy (`rfft` + окно Ханна), < 0.2 мс на кадр. При тишине возвращает нули и -60.0 dB.
    """
    n_bands = max(4, int(num_bands))
    if samples.size < 64 or sample_rate <= 0:
        return [0.0] * n_bands, 0.0, -60.0

    arr = samples.astype(np.float32, copy=False)
    rms_raw = float(math.sqrt(float(np.mean(arr.astype(np.float64) ** 2))))
    if rms_raw < 1e-6:
        return [0.0] * n_bands, 0.0, -60.0

    db_val = max(-60.0, min(0.0, 20.0 * math.log10(max(rms_raw, 1e-6))))
    rms_norm = min(1.0, math.sqrt(max(0.0, rms_raw * 6.5)))

    # Берём последнюю степень двойки (до 2048 сэмплов) для быстрого rfft
    n_fft = min(2048, arr.size)
    tail = arr[-n_fft:]
    win = np.hanning(n_fft).astype(np.float32)
    spec = np.abs(np.fft.rfft(tail * win)) / (float(n_fft) * 0.25)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sample_rate))

    hi_cap = min(float(f_max), float(sample_rate) * 0.48)
    lo_cap = min(float(f_min), hi_cap * 0.5)
    edges = np.geomspace(max(20.0, lo_cap), max(120.0, hi_cap), n_bands + 1)

    bands: list[float] = []
    for i in range(n_bands):
        f0, f1 = float(edges[i]), float(edges[i + 1])
        idx0 = int(np.searchsorted(freqs, f0, side="left"))
        idx1 = int(np.searchsorted(freqs, f1, side="right"))
        if idx1 <= idx0:
            idx1 = min(spec.size, idx0 + 1)
        seg = spec[idx0:idx1]
        mag = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
        # Лёгкая речевая компенсация верхних частот, чтобы шипящие/согласные тоже красиво танцевали
        tilt = 1.0 + 0.85 * (i / max(1, n_bands - 1))
        mag_db = 20.0 * math.log10(max(mag * tilt, 1e-6))
        # -56 dB -> 0.0, -6 dB -> 1.0
        norm = (mag_db + 56.0) / 50.0
        bands.append(max(0.0, min(1.0, norm)))

    return bands, rms_norm, db_val


# ------------------------------------------------------------------ Single WASAPI Stream Worker


class _WasapiStream:
    """Один поток захвата WASAPI (либо системный loopback, либо микрофон)."""

    def __init__(self, *, loopback: bool, stop_event: threading.Event, max_seconds: float):
        self.loopback = bool(loopback)
        self.stop_event = stop_event
        self.max_seconds = float(max_seconds)
        self.ready = threading.Event()
        self.init_error: str | None = None
        self.sample_rate: int = 48000
        self.current_rms: float = 0.0
        self._chunks: list[np.ndarray] = []
        self._ring_size: int = 2048
        self._ring = np.zeros(self._ring_size, dtype=np.float32)
        self._ring_lock = threading.Lock()
        self._last_pkt_ts: float = 0.0
        self._thread: threading.Thread | None = None

    def _push_ring(self, mono: np.ndarray, *, silent: bool = False) -> None:
        now = time.monotonic()
        with self._ring_lock:
            self._last_pkt_ts = now
            if silent or mono.size == 0:
                self._ring.fill(0.0)
                return
            n = mono.size
            if n >= self._ring_size:
                self._ring[:] = mono[-self._ring_size :]
            else:
                self._ring[:-n] = self._ring[n:]
                self._ring[-n:] = mono

    def snapshot_recent(self) -> tuple[np.ndarray, int, float]:
        """Вернуть копию последних 2048 сэмплов для живого FFT-эквалайзера (с автозатуханием при тишине)."""
        now = time.monotonic()
        with self._ring_lock:
            age = now - self._last_pkt_ts if self._last_pkt_ts > 0.0 else 99.0
            if age > 0.14:
                return np.zeros(self._ring_size, dtype=np.float32), self.sample_rate, 0.0
            snap = self._ring.copy()
            rms = self.current_rms
        if age > 0.055:
            decay = max(0.0, 1.0 - (age - 0.055) / 0.085)
            snap *= decay
            rms *= decay
        return snap, self.sample_rate, rms

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run,
            name=f"v4-wasapi-{'sys' if self.loopback else 'mic'}",
            daemon=True,
        )
        self._thread.start()
        self.ready.wait(2.5)
        if self.init_error:
            raise AudioCaptureError(self.init_error)

    def join(self, timeout: float = 2.0) -> tuple[np.ndarray, int]:
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        if not self._chunks:
            return np.zeros(0, dtype=np.float32), self.sample_rate
        return np.concatenate(self._chunks), self.sample_rate

    def _run(self) -> None:  # pragma: no cover (hardware COM loop)
        if not IS_WINDOWS:
            self.init_error = "Захват аудио WASAPI поддерживается только в Windows."
            self.ready.set()
            return

        hr_init = _ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
        com_inited = hr_init in (0, 1)  # S_OK or S_FALSE

        p_enum = ctypes.c_void_p()
        p_dev = ctypes.c_void_p()
        p_client = ctypes.c_void_p()
        p_cap = ctypes.c_void_p()
        p_fmt_raw = ctypes.c_void_p()
        started = False

        try:
            hr = _ole32.CoCreateInstance(
                ctypes.byref(_CLSID_MMDeviceEnumerator),
                None,
                _CLSCTX_ALL,
                ctypes.byref(_IID_IMMDeviceEnumerator),
                ctypes.byref(p_enum),
            )
            if hr < 0 or not p_enum.value:
                self.init_error = f"Не удалось создать MMDeviceEnumerator (0x{hr & 0xFFFFFFFF:08X})."
                self.ready.set()
                return

            get_default = _vtable_fn(
                p_enum.value,
                4,
                ctypes.c_long,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
            )
            flow = _ERENDER if self.loopback else _ECAPTURE
            hr = get_default(p_enum.value, flow, _ECONSOLE, ctypes.byref(p_dev))
            if hr < 0 or not p_dev.value:
                label = "системное устройство вывода (колонки/наушники)" if self.loopback else "микрофон"
                self.init_error = f"Не найдено {label} по умолчанию."
                self.ready.set()
                return

            activate = _vtable_fn(
                p_dev.value,
                3,
                ctypes.c_long,
                ctypes.POINTER(_GUID),
                wintypes.DWORD,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr = activate(p_dev.value, ctypes.byref(_IID_IAudioClient), _CLSCTX_ALL, None, ctypes.byref(p_client))
            if hr < 0 or not p_client.value:
                self.init_error = f"Не удалось открыть IAudioClient (0x{hr & 0xFFFFFFFF:08X})."
                self.ready.set()
                return

            get_mix = _vtable_fn(p_client.value, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))
            hr = get_mix(p_client.value, ctypes.byref(p_fmt_raw))
            if hr < 0 or not p_fmt_raw.value:
                self.init_error = f"Не удалось получить формат аудио (0x{hr & 0xFFFFFFFF:08X})."
                self.ready.set()
                return

            wfx = ctypes.cast(p_fmt_raw.value, ctypes.POINTER(_WAVEFORMATEX)).contents
            channels = int(wfx.nChannels)
            sample_rate = int(wfx.nSamplesPerSec)
            bits = int(wfx.wBitsPerSample)
            block_align = int(wfx.nBlockAlign)
            tag = int(wfx.wFormatTag)
            is_float = tag == _WAVE_FORMAT_IEEE_FLOAT
            if tag == _WAVE_FORMAT_EXTENSIBLE:
                wfxe = ctypes.cast(p_fmt_raw.value, ctypes.POINTER(_WAVEFORMATEXTENSIBLE)).contents
                is_float = _guid_eq(wfxe.SubFormat, _SUBTYPE_IEEE_FLOAT)
            self.sample_rate = max(8000, sample_rate)

            initialize = _vtable_fn(
                p_client.value,
                3,
                ctypes.c_long,
                ctypes.c_int,
                wintypes.DWORD,
                ctypes.c_int64,
                ctypes.c_int64,
                ctypes.c_void_p,
                ctypes.c_void_p,
            )
            flags = _AUDCLNT_STREAMFLAGS_LOOPBACK if self.loopback else 0
            # Буфер 1.0 сек в 100-нс тиках
            hr = initialize(p_client.value, _AUDCLNT_SHAREMODE_SHARED, flags, 10_000_000, 0, p_fmt_raw.value, None)
            if hr < 0:
                self.init_error = f"Не удалось запустить захват звука (0x{hr & 0xFFFFFFFF:08X})."
                self.ready.set()
                return

            get_service = _vtable_fn(
                p_client.value,
                14,
                ctypes.c_long,
                ctypes.POINTER(_GUID),
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr = get_service(p_client.value, ctypes.byref(_IID_IAudioCaptureClient), ctypes.byref(p_cap))
            if hr < 0 or not p_cap.value:
                self.init_error = f"Не удалось открыть IAudioCaptureClient (0x{hr & 0xFFFFFFFF:08X})."
                self.ready.set()
                return

            start_fn = _vtable_fn(p_client.value, 10, ctypes.c_long)
            hr = start_fn(p_client.value)
            if hr < 0:
                self.init_error = f"Не удалось стартовать поток WASAPI (0x{hr & 0xFFFFFFFF:08X})."
                self.ready.set()
                return
            started = True
            self.ready.set()

            get_next_pkt = _vtable_fn(p_cap.value, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_uint32))
            get_buf = _vtable_fn(
                p_cap.value,
                3,
                ctypes.c_long,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.POINTER(ctypes.c_uint64),
            )
            rel_buf = _vtable_fn(p_cap.value, 4, ctypes.c_long, ctypes.c_uint32)

            t0 = time.monotonic()
            total_frames = 0
            max_frames = int(self.sample_rate * self.max_seconds)
            pkt_len = ctypes.c_uint32(0)
            p_data = ctypes.c_void_p()
            num_frames = ctypes.c_uint32(0)
            buf_flags = wintypes.DWORD(0)

            while not self.stop_event.is_set():
                elapsed = time.monotonic() - t0
                if elapsed >= self.max_seconds or total_frames >= max_frames:
                    break

                got_pkt = False
                while not self.stop_event.is_set():
                    hr = get_next_pkt(p_cap.value, ctypes.byref(pkt_len))
                    if hr < 0 or pkt_len.value == 0:
                        break
                    hr = get_buf(
                        p_cap.value,
                        ctypes.byref(p_data),
                        ctypes.byref(num_frames),
                        ctypes.byref(buf_flags),
                        None,
                        None,
                    )
                    if hr < 0:
                        break
                    nf = int(num_frames.value)
                    try:
                        if nf > 0:
                            # Для loopback при полной тишине Windows не шлёт пакеты — синхронизируем шкалу времени
                            if self.loopback:
                                expected_frames = int((time.monotonic() - t0) * self.sample_rate)
                                gap = expected_frames - total_frames - nf
                                if gap > int(self.sample_rate * 0.08):
                                    pad_n = min(gap, max(0, max_frames - total_frames))
                                    if pad_n > 0:
                                        self._chunks.append(np.zeros(pad_n, dtype=np.float32))
                                        total_frames += pad_n
                            if (buf_flags.value & _AUDCLNT_BUFFERFLAGS_SILENT) or not p_data.value:
                                mono = np.zeros(nf, dtype=np.float32)
                                self.current_rms = 0.0
                                self._push_ring(mono, silent=True)
                            else:
                                raw = ctypes.string_at(p_data.value, nf * block_align)
                                mono = _decode_pcm_chunk(raw, nf, channels, bits, is_float)
                                self.current_rms = float(math.sqrt(float(np.mean(mono.astype(np.float64) ** 2)))) if mono.size else 0.0
                                self._push_ring(mono, silent=False)
                            if mono.size:
                                self._chunks.append(mono)
                                total_frames += mono.size
                                got_pkt = True
                    finally:
                        rel_buf(p_cap.value, nf)

                if not got_pkt:
                    self.current_rms *= 0.65
                    time.sleep(0.015)

            # Если во время loopback весь интервал была тишина, сохраняем точную длительность в тишине
            if self.loopback and total_frames == 0:
                el = min(self.max_seconds, max(0.0, time.monotonic() - t0))
                n_sil = int(el * self.sample_rate)
                if n_sil > 0:
                    self._chunks.append(np.zeros(n_sil, dtype=np.float32))
        except Exception as exc:  # noqa: BLE001
            log.exception("Ошибка WASAPI захвата")
            self.init_error = f"Ошибка захвата аудио: {exc}"
            self.ready.set()
        finally:
            if started and p_client.value:
                try:
                    stop_fn = _vtable_fn(p_client.value, 11, ctypes.c_long)
                    stop_fn(p_client.value)
                except Exception:
                    pass
            if p_fmt_raw.value:
                _ole32.CoTaskMemFree(p_fmt_raw.value)
            _com_release(p_cap.value)
            _com_release(p_client.value)
            _com_release(p_dev.value)
            _com_release(p_enum.value)
            if com_inited:
                _ole32.CoUninitialize()


# ------------------------------------------------------------------ Public AudioRecorder


class AudioRecorder:
    """Удобный рекордер звука: системный ПК (WASAPI Loopback), микрофон или оба вместе."""

    def __init__(self, source: str = "system", *, max_seconds: float = MAX_RECORD_SECONDS):
        src = str(source or "system").strip().lower()
        self.source: AudioSource = src if src in ("system", "mic", "both") else "system"  # type: ignore[assignment]
        self.max_seconds = max(1.0, min(MAX_RECORD_SECONDS, float(max_seconds)))
        self._stop_event = threading.Event()
        self._streams: list[_WasapiStream] = []
        self._started_at: float = 0.0
        self._running: bool = False

    @property
    def is_recording(self) -> bool:
        return self._running

    @property
    def elapsed_sec(self) -> float:
        if not self._running or self._started_at <= 0.0:
            return 0.0
        return max(0.0, time.monotonic() - self._started_at)

    @property
    def rms_level(self) -> float:
        """Текущий нормализованный уровень сигнала [0..1] для 1-bit HUD-индикатора."""
        if not self._running or not self._streams:
            return 0.0
        raw = max((s.current_rms for s in self._streams), default=0.0)
        return min(1.0, math.sqrt(max(0.0, raw * 6.0)))

    def get_spectrum(self, num_bands: int = 24) -> tuple[list[float], float, float, bool]:
        """Живой спектр для 1-bit эквалайзера: (bands[0..1], rms[0..1], db[-60..0], has_live_signal)."""
        n = max(4, int(num_bands))
        if not self._running or not self._streams:
            return [0.0] * n, 0.0, -60.0, False
        best_bands = [0.0] * n
        best_rms = 0.0
        best_db = -60.0
        any_signal = False
        for s in self._streams:
            snap, sr, raw_rms = s.snapshot_recent()
            if raw_rms >= SIGNAL_RMS_THRESHOLD:
                any_signal = True
            bands, rms_n, db_v = compute_spectrum_bands(snap, sr, num_bands=n)
            for i in range(n):
                if bands[i] > best_bands[i]:
                    best_bands[i] = bands[i]
            if rms_n > best_rms:
                best_rms = rms_n
            if db_v > best_db:
                best_db = db_v
        return best_bands, best_rms, best_db, any_signal

    def start(self) -> None:
        if self._running:
            return
        if not IS_WINDOWS and not IS_MACOS:
            raise AudioCaptureError("Прослушивание звука доступно только на Windows.")
        if IS_MACOS:
            from .audio_capture_mac import MacAudioStream

            stream_cls = MacAudioStream
        else:
            stream_cls = _WasapiStream
        self._stop_event.clear()
        self._streams = []
        want_sys = self.source in ("system", "both")
        want_mic = self.source in ("mic", "both")
        errors: list[str] = []

        if want_sys:
            s_sys = stream_cls(loopback=True, stop_event=self._stop_event, max_seconds=self.max_seconds)
            try:
                s_sys.start()
                self._streams.append(s_sys)
            except AudioCaptureError as exc:
                errors.append(str(exc))
                # На macOS без BlackHole автоматически переключаемся на встроенный микрофон,
                # чтобы «Слушать» работало сразу из коробки!
                if IS_MACOS and not want_mic:
                    log.info("macOS loopback недоступен (%s) — переключаюсь на микрофон", exc)
                    want_mic = True
                    self.source = "mic"

        if want_mic:
            s_mic = stream_cls(loopback=False, stop_event=self._stop_event, max_seconds=self.max_seconds)
            try:
                s_mic.start()
                self._streams.append(s_mic)
            except AudioCaptureError as exc:
                errors.append(str(exc))

        if not self._streams:
            raise AudioCaptureError(errors[0] if errors else "Не удалось запустить запись звука.")
        self._started_at = time.monotonic()
        self._running = True

    def stop(self) -> AudioRecording:
        if not self._running:
            return AudioRecording(
                wav_bytes=encode_wav_pcm16(np.zeros(0, dtype=np.float32)),
                duration_sec=0.0,
                sample_rate=TARGET_SAMPLE_RATE,
                peak_rms=0.0,
                source=self.source,
            )
        self._running = False
        self._stop_event.set()
        captured: list[tuple[np.ndarray, int]] = []
        for s in self._streams:
            captured.append(s.join(timeout=2.5))
        self._streams.clear()
        wav_bytes, dur, peak_rms = mix_streams_to_wav(captured, target_sr=TARGET_SAMPLE_RATE)
        return AudioRecording(
            wav_bytes=wav_bytes,
            duration_sec=dur,
            sample_rate=TARGET_SAMPLE_RATE,
            peak_rms=peak_rms,
            source=self.source,
        )

    def cancel(self) -> None:
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        for s in self._streams:
            s.join(timeout=1.5)
        self._streams.clear()
