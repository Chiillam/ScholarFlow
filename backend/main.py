"""ScholarFlow FastAPI Backend — Main Application & Static Frontend Host."""
from __future__ import annotations

import json
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import __version__
from .academic_service import lookup_paper, search_openalex, zotero_pull
from .similarity_graph import build_similarity_graph
from .graph_relations import build_graph_relations
from .graph_explore import find_bridge, idea_terms_for_seed, quantum_jump, seed_neighbours, surprise_paper
from .ai_proxy import ai_chat, ai_chat_stream, ai_organize_parsed_pdf
from .calendar_service import collect_all_events, generate_ics_feed
from .config import PROJECT_ROOT, get_public_settings, load_settings, save_settings
from .editor_api import router as editor_router
from .editor_api import sync_status
from .editor_auth import get_editor_token, token_path
from .vault import is_active, resume_if_configured, stop_watcher, vault_status
from .vault_api import router as vault_router
from .database import (
    create_snapshot,
    get_conn,
    get_db_stats,
    init_db,
    kv_bulk_put,
    kv_get,
    kv_get_all,
    kv_get_raw_map,
    kv_put,
    list_notifications,
    list_snapshots,
    list_weekly_reports,
    mark_notifications_read,
    restore_snapshot,
)
from .pdf_engine import (
    HAS_PYMUPDF,
    HAS_PYTESSERACT,
    extract_document_bytes,
    get_pdf_document,
    list_pdf_documents,
    persist_pdf_document,
)
from .rag_engine import get_rag_stats, index_pdf_pages, query_rag
from .scheduler_service import (
    generate_weekly_report,
    push_external_message,
    scan_upcoming_deadlines,
    scheduler,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    get_editor_token()
    scheduler.start()
    resume_if_configured()
    try:
        yield
    finally:
        stop_watcher()
        await scheduler.stop()


app = FastAPI(
    title="ScholarFlow Local Backend API",
    version=__version__,
    description="Python FastAPI backend for ScholarFlow: SQLite sync & snapshots, PyMuPDF multi-column/table PDF parsing, FTS5 full-text RAG, secure LLM proxy, CORS-free Crossref/OpenAlex/Zotero, .ics calendar feed, and scheduled backups/weekly reports.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(editor_router)
app.include_router(vault_router)


# -------------------- Pydantic Schemas --------------------

class StorePutPayload(BaseModel):
    value: Any
    updated_at: Optional[int] = None


class BulkStorePayload(BaseModel):
    items: Dict[str, Any]


class SnapshotCreatePayload(BaseModel):
    label: str = "手動快照"
    write_file: bool = True


class RagQueryPayload(BaseModel):
    query: str
    top_k: int = 6
    doc_ids: Optional[List[str]] = None
    include_library_papers: bool = True


class ChatMessage(BaseModel):
    role: str
    content: str


class AiChatPayload(BaseModel):
    messages: List[ChatMessage]
    use_rag: bool = True
    top_k: int = 6
    doc_ids: Optional[List[str]] = None
    temperature: float = 0.25


class TextOrganizePayload(BaseModel):
    raw_text: str
    filename: str = "pasted_paper.txt"
    topics: Optional[List[Dict[str, Any]]] = None


class MarkReadPayload(BaseModel):
    ids: Optional[List[str]] = None


class ReportGeneratePayload(BaseModel):
    push_external: bool = False


class ZoteroPullPayload(BaseModel):
    limit: int = 50
    merge_into_state: bool = True


class GraphRelationsPayload(BaseModel):
    nodes: List[Dict[str, Any]] = Field(default_factory=list)
    edges: List[Dict[str, Any]] = Field(default_factory=list)
    citation_edges: List[Dict[str, Any]] = Field(default_factory=list)


class GraphJumpPayload(BaseModel):
    seed_id: str = ""
    route: str = "cocite"
    field: str = "any"
    idea_term_ids: List[str] = Field(default_factory=list)
    tried_ids: List[str] = Field(default_factory=list)


class GraphBridgePayload(BaseModel):
    a_id: str = ""
    b_id: str = ""
    b_query: str = ""
    mode: str = "fewest"


class TestNotifyPayload(BaseModel):
    title: str = "ScholarFlow 後端通知測試"
    body: str = "恭喜！您的 ScholarFlow 本機 Python FastAPI 後端推播通道已正常連線。"


# -------------------- Health & Settings --------------------

@app.get("/api/health")
def api_health() -> Dict[str, Any]:
    pub = get_public_settings()
    return {
        "status": "ok",
        "version": __version__,
        "capabilities": {
            "sqlite_sync": True,
            "pymupdf": HAS_PYMUPDF,
            "ocr_tesseract": HAS_PYTESSERACT,
            "fts5_rag": True,
            "ics_calendar": True,
            "scheduler": True,
            "markdown_vault": True,
            "vault_active": is_active(),
            "ai_mode": pub.get("ai_mode", "local"),
            "llm_model": pub.get("llm_model", ""),
            "has_llm_api_key": pub.get("has_llm_api_key", False),
            "has_zotero": bool(pub.get("zotero_user_id") and pub.get("has_zotero_api_key")),
        },
        "stats": get_db_stats(),
        "rag": get_rag_stats(),
        "vault": {
            "active": vault_status().get("active"),
            "user_name": vault_status().get("user_name"),
            "path": vault_status().get("path"),
        },
    }


@app.get("/api/settings")
def api_get_settings() -> Dict[str, Any]:
    return {"settings": get_public_settings()}


@app.put("/api/settings")
def api_put_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    save_settings(patch)
    return {"ok": True, "settings": get_public_settings()}


# -------------------- 1. SQLite KV Sync & Versioned Snapshots --------------------

@app.get("/api/sync/status")
def api_sync_status() -> Dict[str, Any]:
    """Revision timestamps for the open hub. Values and secret keys are omitted."""
    return sync_status()


@app.get("/api/store")
def api_store_get_all() -> Dict[str, Any]:
    return {"store": kv_get_all()}


@app.put("/api/store")
def api_store_bulk_put(payload: BulkStorePayload) -> Dict[str, Any]:
    ts = kv_bulk_put(payload.items)
    return {"ok": True, "updated_at": ts, "count": len(payload.items)}


@app.get("/api/store/{key}")
def api_store_get(key: str) -> Dict[str, Any]:
    if not key.startswith("scholarflow_"):
        raise HTTPException(status_code=400, detail="Invalid key prefix")
    row = kv_get(key)
    if not row:
        return {"found": False, "key": key, "value": None}
    return {"found": True, **row}


@app.put("/api/store/{key}")
def api_store_put(key: str, payload: StorePutPayload) -> Dict[str, Any]:
    if not key.startswith("scholarflow_"):
        raise HTTPException(status_code=400, detail="Invalid key prefix")
    ts = kv_put(key, payload.value, payload.updated_at)
    return {"ok": True, "key": key, "updated_at": ts}


@app.get("/api/snapshots")
def api_list_snapshots(limit: int = Query(30, ge=1, le=100)) -> Dict[str, Any]:
    return {"snapshots": list_snapshots(limit=limit)}


@app.post("/api/snapshots")
def api_create_snapshot(payload: SnapshotCreatePayload) -> Dict[str, Any]:
    snap = create_snapshot(label=payload.label, source="manual", write_file=payload.write_file)
    return {"ok": True, "snapshot": snap}


@app.post("/api/snapshots/{snap_id}/restore")
def api_restore_snapshot(snap_id: str) -> Dict[str, Any]:
    res = restore_snapshot(snap_id)
    if not res:
        raise HTTPException(status_code=404, detail="找不到指定快照")
    return {"ok": True, **res}


@app.get("/api/snapshots/export")
def api_export_store() -> JSONResponse:
    raw_map = kv_get_raw_map()
    parsed = {}
    for k, v in raw_map.items():
        try:
            parsed[k] = json.loads(v)
        except json.JSONDecodeError:
            parsed[k] = v
    return JSONResponse(
        content={"version": __version__, "store": parsed},
        headers={"Content-Disposition": 'attachment; filename="scholarflow_sqlite_backup.json"'},
    )


# -------------------- 2. Professional PDF Extraction + AI-First Organization --------------------

@app.post("/api/pdf/parse")
async def api_pdf_parse(file: UploadFile = File(...)) -> Dict[str, Any]:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="檔案內容為空")
    filename = file.filename or "upload.pdf"
    parsed = extract_document_bytes(data, filename)
    return {"ok": True, "filename": filename, "parsed": parsed}


@app.post("/api/pdf/ai-organize")
async def api_pdf_ai_organize(
    file: UploadFile = File(...),
    topics_json: Optional[str] = Form(None),
) -> Dict[str, Any]:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="檔案內容為空")
    filename = file.filename or "upload.pdf"
    topics = None
    if topics_json:
        try:
            t = json.loads(topics_json)
            if isinstance(t, list):
                topics = t
        except json.JSONDecodeError:
            pass

    parsed = extract_document_bytes(data, filename)
    organized = await ai_organize_parsed_pdf(parsed, filename, topics=topics)
    saved = persist_pdf_document(data, filename, parsed, organized)
    chunks_indexed = await index_pdf_pages(
        doc_id=saved["id"],
        cite_key=organized.get("citeKey", ""),
        title=organized.get("title", filename),
        pages=parsed.get("pages") or [],
    )
    return {
        "ok": True,
        "doc_id": saved["id"],
        "pdf_url": f"/api/pdfs/{saved['id']}/file",
        "filename": filename,
        "rag_chunks_indexed": chunks_indexed,
        "parsed": {
            "parser_engine": parsed["parser_engine"],
            "page_count": parsed["page_count"],
            "char_count": len(parsed.get("raw_text") or ""),
            "table_count": len(parsed.get("tables") or []),
            "tables": parsed.get("tables") or [],
            "formulas": parsed.get("formulas") or [],
            "ocr_used": parsed.get("ocr_used", False),
            "ocr_hint": parsed.get("ocr_hint", ""),
            "raw_text": parsed.get("raw_text") or "",
        },
        "organized": organized,
    }


