# ScholarFlow — 博士研究與學術寫作統一整合平台

**ScholarFlow** 是一套專為博士生與學術研究者打造的純前端、低認知負荷、離線可用的研究工作流整合平台。所有資料皆透過瀏覽器 `localStorage` 即時同步，支援外接 OpenAI 相容 LLM API／Ollama，同時內建完整的離線 AI 輔助引擎。

## 快速開始

- **統一入口（推薦）**：直接於瀏覽器開啟 `index.html`（或 `scholar_hub.html`），即可在單一介面中無縫切換全部 8 大研究平台、AI 研究對話框、研究行程日曆與統一筆記／待辦／收件匣中心。
- **啟用 GitHub Pages**：在儲存庫 `Settings → Pages` 選擇 `main` 分支根目錄，即可直接透過網址使用（自動載入 `index.html`）。

## 平台模組一覽

| 檔案 | 平台名稱 | 核心功能 |
| --- | --- | --- |
| `index.html` / `scholar_hub.html` | **ScholarFlow 整合首頁** | 統一工作區入口、今日焦點 Top 3、博士研究工作流管線、研究行程日曆、統一筆記／待辦／收件匣中心（雙向連結）、跨平台可讀寫 AI 對話框（`Ctrl/Cmd+J`）、全域搜尋（`Ctrl/Cmd+K`）與番茄鐘 |
| `project_manager.html` | **研究專案與路線圖** | 5 階段路線圖里程碑、可無限縮放與自由連線的研究方法流程圖畫布、自訂實驗紀錄、研究資料知識庫、目標期刊與口試 Q&A |
| `scholar_workbench.html` | **文獻研究工作台** | 卡片／列表切換、自訂標籤、Crossref / OpenAlex DOI 查補、Zotero 同步、關係圖譜與 Related Work 合成矩陣 |
| `pdf_reader.html` | **AI PDF 精讀整理器 (v2.0)** | PDF 讀取先經 AI 清洗與 4 階段精讀管線，預設輸出「✨ AI 整理版」閱讀報告，並自動填表與跨平台寫入文獻庫、研究資料、統一筆記/待辦與寫作草稿 |
| `sketch_board.html` | **自由白板（Excalidraw 風格）** | 官方 Excalidraw 與離線手繪畫布雙模式；離線畫布支援先選取再拖動、空白處框選、8 向控點縮放、無限層級群組組合／解組、6 向對齊／等距分佈／智慧吸附線與 `.excalidraw` / PNG / SVG 匯出 |
| `draft_architect.html` | **論文初稿架構台** | 5 種論文結構範本＋8 大期刊格式範本＋自訂範本庫、章節字數配額、MEAL 段落骨架、多格式參考文獻健檢與 Word / LaTeX / BibTeX 匯出 |
| `ai_writing_studio.html` | **AI 段落寫作平台** | 專注單段寫作、寫作卡關救援、語法檢查、AI 味偵測與 APA 7th / Word 匯出 |
| `rebuttal_studio.html` | **期刊審稿回覆工作台** | 審稿信自動切條、語氣檢查、逐詞 Diff 與 LaTeX / Markdown 回覆信匯出 |
| `analytics_studio.html` | **研究數據與能力統計台** | 六維博士能力雷達圖、84 天習慣熱力圖、研究 vs 寫作次數趨勢、24 小時黃金時段分析與 Markdown 報告匯出 |
| `platform_registry.json` | **平台註冊表** | 定義各平台中繼資料、版本與跨平台導覽資訊 |

## 資料隱私與備份

- 所有研究資料僅儲存於您本機瀏覽器的 `localStorage`（主鍵：`scholarflow_state_v2`、`scholarflow_unified_items_v1`、`scholarflow_ai_config_v1`）。
- 可隨時於整合首頁匯出／匯入完整 JSON 備份。
