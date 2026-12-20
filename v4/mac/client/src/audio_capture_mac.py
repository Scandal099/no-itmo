"""Захват звука на macOS через sounddevice (PortAudio).

Микрофон работает через стандартный input-поток. Системный звук на macOS
можно захватить только при наличии виртуального loopback-устройства
(BlackHole / Loopback / Soundflower) — если оно найдено, используем его.
"""

from __future__ import annotations

import math
import threading
import time

import numpy as np

from .audio_capture import AudioCaptureError, TARGET_SAMPLE_RATE


def _load_sounddevice():
    try:
        import sounddevice as sd  # type: ignore
        return sd
    except Exception:
        return None


def _find_device(sd, *, loopback: bool) -> int | None:
    try:
        devices = list(sd.query_devices())
    except Exception:
        return None
    if loopback:
        for idx, dev in enumerate(devices):
            name = str(dev.get("name", "")).lower()
            if int(dev.get("max_input_channels", 0)) > 0 and any(
                key in name for key in ("blackhole", "loopback", "soundflower", "vb-cable")
            ):
                return idx
        return None
    try:
        default_in = sd.default.device[0]
        if default_in is not None and int(default_in) >= 0:
            return int(default_in)
    except Exception:
        pass
    for idx, dev in enumerate(devices):
        if int(dev.get("max_input_channels", 0)) > 0:
            return idx
    return None


class MacAudioStream:
    """Поток записи с микрофона/loopback-устройства, совместимый с _WasapiStream."""

    def __init__(self, *, loopback: bool = False, stop_event: threading.Event, max_seconds: float):
        self.loopback = loopback
        self.stop_event = stop_event
        self.max_seconds = float(max_seconds)
        self.sample_rate = TARGET_SAMPLE_RATE
        self.current_rms = 0.0
        self.init_error = ""
        self.ready = threading.Event()
        self._chunks: list[np.ndarray] = []
        self._ring_size = 4096
        self._ring = np.zeros(self._ring_size, dtype=np.float32)
        self._ring_pos = 0
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def snapshot_recent(self) -> tuple[np.ndarray, int, float]:
        with self._lock:
            # Разворачиваем кольцевой буфер в хронологический порядок, иначе FFT получает стык с фазовым скачком
            snap = np.roll(self._ring, -self._ring_pos).copy()
            rms = self.current_rms
        return snap, self.sample_rate, rms

    def _push_ring(self, mono: np.ndarray) -> None:
        if mono.size == 0:
            return
        with self._lock:
            n = mono.size
            if n >= self._ring_size:
                self._ring[:] = mono[-self._ring_size :]
                self._ring_pos = 0
            else:
                end = self._ring_pos + n
                if end <= self._ring_size:
                    self._ring[self._ring_pos : end] = mono
                else:
                    first = self._ring_size - self._ring_pos
                    self._ring[self._ring_pos :] = mono[:first]
                    self._ring[: n - first] = mono[first:]
                self._ring_pos = (self._ring_pos + n) % self._ring_size

    def start(self) -> None:
        sd = _load_sounddevice()
        if sd is None:
            raise AudioCaptureError(
                "Для захвата звука на macOS установите sounddevice (pip install sounddevice)."
            )
        dev = _find_device(sd, loopback=self.loopback)
        if dev is None:
            if self.loopback:
                raise AudioCaptureError(
                    "Системный звук на macOS требует виртуального аудиоустройства BlackHole/Loopback."
                )
            raise AudioCaptureError("Не найден микрофон для захвата звука.")
        try:
            self.sample_rate = int(sd.query_devices(dev).get("default_samplerate") or TARGET_SAMPLE_RATE)
            self.sample_rate = max(8000, min(48000, self.sample_rate))
        except Exception:
            self.sample_rate = TARGET_SAMPLE_RATE
        self._thread = threading.Thread(
            target=self._run, args=(sd, dev), name=f"v4-mac-audio-{'sys' if self.loopback else 'mic'}", daemon=True
        )
        self._thread.start()
        self.ready.wait(1.0)
        if self.init_error:
            raise AudioCaptureError(self.init_error)

    def _run(self, sd, dev: int) -> None:  # pragma: no cover (hardware loop)
        try:
            with sd.InputStream(
                device=dev, channels=1, samplerate=self.sample_rate, dtype="float32", blocksize=1024
            ) as stream:
                self.ready.set()
                t0 = time.monotonic()
                while not self.stop_event.is_set() and time.monotonic() - t0 < self.max_seconds:
                    data, overflowed = stream.read(1024)
                    mono = np.asarray(data, dtype=np.float32).reshape(-1)
                    if mono.size == 0:
                        continue
                    self.current_rms = float(math.sqrt(float(np.mean(mono.astype(np.float64) ** 2))))
                    self._push_ring(mono)
                    self._chunks.append(mono.copy())
        except Exception as exc:  # noqa: BLE001
            self.init_error = f"Ошибка захвата звука macOS: {exc}"
        finally:
            self.ready.set()

    def join(self, timeout: float = 2.0) -> tuple[np.ndarray, int]:
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        if not self._chunks:
            return np.zeros(0, dtype=np.float32), self.sample_rate
        return np.concatenate(self._chunks), self.sample_rate