@app.post("/api/pdf/ai-organize-batch")
async def api_pdf_ai_organize_batch(
    files: List[UploadFile] = File(...),
    topics_json: Optional[str] = Form(None),
) -> Dict[str, Any]:
    """Batch process multiple PDF/TXT/MD files through PyMuPDF + AI Organizer + FTS5 RAG."""
    topics = None
    if topics_json:
        try:
            t = json.loads(topics_json)
            if isinstance(t, list):
                topics = t
        except json.JSONDecodeError:
            pass

    items: List[Dict[str, Any]] = []
    succeeded = 0
    failed = 0
    for f in files[:25]:
        fname = f.filename or "upload.pdf"
        try:
            data = await f.read()
            if not data:
                raise ValueError("檔案內容為空")
            parsed = extract_document_bytes(data, fname)
            organized = await ai_organize_parsed_pdf(parsed, fname, topics=topics)
            saved = persist_pdf_document(data, fname, parsed, organized)
            chunks_indexed = await index_pdf_pages(
                doc_id=saved["id"],
                cite_key=organized.get("citeKey", ""),
                title=organized.get("title", fname),
                pages=parsed.get("pages") or [],
            )
            succeeded += 1
            items.append(
                {
                    "ok": True,
                    "doc_id": saved["id"],
                    "pdf_url": f"/api/pdfs/{saved['id']}/file",
                    "filename": fname,
                    "rag_chunks_indexed": chunks_indexed,
                    "parsed": {
                        "parser_engine": parsed["parser_engine"],
                        "page_count": parsed["page_count"],
                        "char_count": len(parsed.get("raw_text") or ""),
                        "table_count": len(parsed.get("tables") or []),
                        "tables": parsed.get("tables") or [],
                        "formulas": parsed.get("formulas") or [],
                        "ocr_used": parsed.get("ocr_used", False),
                        "ocr_hint": parsed.get("ocr_hint", ""),
                        "raw_text": parsed.get("raw_text") or "",
                    },
                    "organized": organized,
                }
            )
        except Exception as exc:
            failed += 1
            items.append({"ok": False, "filename": fname, "error": str(exc)})

    return {"ok": True, "total": len(items), "succeeded": succeeded, "failed": failed, "items": items}


