"""CORS-free Academic Metadata Lookup (Crossref + OpenAlex + Journal Tier Metrics) & Zotero Web API v3 Sync."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import httpx

from .config import load_settings
from .database import get_primary_state, kv_put

HEADERS = {"User-Agent": "ScholarFlow-Backend/2.21 (mailto:research@scholarflow.local)"}


def _estimate_journal_tier(two_yr_citedness: float, h_index: int) -> str:
    if two_yr_citedness >= 5.0 or h_index >= 120:
        return "Q1 頂刊 / SSCI·SCI 領先期刊"
    if two_yr_citedness >= 2.5 or h_index >= 60:
        return "Q1 期刊"
    if two_yr_citedness >= 1.2 or h_index >= 30:
        return "Q2 期刊"
    if two_yr_citedness > 0 or h_index > 0:
        return "Q3–Q4 期刊"
    return "待核對分區"


async def _fetch_openalex_source_metrics(client: httpx.AsyncClient, source_id: str) -> Dict[str, Any]:
    if not source_id:
        return {}
    sid = source_id.rstrip("/").split("/")[-1]
    try:
        r = await client.get(f"https://api.openalex.org/sources/{sid}", headers=HEADERS)
        if r.status_code != 200:
            return {}
        s = r.json()
        stats = s.get("summary_stats") or {}
        if2 = round(float(stats.get("2yr_mean_citedness") or 0.0), 2)
        h_idx = int(stats.get("h_index") or 0)
        return {
            "source_name": s.get("display_name", ""),
            "issn": (s.get("issn") or [""])[0],
            "impact_proxy_2yr": if2,
            "h_index": h_idx,
            "estimated_tier": _estimate_journal_tier(if2, h_idx),
            "is_oa": bool(s.get("is_oa")),
            "publisher": s.get("host_organization_name") or "",
        }
    except Exception:
        return {}


def _reconstruct_openalex_abstract(inv_idx: Optional[Dict[str, List[int]]]) -> str:
    if not isinstance(inv_idx, dict) or not inv_idx:
        return ""
    max_pos = max((max(pos_list) for pos_list in inv_idx.values() if pos_list), default=-1)
    if max_pos < 0 or max_pos > 3000:
        return ""
    words = [""] * (max_pos + 1)
    for word, positions in inv_idx.items():
        for p in positions:
            if 0 <= p <= max_pos:
                words[p] = word
    return " ".join(w for w in words if w).strip()


async def lookup_paper(doi: str = "", title: str = "") -> Dict[str, Any]:
    """Server-side Crossref + OpenAlex lookup enriched with citation count, OA PDF link, and journal quartile metrics."""
    clean_doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", (doi or "").strip(), flags=re.I)
    clean_title = (title or "").strip()
    if not clean_doi and not clean_title:
        return {"found": False, "error": "請提供 DOI 或論文標題"}

    result: Dict[str, Any] = {
        "found": False,
        "title": "",
        "authors": [],
        "year": None,
        "venue": "",
        "doi": clean_doi,
        "url": "",
        "oa_pdf_url": "",
        "citations": 0,
        "abstract": "",
        "concepts": [],
        "journal_metrics": {},
        "sources_used": [],
    }

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        # 1. Crossref (by DOI)
        if clean_doi:
            try:
                r = await client.get(f"https://api.crossref.org/works/{clean_doi}", headers=HEADERS)
                if r.status_code == 200:
                    m = (r.json() or {}).get("message") or {}
                    t_arr = m.get("title") or []
                    result["title"] = t_arr[0] if isinstance(t_arr, list) and t_arr else str(t_arr or "")
                    result["authors"] = [
                        ", ".join(p for p in [a.get("family"), a.get("given")] if p)
                        for a in (m.get("author") or [])
                        if a.get("family") or a.get("given")
                    ]
                    dp = (m.get("published") or m.get("published-print") or m.get("issued") or {}).get("date-parts") or [[]]
                    if dp and dp[0]:
                        result["year"] = int(dp[0][0])
                    ct = m.get("container-title") or []
                    result["venue"] = ct[0] if isinstance(ct, list) and ct else str(ct or "")
                    result["doi"] = m.get("DOI") or clean_doi
                    result["url"] = m.get("URL") or f"https://doi.org/{result['doi']}"
                    result["citations"] = int(m.get("is-referenced-by-count") or 0)
                    result["found"] = True
                    result["sources_used"].append("crossref")
            except Exception:
                pass

        # 2. OpenAlex (by DOI or Title) -> enriches OA PDF, citations, abstract, concepts, and journal quartile!
        try:
            oa_work = None
            if clean_doi:
                r = await client.get(f"https://api.openalex.org/works/https://doi.org/{clean_doi}", headers=HEADERS)
                if r.status_code == 200:
                    oa_work = r.json()
            if not oa_work and clean_title:
                r = await client.get(
                    "https://api.openalex.org/works",
                    params={"search": clean_title, "per-page": 1},
                    headers=HEADERS,
                )
                if r.status_code == 200:
                    works = (r.json() or {}).get("results") or []
                    oa_work = works[0] if works else None

            if oa_work:
                result["found"] = True
                result["sources_used"].append("openalex")
                result["title"] = result["title"] or oa_work.get("display_name") or oa_work.get("title") or ""
                if not result["authors"]:
                    result["authors"] = [
                        a.get("author", {}).get("display_name", "")
                        for a in (oa_work.get("authorships") or [])
                        if a.get("author", {}).get("display_name")
                    ]
                result["year"] = result["year"] or oa_work.get("publication_year")
                loc = oa_work.get("primary_location") or {}
                src = loc.get("source") or {}
                result["venue"] = result["venue"] or src.get("display_name") or ""
                oa_doi = re.sub(r"^https?://doi\.org/", "", str(oa_work.get("doi") or ""), flags=re.I)
                result["doi"] = result["doi"] or oa_doi
                result["url"] = result["url"] or oa_work.get("doi") or oa_work.get("id") or ""
                result["citations"] = max(result["citations"], int(oa_work.get("cited_by_count") or 0))
                oa_info = oa_work.get("open_access") or {}
                result["oa_pdf_url"] = oa_info.get("oa_url") or loc.get("pdf_url") or ""
                if not result["abstract"] and oa_work.get("abstract_inverted_index"):
                    result["abstract"] = _reconstruct_openalex_abstract(oa_work.get("abstract_inverted_index"))
                result["concepts"] = [
                    c.get("display_name", "") for c in (oa_work.get("concepts") or [])[:6] if c.get("display_name")
                ]
                if src.get("id"):
                    result["journal_metrics"] = await _fetch_openalex_source_metrics(client, src["id"])
        except Exception:
            pass

    return result


async def search_openalex(query: str, limit: int = 8) -> Dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"query": q, "results": []}
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        r = await client.get(
            "https://api.openalex.org/works",
            params={"search": q, "per-page": max(1, min(limit, 20)), "sort": "relevance_score:desc"},
            headers=HEADERS,
        )
        if r.status_code != 200:
            return {"query": q, "results": [], "error": f"HTTP {r.status_code}"}
        items = []
        for w in (r.json() or {}).get("results") or []:
            src = (w.get("primary_location") or {}).get("source") or {}
            items.append(
                {
                    "title": w.get("display_name") or "",
                    "authors": [a.get("author", {}).get("display_name", "") for a in (w.get("authorships") or [])[:6]],
                    "year": w.get("publication_year"),
                    "venue": src.get("display_name") or "",
                    "doi": re.sub(r"^https?://doi\.org/", "", str(w.get("doi") or ""), flags=re.I),
                    "citations": int(w.get("cited_by_count") or 0),
                    "oa_pdf_url": (w.get("open_access") or {}).get("oa_url") or "",
                    "abstract": _reconstruct_openalex_abstract(w.get("abstract_inverted_index"))[:500],
                }
            )
        return {"query": q, "results": items}


async def zotero_pull(limit: int = 50, merge_into_state: bool = True) -> Dict[str, Any]:
    """CORS-free Zotero Web API v3 pull using server-side credentials."""
    cfg = load_settings()
    uid = str(cfg.get("zotero_user_id") or "").strip()
    key = str(cfg.get("zotero_api_key") or "").strip()
    if not uid or not key:
        return {"ok": False, "error": "尚未在後端設定 Zotero User ID 或 API Key（請於後端控制中心設定）"}

    url = f"https://api.zotero.org/users/{uid}/items/top"
    headers = {"Zotero-API-Key": key, "Zotero-API-Version": "3"}
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.get(url, headers=headers, params={"limit": max(1, min(limit, 100)), "format": "json"})
        if r.status_code != 200:
            return {"ok": False, "error": f"Zotero API HTTP {r.status_code}: {r.text[:160]}"}
        raw_items = r.json() or []

    parsed_papers: List[Dict[str, Any]] = []
    for it in raw_items:
        d = it.get("data") or {}
        if d.get("itemType") in {"attachment", "note"}:
            continue
        title = (d.get("title") or "").strip()
        if not title:
            continue
        creators = [
            ", ".join(p for p in [c.get("lastName"), c.get("firstName")] if p) or c.get("name", "")
            for c in (d.get("creators") or [])
        ]
        ym = re.search(r"\b(19|20)\d{2}\b", str(d.get("date") or ""))
        year = int(ym.group(0)) if ym else 2026
        doi = re.sub(r"^https?://doi\.org/", "", str(d.get("DOI") or "").strip(), flags=re.I)
        parsed_papers.append(
            {
                "zoteroKey": it.get("key", ""),
                "title": title,
                "authors": [c for c in creators if c],
                "year": year,
                "venue": d.get("publicationTitle") or d.get("proceedingsTitle") or "",
                "doi": doi,
                "url": d.get("url") or "",
                "abstract": d.get("abstractNote") or "",
                "tags": [t.get("tag", "") for t in (d.get("tags") or []) if t.get("tag")],
            }
        )

    added = 0
    if merge_into_state and parsed_papers:
        state = get_primary_state()
        papers = state.setdefault("papers", [])
        existing_dois = {str(p.get("doi") or "").strip().lower() for p in papers if p.get("doi")}
        existing_titles = {re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", str(p.get("title") or "").lower()) for p in papers}
        for zp in parsed_papers:
            nd = zp["doi"].lower()
            nt = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", zp["title"].lower())
            if (nd and nd in existing_dois) or (nt and nt in existing_titles):
                continue
            first_sn = re.sub(r"[^a-z0-9]", "", (zp["authors"][0].split(",")[0] if zp["authors"] else "zot").lower()) or "zot"
            ck = f"{first_sn}{zp['year']}_{zp['zoteroKey'][:4].lower()}"
            papers.insert(
                0,
                {
                    "id": f"p_zot_{zp['zoteroKey']}",
                    "citeKey": ck,
                    "title": zp["title"],
                    "authors": zp["authors"],
                    "year": zp["year"],
                    "venue": zp["venue"],
                    "doi": zp["doi"],
                    "url": zp["url"],
                    "type": "article",
                    "status": "unread",
                    "starred": False,
                    "citations": 0,
                    "topicIds": [],
                    "tags": list(dict.fromkeys(["Zotero同步"] + zp["tags"]))[:6],
                    "abstract": zp["abstract"],
                    "extract": {
                        "researchQuestion": "",
                        "methodology": "",
                        "keyFindings": "",
                        "limitations": "",
                        "researchGap": "",
                        "keyQuote": "",
                    },
                },
            )
            added += 1
        if added > 0:
            kv_put("scholarflow_state_v2", state)

    return {"ok": True, "fetched": len(parsed_papers), "added": added, "items": parsed_papers[:20]}
