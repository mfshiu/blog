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


class Segmenter:
    """以音量（RMS）偵測說話段落：說話後停頓超過 pause_s 秒，就視為一個提問結束。

    feed() 每次餵入一小段音訊（建議 0.1 秒），回傳已完成的提問音訊清單。
    """

    def __init__(self, samplerate: int = SAMPLE_RATE, pause_s: float = 1.5,
                 min_speech_s: float = 0.6, max_s: float = 60.0, preroll_s: float = 0.3):
        self.sr = samplerate
        self.pause_s = pause_s
        self.min_speech_s = min_speech_s
        self.max_s = max_s
        self.preroll_s = preroll_s
        self.noise = None          # 背景噪音估計
        self.level = 0.0           # 目前音量（0–1），給音量表用
        self.in_speech = False
        self._buf: list[np.ndarray] = []
        self._pre: list[np.ndarray] = []
        self._loud_run = 0
        self._silence = 0.0
        self._speech = 0.0

    @property
    def threshold(self) -> float:
        return max((self.noise or 0.0) * 3.0, 0.008)

    def feed(self, block: np.ndarray) -> list[np.ndarray]:
        block = block.reshape(-1)
        dur = len(block) / self.sr
        rms = float(np.sqrt(np.mean(block ** 2))) if len(block) else 0.0
        self.level = min(1.0, rms * 10)
        if self.noise is None:
            self.noise = rms
        out: list[np.ndarray] = []
        loud = rms > self.threshold

        if not self.in_speech:
            self.noise = 0.95 * self.noise + 0.05 * rms   # 只在安靜時更新噪音估計
            self._pre.append(block)
            while sum(len(b) for b in self._pre) / self.sr > self.preroll_s:
                self._pre.pop(0)
            self._loud_run = self._loud_run + 1 if loud else 0
            if self._loud_run >= 2:       # 連續兩小段夠大聲才算開始說話
                self.in_speech = True
                self._buf = list(self._pre)
                self._pre = []
                self._speech = sum(len(b) for b in self._buf) / self.sr
                self._silence = 0.0
            return out

        self._buf.append(block)
        if loud:
            self._speech += dur + self._silence
            self._silence = 0.0
        else:
            self._silence += dur
        total = sum(len(b) for b in self._buf) / self.sr
        if self._silence >= self.pause_s or total >= self.max_s:
            seg = self._finish()
            if seg is not None:
                out.append(seg)
        return out

    def _finish(self):
        seg = np.concatenate(self._buf) if self._buf else None
        enough = self._speech >= self.min_speech_s
        self.in_speech = False
        self._buf, self._pre = [], []
        self._loud_run, self._silence, self._speech = 0, 0.0, 0.0
        return seg if enough else None

    def flush(self):
        """停止時把還在說的那段收尾。"""
        return self._finish() if self.in_speech else None


class ContinuousRecorder:
    """持續錄音並自動切出一題一題的提問，交給 on_segment(audio, seconds) 處理。"""

    def __init__(self, on_segment, on_speech_start=None, pause_s: float = 1.5,
                 samplerate: int = SAMPLE_RATE):
        self.sr = samplerate
        self.on_segment = on_segment
        self.on_speech_start = on_speech_start or (lambda: None)
        self.seg = Segmenter(samplerate, pause_s=pause_s)
        self._q: queue.Queue = queue.Queue()
        self._stream = None
        self._thread = None
        self._running = False

    @property
    def is_recording(self) -> bool:
        return self._running

    @property
    def level(self) -> float:
        return self.seg.level

    def start(self) -> None:
        import sounddevice as sd
        self._running = True
        self._stream = sd.InputStream(
            samplerate=self.sr, channels=1, dtype="float32", blocksize=self.sr // 10,
            callback=lambda indata, *_: self._q.put(indata.copy()),
        )
        self._stream.start()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        while self._running or not self._q.empty():
            try:
                block = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            was = self.seg.in_speech
            for audio in self.seg.feed(block):
                self.on_segment(audio, len(audio) / self.sr)
            if self.seg.in_speech and not was:
                self.on_speech_start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        last = self.seg.flush()
        if last is not None:
            self.on_segment(last, len(last) / self.sr)