@app.post("/api/pdf/ai-organize-text")
async def api_pdf_ai_organize_text(payload: TextOrganizePayload) -> Dict[str, Any]:
    data = payload.raw_text.encode("utf-8")
    parsed = extract_document_bytes(data, payload.filename)
    organized = await ai_organize_parsed_pdf(parsed, payload.filename, topics=payload.topics)
    saved = persist_pdf_document(data, payload.filename, parsed, organized)
    chunks_indexed = await index_pdf_pages(
        doc_id=saved["id"],
        cite_key=organized.get("citeKey", ""),
        title=organized.get("title", payload.filename),
        pages=parsed.get("pages") or [],
    )
    return {
        "ok": True,
        "doc_id": saved["id"],
        "rag_chunks_indexed": chunks_indexed,
        "parsed": {
            "parser_engine": parsed["parser_engine"],
            "page_count": parsed["page_count"],
            "char_count": len(parsed.get("raw_text") or ""),
            "table_count": len(parsed.get("tables") or []),
            "tables": parsed.get("tables") or [],
            "formulas": parsed.get("formulas") or [],
            "raw_text": parsed.get("raw_text") or "",
        },
        "organized": organized,
    }


@app.get("/api/pdfs")
def api_list_pdfs(limit: int = Query(50, ge=1, le=200)) -> Dict[str, Any]:
    return {"pdfs": list_pdf_documents(limit=limit)}


