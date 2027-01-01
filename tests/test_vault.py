"""Markdown vault accounts: create, open, watch, write-back, and conflicts."""
from __future__ import annotations

import json
import os
import sys
import time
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


def _create(client: TestClient, name: str = "Chi") -> Path:
    parent = str(client.vault_parent)  # type: ignore[attr-defined]
    created = client.post("/api/vault/create", json={"user_name": name, "location": parent})
    assert created.status_code == 200, created.text
    return Path(created.json()["path"])


def test_markdown_only_folder_is_not_treated_as_vault(client: TestClient):
    _seed(client)
    root = _create(client)
    notes_only = Path(str(client.vault_parent)) / "random-notes"  # type: ignore[attr-defined]
    notes_only.mkdir()
    (notes_only / "todo.md").write_text("# just notes\n", encoding="utf-8")
    rejected = client.post("/api/vault/open", json={"path": str(notes_only)})
    assert rejected.status_code == 400
    status = client.get("/api/vault").json()
    assert status["path"] == str(root)
    assert (root / "README.md").is_file()


def test_export_keeps_unmanaged_files(client: TestClient):
    _seed(client)
    root = _create(client)
    extra = root / "01-notes" / "_unassigned" / "my-own-note.md"
    extra.write_text("# 自己寫的筆記\n不要刪\n", encoding="utf-8")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[1]["content"] = "待辦已改"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert extra.is_file()
    assert "不要刪" in extra.read_text(encoding="utf-8")


def test_folder_edit_survives_unrelated_platform_save(client: TestClient):
    _seed(client)
    root = _create(client)
    note_path = next((root / "01-notes").rglob("nte_aa01--*.md"))
    note_path.write_text(note_path.read_text(encoding="utf-8").replace("第一版筆記內容", "資料夾先改的筆記"), encoding="utf-8")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    todo = next(item for item in items if item["id"] == "tdo_bb02")
    todo["content"] = "只改待辦"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert "資料夾先改的筆記" in note_path.read_text(encoding="utf-8")
    refreshed = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    note = next(item for item in refreshed if item["id"] == "nte_aa01")
    assert "資料夾先改的筆記" in (note.get("content") or "")


def test_experiment_and_qa_bodies_roundtrip(client: TestClient):
    _seed(client)
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    state["projects"]["top_slr"]["experiments"] = [{"id": "exp1", "title": "前測", "notes": "實驗步驟與結果"}]
    state["projects"]["top_slr"]["qaBank"] = [{"id": "qa1", "title": "樣本為何", "answer": "因為前期研究"}]
    state["topics"][0]["colorVar"] = "--chart-1"
    state["docs"][0]["paragraphs"][0]["secondaryTopicIds"] = ["top_slr"]
    client.put("/api/store/scholarflow_state_v2", json={"value": state})
    root = _create(client)
    experiments = next((root / "03-projects").rglob("experiments.md")).read_text(encoding="utf-8")
    qa = next((root / "03-projects").rglob("qa.md")).read_text(encoding="utf-8")
    assert "實驗步驟與結果" in experiments
    assert "因為前期研究" in qa
    client.post("/api/vault/scan")
    loaded = client.get("/api/store/scholarflow_state_v2").json()["value"]
    exp = loaded["projects"]["top_slr"]["experiments"][0]
    qa_item = loaded["projects"]["top_slr"]["qaBank"][0]
    assert exp.get("notes") == "實驗步驟與結果"
    assert qa_item.get("answer") == "因為前期研究"
    assert loaded["topics"][0].get("colorVar") == "--chart-1"
    assert loaded["docs"][0]["paragraphs"][0].get("secondaryTopicIds") == ["top_slr"]
    manuscript = loaded["manuscripts"][0]["sections"][0]["paragraphs"][0]
    assert manuscript.get("id") == "mp1"


def test_paper_reading_note_keeps_inner_headings(client: TestClient):
    _seed(client)
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    state["papers"][0]["aiOrganizedMarkdown"] = "開頭\n\n## 自訂小標\n小標內容還在"
    client.put("/api/store/scholarflow_state_v2", json={"value": state})
    _create(client)
    client.post("/api/vault/scan")
    paper = client.get("/api/store/scholarflow_state_v2").json()["value"]["papers"][0]
    assert "自訂小標" in (paper.get("aiOrganizedMarkdown") or "")
    assert "小標內容還在" in (paper.get("aiOrganizedMarkdown") or "")


