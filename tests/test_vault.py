"""Markdown vault accounts: create, open, watch, write-back, and conflicts."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCHOLARFLOW_DATA_DIR", str(tmp_path / "sf_data"))
    monkeypatch.setenv("SCHOLARFLOW_AI_MODE", "local")
    from backend.main import app

    with TestClient(app) as tc:
        tc.vault_parent = tmp_path / "vaults"  # type: ignore[attr-defined]
        tc.vault_parent.mkdir()  # type: ignore[attr-defined]
        yield tc


def _seed(client: TestClient) -> None:
    client.put(
        "/api/store/scholarflow_state_v2",
        json={
            "value": {
                "topics": [{"id": "top_slr", "name": "系統性文獻回顧", "keywords": ["SLR"]}],
                "projects": {
                    "top_slr": {
                        "topicId": "top_slr",
                        "notes": "專案正文",
                        "milestones": [{"id": "ms1", "title": "完成篩選", "status": "todo"}],
                        "knowledgeItems": [
                            {
                                "id": "kn_1",
                                "categoryId": "kc_finding",
                                "title": "結構化萃取",
                                "summary": "模板能降低綜整負擔。",
                                "tags": ["文獻"],
                                "extraFields": [{"key": "定位", "val": "引言"}],
                            }
                        ],
                        "knowledgeCategories": [{"id": "kc_finding", "name": "關鍵發現"}],
                        "methodFlow": {"title": "路線", "nodes": [{"id": "n1", "label": "篩選"}], "edges": []},
                    }
                },
                "papers": [
                    {
                        "id": "p1",
                        "citeKey": "lin2024",
                        "title": "Structured Extraction",
                        "extract": {"keyFindings": "模板有效"},
                        "aiOrganizedMarkdown": "精讀段落",
                    }
                ],
                "docs": [{"id": "doc1", "title": "段落庫", "paragraphs": [{"id": "para_1", "label": "背景", "text": "寫作段落原文"}]}],
                "manuscripts": [
                    {
                        "id": "ms_1",
                        "title": "初稿",
                        "abstract": "摘要文字",
                        "sections": [{"id": "sec1", "title": "Introduction", "paragraphs": [{"id": "mp1", "title": "開場", "text": "初稿正文"}]}],
                    }
                ],
                "rebuttals": [
                    {
                        "id": "rb1",
                        "journal": "JEM",
                        "manuscriptTitle": "Paper",
                        "comments": [{"id": "c1", "code": "R1-C1", "comment": "樣本太小", "response": "已補分析"}],
                    }
                ],
                "calendarEvents": [{"id": "cev_1", "title": "投稿", "date": "2027-04-20", "note": "日曆備註"}],
                "boards": [{"id": "brd_1", "name": "白板", "elements": []}],
                "aiConfig": {"apiKey": "sk-should-not-leak"},
            }
        },
    )
    client.put(
        "/api/store/scholarflow_unified_items_v1",
        json={
            "value": [
                {
                    "id": "nte_aa01",
                    "itemType": "note",
                    "title": "篩選筆記",
                    "content": "第一版筆記內容",
                    "notes": "第一版筆記內容",
                    "noteType": "研究筆記",
                    "topicId": "top_slr",
                    "tags": ["文獻回顧"],
                    "status": "open",
                },
                {
                    "id": "tdo_bb02",
                    "itemType": "todo",
                    "title": "補缺口",
                    "content": "待辦說明",
                    "status": "open",
                },
                {
                    "id": "inb_cc03",
                    "itemType": "inbox",
                    "title": "速記",
                    "content": "收件匣內容",
                    "status": "open",
                },
            ]
        },
    )
    client.put("/api/store/scholarflow_ai_config_v1", json={"value": {"apiKey": "sk-secret-vault"}})
    client.put("/api/store/scholarflow_theme_v1", json={"value": "dark"})


def test_create_account_writes_layout_and_keeps_secrets_out(client: TestClient):
    _seed(client)
    parent = str(client.vault_parent)  # type: ignore[attr-defined]
    r = client.post("/api/vault/create", json={"user_name": "Chi Lam", "location": parent})
    assert r.status_code == 200, r.text
    body = r.json()
    root = Path(body["path"])
    assert root.is_dir()
    assert (root / "00-inbox").is_dir()
    assert (root / "01-notes").is_dir()
    assert (root / "attachments" / "images").is_dir()
    assert (root / "attachments" / "pdfs").is_dir()
    assert (root / "attachments" / "canvases").is_dir()
    assert (root / "attachments" / "method-flows").is_dir()
    assert (root / "attachments" / "other").is_dir()
    notes = list((root / "01-notes").rglob("nte_aa01--*.md"))
    assert notes, list(root.rglob("*.md"))
    text = notes[0].read_text(encoding="utf-8")
    assert "第一版筆記內容" in text
    assert "id: nte_aa01" in text
    dumped = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in root.rglob("*") if p.is_file())
    assert "sk-secret-vault" not in dumped
    assert "sk-should-not-leak" not in dumped
    from backend.config import get_data_dir

    saved = json.loads((get_data_dir() / "vault.json").read_text(encoding="utf-8"))
    assert saved["path"] == str(root)
    assert saved["user_name"] == "Chi Lam"
    assert not (root / "vault.json").exists()
    snaps = client.get("/api/snapshots").json()["snapshots"]
    assert any("切換 Markdown 資料夾前快照" in (s.get("label") or "") for s in snaps)


def test_platform_edit_writes_markdown_and_external_edit_refreshes(client: TestClient):
    _seed(client)
    parent = str(client.vault_parent)  # type: ignore[attr-defined]
    created = client.post("/api/vault/create", json={"user_name": "Chi", "location": parent}).json()
    root = Path(created["path"])
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[0]["content"] = "平台改過的筆記"
    items[0]["notes"] = "平台改過的筆記"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    note_path = next((root / "01-notes").rglob("nte_aa01--*.md"))
    assert "平台改過的筆記" in note_path.read_text(encoding="utf-8")

    edited = note_path.read_text(encoding="utf-8").replace("平台改過的筆記", "資料夾裡改過的筆記")
    note_path.write_text(edited, encoding="utf-8")
    scan = client.post("/api/vault/scan")
    assert scan.status_code == 200
    refreshed = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    note = next(item for item in refreshed if item["id"] == "nte_aa01")
    assert "資料夾裡改過的筆記" in (note.get("content") or note.get("notes") or "")


def test_open_existing_vault_folder_wins(client: TestClient):
    parent = Path(str(client.vault_parent))  # type: ignore[attr-defined]
    root = parent / "existing-vault"
    note_dir = root / "01-notes" / "_unassigned"
    note_dir.mkdir(parents=True)
    (root / "README.md").write_text("---\nscholarflow_vault: true\nuserName: \"Chi\"\n---\n\n# vault\n", encoding="utf-8")
    note_path = note_dir / "nte_aa01--folder-note.md"
    note_path.write_text(
        "---\nid: nte_aa01\ntype: note\ntitle: 資料夾筆記\nstatus: open\n---\n既有資料夾筆記\n",
        encoding="utf-8",
    )
    _seed(client)
    client.put(
        "/api/store/scholarflow_unified_items_v1",
        json={"value": [{"id": "nte_old", "itemType": "note", "title": "舊瀏覽器資料", "content": "不該覆蓋資料夾"}]},
    )
    opened = client.post("/api/vault/open", json={"path": str(root)})
    assert opened.status_code == 200, opened.text
    assert opened.json()["mode"] == "imported"
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    ids = {item["id"] for item in items}
    assert "nte_aa01" in ids
    assert "nte_old" not in ids
    note = next(item for item in items if item["id"] == "nte_aa01")
    assert "既有資料夾筆記" in (note.get("content") or "")
    assert "不該覆蓋資料夾" not in note_path.read_text(encoding="utf-8")


def test_empty_folder_exports_current_research(client: TestClient):
    _seed(client)
    empty = Path(str(client.vault_parent)) / "empty-vault"  # type: ignore[attr-defined]
    empty.mkdir()
    opened = client.post("/api/vault/open", json={"path": str(empty)})
    assert opened.status_code == 200, opened.text
    assert opened.json()["mode"] == "exported"
    assert list((empty / "01-notes").rglob("nte_aa01--*.md"))
    assert (empty / "attachments" / "method-flows").is_dir()


def test_concurrent_edit_keeps_conflict_copy(client: TestClient):
    _seed(client)
    parent = str(client.vault_parent)  # type: ignore[attr-defined]
    created = client.post("/api/vault/create", json={"user_name": "Chi", "location": parent}).json()
    root = Path(created["path"])
    note_path = next((root / "01-notes").rglob("nte_aa01--*.md"))
    note_path.write_text(note_path.read_text(encoding="utf-8").replace("第一版筆記內容", "外部同時修改"), encoding="utf-8")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[0]["content"] = "平台同時修改"
    items[0]["notes"] = "平台同時修改"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    conflicts = list(note_path.parent.glob("nte_aa01--*.conflict-*.md"))
    assert conflicts, list(note_path.parent.iterdir())
    assert "外部同時修改" in conflicts[0].read_text(encoding="utf-8")
    assert "平台同時修改" in note_path.read_text(encoding="utf-8")


def test_open_unrelated_nonempty_folder_is_rejected(client: TestClient):
    other = Path(str(client.vault_parent)) / "photos"  # type: ignore[attr-defined]
    other.mkdir()
    (other / "holiday.txt").write_text("not a vault", encoding="utf-8")
    r = client.post("/api/vault/open", json={"path": str(other)})
    assert r.status_code == 400
