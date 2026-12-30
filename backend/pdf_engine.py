"""Professional Python PDF Extraction Engine (PyMuPDF multi-column + tables + formulas + optional OCR) & Semantic Organizer."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_data_dir
from .database import get_conn, get_primary_state, now_ms

try:
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24 / 2.x
    except ImportError:
        import fitz  # type: ignore

    HAS_PYMUPDF = True
except ImportError:
    fitz = None  # type: ignore
    HAS_PYMUPDF = False

try:
    import pytesseract
    from PIL import Image

    HAS_PYTESSERACT = bool(shutil.which("tesseract"))
except ImportError:
    pytesseract = None  # type: ignore
    Image = None  # type: ignore
    HAS_PYTESSERACT = False


HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s+)?(abstract|摘要|introduction|前言|緒論|background|related work|literature review|文獻回顧|theoretical framework|methods?|methodology|research design|研究方法|experiments?|results?|findings|研究結果|evaluation|discussion|discussion and limitations|討論|limitations?|局限性|conclusion|conclusions|結論|implications|references|參考文獻)\b",
    re.IGNORECASE,
)

FORMULA_RE = re.compile(
    r"(?:[A-Za-zθασβγμλκΔχρ]\s*(?:\([^)]*\))?\s*[=≈≤≥<>]\s*[^\n,;。]{2,60}|\\(?:frac|sum|int|sqrt|alpha|beta|theta|sigma|mathbb)\b[^\n]{0,60}|[αβγθσμλκχΔ∑∫√±×÷≠≤≥≈][^\n,;。]{1,40})"
)

METRIC_RE = re.compile(
    r"(?:n\s*=\s*\d[\d,]*|\d+(?:\.\d+)?%|p\s*[<≤=]\s*0\.\d+|0\.\d{2}\s*(?:to|→|-)\s*0\.\d{2}|mean\s+\d+(?:\.\d+)?\s*[a-zA-Z]*|[rR]²?\s*=\s*0\.\d+|κ\s*=\s*0\.\d+|RMSE\s*=\s*\d+(?:\.\d+)?|AUC\s*=\s*0\.\d+|F1\s*=\s*0\.\d+)",
    re.IGNORECASE,
)


def clean_pdf_text(raw: str) -> str:
    text = str(raw or "").replace("\r\n", "\n")
    text = re.sub(r"([a-zA-Z])-\n([a-zA-Z])", r"\1\2", text)
    text = re.sub(r"^\s*(?:Page\s*\d+|\d+\s*/\s*\d+|-\s*\d+\s*-)\s*$", "", text, flags=re.IGNORECASE | re.MULTILINE)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_sentences(text: str) -> List[str]:
    """Decimal-safe sentence splitter (never breaks inside 0.001 or 0.91)."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return []
    parts = re.split(r'(?<=[。！？])|(?<!\d)(?<=[.!?])\s+(?=[A-Z\u4e00-\u9fff"“‘(（])', cleaned)
    return [s.strip() for s in parts if s.strip()]


def _table_to_markdown(rows: List[List[Any]]) -> str:
    if not rows:
        return ""
    cleaned_rows: List[List[str]] = []
    max_cols = max((len(r) for r in rows), default=0)
    if max_cols == 0:
        return ""
    for r in rows:
        cells = [re.sub(r"\s+", " ", str(c or "")).replace("|", "\\|").strip() for c in r]
        while len(cells) < max_cols:
            cells.append("")
        if any(cells):
            cleaned_rows.append(cells)
    if not cleaned_rows:
        return ""
    header = cleaned_rows[0]
    body = cleaned_rows[1:] if len(cleaned_rows) > 1 else []
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * max_cols) + " |",
    ]
    for b in body[:40]:
        lines.append("| " + " | ".join(b) + " |")
    return "\n".join(lines)


