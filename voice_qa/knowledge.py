"""讀取資料夾內的檔案、切段，並以關鍵詞重疊度找出與問題最相關的段落。"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".json", ".html", ".htm", ".py", ".log"}
SUPPORTED_EXT = TEXT_EXT | {".pdf", ".docx"}
CHUNK_CHARS = 800
CHUNK_OVERLAP = 150
MAX_FILE_BYTES = 30 * 1024 * 1024


@dataclass
class Chunk:
    source: str   # 相對路徑
    text: str
    tokens: Counter


def _read_file(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        return "\n".join((p.extract_text() or "") for p in PdfReader(path).pages)
    if ext == ".docx":
        import docx
        return "\n".join(p.text for p in docx.Document(path).paragraphs)
    for enc in ("utf-8", "utf-8-sig", "cp950", "big5"):
        try:
            with open(path, encoding=enc) as f:
                text = f.read()
            if ext in {".html", ".htm"}:
                text = re.sub(r"<[^>]+>", " ", text)
            return text
        except UnicodeDecodeError:
            continue
    return ""


_WORD = re.compile(r"[A-Za-z0-9_]+")
# 常見虛字，單獨出現時不列入比對
STOP_CHARS = set("的了在是我你他她它們這那和與及或也都就而且嗎呢吧啊請問什麼怎麼哪裡如何為有個一些")


def tokenize(text: str) -> Counter:
    """中文用字元 bigram（加單字），英數用小寫單字。"""
    tokens: list[str] = [w.lower() for w in _WORD.findall(text)]
    # 依連續中文片段產生 bigram，避免跨越標點
    for run in re.findall(r"[㐀-鿿豈-﫿]+", text):
        tokens.extend(ch for ch in run if ch not in STOP_CHARS)
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return Counter(tokens)


def _split(text: str) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= CHUNK_CHARS:
        return [text] if text else []
    chunks, start = [], 0
    while start < len(text):
        end = min(start + CHUNK_CHARS, len(text))
        # 盡量在句尾或換行切
        cut = max(text.rfind(c, start + CHUNK_CHARS // 2, end) for c in "\n。！？.!?")
        if end < len(text) and cut > start:
            end = cut + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return [c for c in chunks if c]


class KnowledgeBase:
    def __init__(self):
        self.folder: str | None = None
        self.chunks: list[Chunk] = []
        self.files: list[str] = []
        self.skipped: list[str] = []
        self._df: Counter = Counter()

    def load(self, folder: str, progress=None) -> None:
        self.folder = folder
        self.chunks, self.files, self.skipped = [], [], []
        self._df = Counter()
        for root, dirs, names in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in sorted(names):
                path = os.path.join(root, name)
                rel = os.path.relpath(path, folder)
                if os.path.splitext(name)[1].lower() not in SUPPORTED_EXT:
                    continue
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    self.skipped.append(rel)
                    continue
                if progress:
                    progress(rel)
                try:
                    text = _read_file(path)
                except Exception:
                    self.skipped.append(rel)
                    continue
                pieces = _split(text)
                if not pieces:
                    continue
                self.files.append(rel)
                for piece in pieces:
                    toks = tokenize(piece)
                    self.chunks.append(Chunk(rel, piece, toks))
                    self._df.update(toks.keys())

    def search(self, query: str, max_chars: int = 24000, top_k: int = 30) -> list[Chunk]:
        """BM25 排序，回傳總長度不超過 max_chars 的前幾段。"""
        if not self.chunks:
            return []
        q = tokenize(query)
        n = len(self.chunks)
        avg_len = sum(sum(c.tokens.values()) for c in self.chunks) / n
        k1, b = 1.5, 0.75
        scored = []
        for c in self.chunks:
            dl = sum(c.tokens.values())
            s = 0.0
            for t in q:
                tf = c.tokens.get(t, 0)
                if not tf:
                    continue
                idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
                s += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * dl / avg_len))
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        out, total = [], 0
        for _s, c in scored[:top_k]:
            if total + len(c.text) > max_chars:
                break
            out.append(c)
            total += len(c.text)
        return out