def test_exported_images_are_indexed(client: TestClient):
    _seed(client)
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[0]["content"] = f"圖如下\n\n![點](data:image/png;base64,{png})"
    items[0]["notes"] = items[0]["content"]
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    root = _create(client)
    images = list((root / "attachments" / "images").rglob("*.png"))
    assert images
    from backend.config import get_data_dir

    index = json.loads((get_data_dir() / "vault-index.json").read_text(encoding="utf-8"))
    rel = images[0].relative_to(root).as_posix()
    assert rel in index["files"]
    scan = client.post("/api/vault/scan").json()
    assert scan.get("changed") is False


def test_vault_pdf_replacement_is_kept(client: TestClient):
    _seed(client)
    from backend.config import get_data_dir

    pdf_dir = get_data_dir() / "pdfs"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    (pdf_dir / "lin2024.pdf").write_bytes(b"%PDF-backend")
    root = _create(client)
    vault_pdf = next((root / "attachments" / "pdfs").rglob("lin2024.pdf"))
    vault_pdf.write_bytes(b"%PDF-vault-replacement")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[1]["content"] = "觸發匯出"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert vault_pdf.read_bytes() == b"%PDF-vault-replacement"


def test_method_flow_path_cannot_escape_vault(client: TestClient):
    _seed(client)
    root = _create(client)
    outside = Path(str(client.vault_parent)) / "outside-method.json"  # type: ignore[attr-defined]
    outside.write_text(json.dumps({"secret": "should-not-load", "nodes": [], "edges": []}), encoding="utf-8")
    project = next((root / "03-projects").rglob("project.md"))
    text = project.read_text(encoding="utf-8").replace("attachments/method-flows/", "../../outside-method.json#")
    # Point methodFlow at a path outside the vault.
    lines = []
    for line in text.splitlines():
        if line.startswith("methodFlow:"):
            lines.append("methodFlow: ../../outside-method.json")
        else:
            lines.append(line)
    project.write_text("\n".join(lines) + "\n", encoding="utf-8")
    client.post("/api/vault/scan")
    flow = client.get("/api/store/scholarflow_state_v2").json()["value"]["projects"]["top_slr"]["methodFlow"]
    assert "should-not-load" not in json.dumps(flow)


def test_calendar_date_cannot_escape_vault(client: TestClient):
    _seed(client)
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    state["calendarEvents"][0]["date"] = "../../outside-cal"
    client.put("/api/store/scholarflow_state_v2", json={"value": state})
    root = _create(client)
    escaped = [
        path
        for path in Path(str(client.vault_parent)).rglob("*")  # type: ignore[attr-defined]
        if "outside-cal" in path.name and root not in path.parents
    ]
    assert not escaped
    calendar_files = list((root / "07-calendar").glob("*.md"))
    assert calendar_files
    assert all(path.parent == root / "07-calendar" for path in calendar_files)


def test_canvas_conflict_copy_is_not_imported(client: TestClient):
    _seed(client)
    root = _create(client)
    board = next((root / "attachments" / "canvases").rglob("*.json"))
    conflict = board.with_name(board.stem + ".conflict-123.json")
    conflict.write_text(json.dumps({"id": "brd_conflict", "name": "衝突白板", "elements": []}), encoding="utf-8")
    client.post("/api/vault/scan")
    boards = client.get("/api/store/scholarflow_state_v2").json()["value"]["boards"]
    ids = {board.get("id") for board in boards}
    assert "brd_1" in ids
    assert "brd_conflict" not in ids


