"""Secure server-side AI Proxy (OpenAI / Gemini / DeepSeek / Ollama) with SSE Streaming & Full-Text RAG Grounding."""
from __future__ import annotations

import json
import re
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from .config import load_settings
from .database import get_primary_state
from .pdf_engine import build_organized_markdown, semantic_organize_paper
from .rag_engine import query_rag


def _parse_json_object(content: str) -> Optional[Dict[str, Any]]:
    if not content:
        return None
    cleaned = content.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.I)
    if fence:
        cleaned = fence.group(1).strip()
    fb = cleaned.find("{")
    lb = cleaned.rfind("}")
    if fb != -1 and lb > fb:
        cleaned = cleaned[fb : lb + 1]
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _llm_headers_and_endpoint() -> tuple[str, str, Dict[str, str], str]:
    cfg = load_settings()
    mode = str(cfg.get("ai_mode") or "local").strip().lower()
    endpoint = str(cfg.get("llm_endpoint") or "").strip()
    model = str(cfg.get("llm_model") or "llama3.1").strip()
    api_key = str(cfg.get("llm_api_key") or "").strip()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return mode, endpoint, headers, model


async def ai_organize_parsed_pdf(
    parsed: Dict[str, Any],
    filename: str,
    topics: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run AI-First PDF organization: uses server-side LLM when configured, with lossless fallback to backend semantic organizer."""
    state_topics = topics if topics is not None else (get_primary_state().get("topics") or [])
    base = semantic_organize_paper(parsed, filename, state_topics)

    mode, endpoint, headers, model = _llm_headers_and_endpoint()
    if mode != "api" or not endpoint:
        return base

    topic_names = "、".join(t.get("name", "") for t in state_topics if t.get("name"))
    tables_preview = "\n\n".join(
        f"[第 {t['page_num']} 頁表格]\n{t['markdown']}" for t in (parsed.get("tables") or [])[:3]
    )
    user_payload = (parsed.get("raw_text") or "")[:12000]
    if tables_preview:
        user_payload += "\n\n=== 偵測到的表格 ===\n" + tables_preview[:3000]

    sys_prompt = (
        "你是博士級學術論文精讀 AI。請先清洗與理解以下由後端 PyMuPDF 萃取的論文內容與表格，"
        "並嚴格只輸出一個合法 JSON 物件（不要多餘說明文字），鍵名必須包含："
        "title (string), authors (string[]), year (number), venue (string), doi (string), "
        "studyType (string, 繁體中文), tags (string[], 3-6個繁體中文標籤), "
        "tldr (string, 繁體中文一句話核心結論), researchQuestion (string, 繁體中文), "
        "methodology (string, 繁體中文含樣本與模型), keyFindings (string, 繁體中文含關鍵數據), "
        "limitations (string, 繁體中文), researchGap (string, 繁體中文), "
        "keyQuote (string, 原文最關鍵一句), keyMetrics (string[]), "
        "sectionSummaries (array of {heading, summary}), "
        "relatedWorkDraft (string, 繁體中文可直接放入論文文獻回顧的段落), "
        "followUpTodo (string, 繁體中文給博士生的下一步行動), "
        f"matchedTopicNames (string[], 從以下主題挑選最相符者：{topic_names or '無'})。"
    )

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                endpoint,
                headers=headers,
                json={
                    "model": model,
                    "temperature": 0.15,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_payload},
                    ],
                },
            )
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}")
            data = resp.json()
            content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
            parsed_json = _parse_json_object(content)
            if not parsed_json:
                raise RuntimeError("LLM 未回傳合法 JSON")

            matched_ids = base["topicIds"]
            mnames = parsed_json.get("matchedTopicNames")
            if isinstance(mnames, list) and mnames:
                m_ids = [
                    t["id"]
                    for t in state_topics
                    if any(str(n) in t.get("name", "") or t.get("name", "") in str(n) for n in mnames)
                ]
                if m_ids:
                    matched_ids = m_ids

            merged = dict(base)
            for k in (
                "title",
                "venue",
                "doi",
                "studyType",
                "tldr",
                "researchQuestion",
                "methodology",
                "keyFindings",
                "limitations",
                "researchGap",
                "keyQuote",
                "relatedWorkDraft",
                "followUpTodo",
            ):
                if parsed_json.get(k):
                    merged[k] = str(parsed_json[k])
            for lk in ("authors", "tags", "keyMetrics", "sectionSummaries"):
                if isinstance(parsed_json.get(lk), list) and parsed_json[lk]:
                    merged[lk] = parsed_json[lk]
            if parsed_json.get("year"):
                try:
                    merged["year"] = int(parsed_json["year"])
                except (TypeError, ValueError):
                    pass
            merged["topicIds"] = matched_ids
            merged["aiEngineUsed"] = f"backend_llm:{model}"
            t_names = [t.get("name", "") for t in state_topics if t["id"] in matched_ids]
            merged["organizedMarkdown"] = build_organized_markdown(merged, t_names)
            return merged
    except Exception as exc:
        base["aiFallbackNote"] = f"後端外部 LLM 暫無法連線（{exc}），已自動使用後端 PyMuPDF 語意精讀引擎完成整理。"
        return base


def _build_rag_context_block(hits: List[Dict[str, Any]]) -> str:
    if not hits:
        return ""
    lines = ["以下是從後端全文 PDF 向量／FTS5 索引檢索出的最相關原文段落（請於回答中引用頁碼標記如 [@citeKey, p.N]）："]
    for idx, h in enumerate(hits, 1):
        lines.append(
            f"\n[{idx}] {h['citation_tag']} 《{h['title']}》 — {h['section']}\n{h['snippet']}"
        )
    return "\n".join(lines)


def _offline_rag_answer(question: str, hits: List[Dict[str, Any]]) -> str:
    if not hits:
        return (
            f"已透過後端全文 RAG 引擎檢索「{question}」，但目前尚未在已索引的 PDF 全文或文獻庫中找到高相關段落。\n\n"
            "💡 建議：\n"
            "1. 前往 **ScholarFlow Reader** 上傳論文 PDF，後端會自動用 PyMuPDF 切頁建入全文 RAG 索引。\n"
            "2. 或至 **後端控制中心 → AI 代理設定** 啟用外部 LLM／本機 Ollama 以進行開放式學術討論。"
        )
    parts = [f"### 🔍 後端全文 RAG 檢索綜述（共命中 {len(hits)} 處文獻段落）\n"]
    for idx, h in enumerate(hits, 1):
        parts.append(
            f"{idx}. **{h['citation_tag']}**（《{h['title']}》· {h['section']}）\n"
            f"   > {h['snippet']}\n"
        )
    parts.append(
        "\n---\n💡 *目前為「後端離線全文檢索模式」（零 API 費用）。若於後端設定 Ollama / OpenAI / Gemini API Key，將自動以此頁碼證據生成深度學術綜述與流式回覆。*"
    )
    return "\n".join(parts)


async def ai_chat(
    messages: List[Dict[str, str]],
    use_rag: bool = True,
    top_k: int = 6,
    doc_ids: Optional[List[str]] = None,
    temperature: float = 0.25,
) -> Dict[str, Any]:
    last_user = ""
    for m in reversed(messages):
        if m.get("role") == "user" and m.get("content"):
            last_user = str(m["content"])
            break

    rag_result = await query_rag(last_user, top_k=top_k, doc_ids=doc_ids) if (use_rag and last_user) else {"hits": [], "total_indexed_chunks": 0}
    hits = rag_result.get("hits") or []

    mode, endpoint, headers, model = _llm_headers_and_endpoint()
    if mode != "api" or not endpoint:
        return {
            "engine": "backend_rag_local",
            "model": "sqlite-fts5-rag",
            "reply": _offline_rag_answer(last_user, hits),
            "citations": hits,
            "rag_chunks_searched": rag_result.get("total_indexed_chunks", 0),
        }

    rag_block = _build_rag_context_block(hits)
    augmented_messages = list(messages)
    if rag_block:
        augmented_messages.insert(
            0,
            {
                "role": "system",
                "content": (
                    "你是 ScholarFlow 博士研究助理。請用繁體中文回答，並嚴格根據提供的原文段落附帶精確頁碼引用（如 [@citeKey, p.3]）。\n\n"
                    + rag_block
                ),
            },
        )

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                endpoint,
                headers=headers,
                json={"model": model, "temperature": temperature, "messages": augmented_messages},
            )
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:160]}")
            data = resp.json()
            reply = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
            return {
                "engine": "backend_llm_proxy",
                "model": model,
                "reply": reply,
                "citations": hits,
                "rag_chunks_searched": rag_result.get("total_indexed_chunks", 0),
            }
    except Exception as exc:
        return {
            "engine": "backend_rag_fallback",
            "model": "sqlite-fts5-rag",
            "reply": f"⚠️ 後端外部 LLM 連線失敗（{exc}），以下先為您呈現後端全文 RAG 頁碼檢索結果：\n\n"
            + _offline_rag_answer(last_user, hits),
            "citations": hits,
            "rag_chunks_searched": rag_result.get("total_indexed_chunks", 0),
            "error": str(exc),
        }


async def ai_chat_stream(
    messages: List[Dict[str, str]],
    use_rag: bool = True,
    top_k: int = 6,
    doc_ids: Optional[List[str]] = None,
    temperature: float = 0.25,
) -> AsyncGenerator[str, None]:
    """Server-Sent Events (SSE) streaming chat proxy with RAG citations emitted first."""
    last_user = ""
    for m in reversed(messages):
        if m.get("role") == "user" and m.get("content"):
            last_user = str(m["content"])
            break

    rag_result = await query_rag(last_user, top_k=top_k, doc_ids=doc_ids) if (use_rag and last_user) else {"hits": []}
    hits = rag_result.get("hits") or []
    yield f"event: citations\ndata: {json.dumps(hits, ensure_ascii=False)}\n\n"

    mode, endpoint, headers, model = _llm_headers_and_endpoint()
    if mode != "api" or not endpoint:
        text = _offline_rag_answer(last_user, hits)
        for i in range(0, len(text), 48):
            yield f"event: delta\ndata: {json.dumps({'content': text[i:i+48]}, ensure_ascii=False)}\n\n"
        yield "event: done\ndata: {}\n\n"
        return

    rag_block = _build_rag_context_block(hits)
    augmented = list(messages)
    if rag_block:
        augmented.insert(0, {"role": "system", "content": "你是博士研究助理，請用繁體中文回答並標註原文頁碼引用。\n\n" + rag_block})

    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            async with client.stream(
                "POST",
                endpoint,
                headers=headers,
                json={"model": model, "temperature": temperature, "messages": augmented, "stream": True},
            ) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                        delta = (chunk.get("choices") or [{}])[0].get("delta", {}).get("content", "")
                        if delta:
                            yield f"event: delta\ndata: {json.dumps({'content': delta}, ensure_ascii=False)}\n\n"
                    except json.JSONDecodeError:
                        continue
    except Exception as exc:
        fb = f"\n\n⚠️ 串流連線失敗（{exc}），切換為離線檢索：\n\n" + _offline_rag_answer(last_user, hits)
        yield f"event: delta\ndata: {json.dumps({'content': fb}, ensure_ascii=False)}\n\n"

    yield "event: done\ndata: {}\n\n"
