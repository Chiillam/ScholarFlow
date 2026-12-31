"""Citation enrichment and extra paper-to-paper relations for the similarity graph.

The OpenAlex bibliographic-coupling graph stays the primary object. This module
adds a second layer:

- citation edges already present among graph nodes, plus citations inferred from
  titles mentioned in abstracts (and, when an LLM is configured, model-identified
  citations)
- other relationship types the model or the offline heuristic can name:
  shared_topic, method, extends, contrasts, same_authors

When SCHOLARFLOW_AI_MODE is not ``api``, or the LLM call fails, the offline
heuristic still returns a usable overlay so the workbench graph keeps working.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import httpx

from .ai_proxy import _llm_headers_and_endpoint, _parse_json_object

RELATION_KINDS = ("shared_topic", "method", "extends", "contrasts", "same_authors")
MAX_RELATION_EDGES = 80
MAX_INFERRED_CITATIONS = 40

_STOP = {
    "the", "and", "for", "with", "from", "that", "this", "into", "onto", "over",
    "under", "using", "based", "via", "than", "then", "also", "their", "have",
    "has", "are", "was", "were", "been", "being", "a", "an", "of", "on", "in",
    "to", "by", "or", "as", "at", "is", "be", "its", "our", "we", "you",
}


def _bare(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text.rstrip("/").split("/")[-1]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _tokens(text: str) -> Set[str]:
    return {w for w in re.findall(r"[a-z0-9\u4e00-\u9fff]+", (text or "").lower()) if w not in _STOP and len(w) > 2}


def _names(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for item in values or []:
        if isinstance(item, dict):
            name = str(item.get("display_name") or item.get("keyword") or item.get("name") or "").strip()
        else:
            name = str(item or "").strip()
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            out.append(name)
    return out


def node_terms(node: Dict[str, Any]) -> Set[str]:
    terms = set()
    for name in _names(node.get("keywords") or []) + _names(node.get("concepts") or []):
        terms.update(_tokens(name) or {name.lower()})
    topic = node.get("primary_topic")
    if isinstance(topic, dict):
        terms.update(_tokens(str(topic.get("display_name") or "")))
    elif topic:
        terms.update(_tokens(str(topic)))
    terms.update(_tokens(str(node.get("title") or "")))
    return terms


def jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if not inter:
        return 0.0
    return inter / len(a | b)


def _cite_key(src: str, dst: str) -> str:
    return f"{src}->{dst}"


def _pair_key(a: str, b: str) -> str:
    return a + "|" + b if a < b else b + "|" + a


def _title_needles(title: str) -> List[str]:
    cleaned = _norm(title)
    if not cleaned:
        return []
    needles = [cleaned] if len(cleaned) >= 18 else []
    words = [w for w in re.findall(r"[a-z0-9\u4e00-\u9fff]+", cleaned) if w not in _STOP]
    if len(words) >= 4:
        needles.append(" ".join(words[:5]))
        needles.append(" ".join(words[-4:]))
    # Keep unique, longest first so a short generic fragment cannot match first.
    uniq: List[str] = []
    seen: Set[str] = set()
    for item in sorted(needles, key=len, reverse=True):
        if item and item not in seen and len(item) >= 12:
            seen.add(item)
            uniq.append(item)
    return uniq


def complete_citations_offline(
    nodes: Sequence[Dict[str, Any]],
    citation_edges: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    by_id = { _bare(n.get("id")): n for n in nodes if _bare(n.get("id")) }
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    def add(src: str, dst: str, origin: str, reason: str = "") -> None:
        if not src or not dst or src == dst or src not in by_id or dst not in by_id:
            return
        key = _cite_key(src, dst)
        if key in seen:
            return
        seen.add(key)
        item = {"from": src, "to": dst, "origin": origin}
        if reason:
            item["reason"] = reason
        out.append(item)

    for edge in citation_edges or []:
        add(_bare(edge.get("from")), _bare(edge.get("to")), str(edge.get("origin") or "openalex"), str(edge.get("reason") or ""))

    # referenced_works may be present even when the caller omitted citation_edges.
    for node in nodes:
        src = _bare(node.get("id"))
        for ref in node.get("referenced_works") or []:
            add(src, _bare(ref), "openalex")

    inferred = 0
    abstracts = {nid: _norm(str(node.get("abstract") or "")) for nid, node in by_id.items()}
    titles = {nid: _title_needles(str(node.get("title") or "")) for nid, node in by_id.items()}
    for src, abstract in abstracts.items():
        if not abstract or inferred >= MAX_INFERRED_CITATIONS:
            continue
        src_year = by_id[src].get("year")
        for dst, needles in titles.items():
            if src == dst or _cite_key(src, dst) in seen:
                continue
            dst_year = by_id[dst].get("year")
            if src_year and dst_year and int(src_year) < int(dst_year):
                continue
            if any(needle in abstract for needle in needles):
                add(src, dst, "inferred", "摘要提到對方標題")
                inferred += 1
                if inferred >= MAX_INFERRED_CITATIONS:
                    break
    return out


def infer_relations_offline(
    nodes: Sequence[Dict[str, Any]],
    sim_edges: Sequence[Dict[str, Any]],
    citation_edges: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    by_id = { _bare(n.get("id")): n for n in nodes if _bare(n.get("id")) }
    terms = {nid: node_terms(node) for nid, node in by_id.items()}
    authors = {
        nid: {str(a).strip().lower() for a in (node.get("authors") or []) if str(a).strip()}
        for nid, node in by_id.items()
    }
    cites = {_cite_key(_bare(e.get("from")), _bare(e.get("to"))) for e in citation_edges or []}

    candidates: List[Tuple[str, str, float]] = []
    seen_pairs: Set[str] = set()
    for edge in sim_edges or []:
        a, b = _bare(edge.get("source")), _bare(edge.get("target"))
        if a in by_id and b in by_id and a != b:
            key = _pair_key(a, b)
            if key not in seen_pairs:
                seen_pairs.add(key)
                candidates.append((a, b, float(edge.get("sim") or 0.0)))
    # Also consider citation pairs that the similarity graph did not draw.
    for edge in citation_edges or []:
        a, b = _bare(edge.get("from")), _bare(edge.get("to"))
        if a in by_id and b in by_id and a != b:
            key = _pair_key(a, b)
            if key not in seen_pairs:
                seen_pairs.add(key)
                candidates.append((a, b, 0.0))

    scored: List[Tuple[float, Dict[str, Any]]] = []
    for a, b, sim in candidates:
        shared_auth = authors[a] & authors[b]
        topic = jaccard(terms[a], terms[b])
        year_a = by_id[a].get("year")
        year_b = by_id[b].get("year")
        a_cites_b = _cite_key(a, b) in cites
        b_cites_a = _cite_key(b, a) in cites
        kind = ""
        reason = ""
        score = 0.0
        if shared_auth and (topic >= 0.08 or sim >= 0.05):
            kind = "same_authors"
            reason = "共同作者：" + "、".join(sorted(shared_auth)[:3])
            score = 0.55 + min(0.3, topic)
        elif (a_cites_b or b_cites_a) and year_a and year_b and year_a != year_b:
            later, earlier = (a, b) if int(year_a) > int(year_b) else (b, a)
            kind = "extends"
            reason = f"{later} 在 {earlier} 之後延續或引用該工作"
            score = 0.5 + min(0.35, sim + topic)
            a, b = earlier, later
        elif topic >= 0.22:
            kind = "shared_topic"
            overlap = sorted((terms[a] & terms[b]))[:4]
            reason = "共同主題詞：" + "、".join(overlap) if overlap else "主題重疊"
            score = 0.4 + topic
        elif topic >= 0.12 and sim >= 0.08:
            kind = "method"
            reason = "書目相近且方法／主題詞部分重疊"
            score = 0.35 + topic + min(0.2, sim)
        elif topic <= 0.04 and sim >= 0.12:
            kind = "contrasts"
            reason = "書目耦合存在，但主題詞幾乎不重疊"
            score = 0.28 + min(0.2, sim)
        if not kind:
            continue
        scored.append(
            (
                score,
                {
                    "source": a,
                    "target": b,
                    "kind": kind,
                    "reason": reason,
                    "confidence": round(min(0.92, score), 3),
                    "origin": "offline",
                },
            )
        )

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored[:MAX_RELATION_EDGES]]


def _compact_nodes(nodes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    compact = []
    for node in nodes:
        nid = _bare(node.get("id"))
        if not nid:
            continue
        compact.append(
            {
                "id": nid,
                "title": node.get("title") or "",
                "year": node.get("year"),
                "authors": list(node.get("authors") or [])[:4],
                "keywords": _names(node.get("keywords") or [])[:8],
                "abstract": str(node.get("abstract") or "")[:420],
            }
        )
    return compact


def _sanitize_llm_payload(
    parsed: Dict[str, Any],
    nodes: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    ids = {_bare(n.get("id")) for n in nodes if _bare(n.get("id"))}
    citations: List[Dict[str, Any]] = []
    seen_c: Set[str] = set()
    for item in parsed.get("citations") or []:
        if not isinstance(item, dict):
            continue
        src, dst = _bare(item.get("from") or item.get("source")), _bare(item.get("to") or item.get("target"))
        if src not in ids or dst not in ids or src == dst:
            continue
        key = _cite_key(src, dst)
        if key in seen_c:
            continue
        seen_c.add(key)
        citations.append(
            {
                "from": src,
                "to": dst,
                "origin": "ai",
                "reason": str(item.get("reason") or "模型判定引用")[:180],
            }
        )
    relations: List[Dict[str, Any]] = []
    seen_r: Set[str] = set()
    for item in parsed.get("relations") or []:
        if not isinstance(item, dict):
            continue
        src, dst = _bare(item.get("source") or item.get("from")), _bare(item.get("target") or item.get("to"))
        kind = str(item.get("kind") or "").strip()
        if kind not in RELATION_KINDS or src not in ids or dst not in ids or src == dst:
            continue
        key = _pair_key(src, dst) + "|" + kind
        if key in seen_r:
            continue
        try:
            conf = float(item.get("confidence") or 0.6)
        except (TypeError, ValueError):
            conf = 0.6
        if conf < 0.35:
            continue
        seen_r.add(key)
        relations.append(
            {
                "source": src,
                "target": dst,
                "kind": kind,
                "reason": str(item.get("reason") or "")[:220],
                "confidence": round(min(1.0, max(0.0, conf)), 3),
                "origin": "ai",
            }
        )
        if len(relations) >= MAX_RELATION_EDGES:
            break
    return citations, relations


def merge_citations(base: Sequence[Dict[str, Any]], extra: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for edge in list(base or []) + list(extra or []):
        src, dst = _bare(edge.get("from")), _bare(edge.get("to"))
        if not src or not dst or src == dst:
            continue
        key = _cite_key(src, dst)
        if key in seen:
            continue
        seen.add(key)
        item = {"from": src, "to": dst, "origin": str(edge.get("origin") or "openalex")}
        if edge.get("reason"):
            item["reason"] = str(edge.get("reason"))
        out.append(item)
    return out


def merge_relations(base: Sequence[Dict[str, Any]], extra: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    # Prefer model edges when both name the same pair+kind.
    for edge in list(extra or []) + list(base or []):
        src, dst = _bare(edge.get("source")), _bare(edge.get("target"))
        kind = str(edge.get("kind") or "")
        if not src or not dst or src == dst or kind not in RELATION_KINDS:
            continue
        key = _pair_key(src, dst) + "|" + kind
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "source": src,
                "target": dst,
                "kind": kind,
                "reason": str(edge.get("reason") or ""),
                "confidence": float(edge.get("confidence") or 0.5),
                "origin": str(edge.get("origin") or "offline"),
            }
        )
        if len(out) >= MAX_RELATION_EDGES:
            break
    return out


async def _call_llm(nodes: Sequence[Dict[str, Any]], citation_edges: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    mode, endpoint, headers, model = _llm_headers_and_endpoint()
    if mode != "api" or not endpoint:
        raise RuntimeError("llm_disabled")
    compact = _compact_nodes(nodes)
    known = [{"from": e.get("from"), "to": e.get("to")} for e in citation_edges[:80]]
    sys_prompt = (
        "你是學術文獻關係分析助手。只輸出一個 JSON 物件，不要其他文字。"
        "鍵名：citations (array of {from, to, reason})，relations (array of "
        "{source, target, kind, reason, confidence})。"
        "id 必須使用輸入論文的 id。"
        "citations 的 from 引用 to。"
        "relations.kind 只能是 shared_topic、method、extends、contrasts、same_authors。"
        "不要重複輸出已經列在 known_citations 裡的引用，除非你要補上理由。"
        "每種關係請給具體理由。confidence 介於 0 與 1。"
        "最多 40 條 citations、40 條 relations。"
    )
    user_payload = json.dumps(
        {"papers": compact, "known_citations": known},
        ensure_ascii=False,
    )
    async with httpx.AsyncClient(timeout=55.0) as client:
        resp = await client.post(
            endpoint,
            headers=headers,
            json={
                "model": model,
                "temperature": 0.1,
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
        parsed = _parse_json_object(content)
        if not parsed:
            raise RuntimeError("LLM 未回傳合法 JSON")
        return parsed


async def build_graph_relations(
    *,
    nodes: Sequence[Dict[str, Any]],
    edges: Optional[Sequence[Dict[str, Any]]] = None,
    citation_edges: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    clean_nodes = [n for n in (nodes or []) if isinstance(n, dict) and _bare(n.get("id"))]
    if len(clean_nodes) < 2:
        return {
            "ok": False,
            "error": "需要至少兩篇圖譜節點才能分析關係",
            "citation_edges": [],
            "relation_edges": [],
        }

    offline_cites = complete_citations_offline(clean_nodes, citation_edges or [])
    offline_rels = infer_relations_offline(clean_nodes, edges or [], offline_cites)
    engine = "offline_heuristic"
    model = ""
    fallback_note = ""
    citations = offline_cites
    relations = offline_rels

    mode, endpoint, _headers, model_name = _llm_headers_and_endpoint()
    if mode == "api" and endpoint:
        try:
            parsed = await _call_llm(clean_nodes, offline_cites)
            ai_cites, ai_rels = _sanitize_llm_payload(parsed, clean_nodes)
            citations = merge_citations(offline_cites, ai_cites)
            relations = merge_relations(offline_rels, ai_rels)
            engine = "backend_llm"
            model = model_name
        except Exception as exc:
            fallback_note = f"後端外部 LLM 暫無法完成關係分析（{exc}），已改用本機啟發式補齊引用與關係。"
            engine = "offline_fallback"
            model = model_name

    return {
        "ok": True,
        "engine": engine,
        "model": model,
        "fallback_note": fallback_note,
        "citation_edges": citations,
        "relation_edges": relations,
        "kinds": list(RELATION_KINDS),
        "counts": {
            "nodes": len(clean_nodes),
            "citations": len(citations),
            "relations": len(relations),
            "openalex_citations": sum(1 for e in citations if e.get("origin") == "openalex"),
            "inferred_citations": sum(1 for e in citations if e.get("origin") == "inferred"),
            "ai_citations": sum(1 for e in citations if e.get("origin") == "ai"),
        },
    }
