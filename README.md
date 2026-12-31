# ScholarFlow — 博士研究與學術寫作全端整合平台

**ScholarFlow** 是專為博士生與學術研究者打造的低認知負荷研究整合平台，支援 **「本機 Python FastAPI 後端模式（推薦）」** 與 **「純前端靜態模式（GitHub Pages）」** 雙模式無縫運作。

---

## 快速啟動（方案 1：本機 Python FastAPI 後端）

### 方式 A：直接以 Python 啟動（最簡單）

```bash
# 1. 下載儲存庫
git clone https://github.com/Chiillam/ScholarFlow.git
cd ScholarFlow

# 2. 安裝後端依賴（FastAPI、Uvicorn、PyMuPDF、httpx）
pip install -r backend/requirements.txt

# 3. （可選）設定外部 LLM / Ollama / Zotero / 推播金鑰
cp .env.example .env

# 4. 一鍵啟動（自動開啟瀏覽器於 http://127.0.0.1:8000）
python run_server.py
```

### 方式 B：Docker 一鍵部署（適合實驗室伺服器／NAS）

```bash
cp .env.example .env   # 可選
docker compose up -d
# 開啟 http://localhost:8000 （資料與 PDF 皆持久化保存於 ./backend/data/）
```

> 啟動後，整合首頁頂部會亮起 **`🟢 SQLite 後端已連線`** 狀態列，點擊即可開啟 **「⚙️ Python FastAPI 後端控制中心」**。若直接於 GitHub Pages 或離線開啟 `index.html`，介面會自動降級為零報錯純前端模式。

---

## 5 大後端核心優化（`backend/`）

| 模組 | 檔案 | 核心能力 |
| :--- | :--- | :--- |
| **1. SQLite 持久化、跨裝置同步與版本快照** | `backend/database.py` | SQLite WAL 模式即時同步全部 `scholarflow_*` 平台狀態；支援建立命名快照、一鍵還原舊版、自動磁碟輪替備份（`backend/data/backups/`）與完整 JSON 匯出 |
| **2. 專業 PDF 解析（雙欄＋表格＋公式＋可選 OCR）** | `backend/pdf_engine.py` | 採用 **PyMuPDF (`fitz`)** 自動辨識雙欄學術排版閱讀順序、自動萃取表格為 **Markdown 表格**、偵測公式與統計指標、保存原始 PDF 至 `backend/data/pdfs/`，並可選接 `tesseract-ocr` 處理掃描版 PDF |
| **3. 跨 PDF 全文 RAG 頁碼檢索＋安全 AI 代理** | `backend/rag_engine.py`<br>`backend/ai_proxy.py` | SQLite **FTS5 + BM25 + 繁中雙字元混合檢索**（可選配 Embedding 向量重排），回答精準標註 `[@citeKey, p.N]` 原文頁碼；LLM API Key 安全存放於後端，免瀏覽器 CORS 並支援 SSE 串流回覆（支援 OpenAI / Gemini / DeepSeek / Ollama） |
| **4. 學術元資料、期刊分區與 `.ics` 日曆真同步** | `backend/academic_service.py`<br>`backend/calendar_service.py` | 後端代理 Crossref + OpenAlex（零 CORS）自動查補文獻並估算**期刊分區與 2 年影響力指標**；支援 Zotero Web API v3 拉取同步；提供 `/api/calendar/feed.ics` 標準 RFC 5545 日曆訂閱（可匯入 Apple / Google 日曆並附截稿前 1 天提醒） |
| **5. 背景排程、截稿提醒與每週組會週報** | `backend/scheduler_service.py` | 內建非同步排程器：定時自動備份快照、掃描近 N 天截稿里程碑與期刊期限、一鍵生成繁中**博士每週組會週報**，並支援推播至 Telegram Bot、Slack/Discord Webhook 或 Email SMTP |

---

## 專案目錄結構