def _extract_page_multicolumn_pymupdf(page: Any) -> str:
    """Sort blocks intelligently for 1-column and 2-column academic papers."""
    width = float(page.rect.width or 612.0)
    blocks = page.get_text("blocks") or []
    text_blocks = [b for b in blocks if len(b) >= 5 and isinstance(b[4], str) and b[4].strip()]
    if not text_blocks:
        return ""

    mid = width * 0.5
    left_blocks = [b for b in text_blocks if b[2] <= width * 0.54]
    right_blocks = [b for b in text_blocks if b[0] >= width * 0.46]
    full_blocks = [b for b in text_blocks if b not in left_blocks and b not in right_blocks]

    is_two_col = len(left_blocks) >= 2 and len(right_blocks) >= 2
    if not is_two_col:
        ordered = sorted(text_blocks, key=lambda b: (round(b[1] / 6), b[0]))
        return "\n".join(b[4].strip() for b in ordered)

    # Separate top full-width (title/abstract) from bottom full-width (footnotes)
    top_y_cutoff = min((b[1] for b in left_blocks + right_blocks), default=0.0)
    bot_y_cutoff = max((b[3] for b in left_blocks + right_blocks), default=9999.0)
    top_full = sorted([b for b in full_blocks if b[1] <= top_y_cutoff + 12], key=lambda b: b[1])
    mid_full = sorted([b for b in full_blocks if top_y_cutoff + 12 < b[1] < bot_y_cutoff - 12], key=lambda b: b[1])
    bot_full = sorted([b for b in full_blocks if b[1] >= bot_y_cutoff - 12], key=lambda b: b[1])

    left_sorted = sorted(left_blocks, key=lambda b: b[1])
    right_sorted = sorted(right_blocks, key=lambda b: b[1])

    ordered = top_full + left_sorted + mid_full + right_sorted + bot_full
    return "\n".join(b[4].strip() for b in ordered)


def _pure_python_pdf_extract(data: bytes) -> Dict[str, Any]:
    """Fallback PDF extractor using Python stdlib zlib when PyMuPDF is not installed."""
    latin = data.decode("latin1", errors="ignore")
    collected: List[str] = []
    for m in re.finditer(r"stream\r?\n", latin):
        start = m.end()
        end = latin.find("endstream", start)
        if end == -1:
            break
        header = latin[max(0, m.start() - 220) : m.start()]
        raw = data[start:end].rstrip(b"\r\n")
        decoded = ""
        if re.search(r"/FlateDecode", header, re.I):
            for wbits in (15, -15):
                try:
                    decoded = zlib.decompress(raw, wbits).decode("latin1", errors="ignore")
                    break
                except Exception:
                    continue
        else:
            decoded = raw.decode("latin1", errors="ignore")
        if "BT" in decoded and "ET" in decoded:
            parts: List[str] = []
            for bt in re.finditer(r"BT([\s\S]*?)ET", decoded):
                blk = bt.group(1)
                for tj in re.finditer(r"\(([^\\()]*(?:\\.[^\\()]*)*)\)\s*Tj", blk):
                    parts.append(tj.group(1))
                for arr in re.finditer(r"\[([\s\S]*?)\]\s*TJ", blk):
                    seg = "".join(s.group(1) for s in re.finditer(r"\(([^\\()]*(?:\\.[^\\()]*)*)\)", arr.group(1)))
                    if seg:
                        parts.append(seg)
            txt = " ".join(parts).strip()
            if len(txt) > 10:
                collected.append(txt)
    full = clean_pdf_text("\n\n".join(collected))
    return {
        "parser_engine": "stdlib_fallback",
        "page_count": 1,
        "pages": [{"page_num": 1, "text": full}],
        "raw_text": full,
        "tables": [],
        "formulas": list(dict.fromkeys(FORMULA_RE.findall(full)))[:12],
        "ocr_used": False,
        "ocr_hint": "建議安裝 pymupdf（pip install -r backend/requirements.txt）以啟用雙欄排版還原與表格萃取。",
        "pdf_meta": {},
    }


