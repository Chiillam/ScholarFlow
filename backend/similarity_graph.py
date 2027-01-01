"""OpenAlex paper similarity graph, following GraphPapers (MIT).

GraphPapers (https://github.com/OddThumb/GraphPapers) builds a Connected
Papers-style graph from OpenAlex bibliographic coupling and co-citation.
This module ports that method:

- seed lookup (OpenAlex id, DOI, arXiv landing page, title+abstract search)
- pool = seed + first 100 referenced works + top 100 citing works
- score = bibCoupling + coCitation (Salton / cosine-style, sqrt normalisation)
- keep the 40 highest-scoring papers including the seed
- each node links to its three nearest neighbours with similarity > 0

The ScholarFlow literature workbench already has a topic/keyword graph over
the local library. This graph is a different object: OpenAlex neighbourhood
around one seed paper.

MIT License

Copyright (c) 2026 Sangin Kim, Sehwan Cheon

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

import httpx

from .academic_service import HEADERS, _reconstruct_openalex_abstract

API = "https://api.openalex.org"
GRAPH_CAP = 40
SELECT_WORK = (
    "id,display_name,publication_year,cited_by_count,referenced_works,"
    "authorships,doi,open_access,primary_location,updated_date,biblio,type,"
    "primary_topic,keywords,concepts,abstract_inverted_index"
)
SELECT_SEED = (
    "id,doi,display_name,publication_year,cited_by_count,referenced_works,"
    "authorships,abstract_inverted_index,primary_location,open_access,"
    "updated_date,biblio,type,primary_topic,keywords,concepts"
)
RETRY_STATUS = {429, 502, 503, 504}
RETRY_WAITS = (0.8, 2.0, 4.0)


def bare(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text.rstrip("/").split("/")[-1]


def bib_coupling(ra: Optional[Set[str]], rb: Optional[Set[str]]) -> float:
    if not ra or not rb:
        return 0.0
    shared = len(ra & rb)
    if not shared:
        return 0.0
    return shared / math.sqrt(len(ra) * len(rb))


def co_citation(ca: Optional[Set[str]], cb: Optional[Set[str]]) -> float:
    if not ca or not cb:
        return 0.0
    shared = len(ca & cb)
    if not shared:
        return 0.0
    return shared / math.sqrt(len(ca) * len(cb))


def edge_direction(a: str, b: str, refs_of: Dict[str, Set[str]]) -> Optional[str]:
    a_refs = refs_of.get(a) or set()
    b_refs = refs_of.get(b) or set()
    a_cites_b = b in a_refs
    b_cites_a = a in b_refs
    if a_cites_b and not b_cites_a:
        return "st"
    if b_cites_a and not a_cites_b:
        return "ts"
    return None


def sim_scorer(pool: Sequence[Dict[str, Any]]):
    rmap: Dict[str, Set[str]] = {w["id"]: set(w.get("referenced_works") or []) for w in pool}
    cmap: Dict[str, Set[str]] = {}
    for work in pool:
        wid = work["id"]
        for ref in rmap.get(wid) or ():
            cmap.setdefault(ref, set()).add(wid)

    def sim(a: str, b: str) -> float:
        return bib_coupling(rmap.get(a), rmap.get(b)) + co_citation(cmap.get(a), cmap.get(b))

    sim.rmap = rmap  # type: ignore[attr-defined]
    sim.cmap = cmap  # type: ignore[attr-defined]
    return sim


def compute_graph(seed_id: str, pool: Sequence[Dict[str, Any]], cap: int = GRAPH_CAP) -> Dict[str, Any]:
    by_id = {w["id"]: w for w in pool if w.get("id")}
    if seed_id not in by_id:
        return {"nodes": [], "edges": []}
    sim = sim_scorer(pool)
    rmap = sim.rmap  # type: ignore[attr-defined]
    others = [w for w in pool if w.get("id") and w["id"] != seed_id]
    scored = sorted(((w["id"], sim(seed_id, w["id"])) for w in others), key=lambda x: x[1], reverse=True)
    node_ids = [seed_id] + [wid for wid, _ in scored[: max(0, cap - 1)] if wid in by_id]

    cache: Dict[str, float] = {}

    def pair_sim(a: str, b: str) -> float:
        key = a + "|" + b if a < b else b + "|" + a
        if key not in cache:
            cache[key] = sim(a, b)
        return cache[key]

    edge_set: Set[str] = set()
    edges: List[Dict[str, Any]] = []
    for a in node_ids:
        ranked = sorted(
            ((b, pair_sim(a, b)) for b in node_ids if b != a),
            key=lambda x: x[1],
            reverse=True,
        )
        for b, score in [item for item in ranked if item[1] > 0][:3]:
            key = a + "|" + b if a < b else b + "|" + a
            if key in edge_set:
                continue
            edge_set.add(key)
            edges.append({"source": a, "target": b, "sim": score, "dir": edge_direction(a, b, rmap)})
    return {"nodes": [dict(by_id[i]) for i in node_ids], "edges": edges}


def citation_edges(nodes: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
    ids = {n["id"] for n in nodes if n.get("id")}
    out: List[Dict[str, str]] = []
    for node in nodes:
        nid = node.get("id")
        if not nid:
            continue
        for ref in node.get("referenced_works") or []:
            if ref in ids and ref != nid:
                out.append({"from": nid, "to": ref})
    return out


def edge_evidence(a: Dict[str, Any], b: Dict[str, Any], pool: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    a_refs = set(a.get("referenced_works") or [])
    shared_ref_ids = [rid for rid in (b.get("referenced_works") or []) if rid in a_refs]
    both_cite = [
        w
        for w in pool
        if w.get("id") not in {a.get("id"), b.get("id")}
        and a.get("id") in (w.get("referenced_works") or [])
        and b.get("id") in (w.get("referenced_works") or [])
    ]
    title_of = {w["id"]: w.get("display_name") or w.get("title") or "" for w in pool if w.get("id")}
    return {
        "co_cite": {
            "count": len(both_cite),
            "titles": [w.get("display_name") or w.get("title") or "" for w in both_cite[:6] if w.get("display_name") or w.get("title")],
        },
        "shared_refs": {
            "count": len(shared_ref_ids),
            "titles": [title_of[rid] for rid in shared_ref_ids if title_of.get(rid)][:6],
        },
    }


def search_words(query: str) -> List[str]:
    return [w for w in re.sub(r"[^a-z0-9 ]", " ", (query or "").lower()).split() if w]


def title_coverage(q_words: Sequence[str], title: str) -> float:
    if not q_words:
        return 0.0
    in_title = set(search_words(title))
    return sum(1 for w in q_words if w in in_title) / len(q_words)


def parse_doi(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    text = re.sub(
        r"^(?:doi\s*:?\s+|(?:https?://)?(?:www\.)?(?:dx\.)?doi\.org/)",
        "",
        text,
        flags=re.I,
    ).strip()
    # Also accept doi:10.… with no space after the colon.
    text = re.sub(r"^doi:\s*", "", text, flags=re.I).strip()
    match = re.match(r"(10\.\d{4,9}/\S+)", text, flags=re.I)
    if not match:
        return ""
    # A title that merely mentions a DOI does not start with the identifier.
    candidate = match.group(1).rstrip(").;")
    if candidate.endswith(","):
        candidate = candidate[:-1]
    return candidate


def _doi_lookup_missing(exc: BaseException) -> bool:
    message = str(exc)
    return any(code in message for code in ("HTTP 400", "HTTP 403", "HTTP 404", "HTTP 410"))


async def lookup_work_by_doi(client: httpx.AsyncClient, doi: str) -> Optional[Dict[str, Any]]:
    encoded = quote(doi, safe="/")
    try:
        data = await _fetch_json(client, f"{API}/works/https://doi.org/{encoded}", {"select": SELECT_SEED})
        work = normalize_work(data)
        if work.get("id"):
            return work
    except Exception as exc:
        if not _doi_lookup_missing(exc):
            raise
    # Singleton DOI paths can reject a comma; the quoted filter form accepts it.
    quoted = doi.replace('"', "")
    try:
        data = await _fetch_json(
            client,
            f"{API}/works",
            {"filter": f'doi:"{quoted}"', "per-page": 1, "select": SELECT_SEED},
        )
    except Exception as exc:
        if _doi_lookup_missing(exc):
            return None
        raise
    results = data.get("results") or []
    if not results:
        return None
    return normalize_work(results[0])


def parse_arxiv_id(query: str) -> Optional[str]:
    text = (query or "").strip()
    match = re.search(
        r"(?:arxiv[:\s]*|arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5})(v\d+)?$",
        text,
        flags=re.I,
    ) or re.search(
        r"(?:arxiv[:\s]*|arxiv\.org/(?:abs|pdf)/)?([a-z-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?$",
        text,
        flags=re.I,
    )
    if not match:
        return None
    if (
        re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", text, flags=re.I)
        or re.fullmatch(r"[a-z-]+(\.[A-Za-z]{2})?/\d{7}(v\d+)?", text, flags=re.I)
        or re.search(r"arxiv", text, flags=re.I)
    ):
        return match.group(1)
    return None


def normalize_work(work: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(work)
    out["id"] = bare(work.get("id"))
    out["referenced_works"] = [bare(x) for x in (work.get("referenced_works") or []) if bare(x)]
    return out


def _authors(work: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    for item in work.get("authorships") or []:
        name = ((item.get("author") or {}).get("display_name") or "").strip()
        if name:
            names.append(name)
    return names


def _named_items(values: Any, limit: int = 8) -> List[str]:
    names: List[str] = []
    seen: Set[str] = set()
    for item in values or []:
        if isinstance(item, dict):
            name = str(item.get("display_name") or item.get("keyword") or "").strip()
        else:
            name = str(item or "").strip()
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            names.append(name)
        if len(names) >= limit:
            break
    return names


def serialize_node(work: Dict[str, Any], *, seed_id: str, score: float = 0.0) -> Dict[str, Any]:
    loc = work.get("primary_location") or {}
    src = loc.get("source") or {}
    doi = re.sub(r"^https?://doi\.org/", "", str(work.get("doi") or ""), flags=re.I)
    topic = work.get("primary_topic") if isinstance(work.get("primary_topic"), dict) else {}
    return {
        "id": work.get("id") or "",
        "title": work.get("display_name") or work.get("title") or "",
        "year": work.get("publication_year"),
        "citations": int(work.get("cited_by_count") or 0),
        "authors": _authors(work),
        "doi": doi,
        "url": work.get("doi") or (f"https://openalex.org/{work.get('id')}" if work.get("id") else ""),
        "venue": src.get("display_name") or "",
        "oa_pdf_url": (work.get("open_access") or {}).get("oa_url") or loc.get("pdf_url") or "",
        "abstract": _reconstruct_openalex_abstract(work.get("abstract_inverted_index")),
        "referenced_works": list(work.get("referenced_works") or []),
        "keywords": _named_items(work.get("keywords")),
        "concepts": _named_items(work.get("concepts")),
        "primary_topic": (topic or {}).get("display_name") or "",
        "is_oa": bool((work.get("open_access") or {}).get("is_oa")),
        "field": ((topic or {}).get("field") or {}).get("display_name")
        if isinstance((topic or {}).get("field"), dict)
        else str((topic or {}).get("field") or ""),
        "is_seed": work.get("id") == seed_id,
        "score": round(float(score), 6),
        "openalex_id": work.get("id") or "",
    }


async def _fetch_json(client: httpx.AsyncClient, url: str, params: Optional[Dict[str, Any]] = None) -> Any:
    last_status = 0
    for attempt in range(len(RETRY_WAITS) + 1):
        response = await client.get(url, params=params, headers=HEADERS)
        last_status = response.status_code
        if response.status_code == 200:
            return response.json()
        if attempt >= len(RETRY_WAITS) or response.status_code not in RETRY_STATUS:
            break
        await _sleep(RETRY_WAITS[attempt])
    raise RuntimeError(f"OpenAlex HTTP {last_status}")


async def _sleep(seconds: float) -> None:
    import asyncio

    await asyncio.sleep(seconds)


async def fetch_seed(client: httpx.AsyncClient, work_id: str) -> Dict[str, Any]:
    data = await _fetch_json(client, f"{API}/works/{bare(work_id)}", {"select": SELECT_SEED})
    return normalize_work(data)


async def fetch_citers(client: httpx.AsyncClient, work_id: str) -> List[Dict[str, Any]]:
    data = await _fetch_json(
        client,
        f"{API}/works",
        {
            "filter": f"cites:{bare(work_id)}",
            "per-page": 100,
            "sort": "cited_by_count:desc",
            "select": SELECT_WORK,
        },
    )
    return [normalize_work(w) for w in (data.get("results") or [])]


def _chunks(items: Sequence[str], size: int) -> List[List[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


async def fetch_works_by_ids(client: httpx.AsyncClient, ids: Sequence[str]) -> List[Dict[str, Any]]:
    clean = [bare(x) for x in ids if bare(x)]
    if not clean:
        return []
    data = await _fetch_json(
        client,
        f"{API}/works",
        {"filter": "openalex_id:" + "|".join(clean), "per-page": 100, "select": SELECT_WORK},
    )
    return [normalize_work(w) for w in (data.get("results") or [])]


async def fetch_refs(client: httpx.AsyncClient, ref_ids: Sequence[str]) -> List[Dict[str, Any]]:
    chunks = _chunks([bare(x) for x in ref_ids if bare(x)], 50)[:2]
    if not chunks:
        return []
    import asyncio

    results = await asyncio.gather(*[fetch_works_by_ids(client, chunk) for chunk in chunks])
    out: List[Dict[str, Any]] = []
    for group in results:
        out.extend(group)
    return out


async def resolve_seed_id(
    client: httpx.AsyncClient,
    *,
    query: str = "",
    doi: str = "",
    title: str = "",
    openalex_id: str = "",
) -> Tuple[str, List[Dict[str, Any]]]:
    q = (query or "").strip()
    oid = bare(openalex_id)
    clean_title = (title or "").strip()
    matches: List[Dict[str, Any]] = []

    if oid and re.fullmatch(r"W\d+", oid, flags=re.I):
        return "W" + oid[1:], matches
    if q and re.fullmatch(r"W\d+", q, flags=re.I):
        return "W" + q[1:], matches

    doi_candidate = parse_doi(doi) or parse_doi(q)
    if doi_candidate:
        try:
            work = await lookup_work_by_doi(client, doi_candidate)
            if work and work.get("id"):
                return work["id"], [work]
        except Exception as exc:
            # Only a missing or rejected DOI should fall through. Timeouts, 429s,
            # and 5xx must not resolve a different paper from the title.
            if not _doi_lookup_missing(exc):
                raise


    arxiv = parse_arxiv_id(q) or parse_arxiv_id(clean_title)
    if arxiv:
        data = await _fetch_json(
            client,
            f"{API}/works",
            {
                "filter": "locations.landing_page_url:" + f"http://arxiv.org/abs/{arxiv}",
                "per-page": 2,
                "select": SELECT_WORK,
            },
        )
        results = [normalize_work(w) for w in (data.get("results") or [])]
        if results:
            return results[0]["id"], results

    def _same_doi(text: str) -> bool:
        found = parse_doi(text)
        return bool(found and doi_candidate and found.lower() == doi_candidate.lower())

    search_q = ""
    if clean_title and not _same_doi(clean_title):
        search_q = clean_title
    elif q and not _same_doi(q):
        search_q = q
    else:
        search_q = clean_title or q
    if not search_q:
        raise ValueError("請提供 DOI、OpenAlex ID 或論文標題")
    data = await _fetch_json(
        client,
        f"{API}/works",
        {
            "filter": "title_and_abstract.search:" + search_q,
            "per-page": 25,
            "select": "id,display_name,publication_year,cited_by_count,authorships,doi",
        },
    )
    q_words = search_words(search_q)
    ranked = []
    for index, work in enumerate(data.get("results") or []):
        ranked.append((title_coverage(q_words, work.get("display_name") or ""), index, normalize_work(work)))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    matches = [item[2] for item in ranked[:8]]
    if not matches:
        raise LookupError("OpenAlex 查無此文獻")
    return matches[0]["id"], matches


def _dedupe_pool(works: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[str] = set()
    pool: List[Dict[str, Any]] = []
    for work in works:
        wid = work.get("id")
        if not wid or wid in seen:
            continue
        seen.add(wid)
        pool.append(work)
    return pool


async def build_similarity_graph(
    *,
    query: str = "",
    doi: str = "",
    title: str = "",
    openalex_id: str = "",
    cap: int = GRAPH_CAP,
) -> Dict[str, Any]:
    cap = max(2, min(int(cap or GRAPH_CAP), GRAPH_CAP))
    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
        try:
            seed_id, matches = await resolve_seed_id(
                client, query=query, doi=doi, title=title, openalex_id=openalex_id
            )
            seed = await fetch_seed(client, seed_id)
        except LookupError as exc:
            return {"ok": False, "error": str(exc), "nodes": [], "edges": []}
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "nodes": [], "edges": []}
        except Exception as exc:
            return {"ok": False, "error": f"無法解析種子文獻：{exc}", "nodes": [], "edges": []}

        import asyncio

        try:
            citers, refs = await asyncio.gather(
                fetch_citers(client, seed["id"]),
                fetch_refs(client, seed.get("referenced_works") or []),
            )
        except Exception as exc:
            return {
                "ok": False,
                "error": f"無法取得 OpenAlex 引用網絡：{exc}",
                "seed": serialize_node(seed, seed_id=seed["id"], score=1.0),
                "nodes": [],
                "edges": [],
            }

    pool = _dedupe_pool([seed, *refs, *citers])
    graph = compute_graph(seed["id"], pool, cap=cap)
    sim = sim_scorer(pool)
    serialized_nodes = [
        serialize_node(node, seed_id=seed["id"], score=1.0 if node["id"] == seed["id"] else sim(seed["id"], node["id"]))
        for node in graph["nodes"]
    ]
    by_id = {n["id"]: n for n in graph["nodes"]}
    serialized_edges = []
    for edge in graph["edges"]:
        a = by_id.get(edge["source"])
        b = by_id.get(edge["target"])
        evidence = edge_evidence(a, b, pool) if a and b else {"co_cite": {"count": 0, "titles": []}, "shared_refs": {"count": 0, "titles": []}}
        serialized_edges.append(
            {
                "source": edge["source"],
                "target": edge["target"],
                "sim": round(float(edge["sim"]), 6),
                "dir": edge["dir"],
                "evidence": evidence,
            }
        )

    return {
        "ok": True,
        "method": "graphpapers_bibliographic_coupling_and_co_citation",
        "source": "openalex",
        "attribution": {
            "name": "GraphPapers",
            "url": "https://github.com/OddThumb/GraphPapers",
            "license": "MIT",
            "copyright": "Copyright (c) 2026 Sangin Kim, Sehwan Cheon",
            "measures": ["bibliographic_coupling", "co_citation"],
        },
        "seed": serialize_node(seed, seed_id=seed["id"], score=1.0),
        "matches": [
            {
                "id": m.get("id"),
                "title": m.get("display_name") or "",
                "year": m.get("publication_year"),
                "citations": int(m.get("cited_by_count") or 0),
            }
            for m in matches
        ],
        "nodes": serialized_nodes,
        "edges": serialized_edges,
        "citation_edges": citation_edges(graph["nodes"]),
        "pool": {
            "size": len(pool),
            "refs_fetched": len(refs),
            "citers_fetched": len(citers),
            "seed_reference_count": len(seed.get("referenced_works") or []),
            "seed_cited_by_count": int(seed.get("cited_by_count") or 0),
        },
        "graph_cap": cap,
    }
