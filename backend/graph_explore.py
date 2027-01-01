"""GraphPapers exploration tools around the existing similarity graph.

Ports the useful GraphPapers behaviours that ScholarFlow did not yet have:

- Surprise me: a random OpenAlex article that has a bibliography
- Prior / derivative lists for the seed paper
- Quantum Jump across four routes that avoid a direct citation link
- Bridge: a citation chain between two papers

The similarity graph itself is unchanged. This module reuses its OpenAlex
helpers and bibliographic-coupling / co-citation scores.

MIT License — GraphPapers concepts and algorithms
Copyright (c) 2026 Sangin Kim, Sehwan Cheon
"""
from __future__ import annotations

import math
import random
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import httpx

from .similarity_graph import (
    API,
    SELECT_WORK,
    _chunks,
    _fetch_json,
    bare,
    bib_coupling,
    compute_graph,
    fetch_citers,
    fetch_refs,
    fetch_seed,
    fetch_works_by_ids,
    normalize_work,
    serialize_node,
    sim_scorer,
)

SURPRISE_FILTER = "referenced_works_count:>9,has_doi:true,type:article"
BRIDGE_MAX_DEPTH = 5
JUMP_ROUTES = ("cocite", "coupling", "ideas", "chain")
JUMP_FIELDS = ("any", "same", "cross")


def title_key(value: Any) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def field_of(work: Dict[str, Any]) -> Optional[str]:
    topic = work.get("primary_topic") if isinstance(work.get("primary_topic"), dict) else {}
    field = (topic or {}).get("field")
    if isinstance(field, dict):
        name = str(field.get("display_name") or "").strip()
        return name or None
    if isinstance(field, str) and field.strip():
        return field.strip()
    return None


def field_matches(seed: Dict[str, Any], work: Dict[str, Any], field: str) -> bool:
    if not field or field == "any":
        return True
    found = field_of(work)
    if found is None:
        return False
    seed_field = field_of(seed)
    if field == "same":
        return found == seed_field
    return found != seed_field


