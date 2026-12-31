"""SQLite + WAL + FTS5 persistence layer for ScholarFlow Backend."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional

from .config import get_data_dir

# Serializes blob reads and writes so an editor load-modify-save cannot be
# overwritten by a concurrent store PUT, and the reverse.
kv_write_lock = threading.RLock()


def get_db_path() -> Path:
    return get_data_dir() / "scholarflow.db"


@contextmanager
def get_conn() -> Generator[sqlite3.Connection, None, None]:
    conn = sqlite3.connect(str(get_db_path()), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv_store (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS snapshots (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'manual',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pdf_documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                file_path TEXT NOT NULL,
                cite_key TEXT DEFAULT '',
                title TEXT DEFAULT '',
                authors_json TEXT DEFAULT '[]',
                year INTEGER DEFAULT 0,
                venue TEXT DEFAULT '',
                doi TEXT DEFAULT '',
                page_count INTEGER DEFAULT 0,
                char_count INTEGER DEFAULT 0,
                table_count INTEGER DEFAULT 0,
                parser_engine TEXT DEFAULT 'pymupdf',
                ocr_used INTEGER DEFAULT 0,
                organized_md TEXT DEFAULT '',
                structured_json TEXT DEFAULT '{}',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pdf_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                cite_key TEXT DEFAULT '',
                title TEXT DEFAULT '',
                page_num INTEGER NOT NULL DEFAULT 1,
                section TEXT DEFAULT '',
                chunk_index INTEGER NOT NULL DEFAULT 0,
                content TEXT NOT NULL,
                embedding_json TEXT DEFAULT '',
                FOREIGN KEY(doc_id) REFERENCES pdf_documents(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_pdf_chunks_doc ON pdf_chunks(doc_id);
            CREATE INDEX IF NOT EXISTS idx_pdf_docs_sha ON pdf_documents(sha256);

            CREATE VIRTUAL TABLE IF NOT EXISTS pdf_chunks_fts USING fts5(
                content,
                title,
                section,
                cite_key,
                content='pdf_chunks',
                content_rowid='id',
                tokenize='unicode61'
            );

            CREATE TRIGGER IF NOT EXISTS pdf_chunks_ai AFTER INSERT ON pdf_chunks BEGIN
                INSERT INTO pdf_chunks_fts(rowid, content, title, section, cite_key)
                VALUES (new.id, new.content, new.title, new.section, new.cite_key);
            END;

            CREATE TRIGGER IF NOT EXISTS pdf_chunks_ad AFTER DELETE ON pdf_chunks BEGIN
                INSERT INTO pdf_chunks_fts(pdf_chunks_fts, rowid, content, title, section, cite_key)
                VALUES ('delete', old.id, old.content, old.title, old.section, old.cite_key);
            END;

            CREATE TRIGGER IF NOT EXISTS pdf_chunks_au AFTER UPDATE ON pdf_chunks BEGIN
                INSERT INTO pdf_chunks_fts(pdf_chunks_fts, rowid, content, title, section, cite_key)
                VALUES ('delete', old.id, old.content, old.title, old.section, old.cite_key);
                INSERT INTO pdf_chunks_fts(rowid, content, title, section, cite_key)
                VALUES (new.id, new.content, new.title, new.section, new.cite_key);
            END;

            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                level TEXT NOT NULL DEFAULT 'info',
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                due_date TEXT DEFAULT '',
                read INTEGER NOT NULL DEFAULT 0,
                delivered_channels TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS weekly_reports (
                id TEXT PRIMARY KEY,
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                title TEXT NOT NULL,
                markdown TEXT NOT NULL,
                stats_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            );
            """
        )


def now_ms() -> int:
    return int(time.time() * 1000)


# -------------------- KV Store (Cross-Device / Multi-Platform State) --------------------

def kv_get_all() -> Dict[str, Any]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value_json, updated_at FROM kv_store").fetchall()
    out: Dict[str, Any] = {}
    for r in rows:
        try:
            val = json.loads(r["value_json"])
        except json.JSONDecodeError:
            val = r["value_json"]
        out[r["key"]] = {"value": val, "updated_at": r["updated_at"]}
    return out


