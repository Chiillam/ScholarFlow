"""Comprehensive test suite covering all 5 ScholarFlow Python FastAPI backend modules."""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import pymupdf as fitz
except ImportError:
    import fitz  # type: ignore
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCHOLARFLOW_DATA_DIR", str(tmp_path / "sf_data"))
    monkeypatch.setenv("SCHOLARFLOW_AI_MODE", "local")
    from backend.main import app

    with TestClient(app) as tc:
        yield tc


def _build_sample_multipage_pdf_bytes() -> bytes:
    """Create a real 2-page academic PDF containing a structured table and formulas using PyMuPDF."""
    doc = fitz.open()
    # Page 1: Title, Authors, Venue, DOI, Abstract
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text(
        (50, 60),
        "Explainable IRT and Causal Fairness in Adaptive Testing\n"
        "Chen, Mei-Hua; Wang, Yu-Chen\n"
        "2026\n"
        "Journal of Educational Measurement\n"
        "DOI: 10.1111/jedm.2026.7788\n\n"
        "Abstract\n"
        "Adaptive educational assessments can introduce systematic subgroup bias.\n"
        "This study aims to evaluate a counterfactual IRT auditing pipeline.\n"
        "We conducted a controlled experiment with n = 4200 students across 28 schools.\n"
        "Results show that subgroup DIF dropped by 44% (p < 0.001) while reliability stayed 0.92.\n"
        "The latent ability model defines P(Y=1|theta) = 1 / (1 + exp(-a*(theta - b))).",
        fontsize=11,
    )

    # Page 2: Results section + actual bordered table
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text(
        (50, 60),
        "Results\n"
        "Table 1 summarizes model accuracy and fairness across three benchmark datasets.\n"
        "Counterfactual mediation confirms direct socioeconomic pathways explain 61% of item drift.\n\n"
        "Discussion and Limitations\n"
        "However, our evaluation is limited to mathematics items from public middle schools.\n"
        "Future work should extend causal fairness auditing to automated essay scoring.",
        fontsize=11,
    )
    # Draw a 3x3 grid table on Page 2
    x0, y0, cw, rh = 50, 200, 140, 28
    table_data = [
        ["Model", "Reliability", "DIF Reduction"],
        ["Baseline IRT", "0.91", "0%"],
        ["Causal-XIRT", "0.92", "44%"],
    ]
    shape = p2.new_shape()
    for r in range(4):
        shape.draw_line((x0, y0 + r * rh), (x0 + 3 * cw, y0 + r * rh))
    for c in range(4):
        shape.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * rh))
    shape.finish(color=(0, 0, 0), width=1)
    shape.commit()
    for r_idx, row in enumerate(table_data):
        for c_idx, cell in enumerate(row):
            p2.insert_text((x0 + c_idx * cw + 8, y0 + r_idx * rh + 19), cell, fontsize=10)

    data = doc.tobytes()
    doc.close()
    return data


def test_health_and_masked_settings(client: TestClient):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["capabilities"]["pymupdf"] is True
    assert body["capabilities"]["fts5_rag"] is True

    # Save a secret and confirm it is returned masked
    r2 = client.put("/api/settings", json={"llm_api_key": "sk-secret-test-987654", "llm_model": "gpt-4o-mini"})
    assert r2.status_code == 200
    pub = r2.json()["settings"]
    assert pub["has_llm_api_key"] is True
    assert pub["llm_api_key"] == "••••7654"
    assert "sk-secret" not in pub["llm_api_key"]

    # Updating unrelated field with masked placeholder must not clobber secret
    r3 = client.put("/api/settings", json={"llm_api_key": "••••7654", "deadline_alert_days": 10})
    assert r3.status_code == 200
    assert r3.json()["settings"]["has_llm_api_key"] is True
    assert r3.json()["settings"]["deadline_alert_days"] == 10


