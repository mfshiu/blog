# 語音提問助理（voice_qa）

聽取提問、查詢指定資料夾內的檔案，並整理出簡要的文字回答。

## 功能流程

1. **選擇資料來源資料夾**：讀取資料夾（含子資料夾）中的 `.txt .md .csv .json .html .pdf .docx` 等檔案，切成段落建立索引。
2. **啟動錄音**：使用預設麥克風錄音。
3. **結束錄音**：存成 16 kHz WAV。預設勾選「結束錄音後自動轉譯並回答」，會自動接續 4、5。
4. **轉譯音訊**：以 [faster-whisper](https://github.com/SYSTRAN/faster-whisper) 在本機離線轉譯（預設 `small` 模型、中文）。轉譯結果可在畫面上手動修改。
5. **整理回答**：以 BM25 關鍵詞比對找出最相關的資料段落，連同提問交給 Claude（`claude-opus-5-5`）以簡短的繁體中文口語回答（約 2–4 句，可直接唸出來）；回答即時串流顯示，每則回答前會先列出「第 N 題：題目」，多次提問會依序累積，可按「清除回答」讓題號從 1 重新開始；下方列出參考的段落。

視窗下方的「處理訊息」區會依時間列出每個步驟目前在做什麼（讀取檔案、載入模型、辨識進度、搜尋結果、等待 Claude、耗時與 token 數），處理中時右下角的進度條會跑動。

## 安裝

需要 Python 3.10 以上（Windows / macOS 官方安裝版已內含 Tkinter；Linux 需另裝 `python3-tk`）。

```bash
cd voice_qa
pip install -r requirements.txt
```

設定 Claude API 金鑰（Windows 用 `setx ANTHROPIC_API_KEY "sk-ant-..."`，設定後重開終端機）：

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```

## 執行

```bash
python app.py
```

Windows 也可直接雙擊 `run.bat`。

## 說明與注意事項

- 第一次轉譯會從 Hugging Face 下載 Whisper 模型（small 約 500 MB），之後使用快取。電腦較慢可改選 `base`／`tiny`；要更準確可選 `medium`／`large-v3`。
- 回答使用 Claude API，會將「提問」與「檢索到的資料段落」（最多約 24,000 字）傳送到 Anthropic，並依用量計費；錄音檔本身只在本機處理。
- 已啟用伺服器端備援（`fallbacks: "default"`）：若主模型因安全分類拒答，會自動改用備援模型。
- 掃描型 PDF（圖片）沒有文字層，無法讀取。

## 檔案結構

| 檔案 | 用途 |
|---|---|
| `app.py` | Tkinter 主視窗與流程控制 |
| `recorder.py` | 麥克風錄音 |
| `transcriber.py` | faster-whisper 語音轉文字 |
| `knowledge.py` | 讀檔、切段、BM25 檢索 |
| `answerer.py` | 呼叫 Claude 串流產生回答 |
