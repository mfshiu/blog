"""以 faster-whisper 在本機轉譯音訊（離線，不需 API 金鑰）。"""
from __future__ import annotations

from typing import Callable

# faster-whisper 載入很慢，延後到第一次轉譯時才 import，讓視窗能立刻開啟
_model_cache: dict = {}

MODEL_SIZES_MB = {"tiny": 75, "base": 145, "small": 480, "medium": 1500, "large-v3": 3100}


def transcribe(
    audio,  # 音檔路徑，或 16 kHz 單聲道 float32 numpy 陣列
    model_size: str = "small",
    language: str | None = "zh",
    log: Callable[[str], None] = lambda _m: None,
) -> str:
    """第一次使用會下載模型；之後從快取載入。log 會收到處理進度訊息。"""
    model = _model_cache.get(model_size)
    if model is None:
        log("載入語音辨識套件…")
        from faster_whisper import WhisperModel
        log(f"載入 Whisper「{model_size}」模型"
                 f"（第一次使用需下載約 {MODEL_SIZES_MB.get(model_size, '?')} MB，請稍候）…")
        model = WhisperModel(model_size, device="auto", compute_type="int8")
        _model_cache[model_size] = model
        log("模型載入完成。")
    else:
        log(f"使用已載入的「{model_size}」模型。")

    log("開始辨識語音…")
    segments, info = model.transcribe(
        audio, language=language, vad_filter=True, beam_size=5,
        initial_prompt="以下是繁體中文的提問。" if language == "zh" else None,
    )
    if language is None:
        log(f"偵測到語言：{info.language}（信心 {info.language_probability:.0%}）")
    texts = []
    for seg in segments:  # 產生器：逐段辨識
        texts.append(seg.text)
        log(f"辨識進度 {seg.end:.1f} / {info.duration:.1f} 秒：{seg.text.strip()}")
    return "".join(texts).strip()
