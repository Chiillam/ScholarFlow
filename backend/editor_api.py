"""Token-protected record editor routes for local AI clients."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .database import kv_get_all
from .editor_auth import require_editor_token
from .editor_service import (
    CALENDAR_KEY,
    ITEMS_KEY,
    LANG_KEY,
    SECRET_KEYS,
    STATE_KEY,
    apply_patch,
    ensure_project,
    find_topic,
    get_language,
    list_tags,
    load_items,
    load_state,
    mutate_items,
    mutate_state,
    new_id,
    normalize_item,
    normalize_tags,
    now_ms,
    project_view,
    public_state_meta,
    set_language,
    set_record_tags,
    sync_calendar_fallback,
)

router = APIRouter(prefix="/api/editor", tags=["editor"], dependencies=[Depends(require_editor_token)])


class LanguagePayload(BaseModel):
    lang: str


class TagsPayload(BaseModel):
    tags: List[str] = Field(default_factory=list)


class ProjectCreate(BaseModel):
    name: str
    description: str = ""
    keywords: List[str] = Field(default_factory=list)
    phase: str = "scoping"
    deadline: str = ""
    notes: str = ""
    targetVenue: str = ""


class ProjectPatch(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    keywords: Optional[List[str]] = None
    phase: Optional[str] = None
    deadline: Optional[str] = None
    notes: Optional[str] = None
    targetVenue: Optional[str] = None
    priority: Optional[str] = None
    goalWords: Optional[int] = None


class MilestonePayload(BaseModel):
    title: Optional[str] = None
    phase: Optional[str] = None
    dueDate: Optional[str] = None
    status: Optional[str] = None
    note: Optional[str] = None


class MethodNodePayload(BaseModel):
    label: Optional[str] = None
    sub: Optional[str] = None
    status: Optional[str] = None
    tools: Optional[str] = None
    deliverable: Optional[str] = None
    notes: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None


class MethodFlowPayload(BaseModel):
    title: Optional[str] = None
    nodes: Optional[List[Dict[str, Any]]] = None
    edges: Optional[List[Dict[str, Any]]] = None


class ItemPayload(BaseModel):
    itemType: Optional[str] = None
    title: Optional[str] = None
    content: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[str] = None
    dueDate: Optional[str] = None
    topicId: Optional[str] = None
    noteType: Optional[str] = None
    tags: Optional[List[str]] = None
    pinned: Optional[bool] = None


class CanvasPayload(BaseModel):
    name: Optional[str] = None
    tags: Optional[List[str]] = None
    topicId: Optional[str] = None
    kind: Optional[str] = None
    board: Optional[Dict[str, Any]] = None
    scene: Optional[Dict[str, Any]] = None


class PaperPayload(BaseModel):
    title: Optional[str] = None
    citeKey: Optional[str] = None
    authors: Optional[List[str]] = None
    year: Optional[int] = None
    venue: Optional[str] = None
    doi: Optional[str] = None
    status: Optional[str] = None
    tags: Optional[List[str]] = None
    topicIds: Optional[List[str]] = None
    abstract: Optional[str] = None
    starred: Optional[bool] = None


class ParagraphPayload(BaseModel):
    label: Optional[str] = None
    role: Optional[str] = None
    topicId: Optional[str] = None
    text: Optional[str] = None
    status: Optional[str] = None
    tags: Optional[List[str]] = None
    docId: Optional[str] = None


class ManuscriptPayload(BaseModel):
    title: Optional[str] = None
    citeStyle: Optional[str] = None
    targetWords: Optional[int] = None
    keywords: Optional[List[str]] = None
    status: Optional[str] = None


class RebuttalPayload(BaseModel):
    title: Optional[str] = None
    venue: Optional[str] = None
    dueDate: Optional[str] = None
    status: Optional[str] = None
    comments: Optional[List[Dict[str, Any]]] = None


class CalendarPayload(BaseModel):
    title: Optional[str] = None
    date: Optional[str] = None
    time: Optional[str] = None
    tags: Optional[List[str]] = None
    topicId: Optional[str] = None
    note: Optional[str] = None
    done: Optional[bool] = None


def _ok(record: Any, meta: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": True, "record": record, **meta}


@router.get("")
def editor_index() -> Dict[str, Any]:
    state = load_state()
    return {
        "ok": True,
        "language": get_language(),
        "state": public_state_meta(state),
        "item_count": len(load_items()),
        "resources": [
            "language",
            "projects",
            "milestones",
            "method-flow",
            "items",
            "canvases",
            "tags",
            "papers",
            "paragraphs",
            "manuscripts",
            "rebuttals",
            "calendar",
        ],
        "secret_keys_blocked": sorted(SECRET_KEYS),
    }


@router.get("/language")
def editor_get_language() -> Dict[str, Any]:
    return {"lang": get_language()}


@router.put("/language")
def editor_put_language(payload: LanguagePayload) -> Dict[str, Any]:
    # Language writes only scholarflow_lang_v1. Research blobs stay untouched.
    return {"ok": True, **set_language(payload.lang)}


@router.get("/projects")
def editor_list_projects() -> Dict[str, Any]:
    state = load_state()
    return {"projects": [project_view(state, topic) for topic in state["topics"]]}


@router.post("/projects")
def editor_create_project(payload: ProjectCreate) -> Dict[str, Any]:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="專案名稱不可空白")

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        topic_id = new_id("top")
        topic = {
            "id": topic_id,
            "name": name,
            "keywords": normalize_tags(payload.keywords),
            "description": payload.description,
            "colorVar": "--chart-1",
        }
        state["topics"].append(topic)
        proj = ensure_project(state, topic_id)
        proj["phase"] = payload.phase or "scoping"
        proj["deadline"] = payload.deadline
        proj["notes"] = payload.notes or payload.description
        proj["targetVenue"] = payload.targetVenue
        return project_view(state, topic)

    record, meta = mutate_state(f"AI editor create project {name}", edit)
    return _ok(record, meta)


@router.get("/projects/{topic_id}")
def editor_get_project(topic_id: str) -> Dict[str, Any]:
    state = load_state()
    topic = find_topic(state, topic_id)
    proj = ensure_project(state, topic_id)
    view = project_view(state, topic)
    view["project"] = {
        "milestones": proj.get("milestones") or [],
        "methodFlow": proj.get("methodFlow") or {},
        "experiments": proj.get("experiments") or [],
        "venues": proj.get("venues") or [],
        "qaBank": proj.get("qaBank") or [],
    }
    return {"project": view}


@router.patch("/projects/{topic_id}")
def editor_patch_project(topic_id: str, payload: ProjectPatch) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        topic = find_topic(state, topic_id)
        proj = ensure_project(state, topic_id)
        if "name" in patch:
            topic["name"] = str(patch["name"]).strip() or topic.get("name")
        if "description" in patch:
            topic["description"] = patch["description"]
        if "keywords" in patch:
            topic["keywords"] = normalize_tags(patch["keywords"])
        apply_patch(proj, patch, ("phase", "deadline", "notes", "targetVenue", "priority", "goalWords"))
        return project_view(state, topic)

    record, meta = mutate_state(f"AI editor update project {topic_id}", edit)
    return _ok(record, meta)


@router.delete("/projects/{topic_id}")
def editor_delete_project(topic_id: str) -> Dict[str, Any]:
    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        find_topic(state, topic_id)
        state["topics"] = [t for t in state["topics"] if t.get("id") != topic_id]
        state["projects"].pop(topic_id, None)
        return {"id": topic_id, "deleted": True}

    record, meta = mutate_state(f"AI editor delete project {topic_id}", edit)
    return _ok(record, meta)


@router.get("/projects/{topic_id}/milestones")
def editor_list_milestones(topic_id: str) -> Dict[str, Any]:
    state = load_state()
    find_topic(state, topic_id)
    proj = ensure_project(state, topic_id)
    return {"milestones": proj.get("milestones") or []}


@router.post("/projects/{topic_id}/milestones")
def editor_create_milestone(topic_id: str, payload: MilestonePayload) -> Dict[str, Any]:
    title = str(payload.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="里程碑標題不可空白")

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        find_topic(state, topic_id)
        proj = ensure_project(state, topic_id)
        ms = {
            "id": new_id("ms"),
            "title": title,
            "phase": payload.phase or proj.get("phase") or "scoping",
            "dueDate": payload.dueDate or "",
            "status": payload.status if payload.status in {"todo", "in_progress", "done"} else "todo",
            "note": payload.note or "",
        }
        proj["milestones"].append(ms)
        return ms

    record, meta = mutate_state(f"AI editor create milestone {topic_id}", edit)
    return _ok(record, meta)


@router.patch("/projects/{topic_id}/milestones/{milestone_id}")
def editor_patch_milestone(topic_id: str, milestone_id: str, payload: MilestonePayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        find_topic(state, topic_id)
        proj = ensure_project(state, topic_id)
        for ms in proj["milestones"]:
            if ms.get("id") == milestone_id:
                apply_patch(ms, patch, ("title", "phase", "dueDate", "status", "note"))
                return ms
        raise HTTPException(status_code=404, detail="找不到里程碑")

    record, meta = mutate_state(f"AI editor update milestone {milestone_id}", edit)
    return _ok(record, meta)


@router.delete("/projects/{topic_id}/milestones/{milestone_id}")
def editor_delete_milestone(topic_id: str, milestone_id: str) -> Dict[str, Any]:
    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        find_topic(state, topic_id)
        proj = ensure_project(state, topic_id)
        before = len(proj["milestones"])
        proj["milestones"] = [ms for ms in proj["milestones"] if ms.get("id") != milestone_id]
        if len(proj["milestones"]) == before:
            raise HTTPException(status_code=404, detail="找不到里程碑")
        return {"id": milestone_id, "deleted": True}

    record, meta = mutate_state(f"AI editor delete milestone {milestone_id}", edit)
    return _ok(record, meta)


@router.get("/projects/{topic_id}/method-flow")
def editor_get_method_flow(topic_id: str) -> Dict[str, Any]:
    state = load_state()
    find_topic(state, topic_id)
    return {"methodFlow": ensure_project(state, topic_id).get("methodFlow")}


@router.patch("/projects/{topic_id}/method-flow")
def editor_patch_method_flow(topic_id: str, payload: MethodFlowPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        find_topic(state, topic_id)
        flow = ensure_project(state, topic_id)["methodFlow"]
        apply_patch(flow, patch, ("title", "nodes", "edges"))
        return flow

    record, meta = mutate_state(f"AI editor update method flow {topic_id}", edit)
    return _ok(record, meta)


@router.post("/projects/{topic_id}/method-flow/nodes")
def editor_create_method_node(topic_id: str, payload: MethodNodePayload) -> Dict[str, Any]:
    label = str(payload.label or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="方法步驟名稱不可空白")

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        find_topic(state, topic_id)
        flow = ensure_project(state, topic_id)["methodFlow"]
        node = {
            "id": new_id("mn"),
            "label": label,
            "sub": payload.sub or "",
            "status": payload.status or "todo",
            "tools": payload.tools or "",
            "deliverable": payload.deliverable or "",
            "notes": payload.notes or "",
            "x": payload.x if payload.x is not None else 120,
            "y": payload.y if payload.y is not None else 120,
        }
        flow["nodes"].append(node)
        return node

    record, meta = mutate_state(f"AI editor create method node {topic_id}", edit)
    return _ok(record, meta)


@router.patch("/projects/{topic_id}/method-flow/nodes/{node_id}")
def editor_patch_method_node(topic_id: str, node_id: str, payload: MethodNodePayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        find_topic(state, topic_id)
        flow = ensure_project(state, topic_id)["methodFlow"]
        for node in flow["nodes"]:
            if node.get("id") == node_id:
                apply_patch(node, patch, ("label", "sub", "status", "tools", "deliverable", "notes", "x", "y"))
                return node
        raise HTTPException(status_code=404, detail="找不到方法步驟")

    record, meta = mutate_state(f"AI editor update method node {node_id}", edit)
    return _ok(record, meta)


@router.get("/items")
def editor_list_items(item_type: Optional[str] = Query(default=None, alias="itemType")) -> Dict[str, Any]:
    items = load_items()
    if item_type:
        items = [item for item in items if item.get("itemType") == item_type]
    return {"items": items}


@router.post("/items")
def editor_create_item(payload: ItemPayload) -> Dict[str, Any]:
    raw = payload.model_dump(exclude_unset=True)
    raw.setdefault("itemType", "note")
    item = normalize_item({**raw, "id": new_id("nte" if raw.get("itemType") == "note" else "itm")})
    if not item:
        raise HTTPException(status_code=400, detail="標題不可空白")

    def edit(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        items.insert(0, item)
        return item

    record, meta = mutate_items(f"AI editor create {item['itemType']}", edit)
    return _ok(record, meta)


@router.get("/items/{item_id}")
def editor_get_item(item_id: str) -> Dict[str, Any]:
    for item in load_items():
        if item.get("id") == item_id:
            return {"item": item}
    raise HTTPException(status_code=404, detail="找不到項目")


@router.patch("/items/{item_id}")
def editor_patch_item(item_id: str, payload: ItemPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        for idx, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != item_id:
                continue
            merged = {**item, **patch, "id": item_id, "updatedAt": now_ms()}
            if "tags" in patch:
                merged["tags"] = normalize_tags(patch["tags"])
            norm = normalize_item(merged)
            if not norm:
                raise HTTPException(status_code=400, detail="標題不可空白")
            items[idx] = norm
            return norm
        raise HTTPException(status_code=404, detail="找不到項目")

    record, meta = mutate_items(f"AI editor update item {item_id}", edit)
    return _ok(record, meta)


@router.delete("/items/{item_id}")
def editor_delete_item(item_id: str) -> Dict[str, Any]:
    def edit(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        kept = [item for item in items if not (isinstance(item, dict) and item.get("id") == item_id)]
        if len(kept) == len(items):
            raise HTTPException(status_code=404, detail="找不到項目")
        items[:] = kept
        return {"id": item_id, "deleted": True}

    record, meta = mutate_items(f"AI editor delete item {item_id}", edit)
    return _ok(record, meta)


def _canvas_list(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for rec in state.get("excalidrawRecords") or []:
        out.append({
            "id": rec.get("id"),
            "source": "record",
            "kind": rec.get("kind") or "offline",
            "name": rec.get("name") or "",
            "tags": rec.get("tags") or [],
            "topicId": rec.get("topicId") or "",
            "updatedAt": rec.get("updatedAt"),
            "hasBoard": isinstance(rec.get("board"), dict),
            "hasScene": isinstance(rec.get("scene"), dict),
        })
    for board in state.get("boards") or []:
        out.append({
            "id": board.get("id"),
            "source": "board",
            "kind": "offline",
            "name": board.get("name") or "",
            "tags": board.get("tags") or [],
            "topicId": board.get("topicId") or "",
            "updatedAt": board.get("updatedAt"),
            "elementCount": len(board.get("elements") or []),
        })
    return out


def _find_canvas(state: Dict[str, Any], canvas_id: str) -> Dict[str, Any]:
    for rec in state.get("excalidrawRecords") or []:
        if rec.get("id") == canvas_id:
            return rec
    for board in state.get("boards") or []:
        if board.get("id") == canvas_id:
            return board
    raise HTTPException(status_code=404, detail="找不到畫布")


@router.get("/canvases")
def editor_list_canvases() -> Dict[str, Any]:
    return {"canvases": _canvas_list(load_state())}


@router.post("/canvases")
def editor_create_canvas(payload: CanvasPayload) -> Dict[str, Any]:
    name = str(payload.name or "").strip() or "未命名畫布"

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        rec = {
            "id": new_id("exr"),
            "kind": payload.kind if payload.kind in {"offline", "official"} else "offline",
            "name": name,
            "tags": normalize_tags(payload.tags),
            "topicId": payload.topicId or "",
            "createdAt": now_ms(),
            "updatedAt": now_ms(),
        }
        if rec["kind"] == "official":
            rec["scene"] = payload.scene or {"elements": [], "appState": {}}
        else:
            rec["board"] = payload.board or {"id": new_id("brd"), "name": name, "updatedAt": now_ms(), "elements": []}
        state["excalidrawRecords"].insert(0, rec)
        return rec

    record, meta = mutate_state(f"AI editor create canvas {name}", edit)
    return _ok(record, meta)


@router.get("/canvases/{canvas_id}")
def editor_get_canvas(canvas_id: str) -> Dict[str, Any]:
    return {"canvas": _find_canvas(load_state(), canvas_id)}


@router.patch("/canvases/{canvas_id}")
def editor_patch_canvas(canvas_id: str, payload: CanvasPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        canvas = _find_canvas(state, canvas_id)
        if "name" in patch:
            canvas["name"] = str(patch["name"]).strip() or canvas.get("name")
        if "tags" in patch:
            canvas["tags"] = normalize_tags(patch["tags"])
        if "topicId" in patch:
            canvas["topicId"] = patch["topicId"] or ""
        if "board" in patch and isinstance(patch["board"], dict):
            canvas["board"] = patch["board"]
        if "scene" in patch and isinstance(patch["scene"], dict):
            canvas["scene"] = patch["scene"]
        canvas["updatedAt"] = now_ms()
        return canvas

    record, meta = mutate_state(f"AI editor update canvas {canvas_id}", edit)
    return _ok(record, meta)


@router.delete("/canvases/{canvas_id}")
def editor_delete_canvas(canvas_id: str) -> Dict[str, Any]:
    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        before_r = len(state["excalidrawRecords"])
        before_b = len(state["boards"])
        state["excalidrawRecords"] = [r for r in state["excalidrawRecords"] if r.get("id") != canvas_id]
        state["boards"] = [b for b in state["boards"] if b.get("id") != canvas_id]
        if len(state["excalidrawRecords"]) == before_r and len(state["boards"]) == before_b:
            raise HTTPException(status_code=404, detail="找不到畫布")
        return {"id": canvas_id, "deleted": True}

    record, meta = mutate_state(f"AI editor delete canvas {canvas_id}", edit)
    return _ok(record, meta)


@router.get("/tags")
def editor_list_tags() -> Dict[str, Any]:
    return {"tags": list_tags()}


@router.put("/tags/{kind}/{record_id}")
def editor_put_tags(kind: str, record_id: str, payload: TagsPayload) -> Dict[str, Any]:
    result = set_record_tags(kind, record_id, payload.tags)
    return {"ok": True, **result}


@router.get("/papers")
def editor_list_papers() -> Dict[str, Any]:
    return {"papers": load_state().get("papers") or []}


@router.post("/papers")
def editor_create_paper(payload: PaperPayload) -> Dict[str, Any]:
    title = str(payload.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="文獻標題不可空白")

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        paper = {
            "id": new_id("p"),
            "citeKey": payload.citeKey or "",
            "title": title,
            "authors": payload.authors or [],
            "year": payload.year or 0,
            "venue": payload.venue or "",
            "doi": payload.doi or "",
            "status": payload.status or "inbox",
            "tags": normalize_tags(payload.tags),
            "topicIds": payload.topicIds or [],
            "abstract": payload.abstract or "",
            "starred": bool(payload.starred),
            "extract": {
                "researchQuestion": "",
                "methodology": "",
                "keyFindings": "",
                "limitations": "",
                "researchGap": "",
                "keyQuote": "",
            },
            "addedAt": now_ms(),
        }
        state["papers"].insert(0, paper)
        return paper

    record, meta = mutate_state(f"AI editor create paper {title}", edit)
    return _ok(record, meta)


@router.patch("/papers/{paper_id}")
def editor_patch_paper(paper_id: str, payload: PaperPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        for paper in state["papers"]:
            if paper.get("id") == paper_id:
                apply_patch(paper, patch, ("title", "citeKey", "authors", "year", "venue", "doi", "status", "topicIds", "abstract", "starred"))
                if "tags" in patch:
                    paper["tags"] = normalize_tags(patch["tags"])
                return paper
        raise HTTPException(status_code=404, detail="找不到文獻")

    record, meta = mutate_state(f"AI editor update paper {paper_id}", edit)
    return _ok(record, meta)


@router.delete("/papers/{paper_id}")
def editor_delete_paper(paper_id: str) -> Dict[str, Any]:
    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        before = len(state["papers"])
        state["papers"] = [p for p in state["papers"] if p.get("id") != paper_id]
        if len(state["papers"]) == before:
            raise HTTPException(status_code=404, detail="找不到文獻")
        return {"id": paper_id, "deleted": True}

    record, meta = mutate_state(f"AI editor delete paper {paper_id}", edit)
    return _ok(record, meta)


def _all_paragraphs(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for doc in state.get("docs") or []:
        for para in doc.get("paragraphs") or []:
            row = dict(para)
            row["docId"] = doc.get("id")
            out.append(row)
    return out


@router.get("/paragraphs")
def editor_list_paragraphs() -> Dict[str, Any]:
    return {"paragraphs": _all_paragraphs(load_state())}


@router.post("/paragraphs")
def editor_create_paragraph(payload: ParagraphPayload) -> Dict[str, Any]:
    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        doc = None
        if payload.docId:
            doc = next((d for d in state["docs"] if d.get("id") == payload.docId), None)
        if doc is None:
            doc = state["docs"][0]
        para = {
            "id": new_id("para"),
            "label": payload.label or f"P{len(doc['paragraphs']) + 1}",
            "role": payload.role or "文獻回顧",
            "topicId": payload.topicId or "",
            "secondaryTopicIds": [],
            "tags": normalize_tags(payload.tags),
            "status": payload.status or "構想草稿",
            "text": payload.text or "",
        }
        doc["paragraphs"].append(para)
        doc["updatedAt"] = now_ms()
        return para

    record, meta = mutate_state("AI editor create paragraph", edit)
    return _ok(record, meta)


@router.patch("/paragraphs/{para_id}")
def editor_patch_paragraph(para_id: str, payload: ParagraphPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        for doc in state["docs"]:
            for para in doc.get("paragraphs") or []:
                if para.get("id") == para_id:
                    apply_patch(para, patch, ("label", "role", "topicId", "text", "status"))
                    if "tags" in patch:
                        para["tags"] = normalize_tags(patch["tags"])
                    return para
        raise HTTPException(status_code=404, detail="找不到段落")

    record, meta = mutate_state(f"AI editor update paragraph {para_id}", edit)
    return _ok(record, meta)


@router.get("/manuscripts")
def editor_list_manuscripts() -> Dict[str, Any]:
    manuscripts = []
    for ms in load_state().get("manuscripts") or []:
        manuscripts.append({
            "id": ms.get("id"),
            "title": ms.get("title"),
            "citeStyle": ms.get("citeStyle"),
            "targetWords": ms.get("targetWords"),
            "keywords": ms.get("keywords") or [],
            "status": ms.get("status") or "",
            "section_count": len(ms.get("sections") or []),
        })
    return {"manuscripts": manuscripts}


@router.post("/manuscripts")
def editor_create_manuscript(payload: ManuscriptPayload) -> Dict[str, Any]:
    title = str(payload.title or "").strip() or "未命名初稿"

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        ms = {
            "id": new_id("man"),
            "title": title,
            "citeStyle": payload.citeStyle or "apa7",
            "targetWords": payload.targetWords or 6000,
            "keywords": normalize_tags(payload.keywords),
            "status": payload.status or "",
            "sections": [],
            "figuresTables": [],
            "checklist": [],
        }
        state["manuscripts"].insert(0, ms)
        state["activeManuscriptId"] = ms["id"]
        return ms

    record, meta = mutate_state(f"AI editor create manuscript {title}", edit)
    return _ok(record, meta)


@router.patch("/manuscripts/{manuscript_id}")
def editor_patch_manuscript(manuscript_id: str, payload: ManuscriptPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        for ms in state["manuscripts"]:
            if ms.get("id") == manuscript_id:
                apply_patch(ms, patch, ("title", "citeStyle", "targetWords", "status"))
                if "keywords" in patch:
                    ms["keywords"] = normalize_tags(patch["keywords"])
                return ms
        raise HTTPException(status_code=404, detail="找不到初稿")

    record, meta = mutate_state(f"AI editor update manuscript {manuscript_id}", edit)
    return _ok(record, meta)


@router.get("/rebuttals")
def editor_list_rebuttals() -> Dict[str, Any]:
    return {"rebuttals": load_state().get("rebuttals") or []}


@router.post("/rebuttals")
def editor_create_rebuttal(payload: RebuttalPayload) -> Dict[str, Any]:
    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        reb = {
            "id": new_id("rev"),
            "title": payload.title or "R1",
            "venue": payload.venue or "",
            "dueDate": payload.dueDate or "",
            "status": payload.status or "",
            "comments": payload.comments or [],
        }
        state["rebuttals"].append(reb)
        return reb

    record, meta = mutate_state("AI editor create rebuttal", edit)
    return _ok(record, meta)


@router.patch("/rebuttals/{rebuttal_id}")
def editor_patch_rebuttal(rebuttal_id: str, payload: RebuttalPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        for reb in state["rebuttals"]:
            if reb.get("id") == rebuttal_id:
                apply_patch(reb, patch, ("title", "venue", "dueDate", "status", "comments"))
                return reb
        raise HTTPException(status_code=404, detail="找不到審稿回覆")

    record, meta = mutate_state(f"AI editor update rebuttal {rebuttal_id}", edit)
    return _ok(record, meta)


@router.get("/calendar")
def editor_list_calendar() -> Dict[str, Any]:
    return {"events": load_state().get("calendarEvents") or []}


@router.post("/calendar")
def editor_create_calendar(payload: CalendarPayload) -> Dict[str, Any]:
    title = str(payload.title or "").strip()
    date = str(payload.date or "").strip()
    if not title or not date:
        raise HTTPException(status_code=400, detail="行程需要標題與日期")

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        event = {
            "id": new_id("cev"),
            "title": title,
            "date": date,
            "time": payload.time or "",
            "tags": normalize_tags(payload.tags) or ["自訂"],
            "topicId": payload.topicId or "",
            "note": payload.note or "",
            "done": bool(payload.done),
            "createdAt": now_ms(),
        }
        state["calendarEvents"].append(event)
        sync_calendar_fallback(state)
        return event

    record, meta = mutate_state(f"AI editor create calendar {title}", edit)
    return _ok(record, meta)


@router.patch("/calendar/{event_id}")
def editor_patch_calendar(event_id: str, payload: CalendarPayload) -> Dict[str, Any]:
    patch = payload.model_dump(exclude_unset=True)

    def edit(state: Dict[str, Any]) -> Dict[str, Any]:
        for event in state["calendarEvents"]:
            if event.get("id") == event_id:
                apply_patch(event, patch, ("title", "date", "time", "topicId", "note", "done"))
                if "tags" in patch:
                    event["tags"] = normalize_tags(patch["tags"])
                sync_calendar_fallback(state)
                return event
        raise HTTPException(status_code=404, detail="找不到行程")

    record, meta = mutate_state(f"AI editor update calendar {event_id}", edit)
    return _ok(record, meta)


def sync_status() -> Dict[str, Any]:
    store = kv_get_all()
    keys = {}
    revision = 0
    watch = {STATE_KEY, ITEMS_KEY, LANG_KEY, CALENDAR_KEY, "scholarflow_inbox_v1"}
    for key, row in store.items():
        if key in SECRET_KEYS:
            continue
        ts = int(row.get("updated_at") or 0)
        keys[key] = ts
        if key in watch:
            revision = max(revision, ts)
    return {"revision": revision, "keys": keys}
