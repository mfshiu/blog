"""語音提問助理：錄下提問 → 轉譯 → 查詢資料夾 → 由 Claude 整理簡要回答。"""
from __future__ import annotations

import os
import queue
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

print("語音提問助理啟動中…", flush=True)

import anthropic

from answerer import answer
from knowledge import KnowledgeBase
from recorder import ContinuousRecorder, Recorder

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"]
# Whisper 在靜音或雜音上常見的幻覺句，邊問邊答時直接略過
HALLUCINATIONS = ("謝謝觀看", "謝謝收看", "請不吝點贊", "訂閱", "字幕", "Thank you for watching")


class Switch(tk.Canvas):
    """簡單的開關元件（ON / OFF）。"""

    def __init__(self, master, variable: tk.BooleanVar, command=None, **kw):
        super().__init__(master, width=46, height=24, highlightthickness=0,
                         bg=master.winfo_toplevel().cget("bg"), cursor="hand2", **kw)
        self.var, self.command, self.enabled = variable, command, True
        self.bind("<Button-1>", self._toggle)
        variable.trace_add("write", lambda *_: self._draw())
        self._draw()

    def _toggle(self, _e=None):
        if self.enabled:
            self.var.set(not self.var.get())
            if self.command:
                self.command()

    def set_enabled(self, on: bool):
        self.enabled = on
        self._draw()

    def _draw(self):
        self.delete("all")
        on = self.var.get()
        track = ("#34a853" if on else "#b0b0b0") if self.enabled else ("#9fd3ad" if on else "#d6d6d6")
        self.create_oval(2, 2, 22, 22, fill=track, outline=track)
        self.create_oval(24, 2, 44, 22, fill=track, outline=track)
        self.create_rectangle(12, 2, 34, 22, fill=track, outline=track)
        x = 34 if on else 12
        self.create_oval(x - 9, 3, x + 9, 21, fill="white", outline="#999")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("語音提問助理")
        self.geometry("920x940")
        self.minsize(640, 520)

        self.kb = KnowledgeBase()
        self.recorder = Recorder()
        self.audio_path = os.path.join(tempfile.gettempdir(), "voice_qa_question.wav")
        self.has_audio = False
        self.q_count = 0  # 題號
        self.busy = False
        self.ui_queue: queue.Queue = queue.Queue()
        self.rec_started = 0.0
        # 邊問邊答
        self.live_var = tk.BooleanVar(value=False)
        self.live_rec: ContinuousRecorder | None = None
        self.live_jobs: queue.Queue = queue.Queue()
        self.live_pending = 0
        self.live_worker: threading.Thread | None = None

        self._build_ui()
        self._refresh_buttons()
        self.after(50, self._drain_queue)

    # ---------- UI ----------
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # 1. 資料來源
        src = ttk.LabelFrame(self, text="1. 資料來源資料夾")
        src.pack(fill="x", **pad)
        self.folder_var = tk.StringVar(value="（尚未選擇）")
        ttk.Button(src, text="選擇資料夾…", command=self.choose_folder).pack(side="left", **pad)
        ttk.Label(src, textvariable=self.folder_var).pack(side="left", fill="x", expand=True, **pad)

        # 2–5. 操作按鈕
        ctl = ttk.LabelFrame(self, text="操作")
        ctl.pack(fill="x", **pad)
        self.btn_start = ttk.Button(ctl, text="2. 啟動錄音", command=self.start_recording)
        self.btn_stop = ttk.Button(ctl, text="3. 結束錄音", command=self.stop_recording)
        self.btn_trans = ttk.Button(ctl, text="4. 轉譯音訊", command=self.do_transcribe)
        self.btn_answer = ttk.Button(ctl, text="5. 整理回答", command=self.do_answer)
        for b in (self.btn_start, self.btn_stop, self.btn_trans, self.btn_answer):
            b.pack(side="left", **pad)
        self.auto_var = tk.BooleanVar(value=True)
        self.auto_chk = ttk.Checkbutton(ctl, text="結束錄音後自動轉譯並回答", variable=self.auto_var)
        self.auto_chk.pack(side="left", **pad)

        live = ttk.LabelFrame(self, text="邊問邊答")
        live.pack(fill="x", **pad)
        self.live_switch = Switch(live, self.live_var, command=self._on_live_toggle)
        self.live_switch.pack(side="left", padx=(8, 4), pady=4)
        self.live_label = ttk.Label(live, text="關閉：一次錄一題，手動結束")
        self.live_label.pack(side="left")
        ttk.Label(live, text="   停頓幾秒算問完：").pack(side="left")
        self.pause_var = tk.DoubleVar(value=1.5)
        self.pause_spin = ttk.Spinbox(live, from_=0.6, to=5.0, increment=0.1,
                                      textvariable=self.pause_var, width=5)
        self.pause_spin.pack(side="left")
        ttk.Label(live, text="   音量：").pack(side="left")
        self.level_bar = ttk.Progressbar(live, mode="determinate", maximum=1.0, length=120)
        self.level_bar.pack(side="left", padx=(0, 8))
        self.live_state = ttk.Label(live, text="", foreground="#1a4f8b")
        self.live_state.pack(side="left")

        opt = ttk.Frame(self)
        opt.pack(fill="x", **pad)
        ttk.Label(opt, text="語音模型：").pack(side="left")
        self.model_var = tk.StringVar(value="small")
        ttk.Combobox(opt, textvariable=self.model_var, values=WHISPER_MODELS,
                     width=10, state="readonly").pack(side="left")
        ttk.Label(opt, text="  語言：").pack(side="left")
        self.lang_var = tk.StringVar(value="zh")
        ttk.Combobox(opt, textvariable=self.lang_var, values=["zh", "en", "ja", "自動"],
                     width=6, state="readonly").pack(side="left")

        # 提問（可手動修改）
        qf = ttk.LabelFrame(self, text="提問（轉譯結果，可手動修改）")
        qf.pack(fill="x", **pad)
        self.question = tk.Text(qf, height=3, wrap="word", font=("Microsoft JhengHei", 12))
        self.question.pack(fill="x", **pad)

        # 回答
        af = ttk.LabelFrame(self, text="回答")
        af.pack(fill="both", expand=True, **pad)
        self.answer_box = ScrolledText(af, height=8, wrap="word", font=("Microsoft JhengHei", 12))
        self.answer_box.tag_configure("title", font=("Microsoft JhengHei", 13, "bold"),
                                      foreground="#1a4f8b", spacing1=6, spacing3=4)
        self.answer_box.pack(fill="both", expand=True, **pad)
        abar = ttk.Frame(af)
        abar.pack(fill="x")
        ttk.Button(abar, text="清除回答（題號從 1 開始）", command=self.clear_answers).pack(
            side="right", **pad)
        ttk.Button(abar, text="複製全部答案", command=self.copy_answers).pack(side="right", **pad)

        # 參考來源
        rf = ttk.LabelFrame(self, text="參考的資料段落")
        rf.pack(fill="x", **pad)
        self.refs = tk.Listbox(rf, height=4)
        self.refs.pack(fill="x", **pad)

        self.status = tk.StringVar(value="請先選擇資料來源資料夾，或直接錄音。")
        bar = ttk.Frame(self)
        bar.pack(fill="x", side="bottom")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=160)
        self.progress.pack(side="right", padx=8, pady=2)
        ttk.Label(bar, textvariable=self.status, relief="sunken", anchor="w").pack(
            fill="x", side="left", expand=True)

        lf = ttk.LabelFrame(self, text="處理訊息")
        lf.pack(fill="x", side="bottom", **pad)
        self.log_box = ScrolledText(lf, height=6, wrap="word", state="disabled",
                                    font=("Menlo", 11), foreground="#444")
        self.log_box.pack(fill="x", **pad)
        self.log("程式已啟動。請選擇資料來源資料夾，或直接按「啟動錄音」；要連續問答請打開「邊問邊答」開關。")

    def log(self, msg: str):
        """在「處理訊息」區加上一行附時間的訊息，並同步更新狀態列。"""
        self.status.set(msg)
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{time.strftime('%H:%M:%S')}] {msg}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _refresh_buttons(self):
        live = self.live_var.get()
        self.btn_start.configure(text="2. 開始邊問邊答" if live else "2. 啟動錄音")
        self.btn_stop.configure(text="3. 停止" if live else "3. 結束錄音")
        if self.live_rec is not None:  # 邊問邊答進行中
            for b in (self.btn_start, self.btn_trans, self.btn_answer):
                b.state(["disabled"])
            self.btn_stop.state(["!disabled"])
            self.live_switch.set_enabled(False)
            return
        self.live_switch.set_enabled(not self.recorder.is_recording and self.live_pending == 0)
        rec = self.recorder.is_recording
        idle = not self.busy and self.live_pending == 0
        self.btn_start.state(["!disabled"] if idle and not rec else ["disabled"])
        self.btn_stop.state(["!disabled"] if rec else ["disabled"])
        self.btn_trans.state(["!disabled"] if idle and not rec and self.has_audio else ["disabled"])
        self.btn_answer.state(["!disabled"] if idle and not rec else ["disabled"])

    # ---------- 背景執行緒與 UI 溝通 ----------
    def _post(self, fn, *args):
        self.ui_queue.put((fn, args))

    def _drain_queue(self):
        try:
            while True:
                fn, args = self.ui_queue.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        if self.live_rec is not None:
            self.level_bar["value"] = self.live_rec.level
        elif float(self.level_bar["value"]):
            self.level_bar["value"] = 0
        if self.recorder.is_recording:
            self.status.set(f"錄音中… {time.time() - self.rec_started:.0f} 秒")
        self.after(50, self._drain_queue)

    def _run_bg(self, work, status_text):
        self.busy = True
        self.log(status_text)
        self.progress.start(12)
        self._refresh_buttons()

        def runner():
            try:
                work()
            except anthropic.AuthenticationError:
                self._post(self._error, "Claude API 金鑰無效，請設定 ANTHROPIC_API_KEY 環境變數。")
            except anthropic.APIConnectionError:
                self._post(self._error, "無法連線到 Claude API，請檢查網路。")
            except anthropic.RateLimitError:
                self._post(self._error, "Claude API 使用量已達上限，請稍後再試。")
            except anthropic.APIStatusError as e:
                self._post(self._error, f"Claude API 錯誤（{e.status_code}）：{e.message}")
            except Exception as e:  # noqa: BLE001
                self._post(self._error, f"{type(e).__name__}: {e}")
            finally:
                self._post(self._done)

        threading.Thread(target=runner, daemon=True).start()

    def _done(self):
        self.busy = False
        self.progress.stop()
        self._refresh_buttons()

    def _error(self, msg):
        self.log(f"發生錯誤：{msg}")
        messagebox.showerror("錯誤", msg)

    # ---------- 1. 選擇資料夾 ----------
    def choose_folder(self):
        folder = filedialog.askdirectory(title="選擇資料來源資料夾")
        if not folder:
            return
        self.folder_var.set(folder)

        def work():
            self.kb.load(folder, progress=lambda f: self._post(self.log, f"讀取檔案：{f}"))
            msg = f"已載入 {len(self.kb.files)} 個檔案，共 {len(self.kb.chunks)} 個段落。"
            if self.kb.skipped:
                msg += f"（略過 {len(self.kb.skipped)} 個無法讀取的檔案）"
            self._post(self.log, msg)
            for f in self.kb.skipped:
                self._post(self.log, f"略過（太大或無法讀取）：{f}")

        self._run_bg(work, "讀取資料夾中…")

    # ---------- 2 / 3. 錄音 ----------
    def start_recording(self):
        if self.live_var.get():
            self.start_live()
            return
        try:
            self.recorder.start()
        except Exception as e:  # noqa: BLE001
            self.log(f"無法開啟麥克風：{e}")
            messagebox.showerror("錄音失敗", f"無法開啟麥克風：{e}")
            return
        self.rec_started = time.time()
        self.log("開始錄音，請說出提問…")
        self._refresh_buttons()

    def stop_recording(self):
        if self.live_rec is not None:
            self.stop_live()
            return
        try:
            secs = self.recorder.stop(self.audio_path)
        except Exception as e:  # noqa: BLE001
            self._refresh_buttons()
            messagebox.showerror("錄音失敗", str(e))
            return
        self.has_audio = True
        self.log(f"錄音結束，共 {secs:.1f} 秒。")
        self._refresh_buttons()
        if self.auto_var.get():
            self.do_transcribe(then_answer=True)

    # ---------- 4. 轉譯 ----------
    def do_transcribe(self, then_answer=False):
        model = self.model_var.get()
        lang = None if self.lang_var.get() == "自動" else self.lang_var.get()

        def work():
            from transcriber import transcribe
            text = transcribe(self.audio_path, model_size=model, language=lang,
                              log=lambda m: self._post(self.log, m))
            self._post(self._set_question, text)
            self._post(self.log, "轉譯完成。" if text else "沒有辨識到語音內容，請再錄一次。")
            if then_answer and text:
                self._post(self.do_answer)

        self._run_bg(work, f"轉譯中（{model} 模型，首次使用需下載）…")

    def _set_question(self, text):
        self.question.delete("1.0", "end")
        self.question.insert("1.0", text)

    def _begin_answer(self, q, chunks):
        """在回答區加上「第 N 題：題目」，並列出參考段落。"""
        self.q_count += 1
        if self.answer_box.get("1.0", "end").strip():
            self.answer_box.insert("end", "\n\n")
        self.answer_box.insert("end", f"第 {self.q_count} 題：{' '.join(q.split())}\n", "title")
        self.answer_box.see("end")
        self.refs.delete(0, "end")
        for c in chunks:
            self.refs.insert("end", f"{c.source}：{c.text[:60].replace(chr(10), ' ')}…")

    def _append_answer(self, text):
        self.answer_box.insert("end", text)
        self.answer_box.see("end")

    # ---------- 邊問邊答 ----------
    def _on_live_toggle(self):
        on = self.live_var.get()
        self.live_label.configure(
            text="開啟：持續聆聽，每問完一題自動回答" if on else "關閉：一次錄一題，手動結束")
        self.auto_chk.state(["disabled"] if on else ["!disabled"])
        self.log("已開啟邊問邊答模式：按「開始邊問邊答」後持續聆聽，按「停止」結束。"
                 if on else "已關閉邊問邊答模式。")
        self._refresh_buttons()

    def start_live(self):
        if not self.kb.chunks and not messagebox.askyesno(
                "沒有資料", "尚未載入任何資料檔案，仍要只用一般知識回答嗎？"):
            return
        try:
            pause = max(0.6, min(5.0, float(self.pause_var.get())))
        except (tk.TclError, ValueError):
            pause = 1.5
        rec = ContinuousRecorder(
            on_segment=lambda audio, secs: self._post(self._live_enqueue, audio, secs),
            on_speech_start=lambda: self._post(self._live_speaking),
            pause_s=pause,
        )
        try:
            rec.start()
        except Exception as e:  # noqa: BLE001
            self.log(f"無法開啟麥克風：{e}")
            messagebox.showerror("錄音失敗", f"無法開啟麥克風：{e}")
            return
        self.live_rec = rec
        self.rec_started = time.time()
        self.progress.start(12)
        if self.live_worker is None or not self.live_worker.is_alive():
            self.live_worker = threading.Thread(target=self._live_loop, daemon=True)
            self.live_worker.start()
        self.log(f"邊問邊答開始，持續聆聽中（停頓 {pause:.1f} 秒視為問完）。題號從第 {self.q_count + 1} 題接續。")
        self.live_state.configure(text="聆聽中…")
        self._refresh_buttons()

    def stop_live(self):
        rec, self.live_rec = self.live_rec, None
        rec.stop()  # 會把說到一半的那段也送出（透過 _post 排在後面）
        self.live_state.configure(text="")
        self._post(self._live_after_stop)  # 等最後一段排入佇列後再回報
        self._refresh_buttons()

    def _live_after_stop(self):
        self.log("已停止聆聽。" + (f"還有 {self.live_pending} 題處理中，完成後結束。"
                                  if self.live_pending else ""))
        self._live_maybe_done()

    def _live_speaking(self):
        if self.live_rec is not None:
            self.live_state.configure(text="偵測到說話…")

    def _live_enqueue(self, audio, secs):
        self.live_pending += 1
        self.live_jobs.put(audio)
        self.log(f"偵測到一段提問（{secs:.1f} 秒），排入處理"
                 + (f"（前面還有 {self.live_pending - 1} 題）" if self.live_pending > 1 else "") + "。")
        if self.live_rec is not None:
            self.live_state.configure(text="聆聽中…")
        self._refresh_buttons()

    def _live_job_done(self):
        self.live_pending -= 1
        self._live_maybe_done()
        self._refresh_buttons()

    def _live_maybe_done(self):
        if self.live_rec is None and self.live_pending == 0:
            self.progress.stop()
            self.log("邊問邊答已結束。")

    def _live_loop(self):
        """背景工作：依序轉譯、回答每一題，確保題號與順序一致。"""
        from transcriber import transcribe
        while True:
            audio = self.live_jobs.get()
            try:
                self._post(self.log, "轉譯提問中…")
                lang = None if self.lang_var.get() == "自動" else self.lang_var.get()
                q = transcribe(audio, model_size=self.model_var.get(), language=lang,
                               log=lambda m: self._post(self.log, m))
                if len(q.replace(" ", "")) < 2 or any(h in q for h in HALLUCINATIONS):
                    self._post(self.log, f"略過（不像是提問）：{q or '（無內容）'}")
                    continue
                self._post(self._set_question, q)
                chunks = self.kb.search(q)
                self._post(self.log, f"找到 {len(chunks)} 個相關段落。")
                self._post(self._begin_answer, q, chunks)
                answer(q, chunks, on_text=lambda t: self._post(self._append_answer, t),
                       log=lambda m: self._post(self.log, m))
            except anthropic.APIError as e:
                self._post(self._append_answer, f"（回答失敗：{e}）")
                self._post(self.log, f"Claude API 錯誤：{e}")
            except Exception as e:  # noqa: BLE001
                self._post(self.log, f"處理這一題時發生錯誤：{type(e).__name__}: {e}")
            finally:
                self._post(self._live_job_done)

    def copy_answers(self):
        """把回答區的所有題目與答案複製到剪貼簿。"""
        text = self.answer_box.get("1.0", "end").strip()
        if not text:
            self.log("目前沒有可複製的答案。")
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()  # 確保剪貼簿內容在 macOS / Windows 上立即生效
        self.log(f"已複製全部答案（共 {self.q_count} 題、{len(text)} 字）到剪貼簿，可直接貼上。")

    def clear_answers(self):
        self.answer_box.delete("1.0", "end")
        self.refs.delete(0, "end")
        self.q_count = 0
        self.log("已清除回答，題號重新從 1 開始。")

    # ---------- 5. 整理回答 ----------
    def do_answer(self):
        q = self.question.get("1.0", "end").strip()
        if not q:
            messagebox.showinfo("提示", "請先錄音並轉譯，或直接輸入提問。")
            return
        if not self.kb.chunks and not messagebox.askyesno(
                "沒有資料", "尚未載入任何資料檔案，仍要只用一般知識回答嗎？"):
            return
        self.log("在資料中搜尋相關段落…")
        chunks = self.kb.search(q)
        if chunks:
            files = sorted({c.source for c in chunks})
            self.log(f"找到 {len(chunks)} 個相關段落，來自：{'、'.join(files[:5])}"
                     + ("…" if len(files) > 5 else ""))
        else:
            self.log("資料中沒有找到相關段落，將只用一般知識回答。")
        self._begin_answer(q, chunks)

        def work():
            answer(q, chunks, on_text=lambda t: self._post(self._append_answer, t),
                   log=lambda m: self._post(self.log, m))

        self._run_bg(work, "整理回答中…")


if __name__ == "__main__":
    if tk.TkVersion < 8.6:
        print(f"警告：目前的 Tk 版本是 {tk.TkVersion}，在 macOS 上可能出現空白或卡住的視窗。\n"
              "請改用 python.org 下載的 Python 3.10 以上版本執行。", flush=True)
    app = App()
    # macOS 上視窗有時開在終端機後面，先拉到最前面
    app.lift()
    app.attributes("-topmost", True)
    app.after(500, lambda: app.attributes("-topmost", False))
    print("視窗已開啟。", flush=True)
    app.mainloop()