def test_switch_vault_does_not_reuse_previous_managed_paths(client: TestClient):
    _seed(client)
    first = _create(client, "One")
    first_note = next((first / "01-notes").rglob("nte_aa01--*.md"))
    shared_rel = first_note.relative_to(first).as_posix()

    second = Path(str(client.vault_parent)) / "second-vault"  # type: ignore[attr-defined]
    target = second / shared_rel
    target.parent.mkdir(parents=True)
    (second / "README.md").write_text("---\nscholarflow_vault: true\nuserName: \"Two\"\n---\n\n# vault\n", encoding="utf-8")
    target.write_text("---\nid: nte_keep\ntype: note\ntitle: 留下\nstatus: open\n---\n第二個資料夾自己的筆記\n", encoding="utf-8")
    opened = client.post("/api/vault/open", json={"path": str(second)})
    assert opened.status_code == 200, opened.text
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[0]["content"] = "第二個資料夾改過"
    items[0]["notes"] = "第二個資料夾改過"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert target.is_file()
    assert "第二個資料夾" in target.read_text(encoding="utf-8")


def test_legacy_index_without_managed_keeps_user_files(client: TestClient):
    _seed(client)
    root = _create(client)
    extra = root / "01-notes" / "_unassigned" / "personal.txt"
    extra.write_text("私人筆記，不要刪\n", encoding="utf-8")
    from backend.config import get_data_dir

    index_path = get_data_dir() / "vault-index.json"
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    files = {path.relative_to(root).as_posix(): "x" for path in root.rglob("*") if path.is_file()}
    index_path.write_text(json.dumps({"files": files}), encoding="utf-8")
    client.post("/api/vault/scan")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[1]["content"] = "待辦再改一次"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert extra.is_file()
    assert "不要刪" in extra.read_text(encoding="utf-8")


def test_user_named_note_is_not_duplicated(client: TestClient):
    _seed(client)
    root = _create(client)
    custom = root / "01-notes" / "_unassigned" / "my-note.md"
    custom.write_text(
        "---\nid: nte_custom\ntype: note\ntitle: 自訂檔名\nstatus: open\n---\n使用者自己放的筆記\n",
        encoding="utf-8",
    )
    client.post("/api/vault/scan")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    custom_items = [item for item in items if item.get("id") == "nte_custom"]
    assert len(custom_items) == 1
    custom_items[0]["content"] = "平台改過自訂筆記"
    custom_items[0]["notes"] = "平台改過自訂筆記"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert custom.is_file()
    assert "平台改過自訂筆記" in custom.read_text(encoding="utf-8")
    client.post("/api/vault/scan")
    again = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    assert len([item for item in again if item.get("id") == "nte_custom"]) == 1
    named = list((root / "01-notes").rglob("*.md"))
    assert len([path for path in named if "nte_custom" in path.read_text(encoding="utf-8")]) == 1


def test_cleared_color_in_folder_updates_platform(client: TestClient):
    _seed(client)
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    state["topics"][0]["colorVar"] = "--chart-1"
    state["calendarEvents"][0]["colorVar"] = "--chart-2"
    client.put("/api/store/scholarflow_state_v2", json={"value": state})
    root = _create(client)
    project = next((root / "03-projects").rglob("project.md"))
    project.write_text(project.read_text(encoding="utf-8").replace("colorVar: --chart-1", "colorVar:"), encoding="utf-8")
    event = next((root / "07-calendar").glob("*.md"))
    event.write_text(event.read_text(encoding="utf-8").replace("colorVar: --chart-2", "colorVar:"), encoding="utf-8")
    client.post("/api/vault/scan")
    loaded = client.get("/api/store/scholarflow_state_v2").json()["value"]
    assert not loaded["topics"][0].get("colorVar")
    assert not loaded["calendarEvents"][0].get("colorVar")


def test_duplicate_record_keeps_newer_canonical_edit(client: TestClient):
    _seed(client)
    root = _create(client)
    canonical = next((root / "01-notes").rglob("nte_aa01--*.md"))
    duplicate = canonical.with_name("aaa-older-copy.md")
    duplicate.write_text(
        "---\nid: nte_aa01\ntype: note\ntitle: 篩選筆記\nstatus: open\n---\n較舊的重複檔\n",
        encoding="utf-8",
    )
    older = time.time() - 30
    os.utime(duplicate, (older, older))
    canonical.write_text(
        canonical.read_text(encoding="utf-8").replace("第一版筆記內容", "正本較新的外部修改"),
        encoding="utf-8",
    )
    newer = time.time()
    os.utime(canonical, (newer, newer))
    client.post("/api/vault/scan")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    note = next(item for item in items if item.get("id") == "nte_aa01")
    assert "正本較新的外部修改" in (note.get("content") or note.get("notes") or "")
    todo = next(item for item in items if item.get("id") == "tdo_bb02")
    todo["content"] = "待辦觸發寫回"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert canonical.is_file()
    assert "正本較新的外部修改" in canonical.read_text(encoding="utf-8")
    copies = list(canonical.parent.glob("aaa-older-copy.conflict-*.md"))
    assert copies
    assert "較舊的重複檔" in copies[0].read_text(encoding="utf-8")