def test_sqlite_sync_and_snapshot_restore(client: TestClient):
    state_v1 = {
        "topics": [{"id": "top_edu", "name": "因果公平性與教育測量", "keywords": ["causal", "irt", "fairness"]}],
        "papers": [],
        "projects": {
            "top_edu": {
                "deadline": (dt.date.today() + dt.timedelta(days=5)).isoformat(),
                "milestones": [
                    {
                        "id": "ms1",
                        "title": "完成因果中介模擬實驗",
                        "dueDate": (dt.date.today() + dt.timedelta(days=3)).isoformat(),
                        "status": "in_progress",
                    }
                ],
                "venues": [
                    {
                        "id": "v1",
                        "name": "Journal of Educational Measurement",
                        "tier": "SSCI Q1",
                        "fullDue": (dt.date.today() + dt.timedelta(days=6)).isoformat(),
                        "status": "準備中",
                    }
                ],
            }
        },
        "docs": [{"id": "d1", "title": "初稿", "paragraphs": [{"id": "p1", "text": "這是一段教育測量研究草稿。"}]}],
    }
    r = client.put("/api/store/scholarflow_state_v2", json={"value": state_v1})
    assert r.status_code == 200

    # Create snapshot
    s = client.post("/api/snapshots", json={"label": "測試快照 V1", "write_file": True})
    assert s.status_code == 200
    snap_id = s.json()["snapshot"]["id"]
    assert s.json()["snapshot"]["backup_file"].endswith(".json")

    # Mutate state
    client.put("/api/store/scholarflow_state_v2", json={"value": {"topics": [], "papers": []}})
    assert client.get("/api/store/scholarflow_state_v2").json()["value"]["topics"] == []

    # Restore snapshot and verify original state returns
    res = client.post(f"/api/snapshots/{snap_id}/restore")
    assert res.status_code == 200
    restored = client.get("/api/store/scholarflow_state_v2").json()["value"]
    assert len(restored["topics"]) == 1
    assert restored["topics"][0]["id"] == "top_edu"