```text
ScholarFlow/
├── frontend/                   # 前端統一整合介面與 8 大平台
│   ├── index.html              # 統一整合入口（等同 scholar_hub.html）
│   ├── scholar_hub.html        # 統一主殼（已打包全部 8 大研究平台）
│   ├── sf_backend_bridge.js    # 前端 ↔ FastAPI 後端橋接與控制中心 UI
│   ├── sf_notes_md.js          # 筆記 Markdown 編譯、插入圖片／連結與消毒預覽
│   ├── platform_registry.json  # 平台註冊表設定
│   └── platforms/              # 8 大獨立研究平台原始碼
│       ├── project_manager.html
│       ├── scholar_workbench.html
│       ├── pdf_reader.html
│       ├── sketch_board.html
│       ├── draft_architect.html
│       ├── ai_writing_studio.html
│       ├── rebuttal_studio.html
│       └── analytics_studio.html
├── backend/                    # Python FastAPI 後端（SQLite / PyMuPDF / RAG / AI 代理 / ICS / 排程）
├── scripts/                    # 前端重現式打包腳本（bundle_hub.js）
├── tests/                      # 後端自動化測試套件
├── index.html                  # GitHub Pages 根目錄自動跳轉入口 → frontend/index.html
├── run_server.py               # 本機一鍵啟動腳本
├── Dockerfile                  # Docker 容器建置檔
└── docker-compose.yml          # Docker Compose 部署設定
```

---

## 9 大前端研究平台一覽（`frontend/`）

| 檔案路徑 | 平台名稱 | 核心功能 |
| :--- | :--- | :--- |
| `frontend/index.html`<br>`frontend/scholar_hub.html` | **ScholarFlow 整合首頁** | 統一單頁入口、今日焦點 Top 3、7 階段研究管線、研究行程日曆（含 `.ics` 匯出）、統一筆記／待辦／收件匣（雙向連結）、跨平台可讀寫 AI 對話框（`Ctrl/Cmd+J` 整合全文 PDF RAG）、全域搜尋（`Ctrl/Cmd+K`）與番茄鐘 |
| `frontend/platforms/project_manager.html` | **研究專案與路線圖** | 5 階段路線圖里程碑、可無限縮放與自由連線的研究方法流程圖畫布、自訂實驗紀錄、研究資料知識庫、目標期刊與口試 Q&A |
| `frontend/platforms/scholar_workbench.html` | **文獻研究工作台** | 卡片／列表切換、自訂標籤、DOI 查補、Zotero 同步、關係圖譜與 Related Work 合成矩陣 |
| `frontend/platforms/pdf_reader.html` | **AI PDF 精讀整理器 (v2.0)** | PDF 先經 Python PyMuPDF + AI 清洗精讀、預設輸出「✨ AI 整理版」（含萃出表格與公式）、自動填表並跨 4 大平台同步寫入 |
| `frontend/platforms/sketch_board.html` | **自由白板（Excalidraw 風格）** | 官方 Excalidraw 與離線手繪都可保存畫布名稱、標籤與研究專案，以往紀錄放在同一欄並可用標籤篩選；離線手繪支援先選取再拖動、空白處框選、8 向控點縮放、無限層級群組組合／解組、6 向對齊／等距分佈／智慧吸附線 |
| `frontend/platforms/notes_studio.html` | **研究筆記台** | 管理全部筆記，可設定標籤、對應研究專案與筆記類型，並搜尋或篩選；與研究專案路線圖的專案筆記讀寫同一份資料 |
| `frontend/platforms/draft_architect.html` | **論文初稿架構台** | 5 種論文結構＋8 大期刊格式範本＋自訂範本庫、MEAL 段落骨架、參考文獻健檢與 Word / LaTeX / BibTeX 匯出 |
| `frontend/platforms/ai_writing_studio.html` | **AI 段落寫作平台** | 單段專注寫作、寫作卡關救援、語法檢查、AI 味偵測與 APA 7th / Word 匯出 |
| `frontend/platforms/rebuttal_studio.html` | **期刊審稿回覆工作台** | 審稿信自動切條、語氣檢查、逐詞 Diff 與 LaTeX / Markdown 回覆信匯出 |
| `frontend/platforms/analytics_studio.html` | **研究數據與能力統計台** | 六維博士能力雷達圖、84 天習慣熱力圖、研究 vs 寫作次數趨勢、24 小時黃金時段與 Markdown 報告匯出 |

---

## 開發與測試

```bash
# 重新打包全部 9 個子平台進 scholar_hub.html 與 index.html
node scripts/bundle_hub.js

# 執行完整後端測試套件
pytest -v tests/test_backend.py

# 檢查筆記 Markdown 編譯與消毒
node tests/test_notes_md.js
```

## 資料安全與隱私

- `.env` 與 `backend/data/`（SQLite 資料庫、PDF 原檔、自動備份與金鑰設定）皆已預設加入 `.gitignore`，不會被推送至 GitHub。
- API 金鑰僅存放於本機後端，前端透過 `/api/settings` 僅取得遮罩狀態（如 `••••abcd`）。