def test_calendar_file_without_id_stays_one_record(client: TestClient):
    _seed(client)
    root = _create(client)
    event = root / "07-calendar" / "2027-05-01--cev_plain--開會.md"
    event.write_text("---\ntype: calendar\ntitle: 開會\ndate: 2027-05-01\n---\n沒有 id 的日曆\n", encoding="utf-8")
    client.post("/api/vault/scan")
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    plain = [ev for ev in state["calendarEvents"] if "沒有 id 的日曆" in (ev.get("note") or "")]
    assert len(plain) == 1
    plain[0]["note"] = "平台改過日曆"
    client.put("/api/store/scholarflow_state_v2", json={"value": state})
    files = [path for path in (root / "07-calendar").glob("*.md") if path.name == event.name or "平台改過日曆" in path.read_text(encoding="utf-8")]
    assert event.is_file()
    assert "平台改過日曆" in event.read_text(encoding="utf-8")
    assert len([path for path in (root / "07-calendar").glob("*.md") if path.name.startswith("2027-05-01--cev_plain")]) == 1
    event.write_text(event.read_text(encoding="utf-8").replace("平台改過日曆", "資料夾再改日曆"), encoding="utf-8")
    client.post("/api/vault/scan")
    again = client.get("/api/store/scholarflow_state_v2").json()["value"]
    refreshed = [ev for ev in again["calendarEvents"] if "資料夾再改日曆" in (ev.get("note") or "")]
    assert len(refreshed) == 1


def test_scan_keeps_managed_images_until_note_is_removed(client: TestClient):
    _seed(client)
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    items[0]["content"] = f"圖如下\n\n![點](data:image/png;base64,{png})"
    items[0]["notes"] = items[0]["content"]
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    root = _create(client)
    image = next((root / "attachments" / "images").rglob("*.png"))
    unmanaged = root / "attachments" / "images" / "user-drop" / "keep.png"
    unmanaged.parent.mkdir(parents=True)
    unmanaged.write_bytes(image.read_bytes())
    client.post("/api/vault/scan")
    from backend.config import get_data_dir

    index = json.loads((get_data_dir() / "vault-index.json").read_text(encoding="utf-8"))
    rel = image.relative_to(root).as_posix()
    assert rel in index["managed"]
    assert unmanaged.relative_to(root).as_posix() not in index["managed"]
    kept = [item for item in client.get("/api/store/scholarflow_unified_items_v1").json()["value"] if item.get("id") != "nte_aa01"]
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": kept})
    assert not image.is_file()
    assert unmanaged.is_file()


def test_shared_filename_segment_does_not_delete_distinct_notes(client: TestClient):
    _seed(client)
    root = _create(client)
    folder = root / "01-notes" / "_unassigned"
    notes = folder / "meeting--notes.md"
    agenda = folder / "meeting--agenda.md"
    notes.write_text("# 會議筆記\n不要刪筆記\n", encoding="utf-8")
    agenda.write_text("# 會議議程\n不要刪議程\n", encoding="utf-8")
    older = time.time() - 30
    os.utime(notes, (older, older))
    client.post("/api/vault/scan")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    todo = next(item for item in items if item.get("id") == "tdo_bb02")
    todo["content"] = "待辦觸發寫回"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert notes.is_file()
    assert agenda.is_file()
    assert "不要刪筆記" in notes.read_text(encoding="utf-8")
    assert "不要刪議程" in agenda.read_text(encoding="utf-8")