def extract_document_bytes(data: bytes, filename: str) -> Dict[str, Any]:
    """Extract structured multi-page text, Markdown tables, formulas, and metadata from PDF/TXT/MD."""
    lower = (filename or "").lower()
    if not lower.endswith(".pdf"):
        text = clean_pdf_text(data.decode("utf-8", errors="replace"))
        return {
            "parser_engine": "text_native",
            "page_count": 1,
            "pages": [{"page_num": 1, "text": text}],
            "raw_text": text,
            "tables": [],
            "formulas": list(dict.fromkeys(m.strip() for m in FORMULA_RE.findall(text)))[:12],
            "ocr_used": False,
            "ocr_hint": "",
            "pdf_meta": {},
        }

    if not HAS_PYMUPDF:
        return _pure_python_pdf_extract(data)

    doc = fitz.open(stream=data, filetype="pdf")
    pages: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []
    ocr_used = False
    low_text_pages = 0

    try:
        meta = doc.metadata or {}
        page_count = len(doc)
        for idx in range(page_count):
            page = doc[idx]
            pnum = idx + 1
            ptext = clean_pdf_text(_extract_page_multicolumn_pymupdf(page))

            # Optional OCR fallback for scanned image-only pages
            if len(ptext) < 35:
                low_text_pages += 1
                if HAS_PYTESSERACT and pytesseract is not None and Image is not None:
                    try:
                        pix = page.get_pixmap(dpi=220)
                        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                        ocr_txt = clean_pdf_text(pytesseract.image_to_string(img, lang="eng"))
                        if len(ocr_txt) > len(ptext):
                            ptext = ocr_txt
                            ocr_used = True
                    except Exception:
                        pass

            pages.append({"page_num": pnum, "text": ptext})

            # Extract tables via PyMuPDF native table finder
            try:
                tf = page.find_tables()
                if tf and getattr(tf, "tables", None):
                    for t_idx, tbl in enumerate(tf.tables):
                        extracted = tbl.extract()
                        md = _table_to_markdown(extracted)
                        if md and len(extracted) >= 2:
                            tables.append(
                                {
                                    "page_num": pnum,
                                    "table_index": t_idx + 1,
                                    "rows": len(extracted),
                                    "cols": max((len(r) for r in extracted), default=0),
                                    "markdown": md,
                                }
                            )
            except Exception:
                pass
    finally:
        doc.close()

    raw_text = "\n\n".join(p["text"] for p in pages if p["text"]).strip()
    formulas = list(dict.fromkeys(m.strip() for m in FORMULA_RE.findall(raw_text)))[:16]
    ocr_hint = ""
    if low_text_pages > 0 and not ocr_used and len(raw_text) < 200:
        ocr_hint = (
            f"偵測到 {low_text_pages} 頁疑似掃描圖片型頁面。若需自動 OCR，請於本機安裝 tesseract-ocr 與 pytesseract。"
        )

    return {
        "parser_engine": "pymupdf",
        "page_count": page_count,
        "pages": pages,
        "raw_text": raw_text,
        "tables": tables[:15],
        "formulas": formulas,
        "ocr_used": ocr_used,
        "ocr_hint": ocr_hint,
        "pdf_meta": {
            "title": (meta.get("title") or "").strip(),
            "author": (meta.get("author") or "").strip(),
            "subject": (meta.get("subject") or "").strip(),
        },
    }


def split_sections(raw: str) -> List[Dict[str, str]]:
    text = clean_pdf_text(raw)
    if not text:
        return []
    secs: List[Dict[str, str]] = []
    cur_title = "標題與基本資訊 (Header)"
    cur_body: List[str] = []
    for line in text.splitlines():
        tr = line.strip()
        if 0 < len(tr) < 60 and HEADING_RE.match(tr):
            body = "\n".join(cur_body).strip()
            if body:
                secs.append({"title": cur_title, "text": body})
            cur_title = tr
            cur_body = []
        else:
            cur_body.append(line)
    body = "\n".join(cur_body).strip()
    if body:
        secs.append({"title": cur_title, "text": body})
    return secs


def infer_tags(text: str) -> List[str]:
    hay = text.lower()
    rules = [
        ("實驗研究", r"\b(controlled experiment|rct|randomized|randomly assigned|intervention group|control group)\b|實驗設計|控制組"),
        ("系統性綜述", r"\b(systematic review|meta-analysis|prisma|literature review|synthesis)\b|系統性綜述|文獻回顧"),
        ("因果推斷", r"\b(causal|did|difference-in-differences|propensity|instrumental variable|counterfactual)\b|因果推斷|雙重差分"),
        ("教育測量/IRT", r"\b(irt|item response|psychometric|dif|reliability|validity|assessment|cohen'?s kappa)\b|信度|效度|教育測量"),
        ("AI/機器學習", r"\b(llm|large language model|machine learning|neural|automated|explainable ai|xai|knowledge graph)\b|人工智慧|自動化|知識圖譜"),
        ("量化分析", r"\b(p\s*[<≤=]\s*0\.\d+|regression|anova|statistically significant|n\s*=\s*\d+)\b|顯著|迴歸"),
        ("質性/混合方法", r"\b(interview|ethnograph|grounded theory|thematic analysis|mixed methods|case study)\b|訪談|個案研究|混合方法"),
        ("學術工作流", r"\b(doctoral|phd|dissertation|citation|workflow|writing|rebuttal)\b|博士|學術寫作|引用"),
    ]
    tags = ["AI精讀"]
    for name, pat in rules:
        if re.search(pat, hay, re.IGNORECASE):
            tags.append(name)
    return list(dict.fromkeys(tags))[:6]


