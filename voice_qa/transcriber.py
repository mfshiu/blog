"""以 faster-whisper 在本機轉譯音訊（離線，不需 API 金鑰）。"""
from __future__ import annotations

# faster-whisper 載入很慢，延後到第一次轉譯時才 import，讓視窗能立刻開啟
_model_cache: dict = {}


def transcribe(path: str, model_size: str = "small", language: str | None = "zh") -> str:
    """第一次使用會下載模型；之後從快取載入。"""
    model = _model_cache.get(model_size)
    if model is None:
        from faster_whisper import WhisperModel
        model = WhisperModel(model_size, device="auto", compute_type="int8")
        _model_cache[model_size] = model
    segments, _info = model.transcribe(
        path, language=language, vad_filter=True, beam_size=5,
        initial_prompt="以下是繁體中文的提問。" if language == "zh" else None,
    )
    return "".join(seg.text for seg in segments).strip()
