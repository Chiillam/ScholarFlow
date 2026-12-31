"""Record-level editor over ScholarFlow SQLite blobs.

Each write loads the current blob, changes one record, snapshots, then saves
the blob back through kv_put. Secret browser keys are never read or written.
"""
from __future__ import annotations

import copy
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException

from .database import create_snapshot, kv_get, kv_put, kv_write_lock

STATE_KEY = "scholarflow_state_v2"
ITEMS_KEY = "scholarflow_unified_items_v1"
INBOX_KEY = "scholarflow_inbox_v1"
CALENDAR_KEY = "scholarflow_calendar_v1"
LANG_KEY = "scholarflow_lang_v1"

SECRET_KEYS = {
    "scholarflow_ai_config_v1",
    "scholarflow_gist_sync_v1",
}

LANG_ZH = "zh-Hant"
LANG_EN = "en"
NOTE_TYPES = ("研究筆記", "會議紀錄", "文獻摘錄", "方法備忘", "靈感")
ITEM_TYPES = ("note", "todo", "inbox")
ITEM_STATUSES = ("open", "in_progress", "done", "archived")


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _row_value(key: str) -> Any:
    row = kv_get(key)
    return None if not row else row.get("value")


def load_state() -> Dict[str, Any]:
    raw = _row_value(STATE_KEY)
    state = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    state.setdefault("topics", [])
    state.setdefault("papers", [])
    state.setdefault("docs", [])
    state.setdefault("projects", {})
    state.setdefault("rebuttals", [])
    state.setdefault("manuscripts", [])
    state.setdefault("draftTemplates", [])
    state.setdefault("boards", [])
    state.setdefault("excalidrawRecords", [])
    state.setdefault("calendarEvents", [])
    if not isinstance(state["topics"], list):
        state["topics"] = []
    if not isinstance(state["papers"], list):
        state["papers"] = []
    if not isinstance(state["docs"], list):
        state["docs"] = []
    if not isinstance(state["projects"], dict):
        state["projects"] = {}
    if not isinstance(state["rebuttals"], list):
        state["rebuttals"] = []
    if not isinstance(state["manuscripts"], list):
        state["manuscripts"] = []
    if not isinstance(state["boards"], list):
        state["boards"] = []
    if not isinstance(state["excalidrawRecords"], list):
        state["excalidrawRecords"] = []
    if not isinstance(state["calendarEvents"], list):
        state["calendarEvents"] = []
    if not state["docs"]:
        state["docs"] = [{"id": "doc_main", "title": "寫作段落庫", "updatedAt": now_ms(), "paragraphs": []}]
    for doc in state["docs"]:
        if not isinstance(doc.get("paragraphs"), list):
            doc["paragraphs"] = []
    return state


def public_state_meta(state: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "topic_count": len(state.get("topics") or []),
        "paper_count": len(state.get("papers") or []),
        "paragraph_count": sum(len(d.get("paragraphs") or []) for d in (state.get("docs") or [])),
        "manuscript_count": len(state.get("manuscripts") or []),
        "rebuttal_count": len(state.get("rebuttals") or []),
        "canvas_count": len(state.get("boards") or []) + len(state.get("excalidrawRecords") or []),
        "calendar_count": len(state.get("calendarEvents") or []),
    }


def save_state(state: Dict[str, Any], label: str) -> Dict[str, Any]:
    snap = create_snapshot(label=label, source="editor", write_file=True)
    # Never persist a rewritten aiConfig through the editor. Keep whatever the
    # blob already had so a record edit cannot clobber browser AI settings.
    previous = _row_value(STATE_KEY)
    if isinstance(previous, dict) and "aiConfig" in previous:
        state["aiConfig"] = previous["aiConfig"]
    elif "aiConfig" in state:
        state.pop("aiConfig", None)
    ts = kv_put(STATE_KEY, state)
    return {"snapshot_id": snap["id"], "updated_at": ts}


def load_items_raw() -> List[Any]:
    raw = _row_value(ITEMS_KEY)
    return copy.deepcopy(raw) if isinstance(raw, list) else []


def load_items() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in load_items_raw():
        if not isinstance(item, dict):
            continue
        norm = normalize_item(item)
        if norm:
            out.append(norm)
    return out


def save_items(items: List[Any], label: str) -> Dict[str, Any]:
    snap = create_snapshot(label=label, source="editor", write_file=True)
    ts = kv_put(ITEMS_KEY, items)
    inbox = [item for item in items if isinstance(item, dict) and item.get("itemType") == "inbox"]
    kv_put(INBOX_KEY, inbox)
    return {"snapshot_id": snap["id"], "updated_at": ts}