def test_calendar_files_without_id_stay_distinct(client: TestClient):
    _seed(client)
    root = _create(client)
    meeting = root / "07-calendar" / "2027-05-01--開會.md"
    deadline = root / "07-calendar" / "2027-05-01--截止.md"
    meeting.write_text("---\ntype: calendar\ntitle: 開會\ndate: 2027-05-01\n---\n開會備註\n", encoding="utf-8")
    deadline.write_text("---\ntype: calendar\ntitle: 截止\ndate: 2027-05-01\n---\n截止備註\n", encoding="utf-8")
    client.post("/api/vault/scan")
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    notes = {ev.get("note") for ev in state["calendarEvents"]}
    assert "開會備註" in notes
    assert "截止備註" in notes
    client.put("/api/store/scholarflow_state_v2", json={"value": state})
    assert meeting.is_file()
    assert deadline.is_file()
    assert "開會備註" in meeting.read_text(encoding="utf-8")
    assert "截止備註" in deadline.read_text(encoding="utf-8")


def test_linked_user_image_stays_when_another_note_uses_it(client: TestClient):
    _seed(client)
    root = _create(client)
    image = root / "attachments" / "images" / "user-drop" / "shared.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"user-image")
    note = next((root / "01-notes").rglob("nte_aa01--*.md"))
    rel = os.path.relpath(image, start=note.parent).replace("\\", "/")
    note.write_text(note.read_text(encoding="utf-8") + f"\n![共享]({rel})\n", encoding="utf-8")
    other = root / "01-notes" / "_unassigned" / "also-uses-image.md"
    other_rel = os.path.relpath(image, start=other.parent).replace("\\", "/")
    other.write_text(f"# 另一則\n![共享]({other_rel})\n", encoding="utf-8")
    client.post("/api/vault/scan")
    from backend.config import get_data_dir

    index = json.loads((get_data_dir() / "vault-index.json").read_text(encoding="utf-8"))
    assert image.relative_to(root).as_posix() not in index["managed"]
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    note_item = next(item for item in items if item.get("id") == "nte_aa01")
    note_item["content"] = "拿掉圖片"
    note_item["notes"] = "拿掉圖片"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert image.is_file()
    assert other.is_file()


def test_calendar_parent_folder_does_not_change_note_ids(client: TestClient):
    _seed(client)
    parent = Path(str(client.vault_parent)) / "07-calendar"  # type: ignore[attr-defined]
    parent.mkdir()
    created = client.post("/api/vault/create", json={"user_name": "Nested", "location": str(parent)})
    assert created.status_code == 200, created.text
    root = Path(created.json()["path"])
    assert root.parent.name == "07-calendar"
    first = root / "01-notes" / "_unassigned" / "topic--part--one.md"
    second = root / "01-notes" / "_unassigned" / "topic--part--two.md"
    first.write_text("# 第一則\n祖先資料夾不該改 id\n", encoding="utf-8")
    second.write_text("# 第二則\n另一則也要留下\n", encoding="utf-8")
    client.post("/api/vault/scan")
    items = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    texts = " ".join((item.get("content") or item.get("notes") or "") for item in items)
    assert "祖先資料夾不該改 id" in texts
    assert "另一則也要留下" in texts
    todo = next(item for item in items if item.get("id") == "tdo_bb02")
    todo["content"] = "待辦觸發寫回"
    client.put("/api/store/scholarflow_unified_items_v1", json={"value": items})
    assert first.is_file()
    assert second.is_file()


def test_bridge_does_not_push_local_storage_when_vault_active():
    source = Path(__file__).resolve().parents[1] / "frontend" / "sf_backend_bridge.js"
    text = source.read_text(encoding="utf-8")
    assert "prepareVaultSwitch" in text
    create_block = text.split("querySelector('#sfb-vault-create')")[1].split("querySelector('#sfb-vault-open')")[0]
    open_block = text.split("querySelector('#sfb-vault-open')")[1].split("async function renderControlCenter")[0]
    assert "pushAllLocalToSqlite" not in create_block
    assert "pushAllLocalToSqlite" not in open_block
    assert "prepareVaultSwitch" in create_block
    assert "prepareVaultSwitch" in open_block