def kv_get_raw_map() -> Dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value_json FROM kv_store").fetchall()
    return {r["key"]: r["value_json"] for r in rows}


def kv_get(key: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        r = conn.execute(
            "SELECT key, value_json, updated_at FROM kv_store WHERE key = ?", (key,)
        ).fetchone()
    if not r:
        return None
    try:
        val = json.loads(r["value_json"])
    except json.JSONDecodeError:
        val = r["value_json"]
    return {"key": r["key"], "value": val, "updated_at": r["updated_at"]}


def kv_put(key: str, value: Any, updated_at: Optional[int] = None) -> int:
    # Store a server timestamp. A client clock that runs ahead would otherwise
    # make a later editor write look older, and the open hub would skip it.
    ts = now_ms()
    serialized = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    with kv_write_lock:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO kv_store(key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, serialized, ts),
            )
    try:
        from .vault import on_store_write

        on_store_write(key)
    except Exception:
        pass
    return ts


def kv_bulk_put(items: Dict[str, Any]) -> int:
    ts = now_ms()
    with kv_write_lock:
        with get_conn() as conn:
            for k, v in items.items():
                if not isinstance(k, str) or not k.startswith("scholarflow_"):
                    continue
                serialized = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO kv_store(key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                    """,
                    (k, serialized, ts),
                )
    try:
        from .vault import on_store_write

        if any(str(k) in {"scholarflow_state_v2", "scholarflow_unified_items_v1", "scholarflow_inbox_v1", "scholarflow_calendar_v1"} for k in items):
            on_store_write("scholarflow_state_v2")
    except Exception:
        pass
    return ts


def get_primary_state() -> Dict[str, Any]:
    row = kv_get("scholarflow_state_v2")
    if row and isinstance(row["value"], dict):
        return row["value"]
    return {}


def get_unified_items() -> List[Dict[str, Any]]:
    row = kv_get("scholarflow_unified_items_v1")
    if row and isinstance(row["value"], list):
        return row["value"]
    return []


# -------------------- Versioned Snapshots --------------------

def create_snapshot(label: str = "手動快照", source: str = "manual", write_file: bool = True) -> Dict[str, Any]:
    all_kv = kv_get_raw_map()
    payload = json.dumps(
        {"version": "2.21", "created_at": now_ms(), "label": label, "source": source, "store": all_kv},
        ensure_ascii=False,
    )
    snap_id = f"snap_{uuid.uuid4().hex[:12]}"
    ts = now_ms()
    size_bytes = len(payload.encode("utf-8"))
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO snapshots(id, label, source, size_bytes, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (snap_id, label, source, size_bytes, payload, ts),
        )
        # Keep most recent 50 snapshots
        conn.execute(
            """
            DELETE FROM snapshots WHERE id NOT IN (
                SELECT id FROM snapshots ORDER BY created_at DESC LIMIT 50
            )
            """
        )

    backup_file = ""
    if write_file:
        bdir = get_data_dir() / "backups"
        fname = f"scholarflow_backup_{time.strftime('%Y%m%d_%H%M%S')}_{snap_id[-6:]}.json"
        bpath = bdir / fname
        bpath.write_text(payload, encoding="utf-8")
        backup_file = str(bpath.name)
        # Rotate disk backups to keep latest 30 files
        files = sorted(bdir.glob("scholarflow_backup_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[30:]:
            try:
                old.unlink()
            except OSError:
                pass

    return {
        "id": snap_id,
        "label": label,
        "source": source,
        "size_bytes": size_bytes,
        "key_count": len(all_kv),
        "backup_file": backup_file,
        "created_at": ts,
    }


def list_snapshots(limit: int = 30) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, source, size_bytes, created_at FROM snapshots ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def restore_snapshot(snap_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        r = conn.execute("SELECT payload_json, label FROM snapshots WHERE id = ?", (snap_id,)).fetchone()
    if not r:
        return None
    data = json.loads(r["payload_json"])
    store = data.get("store", {})
    if not isinstance(store, dict):
        return None
    with kv_write_lock:
        # Create safety snapshot before restoring
        create_snapshot(label=f"還原前自動備份（即將還原：{r['label']}）", source="pre_restore", write_file=False)
        ts = now_ms()
        with get_conn() as conn:
            conn.execute("DELETE FROM kv_store")
            for k, v in store.items():
                serialized = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                conn.execute(
                    "INSERT INTO kv_store(key, value_json, updated_at) VALUES (?, ?, ?)",
                    (k, serialized, ts),
                )
    try:
        from .vault import on_store_write

        on_store_write("scholarflow_state_v2")
    except Exception:
        pass
    return {"restored_id": snap_id, "label": r["label"], "key_count": len(store), "restored_at": ts}


# -------------------- Notifications & Weekly Reports --------------------

def add_notification(
    kind: str,
    title: str,
    body: str,
    level: str = "info",
    due_date: str = "",
    delivered_channels: str = "",
) -> Dict[str, Any]:
    nid = f"ntf_{uuid.uuid4().hex[:10]}"
    ts = now_ms()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO notifications(id, kind, level, title, body, due_date, read, delivered_channels, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (nid, kind, level, title, body, due_date, delivered_channels, ts),
        )
    return {
        "id": nid,
        "kind": kind,
        "level": level,
        "title": title,
        "body": body,
        "due_date": due_date,
        "read": False,
        "delivered_channels": delivered_channels,
        "created_at": ts,
    }


def list_notifications(limit: int = 40) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM notifications ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["read"] = bool(d["read"])
        out.append(d)
    return out


def mark_notifications_read(ids: Optional[List[str]] = None) -> int:
    with get_conn() as conn:
        if ids:
            placeholders = ",".join("?" for _ in ids)
            cur = conn.execute(f"UPDATE notifications SET read = 1 WHERE id IN ({placeholders})", ids)
        else:
            cur = conn.execute("UPDATE notifications SET read = 1 WHERE read = 0")
        return cur.rowcount


def save_weekly_report(period_start: str, period_end: str, title: str, markdown: str, stats: Dict[str, Any]) -> Dict[str, Any]:
    rid = f"rpt_{uuid.uuid4().hex[:10]}"
    ts = now_ms()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO weekly_reports(id, period_start, period_end, title, markdown, stats_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (rid, period_start, period_end, title, markdown, json.dumps(stats, ensure_ascii=False), ts),
        )
    return {
        "id": rid,
        "period_start": period_start,
        "period_end": period_end,
        "title": title,
        "markdown": markdown,
        "stats": stats,
        "created_at": ts,
    }


def list_weekly_reports(limit: int = 12) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM weekly_reports ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["stats"] = json.loads(d.pop("stats_json", "{}"))
        except json.JSONDecodeError:
            d["stats"] = {}
        out.append(d)
    return out


def get_db_stats() -> Dict[str, Any]:
    with get_conn() as conn:
        kv_count = conn.execute("SELECT COUNT(*) FROM kv_store").fetchone()[0]
        snap_count = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        pdf_count = conn.execute("SELECT COUNT(*) FROM pdf_documents").fetchone()[0]
        chunk_count = conn.execute("SELECT COUNT(*) FROM pdf_chunks").fetchone()[0]
        unread_ntf = conn.execute("SELECT COUNT(*) FROM notifications WHERE read = 0").fetchone()[0]
        report_count = conn.execute("SELECT COUNT(*) FROM weekly_reports").fetchone()[0]
    db_file = get_db_path()
    return {
        "db_path": str(db_file),
        "db_size_bytes": db_file.stat().st_size if db_file.is_file() else 0,
        "kv_keys": kv_count,
        "snapshots": snap_count,
        "pdf_documents": pdf_count,
        "rag_chunks": chunk_count,
        "unread_notifications": unread_ntf,
        "weekly_reports": report_count,
    }