def infer_study_type(text: str) -> str:
    hay = text.lower()
    if re.search(r"randomly assigned|controlled experiment|intervention group|\brct\b", hay):
        return "隨機對照實驗研究（RCT / 實驗介入）"
    if re.search(r"systematic review|meta-analysis|prisma", hay):
        return "系統性文獻綜述 / 後設分析"
    if re.search(r"causal|propensity|difference-in-differences|counterfactual", hay):
        return "因果推斷實證研究"
    if re.search(r"interview|grounded theory|thematic analysis|qualitative", hay):
        return "質性 / 混合方法研究"
    if re.search(r"simulation|monte carlo|algorithm|framework|architecture", hay):
        return "方法論 / 系統架構與模擬研究"
    return "實證學術研究論文"


def make_cite_key(authors: List[str], year: int, title: str) -> str:
    a = authors[0] if authors else "paper"
    surname = (a.split(",")[0] if "," in a else a.strip().split()[-1]).lower()
    surname = re.sub(r"[^a-z0-9]", "", surname) or "ref"
    words = [w for w in re.sub(r"[^a-z0-9\s]", " ", title.lower()).split() if len(w) > 3 and w not in {"this", "that", "with", "from", "into"}]
    tw = words[0] if words else "study"
    return f"{surname}{year or 2026}{tw}"


def build_organized_markdown(ex: Dict[str, Any], topic_names: List[str]) -> str:
    sec_block = (
        "\n\n".join(f"### {s['heading']}\n{s['summary']}" for s in ex.get("sectionSummaries", []))
        or "（原文未含明確章節標題，已由 AI 整合於上方結構化摘要）"
    )
    tables_block = ""
    if ex.get("tables"):
        t_parts = [f"#### 表 {t['table_index']}（第 {t['page_num']} 頁）\n{t['markdown']}" for t in ex["tables"][:5]]
        tables_block = "\n\n## 📋 後端萃取出之統計／資料表格\n" + "\n\n".join(t_parts)
    formulas_block = ""
    if ex.get("formulas"):
        formulas_block = "\n\n## 🧮 偵測到之關鍵公式與統計表達式\n" + "\n".join(f"- `{f}`" for f in ex["formulas"][:8])

    return f"""# ✨ AI 精讀整理版：{ex.get('title', 'Untitled')}

- **作者**：{'; '.join(ex.get('authors') or []) or '未偵測'}
- **年份**：{ex.get('year') or '未偵測'}
- **期刊 / 會議**：{ex.get('venue') or '未偵測'}
- **DOI**：{ex.get('doi') or '未偵測'}
- **研究類型**：{ex.get('studyType') or '學術論文'}
- **AI 標籤**：{' '.join('#' + t for t in (ex.get('tags') or []))}
- **關聯研究主題**：{' / '.join(topic_names) if topic_names else '未指定'}

## 🎯 一句話核心結論 (TL;DR)
{ex.get('tldr') or ex.get('keyFindings') or ''}

## 🔍 研究問題 (Research Question)
{ex.get('researchQuestion') or '（待補充）'}

## 🧭 研究方法與樣本 (Methodology & Data)
{ex.get('methodology') or '（待補充）'}

## 📊 主要發現與關鍵數據 (Key Findings)
{ex.get('keyFindings') or '（待補充）'}
{('**關鍵指標**：' + ' · '.join('`' + m + '`' for m in ex.get('keyMetrics', []))) if ex.get('keyMetrics') else ''}

## ⚠️ 局限性與研究缺口
- **局限性**：{ex.get('limitations') or '（待補充）'}
- **研究缺口 / 延伸方向**：{ex.get('researchGap') or '（待補充）'}

## 📑 章節重點導讀
{sec_block}{tables_block}{formulas_block}

## 💬 可引用原文金句
> {ex.get('keyQuote') or '（待補充）'}

## ✍️ AI 建議 Related Work 合成句
{ex.get('relatedWorkDraft') or ''}

## 📌 AI 建議延伸待辦
- [ ] {ex.get('followUpTodo') or ''}
"""


