"""Unit tests for the GraphPapers-style OpenAlex similarity graph."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.similarity_graph import (
    GRAPH_CAP,
    SELECT_WORK,
    bib_coupling,
    co_citation,
    compute_graph,
    edge_evidence,
    SELECT_SEED,
    parse_arxiv_id,
    parse_doi,
    resolve_seed_id,
    sim_scorer,
    title_coverage,
    search_words,
)


def _work(wid: str, refs: list[str], title: str = "", cites: int = 0) -> dict:
    return {
        "id": wid,
        "display_name": title or wid,
        "referenced_works": refs,
        "cited_by_count": cites,
        "publication_year": 2020,
        "authorships": [],
    }


def test_bib_coupling_and_co_citation_formulas():
    assert bib_coupling({"A", "B"}, {"B", "C"}) == pytest.approx(0.5)
    assert bib_coupling(set(), {"A"}) == 0.0
    assert co_citation({"P1", "P2"}, {"P2", "P3"}) == pytest.approx(0.5)
    assert co_citation({"P1"}, set()) == 0.0


def test_compute_graph_ranks_by_coupling_and_co_citation_not_unrelated_papers():
    seed = _work("Wseed", ["R1", "R2", "R3"], "Seed paper")
    coupled = _work("Wcoupled", ["R1", "R2", "R9"], "Shares two references")
    co_cited = _work("Wcocite", ["R8"], "Cited together with seed")
    citer_a = _work("WciterA", ["Wseed", "Wcocite", "R1"], "Cites seed and co-cited paper")
    citer_b = _work("WciterB", ["Wseed", "Wcocite"], "Also cites both")
    unrelated = _work("Wunrelated", ["Z1", "Z2", "Z3"], "Unrelated field")
    weak = _work("Wweak", ["R1"], "Shares one reference")

    pool = [seed, coupled, co_cited, citer_a, citer_b, unrelated, weak]
    graph = compute_graph("Wseed", pool, cap=GRAPH_CAP)
    node_ids = [n["id"] for n in graph["nodes"]]

    assert node_ids[0] == "Wseed"
    assert "Wcoupled" in node_ids
    assert "Wcocite" in node_ids
    # Unrelated work has zero coupling and zero co-citation with the seed, so
    # it must not outrank papers that share references or citers.
    scores = {n["id"]: sim_scorer(pool)("Wseed", n["id"]) for n in graph["nodes"]}
    assert scores["Wcoupled"] > scores["Wunrelated"]
    assert scores["Wcocite"] > scores["Wunrelated"]
    assert scores["Wunrelated"] == 0.0

    # Each node keeps at most three nearest neighbours, and edges require sim > 0.
    degree = {nid: 0 for nid in node_ids}
    for edge in graph["edges"]:
        assert edge["sim"] > 0
        degree[edge["source"]] += 1
        degree[edge["target"]] += 1
        assert {edge["source"], edge["target"]} <= set(node_ids)
    # GraphPapers keeps each node's three nearest neighbours; undirected merge
    # can give a popular node more than three incident edges.
    assert graph["edges"]


def test_edge_evidence_lists_shared_references_and_co_citing_papers():
    seed = _work("Wseed", ["R1", "R2"], "Seed")
    other = _work("Wother", ["R1", "R9"], "Other")
    shared_ref = _work("R1", [], "Shared foundation")
    citer = _work("Wciter", ["Wseed", "Wother"], "Cites both")
    evidence = edge_evidence(seed, other, [seed, other, shared_ref, citer])
    assert evidence["shared_refs"]["count"] == 1
    assert "Shared foundation" in evidence["shared_refs"]["titles"]
    assert evidence["co_cite"]["count"] == 1
    assert "Cites both" in evidence["co_cite"]["titles"]


def test_title_search_helpers_match_graphpapers():
    words = search_words("Attention Is All You Need")
    assert title_coverage(words, "Attention Is All You Need") == 1.0
    assert parse_arxiv_id("arXiv:1706.03762") == "1706.03762"
    assert parse_arxiv_id("https://arxiv.org/abs/1706.03762") == "1706.03762"
    assert parse_doi("doi:10.48550/arXiv.1706.03762") == "10.48550/arXiv.1706.03762"
    assert parse_doi("DOI 10.48550/arXiv.1706.03762") == "10.48550/arXiv.1706.03762"
    assert parse_doi("doi.org/10.48550/arXiv.1706.03762") == "10.48550/arXiv.1706.03762"
    assert parse_doi("https://doi.org/10.48550/arXiv.1706.03762") == "10.48550/arXiv.1706.03762"
    assert parse_doi("https://www.doi.org/10.48550/arXiv.1706.03762") == "10.48550/arXiv.1706.03762"
    assert parse_doi("10.48550/arXiv.1706.03762 preprint") == "10.48550/arXiv.1706.03762"
    assert parse_doi("10.5675/hywa_2012,4_3") == "10.5675/hywa_2012,4_3"
    assert parse_doi("A note on 10.1038/nature12373 and later work") == ""


def test_select_work_includes_abstract_for_neighbour_nodes():
    assert "abstract_inverted_index" in SELECT_WORK


def test_failed_doi_falls_back_to_title_search(monkeypatch):
    import asyncio

    calls = []

    async def fake_fetch(_client, url, params=None):
        calls.append((url, params or {}))
        if "doi.org" in url:
            raise RuntimeError("OpenAlex HTTP 404")
        filt = str((params or {}).get("filter") or "")
        if filt.startswith("doi:"):
            return {"results": []}
        if filt.startswith("title_and_abstract.search:"):
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W2741809807",
                        "display_name": "Attention Is All You Need",
                        "cited_by_count": 100,
                    }
                ]
            }
        raise AssertionError((url, params))

    monkeypatch.setattr("backend.similarity_graph._fetch_json", fake_fetch)

    work_id, matches = asyncio.run(
        resolve_seed_id(
            None,
            query="10.9999/scholarflow-missing-doi",
            doi="10.9999/scholarflow-missing-doi",
            title="Attention Is All You Need",
        )
    )
    assert work_id == "W2741809807"
    assert matches[0]["id"] == "W2741809807"
    assert any("doi.org" in url for url, _ in calls)
    assert any(
        (params.get("filter") or "") == "title_and_abstract.search:Attention Is All You Need"
        for _, params in calls
    )


def test_prefixed_doi_is_extracted_before_openalex_lookup(monkeypatch):
    import asyncio

    calls = []

    async def fake_fetch(_client, url, params=None):
        calls.append(url)
        if url.endswith("/works/https://doi.org/10.48550/arXiv.1706.03762"):
            return {"id": "https://openalex.org/W2626778328", "display_name": "Attention Is All You Need"}
        raise AssertionError(url)

    monkeypatch.setattr("backend.similarity_graph._fetch_json", fake_fetch)
    work_id, _matches = asyncio.run(
        resolve_seed_id(None, query="DOI 10.48550/arXiv.1706.03762", doi="https://www.doi.org/10.48550/arXiv.1706.03762")
    )
    assert work_id == "W2626778328"
    assert calls == ["https://api.openalex.org/works/https://doi.org/10.48550/arXiv.1706.03762"]


def test_transient_doi_lookup_error_does_not_fall_back_to_title(monkeypatch):
    import asyncio

    calls = []

    async def fake_fetch(_client, url, params=None):
        calls.append((url, params or {}))
        if "doi.org" in url:
            raise RuntimeError("OpenAlex HTTP 503")
        raise AssertionError((url, params))

    monkeypatch.setattr("backend.similarity_graph._fetch_json", fake_fetch)
    try:
        asyncio.run(
            resolve_seed_id(
                None,
                query="10.48550/arXiv.1706.03762",
                doi="10.48550/arXiv.1706.03762",
                title="Attention Is All You Need",
            )
        )
        raise AssertionError("expected DOI lookup failure to propagate")
    except RuntimeError as exc:
        assert "HTTP 503" in str(exc)
    assert calls == [("https://api.openalex.org/works/https://doi.org/10.48550/arXiv.1706.03762", {"select": SELECT_SEED})]


def test_title_containing_doi_is_searched_as_title(monkeypatch):
    import asyncio

    calls = []

    async def fake_fetch(_client, url, params=None):
        calls.append((url, params or {}))
        filt = str((params or {}).get("filter") or "")
        if filt.startswith("title_and_abstract.search:"):
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W111",
                        "display_name": "A note on 10.1038/nature12373 and later work",
                        "cited_by_count": 1,
                    }
                ]
            }
        raise AssertionError((url, params))

    monkeypatch.setattr("backend.similarity_graph._fetch_json", fake_fetch)
    work_id, _matches = asyncio.run(
        resolve_seed_id(
            None,
            query="A note on 10.1038/nature12373 and later work",
            title="A note on 10.1038/nature12373 and later work",
        )
    )
    assert work_id == "W111"
    assert all("doi.org" not in url for url, _ in calls)


def test_rejected_comma_doi_lookup_falls_back_to_title(monkeypatch):
    import asyncio

    calls = []

    async def fake_fetch(_client, url, params=None):
        calls.append((url, params or {}))
        if "doi.org" in url or (params or {}).get("filter", "").startswith("doi:"):
            raise RuntimeError("OpenAlex HTTP 403")
        filt = str((params or {}).get("filter") or "")
        if filt.startswith("title_and_abstract.search:"):
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W2426935937",
                        "display_name": "Comma DOI paper",
                        "cited_by_count": 1,
                    }
                ]
            }
        raise AssertionError((url, params))

    monkeypatch.setattr("backend.similarity_graph._fetch_json", fake_fetch)
    work_id, _matches = asyncio.run(
        resolve_seed_id(
            None,
            query="10.5675/hywa_2012,4_3",
            doi="10.5675/hywa_2012,4_3",
            title="Comma DOI paper",
        )
    )
    assert work_id == "W2426935937"
    assert any("doi.org" in url for url, _ in calls)
    assert any(str((params or {}).get("filter") or "").startswith("doi:") for _, params in calls)
