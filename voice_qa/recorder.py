"""麥克風錄音：開始 / 停止，存成 16 kHz 單聲道 WAV。"""
from __future__ import annotations

import queue
import threading

import numpy as np
import soundfile as sf

SAMPLE_RATE = 16000


class Recorder:
    def __init__(self, samplerate: int = SAMPLE_RATE):
        self.samplerate = samplerate
        self._q: queue.Queue = queue.Queue()
        self._stream = None
        self._frames: list[np.ndarray] = []
        self._lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        return self._stream is not None

    def _callback(self, indata, frames, time_info, status):
        self._q.put(indata.copy())

    def start(self) -> None:
        if self._stream is not None:
            return
        self._frames = []
        self._q = queue.Queue()
        import sounddevice as sd  # 延後載入：缺少 PortAudio 時只影響錄音，不影響開啟視窗
        self._stream = sd.InputStream(
            samplerate=self.samplerate, channels=1, dtype="float32",
            callback=self._callback,
        )
        self._stream.start()

    def stop(self, path: str) -> float:
        """停止錄音並寫入 path，回傳秒數。"""
        if self._stream is None:
            raise RuntimeError("尚未開始錄音")
        self._stream.stop()
        self._stream.close()
        self._stream = None
        while not self._q.empty():
            self._frames.append(self._q.get())
        if not self._frames:
            raise RuntimeError("沒有錄到任何聲音")
        audio = np.concatenate(self._frames, axis=0)
        sf.write(path, audio, self.samplerate)
        return len(audio) / self.samplerate