@app.get("/api/pdfs/{doc_id}")
def api_get_pdf(doc_id: str) -> Dict[str, Any]:
    doc = get_pdf_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="找不到指定 PDF 檔案")
    doc.pop("file_path", None)
    doc["pdf_url"] = f"/api/pdfs/{doc_id}/file"
    return {"pdf": doc}


@app.get("/api/pdfs/{doc_id}/file")
def api_get_pdf_file(doc_id: str) -> FileResponse:
    doc = get_pdf_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="找不到指定 PDF 檔案")
    fp = Path(doc["file_path"])
    if not fp.is_file():
        raise HTTPException(status_code=404, detail="實體檔案不存在")
    mime, _ = mimetypes.guess_type(doc["filename"])
    return FileResponse(path=str(fp), media_type=mime or "application/pdf", filename=doc["filename"])


@app.delete("/api/pdfs/{doc_id}")
def api_delete_pdf(doc_id: str) -> Dict[str, Any]:
    doc = get_pdf_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="找不到指定 PDF 檔案")
    fp = Path(doc["file_path"])
    with get_conn() as conn:
        conn.execute("DELETE FROM pdf_documents WHERE id = ?", (doc_id,))
    if fp.is_file():
        try:
            fp.unlink()
        except OSError:
            pass
    return {"ok": True, "deleted_id": doc_id}


# -------------------- 3. Full-Text RAG & Secure AI Proxy --------------------

@app.get("/api/rag/stats")
def api_rag_stats() -> Dict[str, Any]:
    return get_rag_stats()


@app.post("/api/rag/query")
async def api_rag_query(payload: RagQueryPayload) -> Dict[str, Any]:
    return await query_rag(
        query=payload.query,
        top_k=payload.top_k,
        doc_ids=payload.doc_ids,
        include_library_papers=payload.include_library_papers,
    )


