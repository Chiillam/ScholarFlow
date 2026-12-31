"""Tests for citation enrichment and extra similarity-graph relations."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.graph_relations import (
    build_graph_relations,
    complete_citations_offline,
    infer_relations_offline,
    merge_citations,
    merge_relations,
)
from backend.similarity_graph import serialize_node


def _node(nid: str, title: str, **kwargs):
    data = {
        "id": nid,
        "title": title,
        "year": kwargs.get("year", 2020),
        "authors": kwargs.get("authors", ["Ada Lovelace"]),
        "abstract": kwargs.get("abstract", ""),
        "keywords": kwargs.get("keywords", []),
        "concepts": kwargs.get("concepts", []),
        "referenced_works": kwargs.get("referenced_works", []),
    }
    return data


def test_offline_citations_keep_openalex_edges_and_infer_title_mentions():
    seed = _node("W1", "Attention Is All You Need", year=2017, abstract="We propose the Transformer.")
    later = _node(
        "W2",
        "BERT Pretraining of Deep Bidirectional Transformers",
        year=2018,
        abstract="Our model is inspired by Attention Is All You Need and later encoder work.",
        referenced_works=["W1"],
    )
    cites = complete_citations_offline([seed, later], [])
    pairs = {(e["from"], e["to"], e["origin"]) for e in cites}
    assert ("W2", "W1", "openalex") in pairs
    # referenced_works already supplied the OpenAlex edge; title mention should not duplicate it.
    assert sum(1 for e in cites if e["from"] == "W2" and e["to"] == "W1") == 1


def test_offline_relations_mark_shared_topic_and_same_authors():
    a = _node("W1", "Graph neural networks for molecules", keywords=["graph neural network", "molecules"], authors=["Ann Lee"])
    b = _node("W2", "Message passing graph neural network", keywords=["graph neural network", "message passing"], authors=["Ann Lee", "Bo Chen"])
    c = _node("W3", "Unrelated survey of medieval poetry", keywords=["poetry"], authors=["Cara Wu"])
    rels = infer_relations_offline(
        [a, b, c],
        [{"source": "W1", "target": "W2", "sim": 0.4}, {"source": "W1", "target": "W3", "sim": 0.2}],
        [],
    )
    kinds = {(e["source"], e["target"], e["kind"]) for e in rels} | {(e["target"], e["source"], e["kind"]) for e in rels}
    assert any(kind == "same_authors" for _, _, kind in kinds)
    assert all(e["kind"] != "citation" for e in rels)


def test_build_graph_relations_offline_when_ai_mode_local(monkeypatch):
    monkeypatch.setattr("backend.graph_relations._llm_headers_and_endpoint", lambda: ("local", "", {}, "llama3.1"))
    nodes = [
        _node("W1", "Seed paper on transformers", year=2017, keywords=["transformer"], referenced_works=["W2"]),
        _node("W2", "Earlier sequence model", year=2014, keywords=["sequence model"]),
    ]
    result = asyncio.run(
        build_graph_relations(
            nodes=nodes,
            edges=[{"source": "W1", "target": "W2", "sim": 0.3}],
            citation_edges=[{"from": "W1", "to": "W2"}],
        )
    )
    assert result["ok"] is True
    assert result["engine"] == "offline_heuristic"
    assert any(e["from"] == "W1" and e["to"] == "W2" for e in result["citation_edges"])
    assert result["relation_edges"]


def test_llm_relations_merge_and_fallback(monkeypatch):
    monkeypatch.setattr(
        "backend.graph_relations._llm_headers_and_endpoint",
        lambda: ("api", "http://llm.test/v1/chat/completions", {"Content-Type": "application/json"}, "test-model"),
    )

    async def fake_llm(_nodes, _cites):
        return {
            "citations": [{"from": "W2", "to": "W1", "reason": "BERT cites Transformer"}],
            "relations": [
                {
                    "source": "W1",
                    "target": "W2",
                    "kind": "extends",
                    "reason": "BERT extends the Transformer encoder",
                    "confidence": 0.86,
                }
            ],
        }

    monkeypatch.setattr("backend.graph_relations._call_llm", fake_llm)
    nodes = [
        _node("W1", "Attention Is All You Need", year=2017, keywords=["transformer"]),
        _node("W2", "BERT", year=2018, keywords=["transformer", "pretraining"]),
    ]
    result = asyncio.run(build_graph_relations(nodes=nodes, edges=[{"source": "W1", "target": "W2", "sim": 0.5}], citation_edges=[]))
    assert result["engine"] == "backend_llm"
    assert any(e["from"] == "W2" and e["to"] == "W1" and e["origin"] == "ai" for e in result["citation_edges"])
    assert any(e["kind"] == "extends" and e["origin"] == "ai" for e in result["relation_edges"])


def test_llm_failure_falls_back_to_offline(monkeypatch):
    monkeypatch.setattr(
        "backend.graph_relations._llm_headers_and_endpoint",
        lambda: ("api", "http://llm.test/v1/chat/completions", {"Content-Type": "application/json"}, "test-model"),
    )

    async def boom(_nodes, _cites):
        raise RuntimeError("HTTP 503")

    monkeypatch.setattr("backend.graph_relations._call_llm", boom)
    nodes = [
        _node("W1", "Seed", keywords=["alpha"], referenced_works=["W2"]),
        _node("W2", "Other", keywords=["alpha", "beta"]),
    ]
    result = asyncio.run(build_graph_relations(nodes=nodes, edges=[{"source": "W1", "target": "W2", "sim": 0.2}]))
    assert result["ok"] is True
    assert result["engine"] == "offline_fallback"
    assert "LLM" in result["fallback_note"]
    assert result["citation_edges"]


def test_merge_relations_keeps_distinct_kinds_for_the_same_pair():
    merged = merge_relations(
        [{"source": "W1", "target": "W2", "kind": "same_authors", "origin": "offline", "confidence": 0.7, "reason": "shared author"}],
        [{"source": "W2", "target": "W1", "kind": "extends", "origin": "ai", "confidence": 0.86, "reason": "extends"}],
    )
    kinds = {(e["kind"], e["origin"]) for e in merged}
    assert ("same_authors", "offline") in kinds
    assert ("extends", "ai") in kinds
    same_kind = merge_relations(
        [{"source": "W1", "target": "W2", "kind": "extends", "origin": "offline", "confidence": 0.5}],
        [{"source": "W1", "target": "W2", "kind": "extends", "origin": "ai", "confidence": 0.9, "reason": "model"}],
    )
    assert len(same_kind) == 1
    assert same_kind[0]["origin"] == "ai"


def test_merge_citations_dedupes_openalex_and_ai():
    merged = merge_citations(
        [{"from": "W1", "to": "W2", "origin": "openalex"}],
        [{"from": "W1", "to": "W2", "origin": "ai", "reason": "model"}],
    )
    assert len(merged) == 1
    assert merged[0]["origin"] == "openalex"


def test_serialize_node_includes_keywords_for_relation_layer():
    node = serialize_node(
        {
            "id": "W9",
            "display_name": "Paper",
            "keywords": [{"display_name": "Transformer"}],
            "concepts": [{"display_name": "Natural language processing"}],
            "primary_topic": {"display_name": "Machine translation"},
            "referenced_works": [],
        },
        seed_id="W9",
        score=1.0,
    )
    assert node["keywords"] == ["Transformer"]
    assert node["concepts"] == ["Natural language processing"]
    assert node["primary_topic"] == "Machine translation"
