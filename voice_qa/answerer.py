"""結合檢索到的資料段落，請 Claude 以繁體中文簡要回答。"""
from __future__ import annotations

import time
from typing import Callable, Iterable

import anthropic

from knowledge import Chunk

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """你是現場的提問助理。使用者給你一段語音轉譯的提問（可能有錯字或同音字），以及從資料夾檢索到的參考資料。

回答方式：
- 用臺灣繁體中文的口語回答，像當面跟人說話一樣自然，可以直接唸出來。
- 簡短扼要：先一句話講結論，再補一兩句重點，總共大約 2–4 句、150 字以內。
- 不要用條列、標題、粗體、表格或任何 Markdown 符號。
- 以參考資料為主要依據。需要提到出處時，口語帶過即可，例如「根據講義的內容」，不要寫檔名或括號標註。
- 提問有明顯的轉譯錯字時，自行理解真正的意思來回答，不必指出錯字。
- 資料裡沒有提到的，就直說「資料裡沒有提到」，可以再用一句話補充一般常識，並說明那是一般常識。"""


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
    log: Callable[[str], None] = lambda _m: None,
) -> str:
    """串流回答，每收到一段文字就呼叫 on_text；log 會收到處理進度訊息。回傳完整答案。"""
    client = client or anthropic.Anthropic()
    parts: list[str] = []
    ref_chars = sum(len(c.text) for c in chunks)
    log(f"傳送提問與 {len(chunks)} 段參考資料（約 {ref_chars} 字）給 Claude（{MODEL}）…")
    t0 = time.time()
    first = True
    with client.beta.messages.stream(
        model=MODEL,
        system=SYSTEM_PROMPT,
        max_tokens=2000,
        output_config={"effort": "low"},
        # 若主模型因安全分類拒答，由伺服器自動改用備援模型重試
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": build_user_message(question, chunks)}],
    ) as stream:
        log("等待 Claude 回應…")
        for text in stream.text_stream:
            if first:
                log(f"開始收到回答（等候 {time.time() - t0:.1f} 秒）")
                first = False
            parts.append(text)
            on_text(text)
        final = stream.get_final_message()
    u = final.usage
    log(f"回答完成，耗時 {time.time() - t0:.1f} 秒（輸入 {u.input_tokens} / 輸出 {u.output_tokens} tokens）")
    if final.model != MODEL:
        log(f"主模型拒答，已改由備援模型 {final.model} 回答")
    if final.stop_reason == "refusal":
        msg = "\n\n（模型拒絕回答此問題）"
        on_text(msg)
        parts.append(msg)
    elif final.stop_reason == "max_tokens":
        msg = "\n\n（回答因長度上限被截斷）"
        on_text(msg)
        parts.append(msg)
    return "".join(parts)
