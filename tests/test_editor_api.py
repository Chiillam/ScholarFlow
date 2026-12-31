"""Record-level editor API: token, snapshots, and one-record writes."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCHOLARFLOW_DATA_DIR", str(tmp_path / "sf_data"))
    monkeypatch.setenv("SCHOLARFLOW_AI_MODE", "local")
    monkeypatch.delenv("SCHOLARFLOW_EDITOR_TOKEN", raising=False)
    from backend.editor_auth import get_editor_token
    from backend.main import app

    token = get_editor_token()
    with TestClient(app) as tc:
        tc.editor_token = token  # type: ignore[attr-defined]
        yield tc


def auth(client: TestClient) -> dict:
    return {"Authorization": f"Bearer {client.editor_token}"}  # type: ignore[attr-defined]


def seed_state(client: TestClient) -> None:
    client.put(
        "/api/store/scholarflow_state_v2",
        json={
            "value": {
                "topics": [{"id": "top_edu", "name": "教育測量", "keywords": ["IRT"], "description": "效度"}],
                "papers": [],
                "docs": [{"id": "doc1", "title": "草稿", "paragraphs": []}],
                "projects": {"top_edu": {"topicId": "top_edu", "phase": "scoping", "notes": "舊備註", "milestones": [], "methodFlow": {"title": "路線", "nodes": [], "edges": []}}},
                "boards": [{"id": "brd_keep", "name": "自由草圖畫布 1", "elements": [{"id": "el1", "type": "text", "text": "潛在構念 θ"}]}],
                "excalidrawRecords": [],
                "rebuttals": [],
                "manuscripts": [],
                "calendarEvents": [],
                "aiConfig": {"mode": "local", "apiKey": "should-stay"},
            }
        },
    )
    client.put("/api/store/scholarflow_ai_config_v1", json={"value": {"apiKey": "secret-browser-key"}})
    client.put("/api/store/scholarflow_gist_sync_v1", json={"value": {"token": "gist-secret"}})


def test_editor_rejects_missing_and_wrong_token(client: TestClient):
    assert client.get("/api/editor/projects").status_code == 401
    assert client.get("/api/editor/projects", headers={"Authorization": "Bearer wrong-token"}).status_code == 401
    assert client.put("/api/editor/language", json={"lang": "en"}).status_code == 401


def test_editor_hides_secret_keys(client: TestClient):
    seed_state(client)
    listing = client.get("/api/editor", headers=auth(client))
    assert listing.status_code == 200
    body = listing.json()
    assert "scholarflow_ai_config_v1" in body["secret_keys_blocked"]
    assert "secret-browser-key" not in listing.text
    assert "gist-secret" not in listing.text
    assert client.get("/api/editor/scholarflow_ai_config_v1", headers=auth(client)).status_code == 404


def test_create_and_edit_note_and_project_field(client: TestClient):
    seed_state(client)
    created = client.post(
        "/api/editor/items",
        headers=auth(client),
        json={"itemType": "note", "title": "API 筆記", "content": "第一版", "tags": ["方法"], "noteType": "組會準備"},
    )
    assert created.status_code == 200
    assert created.json()["record"]["noteType"] == "組會準備"
    note_id = created.json()["record"]["id"]
    assert created.json()["snapshot_id"]

    edited = client.patch(
        f"/api/editor/items/{note_id}",
        headers=auth(client),
        json={"title": "API 筆記已改", "content": "第二版"},
    )
    assert edited.status_code == 200
    assert edited.json()["record"]["title"] == "API 筆記已改"

    stored = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    assert stored[0]["title"] == "API 筆記已改"
    assert stored[0]["content"] == "第二版"

    patched = client.patch(
        "/api/editor/projects/top_edu",
        headers=auth(client),
        json={"notes": "由 AI 更新的專案備註", "phase": "reading"},
    )
    assert patched.status_code == 200
    assert patched.json()["record"]["notes"] == "由 AI 更新的專案備註"
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    assert state["projects"]["top_edu"]["notes"] == "由 AI 更新的專案備註"
    assert state["projects"]["top_edu"]["phase"] == "reading"
    assert state["topics"][0]["name"] == "教育測量"
    assert state["boards"][0]["elements"][0]["text"] == "潛在構念 θ"
    assert state["aiConfig"]["apiKey"] == "should-stay"


def test_language_change_does_not_touch_canvas(client: TestClient):
    seed_state(client)
    before = client.get("/api/store/scholarflow_state_v2").json()["value"]
    changed = client.put("/api/editor/language", headers=auth(client), json={"lang": "en"})
    assert changed.status_code == 200
    assert changed.json()["lang"] == "en"
    assert client.get("/api/store/scholarflow_lang_v1").json()["value"] == "en"
    after = client.get("/api/store/scholarflow_state_v2").json()["value"]
    assert after["boards"] == before["boards"]
    assert after["topics"] == before["topics"]
    assert after["projects"] == before["projects"]


def test_sync_status_omits_secret_values(client: TestClient):
    seed_state(client)
    status = client.get("/api/sync/status")
    assert status.status_code == 200
    body = status.json()
    assert "scholarflow_ai_config_v1" not in body["keys"]
    assert "scholarflow_gist_sync_v1" not in body["keys"]
    assert "scholarflow_state_v2" in body["keys"]


def test_item_write_keeps_records_that_fail_normalize(client: TestClient):
    seed_state(client)
    leftover = {"id": "raw_keep", "itemType": "note", "extra": "keep-me"}
    client.put(
        "/api/store/scholarflow_unified_items_v1",
        json={"value": [leftover, {"id": "nte_old", "itemType": "note", "title": "舊筆記", "content": "原文"}]},
    )
    edited = client.patch(
        "/api/editor/items/nte_old",
        headers=auth(client),
        json={"content": "改過"},
    )
    assert edited.status_code == 200
    stored = client.get("/api/store/scholarflow_unified_items_v1").json()["value"]
    assert any(item.get("id") == "raw_keep" and item.get("extra") == "keep-me" for item in stored)
    assert any(item.get("id") == "nte_old" and item.get("content") == "改過" for item in stored)


def test_board_canvas_can_receive_tags(client: TestClient):
    seed_state(client)
    tagged = client.put(
        "/api/editor/tags/canvas/brd_keep",
        headers=auth(client),
        json={"tags": ["草圖"]},
    )
    assert tagged.status_code == 200
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    assert state["boards"][0]["tags"] == ["草圖"]
    assert state["boards"][0]["elements"][0]["text"] == "潛在構念 θ"


def test_store_put_uses_server_timestamp(client: TestClient):
    future = 9_999_999_999_999
    put = client.put(
        "/api/store/scholarflow_lang_v1",
        json={"value": "zh-Hant", "updated_at": future},
    )
    assert put.status_code == 200
    assert put.json()["updated_at"] < future
    changed = client.put("/api/editor/language", headers=auth(client), json={"lang": "en"})
    assert changed.status_code == 200
    assert changed.json()["updated_at"] >= put.json()["updated_at"]


def test_overlapping_project_writes_keep_both_fields(client: TestClient):
    import threading

    seed_state(client)
    errors = []

    def write(field, value):
        try:
            res = client.patch(
                "/api/editor/projects/top_edu",
                headers=auth(client),
                json={field: value},
            )
            if res.status_code != 200:
                errors.append(res.text)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))

    threads = [
        threading.Thread(target=write, args=("notes", "並行備註")),
        threading.Thread(target=write, args=("targetVenue", "並行期刊")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    state = client.get("/api/store/scholarflow_state_v2").json()["value"]
    assert state["projects"]["top_edu"]["notes"] == "並行備註"
    assert state["projects"]["top_edu"]["targetVenue"] == "並行期刊"