def test_pdf_pymupdf_ai_organize_and_rag_page_citations(client: TestClient):
    pdf_bytes = _build_sample_multipage_pdf_bytes()
    r = client.post(
        "/api/pdf/ai-organize",
        files={"file": ("causal_xirt_2026.pdf", pdf_bytes, "application/pdf")},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["parsed"]["parser_engine"] == "pymupdf"
    assert data["parsed"]["page_count"] == 2
    assert data["parsed"]["table_count"] >= 1
    assert "Causal-XIRT" in data["parsed"]["tables"][0]["markdown"]
    assert data["rag_chunks_indexed"] >= 2

    org = data["organized"]
    assert "Explainable IRT" in org["title"]
    assert org["year"] == 2026
    assert org["doi"] == "10.1111/jedm.2026.7788"
    assert "p < 0.001" in org["keyFindings"]
    assert "0.92" in org["keyFindings"]

    # Confirm original PDF file is downloadable
    f_resp = client.get(data["pdf_url"])
    assert f_resp.status_code == 200
    assert f_resp.content.startswith(b"%PDF")

    # Query RAG for text uniquely on Page 2 -> must cite p.2 AND include direct #page=2 pdf_url!
    rag = client.post("/api/rag/query", json={"query": "socioeconomic pathways item drift essay scoring", "top_k": 5})
    assert rag.status_code == 200
    hits = rag.json()["hits"]
    assert len(hits) >= 1
    assert any(h["page_num"] == 2 and ", p.2]" in h["citation_tag"] and h.get("pdf_url", "").endswith("#page=2") for h in hits)

    # Batch multi-PDF upload endpoint
    txt_paper = b"Dynamic Knowledge Tracing in STEM\nLee, Han\n2026\nComputers & Education\nAbstract\nThis study aims to model mastery learning with n = 850 students. Results show accuracy improved by 12% (p < 0.01)."
    batch_r = client.post(
        "/api/pdf/ai-organize-batch",
        files=[
            ("files", ("causal_xirt_2026.pdf", pdf_bytes, "application/pdf")),
            ("files", ("stem_dkt_2026.txt", txt_paper, "text/plain")),
        ],
    )
    assert batch_r.status_code == 200
    bdata = batch_r.json()
    assert bdata["ok"] is True
    assert bdata["total"] == 2
    assert bdata["succeeded"] == 2

    # Query AI chat proxy in local RAG mode -> must return grounded page citation
    chat = client.post(
        "/api/ai/chat",
        json={"messages": [{"role": "user", "content": "What did the paper find about socioeconomic pathways?"}], "use_rag": True},
    )
    assert chat.status_code == 200
    c_body = chat.json()
    assert "p.2" in c_body["reply"]
    assert len(c_body["citations"]) >= 1


def test_ics_calendar_deadlines_and_weekly_report(client: TestClient):
    due_soon = (dt.date.today() + dt.timedelta(days=2)).isoformat()
    client.put(
        "/api/store/scholarflow_unified_items_v1",
        json={
            "value": [
                {
                    "id": "u1",
                    "itemType": "todo",
                    "title": "提交 JEM 期刊修訂稿",
                    "dueDate": due_soon,
                    "status": "open",
                }
            ]
        },
    )

    # 1. ICS calendar feed
    ics_r = client.get("/api/calendar/feed.ics")
    assert ics_r.status_code == 200
    assert "text/calendar" in ics_r.headers["content-type"]
    ics = ics_r.text
    assert "BEGIN:VCALENDAR" in ics
    assert "BEGIN:VEVENT" in ics
    assert "提交 JEM 期刊修訂稿" in ics
    assert "BEGIN:VALARM" in ics

    # 2. Deadline scanner notification
    scan = client.post("/api/notifications/scan")
    assert scan.status_code == 200
    assert scan.json()["upcoming_count"] >= 1
    assert scan.json()["new_alerts"] >= 1

    # 3. Weekly PhD group meeting report
    rpt = client.post("/api/reports/weekly/generate", json={"push_external": False})
    assert rpt.status_code == 200
    report = rpt.json()["report"]
    assert "博士研究每週組會彙報" in report["markdown"]
    assert "提交 JEM 期刊修訂稿" in report["markdown"]


def test_similarity_graph_endpoint_requires_query(client: TestClient):
    r = client.get("/api/academic/similarity-graph")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["nodes"] == []
    assert "DOI" in (body.get("error") or "") or "標題" in (body.get("error") or "")


def test_similarity_graph_relations_offline_endpoint(client: TestClient):
    r = client.post(
        "/api/academic/similarity-graph/relations",
        json={
            "nodes": [
                {"id": "W1", "title": "Seed transformers", "year": 2017, "keywords": ["transformer"], "referenced_works": ["W2"]},
                {"id": "W2", "title": "Earlier sequence model", "year": 2014, "keywords": ["transformer", "sequence"]},
            ],
            "edges": [{"source": "W1", "target": "W2", "sim": 0.4}],
            "citation_edges": [{"from": "W1", "to": "W2"}],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["engine"] == "offline_heuristic"
    assert any(e["from"] == "W1" and e["to"] == "W2" for e in body["citation_edges"])
    assert body["relation_edges"]


def test_similarity_graph_relations_requires_two_nodes(client: TestClient):
    r = client.post("/api/academic/similarity-graph/relations", json={"nodes": [{"id": "W1", "title": "Only"}]})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["relation_edges"] == []


def test_static_frontend_serving_and_security(client: TestClient):
    assert client.get("/").status_code == 200
    assert client.get("/sf_backend_bridge.js").status_code == 200
    assert client.get("/sf_i18n.js").status_code == 200
    assert client.get("/sf_i18n_catalog.js").status_code == 200
    assert client.get("/sf_notes_md.js").status_code == 200
    assert client.get("/sf_note_fields.js").status_code == 200
    assert client.get("/sf_ui_mode.js").status_code == 200
    assert client.get("/pdf_reader.html").status_code == 200
    assert client.get("/frontend/index.html").status_code == 200
    assert client.get("/frontend/sf_backend_bridge.js").status_code == 200
    assert client.get("/frontend/platforms/pdf_reader.html").status_code == 200
    license_r = client.get("/licenses/GraphPapers-MIT.txt")
    assert license_r.status_code == 200
    assert "Copyright (c) 2026 Sangin Kim, Sehwan Cheon" in license_r.text
    platforms_page = client.get("/platforms/scholar_workbench.html")
    assert platforms_page.status_code == 200
    assert "graphPapersLicenseHref" in platforms_page.text
    assert "../licenses/GraphPapers-MIT.txt" in platforms_page.text
    assert "graphUI.oaGraph = null" in platforms_page.text
    hub = client.get("/")
    assert hub.status_code == 200
    assert "graphUI.oaGraph = null" in hub.text
    assert "sf_notes_md.js" in hub.text
    assert "sf_note_fields.js" in hub.text
    assert "sf_ui_mode.js" in hub.text
    assert client.get("/favicon.ico").status_code == 204
    # Must block direct access to backend internals / .env
    assert client.get("/.env").status_code == 404
    assert client.get("/backend/config.py").status_code == 404
