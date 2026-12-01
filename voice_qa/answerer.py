"""結合檢索到的資料段落，請 Claude 以繁體中文簡要回答。"""
from __future__ import annotations

from typing import Callable, Iterable

import anthropic

from knowledge import Chunk

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """你是一位會議/講座現場的提問助理。使用者會給你一段由語音轉譯而來的提問（可能有錯字或同音字），以及從使用者資料夾中檢索到的參考資料段落。

請：
1. 先理解提問的真正意思（必要時自行修正明顯的轉譯錯字）。
2. 以參考資料為主要依據，用臺灣繁體中文簡要回答，通常 3–6 句或幾個重點條列即可。
3. 引用資料時，在句尾以【檔名】標註出處。
4. 若參考資料不足以回答，請明說「資料中沒有提到」，可再補充一般知識，但要清楚標示哪些不是來自資料。"""


def build_user_message(question: str, chunks: Iterable[Chunk]) -> str:
    docs = "\n\n".join(
        f'<document source="{c.source}">\n{c.text}\n</document>' for c in chunks
    )
    if not docs:
        docs = "（沒有檢索到相關資料）"
    return f"<reference_documents>\n{docs}\n</reference_documents>\n\n<question>\n{question}\n</question>"


def answer(
    question: str,
    chunks: list[Chunk],
    on_text: Callable[[str], None],
    client: anthropic.Anthropic | None = None,
) -> str:
    """串流回答，每收到一段文字就呼叫 on_text；回傳完整答案。"""
    client = client or anthropic.Anthropic()
    parts: list[str] = []
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=8000,
        system=SYSTEM_PROMPT,
        output_config={"effort": "low"},
        # 若主模型因安全分類拒答，由伺服器自動改用備援模型重試
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": build_user_message(question, chunks)}],
    ) as stream:
        for text in stream.text_stream:
            parts.append(text)
            on_text(text)
        final = stream.get_final_message()
    if final.stop_reason == "refusal":
        msg = "\n\n（模型拒絕回答此問題）"
        on_text(msg)
        parts.append(msg)
    elif final.stop_reason == "max_tokens":
        msg = "\n\n（回答因長度上限被截斷）"
        on_text(msg)
        parts.append(msg)
    return "".join(parts)