def semantic_organize_paper(
    parsed: Dict[str, Any],
    filename: str,
    topics: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Backend semantic organizer producing complete structured extraction & AI Organized Edition."""
    text = clean_pdf_text(parsed.get("raw_text") or "")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    secs = split_sections(text)

    def find_sec(pat: str) -> str:
        for s in secs:
            if re.search(pat, s["title"], re.I):
                return s["text"]
        return ""

    pdf_meta = parsed.get("pdf_meta") or {}
    fallback_title = re.sub(r"\.(pdf|txt|md)$", "", filename or "", flags=re.I) or "Untitled Paper"
    title = lines[0] if (lines and len(lines[0]) < 180) else (pdf_meta.get("title") or fallback_title)
    if len(title) < 6 and pdf_meta.get("title"):
        title = pdf_meta["title"]

    author_line = ""
    for l in lines[1:6]:
        if re.search(r"[;,]", l) and not re.search(r"\d{4}", l) and not re.match(r"^DOI", l, re.I) and len(l) < 150:
            author_line = l
            break
    if not author_line and pdf_meta.get("author"):
        author_line = pdf_meta["author"]
    authors = [a.strip() for a in re.split(r"[;；]", author_line) if a.strip()] if author_line else []

    ym = re.search(r"\b(19|20)\d{2}\b", text[:1000])
    year = int(ym.group(0)) if ym else 2026
    dm = re.search(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+\b", text, re.I)
    doi = dm.group(0).rstrip(".,;)") if dm else ""
    venue = ""
    for l in lines[1:9]:
        if re.search(r"(Journal|Proceedings|Conference|Workshop|Transactions|Letters|Review|Quarterly|Education|Measurement|學報|期刊)", l, re.I) and len(l) < 150:
            venue = l
            break

    abs_text = find_sec(r"abstract|摘要") or text[:1500]
    all_sents = [s for s in split_sentences(text) if len(s) >= 16]

    def pick(pat: str, sec_text: str, excl: Optional[str] = None) -> str:
        pool = [s for s in split_sentences(sec_text) if len(s) >= 14] if sec_text else all_sents
        matched = [s for s in pool if re.search(pat, s, re.I) and (not excl or not re.search(excl, s, re.I))]
        if matched:
            return " ".join(matched[:2])
        return " ".join(pool[:2]) if sec_text else ""

    rq = pick(r"(aims? to|objective|purpose|investigate|examine|propose|research question|address|目的|探討|旨在|本文提出)", abs_text, r"^(we evaluated|however|nevertheless)")
    method = pick(r"(conducted|evaluated|experiment|participants|dataset|survey|interview|random|controlled|assigned|assessments|model|採用|實驗|方法|訪談|問卷|資料集|樣本)", find_sec(r"method|research design|研究方法") or abs_text, r"^(however|nevertheless|results? show)")
    results_sec = find_sec(r"result|findings|研究結果")
    findings_pool = f"{results_sec}\n{abs_text}".strip() if results_sec else abs_text
    findings = pick(r"(results? show|demonstrat|decreas|increas|improv|dropped|outperform|significant|confirms?|explain\s+\d+|p\s*[<≤=]\s*0\.\d+|notably|結果顯示|表明|顯著|降低|提升|發現)", findings_pool)
    limits = pick(r"(limit|limitation|restricted to|lack of|assumes?|scanned|two-university|however|nevertheless|caveat|局限|限制|不足|尚待)", find_sec(r"limit|discussion|討論|局限") or text)
    gap = pick(r"(future work|should integrate|should extend|remains? to be|lack of|gap|next step|未來|研究缺口|進一步)", find_sec(r"discussion|conclusion|結論|討論") or text)

    metrics = list(dict.fromkeys(m.strip() for m in METRIC_RE.findall(text)))[:10]
    tags = infer_tags(text)
    study_type = infer_study_type(text)
    cite_key = make_cite_key(authors, year, title)

    state_topics = topics if topics is not None else (get_primary_state().get("topics") or [])
    hay = f"{title} {abs_text} {method} {findings}".lower()
    matched_ids: List[str] = []
    match_reasons: List[str] = []
    topic_names: List[str] = []
    for t in state_topics:
        kws = [k for k in (t.get("keywords") or []) if k and str(k).lower() in hay]
        if kws:
            matched_ids.append(t["id"])
            topic_names.append(t.get("name", t["id"]))
            match_reasons.append(f"{t.get('name', '')}（命中：{'/'.join(kws[:3])}）")
    if not matched_ids and state_topics:
        matched_ids.append(state_topics[0]["id"])
        topic_names.append(state_topics[0].get("name", ""))
        match_reasons.append(f"{state_topics[0].get('name', '')}（預設歸類，可手動調整）")

    first_finding = (split_sentences(findings) or [findings])[0] if findings else ""
    first_rq = (split_sentences(rq) or [rq])[0] if rq else ""
    first_method = (split_sentences(method) or [method])[0] if method else ""
    key_quote = f'"{first_finding}"' if first_finding else ""

    sec_summaries = []
    for s in secs:
        if re.match(r"^標題與基本資訊", s["title"]) or re.search(r"references|參考文獻", s["title"], re.I):
            continue
        sents_s = [x for x in split_sentences(s["text"]) if len(x) >= 12]
        sec_summaries.append(
            {
                "heading": s["title"],
                "summary": " ".join(sents_s[:2]) if sents_s else s["text"][:220],
                "wordCount": len(s["text"].split()),
            }
        )

    first_author = (authors[0].split(",")[0] if "," in authors[0] else authors[0].split()[-1]) if authors else "Authors"
    tldr = (
        f"本篇屬「{study_type}」：{first_rq + ' ' if first_rq else ''}核心實證顯示：{first_finding}"
        + (f"（關鍵指標：{'、'.join(metrics[:3])}）" if metrics else "")
        + "。"
        if first_finding
        else f"本篇屬「{study_type}」，聚焦於「{title}」，已完成結構化語意切分與要點整理。"
    )
    rw_draft = (
        f"{first_author}{' et al.' if len(authors) > 1 else ''} ({year}) [@{cite_key}] 針對相關研究問題進行了"
        f"{re.sub(r'（.*?）', '', study_type)}，"
        + (f"其研究設計採用 {first_method}，" if first_method else "")
        + f"結果指出 {findings or '具有顯著實證成效'}。然而，{limits or '該研究仍存在樣本與情境限制'}，"
        + f"這亦突顯本研究後續可切入之缺口（{gap or '跨情境驗證與自動化流程整合'}）。"
    )
    follow_todo = (
        f"追蹤 [@{cite_key}] 研究缺口並評估納入自身論文設計：{gap[:110]}"
        if gap
        else f"核對 [@{cite_key}] 的方法與數據指標，並決定是否引用至 Related Work"
    )

    ex: Dict[str, Any] = {
        "citeKey": cite_key,
        "title": title,
        "authors": authors,
        "year": year,
        "venue": venue,
        "doi": doi,
        "tags": tags,
        "studyType": study_type,
        "tldr": tldr,
        "abstract": abs_text[:1400],
        "researchQuestion": rq,
        "methodology": method,
        "keyFindings": findings,
        "limitations": limits,
        "researchGap": gap,
        "keyQuote": key_quote,
        "keyMetrics": metrics,
        "tables": parsed.get("tables") or [],
        "formulas": parsed.get("formulas") or [],
        "topicIds": matched_ids,
        "matchReasons": match_reasons,
        "sections": secs,
        "sectionSummaries": sec_summaries,
        "relatedWorkDraft": rw_draft,
        "followUpTodo": follow_todo,
        "pageCount": parsed.get("page_count", 1),
        "parserEngine": parsed.get("parser_engine", "pymupdf"),
        "ocrUsed": bool(parsed.get("ocr_used")),
        "ocrHint": parsed.get("ocr_hint", ""),
        "aiEngineUsed": "backend_local",
    }
    ex["organizedMarkdown"] = build_organized_markdown(ex, topic_names)
    return ex


def persist_pdf_document(
    data: bytes,
    filename: str,
    parsed: Dict[str, Any],
    organized: Dict[str, Any],
) -> Dict[str, Any]:
    """Save original file to backend/data/pdfs and upsert metadata in SQLite."""
    sha = hashlib.sha256(data).hexdigest()
    ts = now_ms()
    safe_name = re.sub(r"[^\w.\u4e00-\u9fff-]+", "_", filename or "paper.pdf")[:80]

    with get_conn() as conn:
        existing = conn.execute("SELECT id, file_path FROM pdf_documents WHERE sha256 = ?", (sha,)).fetchone()
        if existing:
            doc_id = existing["id"]
            file_path = existing["file_path"]
            if not Path(file_path).is_file():
                target = get_data_dir() / "pdfs" / f"{doc_id}_{safe_name}"
                target.write_bytes(data)
                file_path = str(target)
            conn.execute(
                """
                UPDATE pdf_documents
                SET filename=?, file_path=?, cite_key=?, title=?, authors_json=?, year=?, venue=?, doi=?,
                    page_count=?, char_count=?, table_count=?, parser_engine=?, ocr_used=?,
                    organized_md=?, structured_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    filename,
                    file_path,
                    organized.get("citeKey", ""),
                    organized.get("title", ""),
                    json.dumps(organized.get("authors") or [], ensure_ascii=False),
                    int(organized.get("year") or 0),
                    organized.get("venue", ""),
                    organized.get("doi", ""),
                    int(parsed.get("page_count") or 1),
                    len(parsed.get("raw_text") or ""),
                    len(parsed.get("tables") or []),
                    parsed.get("parser_engine", "pymupdf"),
                    1 if parsed.get("ocr_used") else 0,
                    organized.get("organizedMarkdown", ""),
                    json.dumps(organized, ensure_ascii=False),
                    ts,
                    doc_id,
                ),
            )
        else:
            doc_id = f"pdf_{uuid.uuid4().hex[:10]}"
            target = get_data_dir() / "pdfs" / f"{doc_id}_{safe_name}"
            target.write_bytes(data)
            file_path = str(target)
            conn.execute(
                """
                INSERT INTO pdf_documents(
                    id, filename, sha256, file_path, cite_key, title, authors_json, year, venue, doi,
                    page_count, char_count, table_count, parser_engine, ocr_used,
                    organized_md, structured_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    filename,
                    sha,
                    file_path,
                    organized.get("citeKey", ""),
                    organized.get("title", ""),
                    json.dumps(organized.get("authors") or [], ensure_ascii=False),
                    int(organized.get("year") or 0),
                    organized.get("venue", ""),
                    organized.get("doi", ""),
                    int(parsed.get("page_count") or 1),
                    len(parsed.get("raw_text") or ""),
                    len(parsed.get("tables") or []),
                    parsed.get("parser_engine", "pymupdf"),
                    1 if parsed.get("ocr_used") else 0,
                    organized.get("organizedMarkdown", ""),
                    json.dumps(organized, ensure_ascii=False),
                    ts,
                    ts,
                ),
            )

    return {"id": doc_id, "sha256": sha, "file_path": file_path, "updated_at": ts}


def list_pdf_documents(limit: int = 50) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, filename, cite_key, title, authors_json, year, venue, doi,
                   page_count, char_count, table_count, parser_engine, ocr_used, created_at, updated_at
            FROM pdf_documents ORDER BY updated_at DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["authors"] = json.loads(d.pop("authors_json", "[]"))
        except json.JSONDecodeError:
            d["authors"] = []
        d["ocr_used"] = bool(d["ocr_used"])
        out.append(d)
    return out


def get_pdf_document(doc_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM pdf_documents WHERE id = ?", (doc_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["authors"] = json.loads(d.pop("authors_json", "[]"))
    except json.JSONDecodeError:
        d["authors"] = []
    try:
        d["structured"] = json.loads(d.pop("structured_json", "{}"))
    except json.JSONDecodeError:
        d["structured"] = {}
    d["ocr_used"] = bool(d["ocr_used"])
    return d
