"""Cross-PDF & Cross-Platform Full-Text RAG Engine with exact page citations."""
from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .config import load_settings
from .database import get_conn, get_primary_state

HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s+)?(abstract|摘要|introduction|前言|緒論|background|related work|literature review|文獻回顧|theoretical framework|methods?|methodology|research design|研究方法|experiments?|results?|findings|研究結果|evaluation|discussion|discussion and limitations|討論|limitations?|局限性|conclusion|conclusions|結論|implications|references|參考文獻)\b",
    re.IGNORECASE,
)


def _tokenize_query(q: str) -> Tuple[List[str], List[str]]:
    """Return (latin_words, cjk_ngrams) for bilingual English + Traditional Chinese retrieval."""
    latin = [w.lower() for w in re.findall(r"[A-Za-z0-9_]{2,}", q)]
    cjk_seqs = re.findall(r"[\u4e00-\u9fff]+", q)
    cjk_grams: List[str] = []
    for seq in cjk_seqs:
        if len(seq) == 1:
            cjk_grams.append(seq)
        else:
            cjk_grams.append(seq)
            for i in range(len(seq) - 1):
                cjk_grams.append(seq[i : i + 2])
    return list(dict.fromkeys(latin)), list(dict.fromkeys(cjk_grams))


def _chunk_page_text(text: str, chunk_size: int = 900, overlap: int = 160) -> List[str]:
    clean = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]
    chunks: List[str] = []
    start = 0
    n = len(clean)
    while start < n:
        end = min(n, start + chunk_size)
        if end < n:
            # Prefer breaking on paragraph or sentence boundary
            cut = max(clean.rfind("\n\n", start + chunk_size // 2, end), clean.rfind(". ", start + chunk_size // 2, end), clean.rfind("。", start + chunk_size // 2, end))
            if cut > start + 200:
                end = cut + 1
        seg = clean[start:end].strip()
        if seg:
            chunks.append(seg)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks


async def _fetch_embeddings(texts: List[str]) -> Optional[List[List[float]]]:
    cfg = load_settings()
    ep = str(cfg.get("embed_endpoint") or "").strip()
    model = str(cfg.get("embed_model") or "").strip()
    if not ep or not model or not texts:
        return None
    headers = {"Content-Type": "application/json"}
    if cfg.get("llm_api_key"):
        headers["Authorization"] = f"Bearer {cfg['llm_api_key']}"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(ep, headers=headers, json={"model": model, "input": texts})
            if resp.status_code != 200:
                return None
            data = resp.json()
            items = data.get("data") or []
            if len(items) == len(texts):
                return [it["embedding"] for it in items]
    except Exception:
        return None
    return None


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


async def index_pdf_pages(
    doc_id: str,
    cite_key: str,
    title: str,
    pages: List[Dict[str, Any]],
) -> int:
    """Split PDF pages into overlapping chunks with page numbers & section labels and index into SQLite FTS5."""
    rows_to_insert: List[Tuple[str, str, str, int, str, int, str]] = []
    current_section = "Header / Abstract"
    chunk_idx = 0

    for p in pages:
        pnum = int(p.get("page_num", 1))
        ptext = str(p.get("text", "") or "").strip()
        if not ptext:
            continue
        # Track heading updates inside page
        for line in ptext.splitlines():
            tr = line.strip()
            if 0 < len(tr) < 60 and HEADING_RE.match(tr):
                current_section = tr
                break
        for ch in _chunk_page_text(ptext):
            rows_to_insert.append((doc_id, cite_key or "", title or "", pnum, current_section, chunk_idx, ch))
            chunk_idx += 1

    # Optionally compute embeddings if configured
    embeddings: Optional[List[List[float]]] = None
    if rows_to_insert:
        embeddings = await _fetch_embeddings([r[6][:1800] for r in rows_to_insert[:64]])

    with get_conn() as conn:
        conn.execute("DELETE FROM pdf_chunks WHERE doc_id = ?", (doc_id,))
        for idx, r in enumerate(rows_to_insert):
            emb_str = json.dumps(embeddings[idx]) if (embeddings and idx < len(embeddings)) else ""
            conn.execute(
                """
                INSERT INTO pdf_chunks(doc_id, cite_key, title, page_num, section, chunk_index, content, embedding_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*r, emb_str),
            )
    return len(rows_to_insert)


def _score_text_hit(content: str, title: str, section: str, latin: List[str], cjk: List[str], fts_bonus: float = 0.0) -> float:
    low = content.lower()
    tlow = f"{title} {section}".lower()
    score = fts_bonus
    for w in latin:
        cnt = low.count(w)
        if cnt:
            score += min(cnt, 5) * 1.4
        if w in tlow:
            score += 2.2
    for g in cjk:
        weight = 2.6 if len(g) >= 3 else 1.3
        cnt = content.count(g)
        if cnt:
            score += min(cnt, 5) * weight
        if g in f"{title} {section}":
            score += weight * 1.4
    return score


def _make_snippet(content: str, latin: List[str], cjk: List[str], max_len: int = 340) -> str:
    clean = re.sub(r"\s+", " ", content).strip()
    if len(clean) <= max_len:
        return clean
    pos = -1
    low = clean.lower()
    for term in cjk + latin:
        idx = low.find(term.lower())
        if idx != -1:
            pos = idx
            break
    if pos == -1:
        return clean[:max_len] + "…"
    start = max(0, pos - 90)
    end = min(len(clean), start + max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return prefix + clean[start:end] + suffix


async def query_rag(
    query: str,
    top_k: int = 6,
    doc_ids: Optional[List[str]] = None,
    include_library_papers: bool = True,
) -> Dict[str, Any]:
    """Hybrid full-text search across all indexed PDF pages + synced library papers with exact page citations."""
    q = (query or "").strip()
    if not q:
        return {"query": q, "hits": [], "total_indexed_chunks": 0}

    latin, cjk = _tokenize_query(q)
    candidates: Dict[int, Dict[str, Any]] = {}

    with get_conn() as conn:
        total_chunks = conn.execute("SELECT COUNT(*) FROM pdf_chunks").fetchone()[0]

        # 1. SQLite FTS5 BM25 pass for Latin/exact terms
        fts_terms = [re.sub(r'["\'*]', "", w) for w in (latin + cjk) if len(w) >= 2][:12]
        if fts_terms:
            fts_expr = " OR ".join(f'"{t}"' for t in fts_terms)
            try:
                sql = """
                    SELECT c.id, c.doc_id, c.cite_key, c.title, c.page_num, c.section, c.content, c.embedding_json,
                           bm25(pdf_chunks_fts) AS rank
                    FROM pdf_chunks_fts
                    JOIN pdf_chunks c ON c.id = pdf_chunks_fts.rowid
                    WHERE pdf_chunks_fts MATCH ?
                """
                params: List[Any] = [fts_expr]
                if doc_ids:
                    placeholders = ",".join("?" for _ in doc_ids)
                    sql += f" AND c.doc_id IN ({placeholders})"
                    params.extend(doc_ids)
                sql += " ORDER BY rank LIMIT 40"
                for r in conn.execute(sql, params).fetchall():
                    # SQLite bm25() returns negative scores where more negative = better match
                    fts_bonus = max(0.5, min(12.0, abs(float(r["rank"] or 0.0)) + 2.0))
                    candidates[r["id"]] = {
                        "row": dict(r),
                        "fts_bonus": fts_bonus,
                    }
            except Exception:
                pass

        # 2. CJK / fallback scan pass (ensures Chinese queries match substrings inside pdf_chunks)
        if cjk or len(candidates) < top_k:
            sql = "SELECT id, doc_id, cite_key, title, page_num, section, content, embedding_json FROM pdf_chunks"
            params = []
            if doc_ids:
                placeholders = ",".join("?" for _ in doc_ids)
                sql += f" WHERE doc_id IN ({placeholders})"
                params.extend(doc_ids)
            sql += " LIMIT 800"
            for r in conn.execute(sql, params).fetchall():
                if r["id"] not in candidates:
                    candidates[r["id"]] = {"row": dict(r), "fts_bonus": 0.0}

    # Optional query embedding for semantic reranking
    q_embs = await _fetch_embeddings([q])
    q_vec = q_embs[0] if q_embs else None

    hits: List[Dict[str, Any]] = []
    for entry in candidates.values():
        row = entry["row"]
        score = _score_text_hit(row["content"], row["title"], row["section"], latin, cjk, entry["fts_bonus"])
        if q_vec and row.get("embedding_json"):
            try:
                vec = json.loads(row["embedding_json"])
                score += _cosine(q_vec, vec) * 10.0
            except Exception:
                pass
        if score > 0.2:
            ck = row["cite_key"] or row["doc_id"][:10]
            hits.append(
                {
                    "source_type": "pdf_page",
                    "doc_id": row["doc_id"],
                    "cite_key": ck,
                    "title": row["title"],
                    "page_num": row["page_num"],
                    "section": row["section"] or "全文",
                    "citation_tag": f"[@{ck}, p.{row['page_num']}]",
                    "pdf_url": f"/api/pdfs/{row['doc_id']}/file#page={row['page_num']}",
                    "score": round(score, 3),
                    "snippet": _make_snippet(row["content"], latin, cjk),
                }
            )

    # 3. Also search synced library papers (abstract + extract + aiOrganizedMarkdown)
    if include_library_papers and not doc_ids:
        state = get_primary_state()
        for p in state.get("papers", []) or []:
            ex = p.get("extract") or {}
            blob = "\n".join(
                str(x or "")
                for x in [
                    p.get("abstract"),
                    ex.get("researchQuestion"),
                    ex.get("methodology"),
                    ex.get("keyFindings"),
                    ex.get("limitations"),
                    ex.get("researchGap"),
                    ex.get("keyQuote"),
                    p.get("aiOrganizedMarkdown"),
                ]
            ).strip()
            if not blob:
                continue
            score = _score_text_hit(blob, str(p.get("title", "")), "文獻精讀卡", latin, cjk, 0.0)
            if score > 0.8:
                ck = p.get("citeKey") or p.get("id", "paper")
                hits.append(
                    {
                        "source_type": "library_paper",
                        "doc_id": str(p.get("id", "")),
                        "cite_key": ck,
                        "title": str(p.get("title", "")),
                        "page_num": None,
                        "section": "文獻庫精讀卡片",
                        "citation_tag": f"[@{ck}]",
                        "score": round(score * 0.85, 3),
                        "snippet": _make_snippet(blob, latin, cjk),
                    }
                )

    hits.sort(key=lambda h: h["score"], reverse=True)
    return {
        "query": q,
        "hits": hits[: max(1, min(top_k, 20))],
        "total_indexed_chunks": total_chunks,
    }


def get_rag_stats() -> Dict[str, Any]:
    with get_conn() as conn:
        doc_count = conn.execute("SELECT COUNT(*) FROM pdf_documents").fetchone()[0]
        chunk_count = conn.execute("SELECT COUNT(*) FROM pdf_chunks").fetchone()[0]
        page_sum = conn.execute("SELECT COALESCE(SUM(page_count), 0) FROM pdf_documents").fetchone()[0]
    state = get_primary_state()
    lib_papers = len(state.get("papers", []) or [])
    return {
        "indexed_pdfs": doc_count,
        "indexed_pages": page_sum,
        "indexed_chunks": chunk_count,
        "library_papers": lib_papers,
    }