@app.post("/api/ai/chat")
async def api_ai_chat(payload: AiChatPayload) -> Dict[str, Any]:
    return await ai_chat(
        messages=[m.model_dump() for m in payload.messages],
        use_rag=payload.use_rag,
        top_k=payload.top_k,
        doc_ids=payload.doc_ids,
        temperature=payload.temperature,
    )


@app.post("/api/ai/chat/stream")
async def api_ai_chat_stream(payload: AiChatPayload) -> StreamingResponse:
    gen = ai_chat_stream(
        messages=[m.model_dump() for m in payload.messages],
        use_rag=payload.use_rag,
        top_k=payload.top_k,
        doc_ids=payload.doc_ids,
        temperature=payload.temperature,
    )
    return StreamingResponse(gen, media_type="text/event-stream")


# -------------------- 4. CORS-Free Academic Tools & .ics Calendar Sync --------------------

@app.get("/api/academic/lookup")
async def api_academic_lookup(doi: str = "", title: str = "") -> Dict[str, Any]:
    return await lookup_paper(doi=doi, title=title)


@app.get("/api/academic/search")
async def api_academic_search(q: str = "", limit: int = Query(8, ge=1, le=20)) -> Dict[str, Any]:
    return await search_openalex(query=q, limit=limit)


@app.get("/api/academic/similarity-graph")
async def api_academic_similarity_graph(
    q: str = "",
    doi: str = "",
    title: str = "",
    openalex_id: str = "",
    cap: int = Query(40, ge=2, le=40),
) -> Dict[str, Any]:
    return await build_similarity_graph(query=q, doi=doi, title=title, openalex_id=openalex_id, cap=cap)


@app.post("/api/academic/similarity-graph/relations")
async def api_academic_similarity_graph_relations(payload: GraphRelationsPayload) -> Dict[str, Any]:
    return await build_graph_relations(
        nodes=payload.nodes,
        edges=payload.edges,
        citation_edges=payload.citation_edges,
    )


@app.get("/api/academic/similarity-graph/surprise")
async def api_academic_similarity_graph_surprise() -> Dict[str, Any]:
    return await surprise_paper()


@app.get("/api/academic/similarity-graph/neighbours")
async def api_academic_similarity_graph_neighbours(openalex_id: str = "") -> Dict[str, Any]:
    return await seed_neighbours(openalex_id)


@app.get("/api/academic/similarity-graph/idea-terms")
async def api_academic_similarity_graph_idea_terms(openalex_id: str = "") -> Dict[str, Any]:
    return await idea_terms_for_seed(openalex_id)


@app.post("/api/academic/similarity-graph/jump")
async def api_academic_similarity_graph_jump(payload: GraphJumpPayload) -> Dict[str, Any]:
    return await quantum_jump(
        seed_id=payload.seed_id,
        route=payload.route,
        field=payload.field,
        idea_term_ids=payload.idea_term_ids,
        tried_ids=payload.tried_ids,
    )


@app.post("/api/academic/similarity-graph/bridge")
async def api_academic_similarity_graph_bridge(payload: GraphBridgePayload) -> Dict[str, Any]:
    return await find_bridge(a_id=payload.a_id, b_id=payload.b_id, b_query=payload.b_query, mode=payload.mode)


@app.post("/api/academic/zotero/pull")
async def api_zotero_pull(payload: ZoteroPullPayload) -> Dict[str, Any]:
    return await zotero_pull(limit=payload.limit, merge_into_state=payload.merge_into_state)


@app.get("/api/calendar/events")
def api_calendar_events() -> Dict[str, Any]:
    events = collect_all_events()
    return {"count": len(events), "events": events}


@app.get("/api/calendar/feed.ics")
def api_calendar_ics(name: str = "ScholarFlow 博士研究行程") -> PlainTextResponse:
    ics = generate_ics_feed(calendar_name=name)
    return PlainTextResponse(
        content=ics,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="scholarflow_calendar.ics"'},
    )