def dedupe_by_title(seed: Dict[str, Any], works: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = {title_key(seed.get("display_name") or seed.get("title"))}
    out: List[Dict[str, Any]] = []
    for work in works:
        key = title_key(work.get("display_name") or work.get("title"))
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(work)
    return out


def co_citation_counts(
    seed: Dict[str, Any],
    refs: Sequence[Dict[str, Any]],
    citers: Sequence[Dict[str, Any]],
) -> Dict[str, int]:
    exclude = {seed.get("id"), *(seed.get("referenced_works") or []), *[w.get("id") for w in citers]}
    source = citers if citers else refs
    counts: Dict[str, int] = {}
    for work in source:
        for ref_id in work.get("referenced_works") or []:
            if not ref_id or ref_id in exclude:
                continue
            counts[ref_id] = counts.get(ref_id, 0) + 1
    return counts


def shortlist_ids(counts: Dict[str, int], rng: Optional[Callable[[], float]] = None) -> List[str]:
    rng = rng or random.random
    band = sorted(((wid, n) for wid, n in counts.items() if n >= 2), key=lambda item: item[1], reverse=True)
    ranked = [wid for wid, _ in band[:45]]
    rest = [wid for wid, _ in band[45:]]
    for i in range(len(rest) - 1, 0, -1):
        j = int(rng() * (i + 1))
        rest[i], rest[j] = rest[j], rest[i]
    merged = list(ranked)
    seen = set(merged)
    for wid in rest[:45]:
        if wid not in seen:
            merged.append(wid)
            seen.add(wid)
    return merged


def coupling_counts_from_citers(
    seed: Dict[str, Any],
    rare_refs: Sequence[Dict[str, Any]],
    citers: Sequence[Dict[str, Any]],
    rare_citer_lists: Sequence[Sequence[Dict[str, Any]]],
) -> Tuple[Dict[str, int], List[Dict[str, Any]]]:
    exclude = {seed.get("id"), *(seed.get("referenced_works") or []), *[w.get("id") for w in citers]}
    rare_ids = [r.get("id") for r in rare_refs if r.get("id")]
    counts: Dict[str, int] = {}
    works: Dict[str, Dict[str, Any]] = {}
    for group in rare_citer_lists:
        for work in group:
            wid = work.get("id")
            if not wid or wid in exclude:
                continue
            works[wid] = work
            refs = set(work.get("referenced_works") or [])
            counts[wid] = sum(1 for rid in rare_ids if rid in refs)
    return counts, list(works.values())


def merge_idea_terms(seed: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw: List[Dict[str, Any]] = []
    for item in seed.get("keywords") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("display_name") or item.get("keyword") or "").strip()
        if name:
            raw.append({"id": item.get("id") or name, "display_name": name, "score": float(item.get("score") or 0), "kind": "keyword"})
    for item in seed.get("concepts") or []:
        if not isinstance(item, dict):
            continue
        level = item.get("level")
        if level is not None and not (2 <= int(level) <= 4):
            continue
        name = str(item.get("display_name") or "").strip()
        if name:
            raw.append({"id": item.get("id") or name, "display_name": name, "score": float(item.get("score") or 0), "kind": "concept"})
    by_name: Dict[str, Dict[str, Any]] = {}
    for term in raw:
        key = term["display_name"].lower()
        existing = by_name.get(key)
        if not existing or term["score"] > existing["score"]:
            by_name[key] = term
    return sorted(by_name.values(), key=lambda t: t["score"], reverse=True)[:10]


def bibliometric_ties(
    seed: Dict[str, Any],
    citers: Sequence[Dict[str, Any]],
    cocite_counts: Dict[str, int],
    coupling_counts: Dict[str, int],
) -> Set[str]:
    return {
        seed.get("id"),
        *(seed.get("referenced_works") or []),
        *[w.get("id") for w in citers],
        *cocite_counts.keys(),
        *coupling_counts.keys(),
    } - {None, ""}


def quantum_candidates(
    seed: Dict[str, Any],
    scorer_pool: Sequence[Dict[str, Any]],
    candidates: Sequence[Dict[str, Any]],
    *,
    route: str = "cocite",
    field: str = "any",
    co_counts: Optional[Dict[str, int]] = None,
    n_citers: int = 0,
) -> List[Dict[str, Any]]:
    co_counts = co_counts or {}
    sim = sim_scorer(scorer_pool)
    rmap = sim.rmap  # type: ignore[attr-defined]
    seed_refs = rmap.get(seed.get("id")) or set()

    def co_score(work: Dict[str, Any]) -> float:
        count = co_counts.get(work.get("id") or "", 0)
        if not count:
            return 0.0
        cites = max(1, int(work.get("cited_by_count") or 0))
        if route == "coupling":
            return count / math.sqrt(cites)
        if n_citers:
            return count / math.sqrt(n_citers * cites)
        return 0.0

    scored = []
    for work in candidates:
        if work.get("id") == seed.get("id"):
            continue
        if not field_matches(seed, work, field):
            continue
        score = co_score(work) + bib_coupling(seed_refs, rmap.get(work.get("id")))
        if score > 0:
            scored.append((score, work))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [work for _, work in scored[:12]]


def ideas_candidates(
    seed: Dict[str, Any],
    candidates: Sequence[Dict[str, Any]],
    exclude: Set[str],
    terms: Sequence[Dict[str, Any]],
    *,
    field: str = "any",
) -> List[Dict[str, Any]]:
    scored = []
    for work in candidates:
        wid = work.get("id")
        if wid == seed.get("id") or wid in exclude:
            continue
        if not field_matches(seed, work, field):
            continue
        ids = {
            *(k.get("id") for k in (work.get("keywords") or []) if isinstance(k, dict) and k.get("id")),
            *(c.get("id") for c in (work.get("concepts") or []) if isinstance(c, dict) and c.get("id")),
        }
        overlap = sum(float(term.get("score") or 0) for term in terms if term.get("id") in ids)
        score = overlap / math.sqrt(max(1, int(work.get("cited_by_count") or 0)))
        if score > 0:
            scored.append((score, work))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [work for _, work in scored[:12]]


def top_similar_nodes(
    seed: Dict[str, Any],
    pool: Sequence[Dict[str, Any]],
    nodes: Sequence[Dict[str, Any]],
    n: int = 5,
) -> List[Dict[str, Any]]:
    sim = sim_scorer(pool)
    ranked = []
    for work in nodes:
        if work.get("id") == seed.get("id"):
            continue
        ranked.append((sim(seed.get("id"), work.get("id")), work))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [work for _, work in ranked[:n]]


def combine_chain_counts(
    b_list: Sequence[Dict[str, Any]],
    counts_per_b: Sequence[Dict[str, int]],
    exclude: Set[str],
) -> Dict[str, Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}
    for b_work, counts in zip(b_list, counts_per_b):
        for wid, count in counts.items():
            if wid in exclude:
                continue
            cur = merged.get(wid) or {"total": 0, "via": None, "via_count": 0}
            cur["total"] += count
            if count > cur["via_count"]:
                cur["via_count"] = count
                cur["via"] = b_work
            merged[wid] = cur
    return merged


def chain_candidates(
    seed: Dict[str, Any],
    candidates: Sequence[Dict[str, Any]],
    merged: Dict[str, Dict[str, Any]],
    *,
    field: str = "any",
) -> List[Dict[str, Any]]:
    scored = []
    for work in candidates:
        if work.get("id") == seed.get("id"):
            continue
        if not field_matches(seed, work, field):
            continue
        info = merged.get(work.get("id") or "")
        score = (info["total"] / math.sqrt(max(1, int(work.get("cited_by_count") or 0)))) if info else 0.0
        if score > 0:
            via = info.get("via") if info else None
            scored.append(
                (
                    score,
                    dict(work, _chain_via={"id": via.get("id"), "title": via.get("display_name") or via.get("title") or "", "count": info.get("via_count")} if via else None),
                )
            )
    scored.sort(key=lambda item: item[0], reverse=True)
    return [work for _, work in scored[:12]]


def neighbours_of(work_id: str, pool: Sequence[Dict[str, Any]]) -> Set[str]:
    out: Set[str] = set()
    for work in pool:
        if work.get("id") == work_id:
            out.update(ref for ref in (work.get("referenced_works") or []) if ref)
        elif work_id in (work.get("referenced_works") or []):
            if work.get("id"):
                out.add(work["id"])
    return out


def _reconstruct_route(a_id: str, b_id: str, meet_id: str, visited_a: Dict[str, Optional[str]], visited_b: Dict[str, Optional[str]]) -> List[str]:
    left = [meet_id]
    cur = meet_id
    while cur != a_id:
        parent = visited_a.get(cur)
        if not parent:
            break
        cur = parent
        left.insert(0, cur)
    right: List[str] = []
    cur = meet_id
    while cur != b_id:
        parent = visited_b.get(cur)
        if not parent:
            break
        cur = parent
        right.append(cur)
    return left + right


def bridge_search(
    a_id: str,
    b_id: str,
    pool: Sequence[Dict[str, Any]],
    max_depth: int = BRIDGE_MAX_DEPTH,
    *,
    keep_going: bool = True,
    fetched_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    if a_id == b_id:
        return {"first_distance": 0, "candidates_by_distance": {0: [[a_id]]}}
    n_a = neighbours_of(a_id, pool)
    n_b = neighbours_of(b_id, pool)
    if b_id in n_a or a_id in n_b:
        return {"first_distance": 1, "candidates_by_distance": {1: [[a_id, b_id]]}}

    visited_a: Dict[str, Optional[str]] = {a_id: None}
    visited_b: Dict[str, Optional[str]] = {b_id: None}
    front_a = {nid: a_id for nid in n_a}
    front_b = {nid: b_id for nid in n_b}
    visited_a.update(front_a)
    visited_b.update(front_b)
    d_a = d_b = 1
    first_distance: Optional[int] = None
    candidates: Dict[int, List[List[str]]] = {}

    def meet_ids() -> List[str]:
        found = set()
        for nid in front_a:
            if nid in visited_b:
                found.add(nid)
        for nid in front_b:
            if nid in visited_a:
                found.add(nid)
        return list(found)

    def record() -> bool:
        meets = meet_ids()
        if not meets:
            return False
        candidates[d_a + d_b] = [_reconstruct_route(a_id, b_id, mid, visited_a, visited_b) for mid in meets]
        return True

    if record():
        first_distance = d_a + d_b

    while d_a + d_b < max_depth:
        if first_distance is not None and (not keep_going or d_a + d_b >= first_distance + 1):
            break
        side = "A" if len(front_a) <= len(front_b) else "B"
        frontier = front_a if side == "A" else front_b
        if fetched_ids is not None:
            missing = [nid for nid in frontier if nid not in fetched_ids]
            if missing:
                return {"first_distance": first_distance, "candidates_by_distance": candidates, "needs_fetch": missing}
        nxt: Dict[str, str] = {}
        visited = visited_a if side == "A" else visited_b
        for nid in frontier:
            for nb in neighbours_of(nid, pool):
                if nb not in visited and nb not in nxt:
                    nxt[nb] = nid
        if not nxt:
            break
        if side == "A":
            front_a = nxt
            visited_a.update(nxt)
            d_a += 1
        else:
            front_b = nxt
            visited_b.update(nxt)
            d_b += 1
        if record() and first_distance is None:
            first_distance = d_a + d_b
    return {"first_distance": first_distance, "candidates_by_distance": candidates}


def route_cost(route: Sequence[str], weight: Callable[[str, str], float]) -> float:
    return sum(weight(route[i], route[i + 1]) for i in range(len(route) - 1))


def pick_best_route(candidates_by_distance: Dict[int, List[List[str]]], weight: Callable[[str, str], float]) -> Dict[str, Any]:
    best_route = None
    best_cost = float("inf")
    best_distance = None
    for distance, routes in candidates_by_distance.items():
        for route in routes:
            cost = route_cost(route, weight)
            if cost < best_cost:
                best_cost = cost
                best_route = route
                best_distance = distance
    return {"route": best_route, "distance": best_distance, "cost": best_cost}


def choose_bridge_route(
    candidates_by_distance: Dict[int, List[List[str]]],
    pool: Sequence[Dict[str, Any]],
    mode: str,
) -> Dict[str, Any]:
    if not candidates_by_distance:
        return {"route": None, "distance": None, "shorter_rejected": None}
    shortest = min(candidates_by_distance)
    if mode != "strongest":
        routes = candidates_by_distance.get(shortest) or []
        return {"route": routes[0] if routes else None, "distance": shortest, "shorter_rejected": None}
    sim = sim_scorer(pool)

    def weight(a: str, b: str) -> float:
        return 1.0 / max(sim(a, b), 1e-3)

    best = pick_best_route(candidates_by_distance, weight)
    rejected = shortest if best["distance"] and best["distance"] > shortest else None
    return {"route": best["route"], "distance": best["distance"], "shorter_rejected": rejected}


def _list_item(work: Dict[str, Any]) -> Dict[str, Any]:
    node = serialize_node(work, seed_id="", score=0.0)
    node["is_oa"] = bool((work.get("open_access") or {}).get("is_oa"))
    node["field"] = field_of(work) or ""
    return node


async def _fetch_all_refs(client: httpx.AsyncClient, ref_ids: Sequence[str], cap: int = 200) -> Tuple[List[Dict[str, Any]], int]:
    clean = [bare(x) for x in ref_ids if bare(x)]
    missing = max(0, len(clean) - cap)
    works: List[Dict[str, Any]] = []
    for chunk in _chunks(clean[:cap], 50):
        works.extend(await fetch_works_by_ids(client, chunk))
    retrieved = {w.get("id") for w in works}
    unresolved = len([rid for rid in clean[:cap] if rid not in retrieved]) + missing
    return works, unresolved


async def surprise_paper() -> Dict[str, Any]:
    seed = random.randint(1, 10**9)
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        try:
            data = await _fetch_json(
                client,
                f"{API}/works",
                {"sample": 1, "seed": seed, "per-page": 1, "filter": SURPRISE_FILTER, "select": "id,display_name,doi"},
            )
        except Exception as exc:
            return {"ok": False, "error": f"無法抽取隨機文獻：{exc}"}
    results = data.get("results") or []
    if not results:
        return {"ok": False, "error": "OpenAlex 沒有回傳隨機文獻"}
    work = results[0]
    return {
        "ok": True,
        "id": bare(work.get("id")),
        "title": work.get("display_name") or "",
        "doi": str(work.get("doi") or "").replace("https://doi.org/", ""),
    }


async def seed_neighbours(openalex_id: str) -> Dict[str, Any]:
    oid = bare(openalex_id)
    if not oid:
        return {"ok": False, "error": "請提供 OpenAlex ID", "prior": [], "derivative": []}
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        try:
            seed = await fetch_seed(client, oid)
            refs, unresolved = await _fetch_all_refs(client, seed.get("referenced_works") or [])
            citers = await fetch_citers(client, seed["id"])
        except Exception as exc:
            return {"ok": False, "error": f"無法取得先前或後續文獻：{exc}", "prior": [], "derivative": []}
    prior = sorted((_list_item(w) for w in refs), key=lambda n: n.get("citations") or 0, reverse=True)
    derivative = sorted((_list_item(w) for w in citers), key=lambda n: n.get("citations") or 0, reverse=True)
    return {
        "ok": True,
        "seed": _list_item(seed),
        "prior": prior,
        "derivative": derivative,
        "prior_total": len(seed.get("referenced_works") or []),
        "prior_unresolved": unresolved,
        "derivative_total": int(seed.get("cited_by_count") or len(derivative)),
    }


async def idea_terms_for_seed(openalex_id: str) -> Dict[str, Any]:
    oid = bare(openalex_id)
    if not oid:
        return {"ok": False, "error": "請提供 OpenAlex ID", "terms": []}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        try:
            seed = await fetch_seed(client, oid)
        except Exception as exc:
            return {"ok": False, "error": f"無法讀取種子文獻主題：{exc}", "terms": []}
    return {"ok": True, "seed_id": seed.get("id"), "terms": merge_idea_terms(seed)}


async def _seed_context(client: httpx.AsyncClient, seed_id: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    seed = await fetch_seed(client, seed_id)
    refs = await fetch_refs(client, seed.get("referenced_works") or [])
    citers = await fetch_citers(client, seed["id"])
    pool: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for work in [seed, *refs, *citers]:
        wid = work.get("id")
        if wid and wid not in seen:
            seen.add(wid)
            pool.append(work)
    return seed, refs, citers, pool


async def _coupling_pool(
    client: httpx.AsyncClient,
    seed: Dict[str, Any],
    refs: Sequence[Dict[str, Any]],
    citers: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, int], List[Dict[str, Any]], List[Dict[str, Any]]]:
    rare = sorted(refs, key=lambda w: int(w.get("cited_by_count") or 0))[:6]
    citer_lists = []
    for ref in rare:
        citer_lists.append(await fetch_citers(client, ref["id"]))
    counts, works = coupling_counts_from_citers(seed, rare, citers, citer_lists)
    return counts, works, list(rare)


async def _fetch_ideas_works(client: httpx.AsyncClient, terms: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not terms:
        return []

    async def run_with(chosen: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        clauses = []
        for term in chosen:
            key = "concepts.id" if term.get("kind") == "concept" else "keywords.id"
            clauses.append(f"{key}:{term.get('id')}")
        data = await _fetch_json(
            client,
            f"{API}/works",
            {"filter": ",".join(clauses), "per-page": 100, "sort": "cited_by_count:desc", "select": SELECT_WORK},
        )
        return [normalize_work(w) for w in (data.get("results") or [])]

    chosen = list(terms)
    results = await run_with(chosen)
    if len(results) < 25 and len(chosen) > 1:
        chosen = chosen[:-1]
        results = await run_with(chosen)
    if len(results) < 10 and len(chosen) > 1:
        chosen = chosen[:-1]
        results = await run_with(chosen)
    return results


def _jump_evidence(
    route: str,
    seed: Dict[str, Any],
    chosen: Dict[str, Any],
    *,
    citers: Sequence[Dict[str, Any]],
    pool: Sequence[Dict[str, Any]],
    rare_refs: Sequence[Dict[str, Any]],
    terms: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    if route == "coupling":
        shared = [r for r in rare_refs if r.get("id") in (chosen.get("referenced_works") or [])]
        return {
            "route": route,
            "shared_refs": {
                "count": len(shared),
                "titles": [r.get("display_name") or r.get("title") or "" for r in shared[:6] if r.get("display_name") or r.get("title")],
            },
        }
    if route == "ideas":
        names = [t.get("display_name") for t in terms if t.get("display_name")]
        return {"route": route, "ideas": {"keywords": names}}
    if route == "chain":
        via = chosen.get("_chain_via")
        return {"route": route, "chain": via}
    co_citers = [c for c in citers if chosen.get("id") in (c.get("referenced_works") or [])]
    a_refs = set(seed.get("referenced_works") or [])
    shared_ids = [rid for rid in (chosen.get("referenced_works") or []) if rid in a_refs]
    title_of = {w.get("id"): w.get("display_name") or w.get("title") or "" for w in pool}
    return {
        "route": route,
        "co_cite": {
            "count": len(co_citers),
            "titles": [c.get("display_name") or "" for c in co_citers[:6] if c.get("display_name")],
        },
        "shared_refs": {
            "count": len(shared_ids),
            "titles": [title_of[rid] for rid in shared_ids if title_of.get(rid)][:6],
        },
    }


async def quantum_jump(
    *,
    seed_id: str,
    route: str = "cocite",
    field: str = "any",
    idea_term_ids: Optional[Sequence[str]] = None,
    tried_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    oid = bare(seed_id)
    route = route if route in JUMP_ROUTES else "cocite"
    field = field if field in JUMP_FIELDS else "any"
    tried = {bare(x) for x in (tried_ids or []) if bare(x)}
    if not oid:
        return {"ok": False, "error": "請提供種子文獻的 OpenAlex ID"}

    async with httpx.AsyncClient(timeout=40.0, follow_redirects=True) as client:
        try:
            seed, refs, citers, pool = await _seed_context(client, oid)
            rare_refs: List[Dict[str, Any]] = []
            terms: List[Dict[str, Any]] = []
            jump_works: List[Dict[str, Any]] = []
            counts: Dict[str, int] = {}
            n_citers = 0
            exclude: Set[str] = set()
            merged: Dict[str, Dict[str, Any]] = {}

            cocite_counts = co_citation_counts(seed, refs, citers)
            coupling_counts, coupling_works, rare_refs = await _coupling_pool(client, seed, refs, citers)

            if route == "coupling":
                counts = coupling_counts
                jump_works = coupling_works
            elif route == "ideas":
                exclude = bibliometric_ties(seed, citers, cocite_counts, coupling_counts)
                all_terms = merge_idea_terms(seed)
                wanted = {str(x) for x in (idea_term_ids or []) if x}
                terms = [t for t in all_terms if not wanted or str(t.get("id")) in wanted]
                if not terms:
                    terms = all_terms[:3]
                if not terms:
                    return {"ok": False, "error": "這篇種子文獻沒有可用的主題詞", "remaining": 0}
                jump_works = await _fetch_ideas_works(client, terms)
            elif route == "chain":
                exclude = bibliometric_ties(seed, citers, cocite_counts, coupling_counts)
                graph = compute_graph(seed["id"], pool)
                b_list = top_similar_nodes(seed, pool, graph["nodes"], 5)
                counts_per_b = []
                for b_work in b_list:
                    b_citers = await fetch_citers(client, b_work["id"])
                    counts_per_b.append(co_citation_counts(b_work, [], b_citers))
                merged = combine_chain_counts(b_list, counts_per_b, exclude)
                id_counts = {wid: int(info.get("total") or 0) for wid, info in merged.items()}
                jump_works = []
                for chunk in _chunks(shortlist_ids(id_counts), 50):
                    jump_works.extend(await fetch_works_by_ids(client, chunk))
            else:
                counts = cocite_counts
                n_citers = len(citers)
                jump_works = []
                for chunk in _chunks(shortlist_ids(counts), 50):
                    jump_works.extend(await fetch_works_by_ids(client, chunk))
        except Exception as exc:
            return {"ok": False, "error": f"跳躍搜尋失敗：{exc}"}

    jump_works = dedupe_by_title(seed, jump_works)
    scorer_pool = []
    seen: Set[str] = set()
    for work in [seed, *pool, *jump_works]:
        wid = work.get("id")
        if wid and wid not in seen:
            seen.add(wid)
            scorer_pool.append(work)

    if route == "ideas":
        ranked = ideas_candidates(seed, jump_works, exclude, terms, field=field)
    elif route == "chain":
        ranked = chain_candidates(seed, jump_works, merged, field=field)
    else:
        ranked = quantum_candidates(seed, scorer_pool, jump_works, route=route, field=field, co_counts=counts, n_citers=n_citers)

    remaining = [w for w in ranked if w.get("id") not in tried]
    if not remaining:
        return {
            "ok": False,
            "error": "這條路徑目前沒有新的候選文獻" if ranked else "找不到沒有直接引用關係的候選文獻",
            "remaining": 0,
            "exhausted": bool(ranked),
        }
    chosen = remaining[0]
    evidence = _jump_evidence(route, seed, chosen, citers=citers, pool=scorer_pool, rare_refs=rare_refs, terms=terms)
    return {
        "ok": True,
        "route": route,
        "field": field,
        "candidate": _list_item(chosen),
        "evidence": evidence,
        "remaining": max(0, len(remaining) - 1),
        "ranked": len(ranked),
        "terms": terms,
    }


async def fetch_citers_of_many(client: httpx.AsyncClient, ids: Sequence[str]) -> List[Dict[str, Any]]:
    clean = [bare(x) for x in ids if bare(x)]
    if not clean:
        return []
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for chunk in _chunks(clean, 50)[:2]:
        data = await _fetch_json(
            client,
            f"{API}/works",
            {"filter": "cites:" + "|".join(chunk), "per-page": 100, "select": SELECT_WORK},
        )
        for work in data.get("results") or []:
            norm = normalize_work(work)
            if norm.get("id") and norm["id"] not in seen:
                seen.add(norm["id"])
                out.append(norm)
    return out


async def find_bridge(*, a_id: str, b_id: str = "", b_query: str = "", mode: str = "fewest") -> Dict[str, Any]:
    mode = "strongest" if mode == "strongest" else "fewest"
    a_oid = bare(a_id)
    if not a_oid:
        return {"ok": False, "error": "請先建立種子文獻圖譜"}

    async with httpx.AsyncClient(timeout=55.0, follow_redirects=True) as client:
        try:
            if not bare(b_id) and b_query:
                from .similarity_graph import resolve_seed_id

                b_id, _ = await resolve_seed_id(client, query=b_query, title=b_query, doi=b_query)
            b_oid = bare(b_id)
            if not b_oid:
                return {"ok": False, "error": "請提供第二篇文獻"}
            a = await fetch_seed(client, a_oid)
            b = await fetch_seed(client, b_oid)
            if a["id"] == b["id"]:
                return {"ok": True, "same_paper": True, "a": _list_item(a), "b": _list_item(b), "route": [_list_item(a)], "distance": 0}

            by_id: Dict[str, Dict[str, Any]] = {}
            pool: List[Dict[str, Any]] = []
            fetched: Set[str] = set()

            def add_pool(works: Iterable[Dict[str, Any]]) -> None:
                for work in works:
                    wid = work.get("id")
                    if wid and wid not in by_id:
                        by_id[wid] = work
                        pool.append(work)

            add_pool([a, b])
            fetched.update({a["id"], b["id"]})
            citers_a, citers_b = await fetch_citers(client, a["id"]), await fetch_citers(client, b["id"])
            add_pool(citers_a)
            add_pool(citers_b)
            fetched.update(w["id"] for w in citers_a + citers_b if w.get("id"))
            refs_a = await fetch_refs(client, a.get("referenced_works") or [])
            refs_b = await fetch_refs(client, b.get("referenced_works") or [])
            add_pool(refs_a)
            add_pool(refs_b)

            best = None
            result: Dict[str, Any] = {"first_distance": None, "candidates_by_distance": {}}
            for _round in range(BRIDGE_MAX_DEPTH * 4):
                result = bridge_search(
                    a["id"],
                    b["id"],
                    pool,
                    BRIDGE_MAX_DEPTH,
                    keep_going=(mode == "strongest"),
                    fetched_ids=fetched,
                )
                if result.get("first_distance") is not None:
                    best = result
                missing = result.get("needs_fetch") or []
                if not missing:
                    best = result
                    break
                if best and len(missing) > 300:
                    break
                queried = []
                for chunk in _chunks(missing, 50)[:2]:
                    queried.extend(chunk)
                ref_works = await fetch_works_by_ids(client, queried)
                # Also pull references of the frontier works so neighbours_of can see what they cite.
                frontier_refs: List[str] = []
                for work in ref_works:
                    frontier_refs.extend(work.get("referenced_works") or [])
                extra_refs = await fetch_works_by_ids(client, [rid for rid in frontier_refs if rid not in by_id][:100])
                citer_works = await fetch_citers_of_many(client, queried)
                add_pool(ref_works)
                add_pool(extra_refs)
                add_pool(citer_works)
                fetched.update(queried)

            result = best or result
            if not result.get("first_distance"):
                return {
                    "ok": True,
                    "no_route": True,
                    "a": _list_item(a),
                    "b": _list_item(b),
                    "route": [],
                    "message": "在五步之內找不到引用鏈。這表示兩篇文獻目前沒有透過引用紀錄連起來。",
                }

            if mode == "strongest":
                route_ids = {nid for routes in (result.get("candidates_by_distance") or {}).values() for route in routes for nid in route}
                missing_nodes = [nid for nid in route_ids if nid not in by_id]
                if missing_nodes:
                    add_pool(await fetch_works_by_ids(client, missing_nodes[:100]))

            chosen = choose_bridge_route(result.get("candidates_by_distance") or {}, pool, mode)
            route_ids = chosen.get("route") or []
            missing_chosen = [nid for nid in route_ids if nid not in by_id]
            if missing_chosen:
                add_pool(await fetch_works_by_ids(client, missing_chosen))
            route_nodes = [_list_item(by_id[nid]) if nid in by_id else {"id": nid, "title": nid} for nid in route_ids]

            cluster_a = compute_graph(a["id"], [a, *refs_a, *citers_a], cap=16)
            cluster_b = compute_graph(b["id"], [b, *refs_b, *citers_b], cap=16)
            direct = result.get("first_distance") == 1
            return {
                "ok": True,
                "mode": mode,
                "direct": direct,
                "distance": chosen.get("distance"),
                "shorter_rejected": chosen.get("shorter_rejected"),
                "a": _list_item(a),
                "b": _list_item(b),
                "route": route_nodes,
                "cluster_a": {
                    "nodes": [_list_item(n) | {"is_seed": n.get("id") == a["id"]} for n in cluster_a["nodes"]],
                    "edges": cluster_a["edges"],
                },
                "cluster_b": {
                    "nodes": [_list_item(n) | {"is_seed": n.get("id") == b["id"]} for n in cluster_b["nodes"]],
                    "edges": cluster_b["edges"],
                },
                "message": "第二篇文獻已被第一篇直接引用或引用第一篇，沒有中間文獻。" if direct else "",
            }
        except Exception as exc:
            return {"ok": False, "error": f"橋接搜尋失敗：{exc}"}
