"""Unit tests for GraphPapers-style jump, bridge, and neighbour helpers."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.graph_explore import (
    bibliometric_ties,
    bridge_search,
    choose_bridge_route,
    co_citation_counts,
    coupling_counts_from_citers,
    field_matches,
    ideas_candidates,
    merge_idea_terms,
    neighbours_of,
    quantum_candidates,
    shortlist_ids,
)


def _work(wid: str, refs: list[str], title: str = "", cites: int = 0, field: str = "") -> dict:
    topic = {"display_name": field or "Topic", "field": {"display_name": field}} if field else {}
    return {
        "id": wid,
        "display_name": title or wid,
        "referenced_works": refs,
        "cited_by_count": cites,
        "publication_year": 2020,
        "authorships": [],
        "primary_topic": topic,
        "keywords": [],
        "concepts": [],
    }


def test_co_citation_counts_skip_direct_neighbourhood():
    seed = _work("Wseed", ["R1", "R2"], "Seed")
    refs = [_work("R1", ["X1"], "Ref 1")]
    citers = [
        _work("C1", ["Wseed", "Pjump", "Pfamous"], "Citer 1"),
        _work("C2", ["Wseed", "Pjump"], "Citer 2"),
        _work("C3", ["Wseed", "R1"], "Citer of a seed reference"),
    ]
    counts = co_citation_counts(seed, refs, citers)
    assert counts["Pjump"] == 2
    assert "Wseed" not in counts
    assert "R1" not in counts
    assert "C1" not in counts
    assert counts["Pfamous"] == 1


def test_shortlist_ids_keeps_count_two_and_mixes_long_tail():
    counts = {f"W{i}": 10 - (i % 3) for i in range(50)}
    counts["Wrare"] = 1
    picked = shortlist_ids(counts, rng=lambda: 0.0)
    assert "Wrare" not in picked
    assert len(picked) <= 90
    assert picked[0] in counts


def test_quantum_candidates_prefer_specific_links_over_famous_noise():
    seed = _work("Wseed", ["R1", "R2"], "Seed", cites=20, field="Computer science")
    specific = _work("Wspec", ["R1", "R2"], "Specific neighbour", cites=8, field="Computer science")
    famous = _work("Wfame", ["Z9"], "Famous unrelated", cites=9000, field="Medicine")
    pool = [seed, specific, famous]
    ranked = quantum_candidates(
        seed,
        pool,
        [specific, famous],
        route="cocite",
        co_counts={"Wspec": 4, "Wfame": 2},
        n_citers=10,
    )
    assert ranked[0]["id"] == "Wspec"


def test_field_filter_same_and_cross():
    seed = _work("Wseed", [], "Seed", field="Computer science")
    same = _work("Wsame", [], "Same field", field="Computer science")
    other = _work("Wother", [], "Other field", field="Medicine")
    assert field_matches(seed, same, "same")
    assert not field_matches(seed, other, "same")
    assert field_matches(seed, other, "cross")
    assert field_matches(seed, other, "any")


def test_ideas_candidates_exclude_bibliometric_ties():
    seed = {
        "id": "Wseed",
        "display_name": "Seed",
        "keywords": [{"id": "K1", "display_name": "attention", "score": 0.9}],
        "concepts": [],
        "cited_by_count": 10,
        "referenced_works": [],
        "primary_topic": {"field": {"display_name": "Computer science"}},
    }
    tied = {
        "id": "Wtied",
        "display_name": "Already tied",
        "keywords": [{"id": "K1", "display_name": "attention", "score": 0.9}],
        "concepts": [],
        "cited_by_count": 4,
        "primary_topic": {"field": {"display_name": "Computer science"}},
    }
    fresh = {
        "id": "Wfresh",
        "display_name": "Same idea elsewhere",
        "keywords": [{"id": "K1", "display_name": "attention", "score": 0.9}],
        "concepts": [],
        "cited_by_count": 4,
        "primary_topic": {"field": {"display_name": "Medicine"}},
    }
    terms = merge_idea_terms(seed)
    ranked = ideas_candidates(seed, [tied, fresh], {"Wtied"}, terms, field="any")
    assert [w["id"] for w in ranked] == ["Wfresh"]


def test_bibliometric_ties_include_refs_citers_and_jump_counts():
    seed = _work("Wseed", ["R1"], "Seed")
    ties = bibliometric_ties(seed, [_work("C1", ["Wseed"])], {"P1": 2}, {"P2": 1})
    assert {"Wseed", "R1", "C1", "P1", "P2"} <= ties


def test_bridge_search_finds_direct_and_two_step_routes():
    a = _work("A", ["M"], "Paper A")
    mid = _work("M", ["B"], "Middle")
    b = _work("B", [], "Paper B")
    pool = [a, mid, b]
    assert neighbours_of("A", pool) == {"M"}
    direct = bridge_search("A", "M", pool, 5, keep_going=False)
    assert direct["first_distance"] == 1
    two = bridge_search("A", "B", pool, 5, keep_going=False)
    assert two["first_distance"] == 2
    route = two["candidates_by_distance"][2][0]
    assert route[0] == "A" and route[-1] == "B"


def test_choose_bridge_route_fewest_and_strongest():
    a = _work("A", ["X", "Y"], "A")
    x = _work("X", ["B", "Y"], "X")
    y = _work("Y", ["B"], "Y")
    b = _work("B", [], "B")
    pool = [a, x, y, b]
    found = bridge_search("A", "B", pool, 5, keep_going=True)
    fewest = choose_bridge_route(found["candidates_by_distance"], pool, "fewest")
    strongest = choose_bridge_route(found["candidates_by_distance"], pool, "strongest")
    assert fewest["route"][0] == "A" and fewest["route"][-1] == "B"
    assert strongest["route"][0] == "A" and strongest["route"][-1] == "B"
    assert fewest["distance"] <= strongest["distance"]


def test_coupling_counts_from_rare_reference_citers():
    seed = _work("Wseed", ["Rrare"], "Seed")
    rare = [_work("Rrare", [], "Rare ref", cites=8)]
    citers = [_work("Cseed", ["Wseed"], "Cites seed")]
    rare_citers = [[
        _work("Wshare", ["Rrare", "R2"], "Shares rare ref", cites=12),
        _work("Cseed", ["Wseed", "Rrare"], "Already a citer"),
    ]]
    counts, works = coupling_counts_from_citers(seed, rare, citers, rare_citers)
    assert counts["Wshare"] == 1
    assert "Cseed" not in counts
    assert works[0]["id"] == "Wshare"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCHOLARFLOW_DATA_DIR", str(tmp_path / "sf_data"))
    monkeypatch.setenv("SCHOLARFLOW_AI_MODE", "local")
    from backend.main import app

    with TestClient(app) as tc:
        yield tc


def test_jump_and_bridge_endpoints_require_ids(client: TestClient):
    jump = client.post("/api/academic/similarity-graph/jump", json={"seed_id": ""})
    assert jump.status_code == 200
    assert jump.json()["ok"] is False
    bridge = client.post("/api/academic/similarity-graph/bridge", json={"a_id": ""})
    assert bridge.status_code == 200
    assert bridge.json()["ok"] is False
    neighbours = client.get("/api/academic/similarity-graph/neighbours")
    assert neighbours.status_code == 200
    assert neighbours.json()["ok"] is False
    terms = client.get("/api/academic/similarity-graph/idea-terms")
    assert terms.status_code == 200
    assert terms.json()["ok"] is False