def normalize_tags(raw: Any) -> List[str]:
    if isinstance(raw, str):
        parts = raw.replace("，", ",").split(",")
    elif isinstance(raw, list):
        parts = raw
    else:
        parts = []
    out: List[str] = []
    for part in parts:
        tag = str(part or "").strip().lstrip("#")
        if tag and tag not in out:
            out.append(tag)
    return out


def normalize_item(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    item_type = raw.get("itemType") if raw.get("itemType") in ITEM_TYPES else "inbox"
    title = str(raw.get("title") or raw.get("text") or "").strip()
    if not title:
        return None
    content = str(raw.get("content") or raw.get("notes") or "").strip()
    status = raw.get("status") if raw.get("status") in ITEM_STATUSES else "open"
    note_type = str(raw.get("noteType") or "")
    if item_type == "note" and note_type not in NOTE_TYPES:
        note_type = "研究筆記"
    return {
        "id": str(raw.get("id") or new_id("itm")),
        "itemType": item_type,
        "title": title,
        "text": title,
        "content": content,
        "notes": content,
        "status": status,
        "processed": status in {"done", "archived"},
        "priority": raw.get("priority") if raw.get("priority") in {"high", "medium", "low"} else "medium",
        "dueDate": str(raw.get("dueDate") or ""),
        "topicId": str(raw.get("topicId") or ""),
        "noteType": note_type if item_type == "note" else str(raw.get("noteType") or ""),
        "tags": normalize_tags(raw.get("tags")),
        "links": raw.get("links") if isinstance(raw.get("links"), list) else [],
        "pinned": bool(raw.get("pinned")),
        "kindHint": str(raw.get("kindHint") or item_type),
        "resultNote": str(raw.get("resultNote") or ""),
        "href": str(raw.get("href") or ""),
        "createdAt": int(raw.get("createdAt") or now_ms()),
        "updatedAt": int(raw.get("updatedAt") or raw.get("createdAt") or now_ms()),
    }


def ensure_project(state: Dict[str, Any], topic_id: str) -> Dict[str, Any]:
    projects = state["projects"]
    proj = projects.get(topic_id)
    if not isinstance(proj, dict):
        proj = {}
        projects[topic_id] = proj
    proj.setdefault("topicId", topic_id)
    proj.setdefault("phase", "scoping")
    proj.setdefault("priority", "medium")
    proj.setdefault("targetVenue", "")
    proj.setdefault("deadline", "")
    proj.setdefault("goalWords", 3000)
    proj.setdefault("notes", "")
    proj.setdefault("milestones", [])
    proj.setdefault("experiments", [])
    proj.setdefault("venues", [])
    proj.setdefault("qaBank", [])
    proj.setdefault("knowledgeItems", [])
    if not isinstance(proj.get("methodFlow"), dict):
        proj["methodFlow"] = {"title": "", "nodes": [], "edges": []}
    proj["methodFlow"].setdefault("nodes", [])
    proj["methodFlow"].setdefault("edges", [])
    return proj


def find_topic(state: Dict[str, Any], topic_id: str) -> Dict[str, Any]:
    for topic in state["topics"]:
        if str(topic.get("id")) == topic_id:
            return topic
    raise HTTPException(status_code=404, detail="找不到研究專案")


def project_view(state: Dict[str, Any], topic: Dict[str, Any]) -> Dict[str, Any]:
    proj = ensure_project(state, str(topic.get("id")))
    return {
        "id": topic.get("id"),
        "name": topic.get("name"),
        "keywords": topic.get("keywords") or [],
        "description": topic.get("description") or "",
        "colorVar": topic.get("colorVar") or "",
        "phase": proj.get("phase"),
        "priority": proj.get("priority"),
        "targetVenue": proj.get("targetVenue") or "",
        "deadline": proj.get("deadline") or "",
        "goalWords": proj.get("goalWords"),
        "notes": proj.get("notes") or "",
        "milestone_count": len(proj.get("milestones") or []),
        "tags": topic.get("keywords") or [],
    }


def apply_patch(target: Dict[str, Any], patch: Dict[str, Any], allowed: Tuple[str, ...]) -> Dict[str, Any]:
    for key in allowed:
        if key in patch and patch[key] is not None:
            target[key] = patch[key]
    return target


def mutate_state(label: str, mutator: Callable[[Dict[str, Any]], Any]) -> Tuple[Any, Dict[str, Any]]:
    with kv_write_lock:
        state = load_state()
        result = mutator(state)
        meta = save_state(state, label)
        return result, meta


def mutate_items(label: str, mutator: Callable[[List[Any]], Any]) -> Tuple[Any, Dict[str, Any]]:
    with kv_write_lock:
        items = load_items_raw()
        result = mutator(items)
        meta = save_items(items, label)
        return result, meta


def get_language() -> str:
    raw = _row_value(LANG_KEY)
    if raw == LANG_EN or raw == "en-US":
        return LANG_EN
    return LANG_ZH


def set_language(lang: str) -> Dict[str, Any]:
    value = LANG_EN if str(lang).strip() in {LANG_EN, "en-US"} else LANG_ZH
    with kv_write_lock:
        snap = create_snapshot(label=f"AI editor language → {value}", source="editor", write_file=True)
        ts = kv_put(LANG_KEY, value)
    return {"lang": value, "snapshot_id": snap["id"], "updated_at": ts}


def list_tags() -> List[Dict[str, Any]]:
    counts: Dict[str, int] = {}

    def add(tags: Any) -> None:
        for tag in normalize_tags(tags):
            counts[tag] = counts.get(tag, 0) + 1

    state = load_state()
    for topic in state["topics"]:
        add(topic.get("keywords"))
    for paper in state["papers"]:
        add(paper.get("tags"))
    for doc in state["docs"]:
        for para in doc.get("paragraphs") or []:
            add(para.get("tags"))
    for rec in state["excalidrawRecords"]:
        add(rec.get("tags"))
    for board in state["boards"]:
        add(board.get("tags"))
    for event in state["calendarEvents"]:
        add(event.get("tags"))
    for item in load_items():
        add(item.get("tags"))
    return [{"tag": tag, "count": counts[tag]} for tag in sorted(counts)]


def find_tagged_record(kind: str, record_id: str) -> Tuple[str, Dict[str, Any], Callable[[], Dict[str, Any]]]:
    """Return (storage, record, saver-prep). Caller mutates record then saves."""
    kind = kind.strip().lower()
    if kind in {"note", "todo", "inbox", "item"}:
        items = load_items()
        for item in items:
            if item.get("id") == record_id and (kind == "item" or item.get("itemType") == kind):
                return "items", item, lambda: None
        raise HTTPException(status_code=404, detail="找不到該筆記／待辦／收件匣項目")
    state = load_state()
    if kind in {"project", "topic"}:
        topic = find_topic(state, record_id)
        return "state", topic, lambda: None
    if kind == "paper":
        for paper in state["papers"]:
            if paper.get("id") == record_id:
                return "state", paper, lambda: None
    if kind == "paragraph":
        for doc in state["docs"]:
            for para in doc.get("paragraphs") or []:
                if para.get("id") == record_id:
                    return "state", para, lambda: None
    if kind == "canvas":
        for rec in state["excalidrawRecords"]:
            if rec.get("id") == record_id:
                return "state", rec, lambda: None
        for board in state["boards"]:
            if board.get("id") == record_id:
                return "state", board, lambda: None
    if kind == "calendar":
        for event in state["calendarEvents"]:
            if event.get("id") == record_id:
                return "state", event, lambda: None
    raise HTTPException(status_code=404, detail="找不到可加標籤的紀錄")


def set_record_tags(kind: str, record_id: str, tags: List[str]) -> Dict[str, Any]:
    kind = kind.strip().lower()
    clean = normalize_tags(tags)
    if kind in {"note", "todo", "inbox", "item"}:
        def edit(items: List[Dict[str, Any]]) -> Dict[str, Any]:
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("id") == record_id and (kind == "item" or item.get("itemType") == kind):
                    item["tags"] = clean
                    item["updatedAt"] = now_ms()
                    return item
            raise HTTPException(status_code=404, detail="找不到該筆記／待辦／收件匣項目")

        record, meta = mutate_items(f"AI editor tags {kind}:{record_id}", edit)
        return {"record": record, **meta}

    def edit_state(state: Dict[str, Any]) -> Dict[str, Any]:
        if kind in {"project", "topic"}:
            topic = find_topic(state, record_id)
            topic["keywords"] = clean
            return topic
        if kind == "paper":
            for paper in state["papers"]:
                if paper.get("id") == record_id:
                    paper["tags"] = clean
                    return paper
        if kind == "paragraph":
            for doc in state["docs"]:
                for para in doc.get("paragraphs") or []:
                    if para.get("id") == record_id:
                        para["tags"] = clean
                        return para
        if kind == "canvas":
            for rec in state["excalidrawRecords"]:
                if rec.get("id") == record_id:
                    rec["tags"] = clean
                    rec["updatedAt"] = now_ms()
                    return rec
            for board in state["boards"]:
                if board.get("id") == record_id:
                    board["tags"] = clean
                    board["updatedAt"] = now_ms()
                    return board
        if kind == "calendar":
            for event in state["calendarEvents"]:
                if event.get("id") == record_id:
                    event["tags"] = clean
                    return event
        raise HTTPException(status_code=404, detail="找不到可加標籤的紀錄")

    record, meta = mutate_state(f"AI editor tags {kind}:{record_id}", edit_state)
    return {"record": record, **meta}


def sync_calendar_fallback(state: Dict[str, Any]) -> None:
    kv_put(CALENDAR_KEY, {"events": state.get("calendarEvents") or []})