# -------------------- 5. Notifications, Deadline Scanner & Weekly Reports --------------------

@app.get("/api/notifications")
def api_list_notifications(limit: int = Query(40, ge=1, le=100)) -> Dict[str, Any]:
    return {"notifications": list_notifications(limit=limit)}


@app.post("/api/notifications/read")
def api_mark_notifications_read(payload: MarkReadPayload) -> Dict[str, Any]:
    updated = mark_notifications_read(payload.ids)
    return {"ok": True, "updated": updated}


@app.post("/api/notifications/scan")
async def api_scan_deadlines(push_external: bool = False) -> Dict[str, Any]:
    return await scan_upcoming_deadlines(push_external=push_external)


@app.post("/api/notifications/test")
async def api_test_notify(payload: TestNotifyPayload) -> Dict[str, Any]:
    channels = await push_external_message(payload.title, payload.body)
    return {
        "ok": True,
        "delivered_channels": channels,
        "message": f"已推播至：{', '.join(channels)}" if channels else "未設定外部推播通道（Webhook / Telegram / Email），僅驗證後端正常運作。",
    }


@app.get("/api/reports/weekly")
def api_list_weekly_reports(limit: int = Query(12, ge=1, le=50)) -> Dict[str, Any]:
    return {"reports": list_weekly_reports(limit=limit)}


@app.post("/api/reports/weekly/generate")
async def api_generate_weekly_report(payload: ReportGeneratePayload) -> Dict[str, Any]:
    report = await generate_weekly_report(push_external=payload.push_external)
    return {"ok": True, "report": report}


# -------------------- Static Frontend Hosting (Whitelisted Public Assets Only) --------------------

FRONTEND_DIR = PROJECT_ROOT / "frontend"
PLATFORMS_DIR = FRONTEND_DIR / "platforms"

FRONTEND_ROOT_FILES = {
    "index.html",
    "scholar_hub.html",
    "platform_registry.json",
    "sf_backend_bridge.js",
    "sf_i18n.js",
    "sf_i18n_catalog.js",
    "sf_notes_md.js",
    "sf_note_fields.js",
    "sf_ui_mode.js",
    "licenses/GraphPapers-MIT.txt",
}

PLATFORM_FILES = {
    "project_manager.html",
    "scholar_workbench.html",
    "pdf_reader.html",
    "sketch_board.html",
    "notes_studio.html",
    "excalidraw_host.html",
    "draft_architect.html",
    "ai_writing_studio.html",
    "rebuttal_studio.html",
    "analytics_studio.html",
}


def _resolve_frontend_file(req_path: str) -> Optional[Path]:
    clean = req_path.lstrip("/")
    if clean.startswith("frontend/"):
        clean = clean[len("frontend/"):]
    if clean in FRONTEND_ROOT_FILES:
        fp = FRONTEND_DIR / clean
        return fp if fp.is_file() else None
    if clean.startswith("platforms/"):
        name = clean[len("platforms/"):]
        if name in PLATFORM_FILES:
            fp = PLATFORMS_DIR / name
            return fp if fp.is_file() else None
    if clean in PLATFORM_FILES:
        fp = PLATFORMS_DIR / clean
        return fp if fp.is_file() else None
    return None


@app.get("/")
def serve_root() -> FileResponse:
    target = FRONTEND_DIR / "index.html"
    if not target.is_file():
        target = FRONTEND_DIR / "scholar_hub.html"
    return FileResponse(str(target), headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def serve_favicon():
    from fastapi import Response
    return Response(status_code=204)


@app.get("/{filename:path}")
def serve_frontend_asset(filename: str) -> FileResponse:
    fp = _resolve_frontend_file(filename)
    if fp is not None:
        return FileResponse(str(fp), headers={"Cache-Control": "no-cache"})
    raise HTTPException(status_code=404, detail="Not Found")
