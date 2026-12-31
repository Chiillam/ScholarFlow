"""Markdown vault: create/open a local folder, export research records, watch, write back."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .config import get_data_dir
from .database import create_snapshot, kv_get, kv_put, kv_write_lock
from .vault_md import dump_frontmatter, parse_frontmatter, parse_kv_block, record_filename, safe_name, split_sections

STATE_KEY = "scholarflow_state_v2"
ITEMS_KEY = "scholarflow_unified_items_v1"
INBOX_KEY = "scholarflow_inbox_v1"
CALENDAR_KEY = "scholarflow_calendar_v1"
SECRET_KEYS = {
    "scholarflow_ai_config_v1",
    "scholarflow_gist_sync_v1",
}
RESEARCH_KEYS = {STATE_KEY, ITEMS_KEY, INBOX_KEY, CALENDAR_KEY}

VAULT_DIRS = [
    "00-inbox",
    "01-notes/_unassigned",
    "02-todos",
    "03-projects",
    "04-papers",
    "05-writing/paragraphs",
    "05-writing/manuscripts",
    "06-rebuttals",
    "07-calendar",
    "attachments/images",
    "attachments/pdfs",
    "attachments/canvases",
    "attachments/method-flows",
    "attachments/other",
    ".scholarflow",
]

DATA_URL_RE = re.compile(
    r"!\[([^\]]*)\]\((data:image/(png|jpeg|jpg|gif|webp);base64,[a-zA-Z0-9+/=\s]+)\)",
    re.IGNORECASE,
)
API_FILE_RE = re.compile(r"/api/vault/file\?rel=([^)\s]+)")
REL_ATTACH_RE = re.compile(r"(?:\.\./)+attachments/|attachments/")
CONFLICT_RE = re.compile(r"\.conflict-\d+")

vault_lock = threading.RLock()
_watcher_thread: Optional[threading.Thread] = None
_watcher_stop = threading.Event()
_applying = False
_writing = False
_last_scan_sig = ""


def _config_path() -> Path:
    return get_data_dir() / "vault.json"


def _index_path() -> Path:
    return get_data_dir() / "vault-index.json"


def load_config() -> Dict[str, Any]:
    path = _config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_config(cfg: Dict[str, Any]) -> None:
    path = _config_path()
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _load_index_payload() -> Dict[str, Any]:
    path = _index_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_index() -> Dict[str, str]:
    files = _load_index_payload().get("files")
    return files if isinstance(files, dict) else {}


def load_managed() -> List[str]:
    payload = _load_index_payload()
    managed = payload.get("managed")
    if isinstance(managed, list):
        return [str(rel) for rel in managed]
    # Older indexes stored every scanned path in files. Those paths are not a managed set.
    return []


def save_index(
    files: Dict[str, str],
    managed: Optional[Iterable[str]] = None,
    vault_path: Optional[Path] = None,
) -> None:
    payload: Dict[str, Any] = {"files": files}
    if managed is None:
        payload["managed"] = load_managed()
    else:
        payload["managed"] = sorted({str(rel) for rel in managed})
    previous = _load_index_payload()
    if vault_path is not None:
        payload["vault"] = str(vault_path.resolve())
    elif previous.get("vault"):
        payload["vault"] = previous.get("vault")
    _index_path().write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _index_is_for(root: Path) -> bool:
    saved = _load_index_payload().get("vault")
    if not saved:
        return False
    try:
        return Path(str(saved)).resolve() == root.resolve()
    except OSError:
        return False


def _hash_tree(root: Path) -> Dict[str, str]:
    files: Dict[str, str] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        try:
            files[rel] = _hash_bytes(path.read_bytes())
        except OSError:
            continue
    return files


def _contained_path(root: Path, rel: str) -> Optional[Path]:
    clean = str(rel or "").replace("\\", "/").lstrip("/")
    if not clean or ".." in Path(clean).parts:
        return None
    target = (root / clean).resolve()
    root_resolved = root.resolve()
    if root_resolved not in target.parents and target != root_resolved:
        return None
    return target


def active_vault_path() -> Optional[Path]:
    cfg = load_config()
    raw = str(cfg.get("path") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_dir() else None


def is_active() -> bool:
    return active_vault_path() is not None


def vault_status() -> Dict[str, Any]:
    cfg = load_config()
    path = active_vault_path()
    tree = list_tree(path) if path else []
    return {
        "active": bool(path),
        "path": str(path) if path else "",
        "user_name": str(cfg.get("user_name") or ""),
        "opened_at": cfg.get("opened_at"),
        "file_count": len(tree),
        "tree": tree[:400],
        "suggested_location": str(Path.home() / "ScholarFlow"),
    }


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_text(text: str) -> str:
    return _hash_bytes(text.encode("utf-8"))


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _ensure_layout(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for rel in VAULT_DIRS:
        (root / rel).mkdir(parents=True, exist_ok=True)


def _readme(user_name: str) -> str:
    name = user_name.strip() or "ScholarFlow"
    return (
        "---\n"
        "scholarflow_vault: true\n"
        f"userName: {json.dumps(name, ensure_ascii=False)}\n"
        "---\n\n"
        f"# ScholarFlow 資料夾（{name}）\n\n"
        "這個資料夾是研究紀錄的來源。請用資料夾或文字編輯器直接查看、修改 Markdown。\n\n"
        "- `00-inbox/` 收件匣\n"
        "- `01-notes/` 筆記。沒有綁定專案的放在 `_unassigned/`，其餘依專案分子資料夾\n"
        "- `02-todos/` 待辦\n"
        "- `03-projects/` 專案說明、里程碑、實驗、期刊、口試問答與研究資料\n"
        "- `04-papers/` 文獻與精讀筆記\n"
        "- `05-writing/` 寫作段落與初稿正文\n"
        "- `06-rebuttals/` 審稿回覆\n"
        "- `07-calendar/` 日曆備註\n"
        "- `attachments/` 依類型存放圖片、PDF、白板、方法流程與其他附件，再依所屬筆記或專案分子資料夾\n\n"
        "密鑰、介面設定與圖譜快取不放在這個資料夾。平台改動會寫回同一批 Markdown 檔。兩邊同時改同一個檔案時，會留下衝突副本。\n"
    )


def looks_like_vault(root: Path) -> bool:
    if not root.is_dir():
        return False
    readme = root / "README.md"
    if readme.is_file() and "scholarflow_vault:" in _read_text(readme):
        return True
    markers = [
        "00-inbox",
        "01-notes",
        "02-todos",
        "03-projects",
        "04-papers",
        "05-writing",
        "06-rebuttals",
        "07-calendar",
        "attachments",
    ]
    return all((root / name).is_dir() for name in markers)


def folder_is_empty_for_export(root: Path) -> bool:
    if not root.exists():
        return True
    if not root.is_dir():
        return False
    if looks_like_vault(root):
        return False
    for path in root.iterdir():
        if path.name.startswith("."):
            continue
        return False
    return True


def list_tree(root: Optional[Path]) -> List[str]:
    if not root or not root.is_dir():
        return []
    out: List[str] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == ".scholarflow" or rel.startswith(".scholarflow/"):
            continue
        if path.is_dir():
            out.append(rel + "/")
        elif path.is_file():
            out.append(rel)
    return out


def resolve_vault_file(rel: str) -> Path:
    root = active_vault_path()
    if not root:
        raise FileNotFoundError("尚未開啟 Markdown 資料夾")
    clean = str(rel or "").replace("\\", "/").lstrip("/")
    if not clean or ".." in Path(clean).parts:
        raise ValueError("無效的資料夾路徑")
    target = (root / clean).resolve()
    root_resolved = root.resolve()
    if root_resolved not in target.parents and target != root_resolved:
        raise ValueError("路徑超出資料夾")
    return target


def _topic_map(state: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for topic in state.get("topics") or []:
        if isinstance(topic, dict) and topic.get("id"):
            out[str(topic["id"])] = topic
    return out


def _project_folder(topic: Dict[str, Any]) -> str:
    return f"{safe_name(topic.get('name') or 'project')}--{safe_name(str(topic.get('id') or 'id'), fallback='id')}"


def _load_state() -> Dict[str, Any]:
    row = kv_get(STATE_KEY)
    state = row["value"] if row and isinstance(row.get("value"), dict) else {}
    return json.loads(json.dumps(state)) if state else {}


def _load_items() -> List[Dict[str, Any]]:
    row = kv_get(ITEMS_KEY)
    raw = row["value"] if row else []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _rel_from(note_path: Path, target: Path, root: Path) -> str:
    return os.path.relpath(target, start=note_path.parent).replace("\\", "/")


def _extract_images(
    body: str,
    owner_id: str,
    note_path: Path,
    root: Path,
    written: Optional[Dict[str, str]] = None,
    keep: Optional[set] = None,
    managed_before: Optional[set] = None,
) -> str:
    owner = safe_name(owner_id, fallback="note")
    folder = root / "attachments" / "images" / owner
    counter = {"n": 0}

    def remember(dest: Path, manage: bool = True) -> None:
        if not dest.is_file():
            return
        try:
            rel = dest.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return
        if written is not None:
            written[rel] = _hash_bytes(dest.read_bytes())
        if manage and keep is not None:
            keep.add(rel)

    def repl(match: re.Match[str]) -> str:
        alt = match.group(1) or "圖片"
        data_url = match.group(2)
        kind = (match.group(3) or "png").lower().replace("jpg", "jpeg")
        ext = "jpg" if kind == "jpeg" else kind
        try:
            b64 = data_url.split(",", 1)[1]
            raw = base64.b64decode(re.sub(r"\s+", "", b64))
        except Exception:
            return match.group(0)
        folder.mkdir(parents=True, exist_ok=True)
        counter["n"] += 1
        filename = f"img-{counter['n']}.{ext}"
        dest = folder / filename
        dest.write_bytes(raw)
        remember(dest)
        return f"![{alt}]({_rel_from(note_path, dest, root)})"

    text = DATA_URL_RE.sub(repl, body or "")

    def api_repl(match: re.Match[str]) -> str:
        rel = match.group(1)
        dest = _contained_path(root, rel) or (root / rel)
        # Linking a user image does not make the vault the owner of that file.
        remember(dest, manage=bool(managed_before and rel in managed_before))
        return _rel_from(note_path, dest, root)

    return API_FILE_RE.sub(api_repl, text)


def _rewrite_links_for_app(body: str, file_path: Path, root: Path) -> str:
    def repl(match: re.Match[str]) -> str:
        prefix, dest, suffix = match.group(1), match.group(2), match.group(3)
        if dest.startswith(("http://", "https://", "data:", "/api/vault/file")):
            return match.group(0)
        candidate = (file_path.parent / dest).resolve()
        try:
            rel = candidate.relative_to(root.resolve()).as_posix()
        except ValueError:
            return match.group(0)
        if not rel.startswith("attachments/"):
            return match.group(0)
        return f"{prefix}/api/vault/file?rel={rel}{suffix}"

    return re.sub(r"(!?\[[^\]]*\]\()([^)]+)(\))", repl, body or "")


def _linked_image_rels(root: Path, file_path: Path, text: str) -> set[str]:
    found: set[str] = set()
    for match in re.finditer(r"(!?\[[^\]]*\]\()([^)]+)(\))", text or ""):
        dest = match.group(2).strip()
        rel = ""
        if dest.startswith("/api/vault/file?rel="):
            rel = dest.split("rel=", 1)[1]
        elif dest.startswith(("http://", "https://", "data:")):
            continue
        else:
            candidate = (file_path.parent / dest).resolve()
            try:
                rel = candidate.relative_to(root.resolve()).as_posix()
            except ValueError:
                continue
        rel = rel.replace("\\", "/").lstrip("/")
        if not rel.startswith("attachments/images/") or CONFLICT_RE.search(Path(rel).name):
            continue
        path = _contained_path(root, rel)
        if path and path.is_file():
            found.add(rel)
    return found


def _images_still_linked(root: Path, ignore: Optional[set] = None) -> set[str]:
    linked: set[str] = set()
    skipped = ignore or set()
    for path in root.rglob("*.md"):
        if not path.is_file() or CONFLICT_RE.search(path.name):
            continue
        rel = path.relative_to(root).as_posix()
        if rel in skipped:
            continue
        linked.update(_linked_image_rels(root, path, _read_text(path)))
    return linked


def _retire_file(root: Path, rel: str, index: Dict[str, str], force_copy: bool = False) -> None:
    path = _contained_path(root, rel)
    if not path or not path.is_file():
        return
    try:
        raw = path.read_bytes()
    except OSError:
        return
    digest = _hash_bytes(raw)
    last = index.get(rel)
    newer_external = bool(last and digest != last)
    if force_copy or newer_external:
        stamp = int(time.time() * 1000)
        conflict = path.with_name(f"{path.stem}.conflict-{stamp}{path.suffix}")
        try:
            conflict.write_bytes(raw)
        except OSError:
            return
    try:
        path.unlink()
    except OSError:
        pass


def _note_body_for_app(text: str, file_path: Path, root: Path) -> str:
    return _rewrite_links_for_app(text, file_path, root)


_kept_external = False


def _write_file(root: Path, rel: str, content: str, index: Dict[str, str], written: Dict[str, str]) -> None:
    global _kept_external
    path = _contained_path(root, rel)
    if path is None:
        raise ValueError("路徑超出資料夾")
    path.parent.mkdir(parents=True, exist_ok=True)
    new_hash = _hash_text(content)
    if path.is_file():
        disk = _read_text(path)
        disk_hash = _hash_text(disk)
        last = index.get(rel)
        if disk == content:
            written[rel] = disk_hash
            return
        if last and disk_hash != last:
            if new_hash == last:
                # Folder changed this file; the platform is still writing the last synced text.
                written[rel] = disk_hash
                _kept_external = True
                return
            stamp = int(time.time() * 1000)
            conflict = path.with_name(f"{path.stem}.conflict-{stamp}{path.suffix}")
            conflict.write_text(disk, encoding="utf-8")
    path.write_text(content, encoding="utf-8")
    written[rel] = new_hash


def _dump_records_md(title: str, records: List[Dict[str, Any]], body_key: str = "") -> str:
    lines = [f"# {title}", ""]
    for rec in records:
        if not isinstance(rec, dict):
            continue
        heading = str(rec.get("title") or rec.get("name") or rec.get("id") or "項目")
        lines.append(f"## {heading}")
        for key, value in rec.items():
            if key in {body_key, "title"}:
                continue
            if isinstance(value, (dict, list)):
                lines.append(f"- {key}: {json.dumps(value, ensure_ascii=False)}")
            else:
                lines.append(f"- {key}: {value}")
        if body_key and rec.get(body_key):
            lines.append("")
            lines.append(str(rec.get(body_key)))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _parse_records_md(text: str, body_key: str = "note") -> List[Dict[str, Any]]:
    meta, body = parse_frontmatter(text)
    records: List[Dict[str, Any]] = []
    for heading, section in split_sections(body):
        if not heading or heading.startswith("#"):
            continue
        rec = parse_kv_block(section)
        rec.setdefault("title", heading)
        leftover = []
        for line in section.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("- ") and ":" in stripped:
                continue
            leftover.append(line)
        if leftover and body_key not in rec:
            rec[body_key] = "\n".join(leftover).strip()
        for key, value in list(rec.items()):
            if isinstance(value, str) and value[:1] in "[{":
                try:
                    rec[key] = json.loads(value)
                except json.JSONDecodeError:
                    pass
        records.append(rec)
    if not records and meta:
        records.append(meta)
    return records


def _records_by_id(records: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(records, list):
        return out
    for rec in records:
        if isinstance(rec, dict) and rec.get("id"):
            out[str(rec["id"])] = rec
    return out


def _merge_record(previous: Optional[Dict[str, Any]], incoming: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(previous, dict):
        return incoming
    merged = dict(previous)
    merged.update(incoming)
    return merged


def _merge_record_list(previous: Any, incoming: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    prev = _records_by_id(previous)
    return [_merge_record(prev.get(str(rec.get("id") or "")), rec) for rec in incoming]


def export_vault(root: Optional[Path] = None) -> Dict[str, Any]:
    global _writing, _kept_external
    root = root or active_vault_path()
    if not root:
        return {"ok": False, "reason": "inactive"}
    with vault_lock:
        _writing = True
        _kept_external = False
        try:
            cfg = load_config()
            _ensure_layout(root)
            state = _load_state()
            items = _load_items()
            ai_config = state.pop("aiConfig", None)
            index = load_index()
            managed_before = set(load_managed())
            written: Dict[str, str] = {}
            keep: set[str] = set()

            readme = _readme(str(cfg.get("user_name") or ""))
            _write_file(root, "README.md", readme, index, written)
            keep.add("README.md")

            topics = _topic_map(state)
            for item in items:
                item_type = str(item.get("itemType") or "inbox")
                item_id = str(item.get("id") or "")
                if not item_id:
                    continue
                title = str(item.get("title") or item.get("text") or item_id)
                filename = record_filename(item_id, title)
                if item_type == "todo":
                    rel_dir = "02-todos"
                elif item_type == "note":
                    topic_id = str(item.get("topicId") or "")
                    topic = topics.get(topic_id)
                    rel_dir = f"01-notes/{_project_folder(topic)}" if topic else "01-notes/_unassigned"
                else:
                    rel_dir = "00-inbox"
                canonical = f"{rel_dir}/{filename}"
                search_prefix = "01-notes" if item_type == "note" else rel_dir
                rel = _export_record_rel(root, search_prefix, item_id, canonical)
                if (
                    rel != canonical
                    and Path(rel).name == Path(canonical).name
                    and Path(rel).parent.as_posix() != rel_dir
                ):
                    rel = canonical
                note_path = root / rel
                body = _extract_images(
                    str(item.get("content") or item.get("notes") or ""),
                    item_id,
                    note_path,
                    root,
                    written,
                    keep,
                    managed_before,
                )
                meta = {
                    "id": item_id,
                    "type": item_type,
                    "title": title,
                    "status": item.get("status") or "open",
                    "priority": item.get("priority") or "medium",
                    "dueDate": item.get("dueDate") or "",
                    "topicId": item.get("topicId") or "",
                    "noteType": item.get("noteType") or "",
                    "tags": item.get("tags") or [],
                    "pinned": bool(item.get("pinned")),
                    "createdAt": item.get("createdAt") or "",
                    "updatedAt": item.get("updatedAt") or "",
                }
                _write_file(root, rel, dump_frontmatter(meta, body), index, written)
                keep.add(rel)
                _retire_duplicate_records(root, rel, search_prefix, item_id, index)

            for topic_id, topic in topics.items():
                proj = state.get("projects", {}).get(topic_id) if isinstance(state.get("projects"), dict) else {}
                if not isinstance(proj, dict):
                    proj = {}
                folder = f"03-projects/{_project_folder(topic)}"
                method_rel = f"attachments/method-flows/{safe_name(topic_id)}/method-flow.json"
                method_path = root / method_rel
                method_path.parent.mkdir(parents=True, exist_ok=True)
                method_flow = proj.get("methodFlow") if isinstance(proj.get("methodFlow"), dict) else {"nodes": [], "edges": []}
                method_text = json.dumps(method_flow, ensure_ascii=False, indent=2)
                _write_file(root, method_rel, method_text, index, written)
                keep.add(method_rel)

                project_md = dump_frontmatter(
                    {
                        "id": topic_id,
                        "type": "project",
                        "name": topic.get("name") or "",
                        "keywords": topic.get("keywords") or [],
                        "description": topic.get("description") or "",
                        "phase": proj.get("phase") or "",
                        "priority": proj.get("priority") or "",
                        "targetVenue": proj.get("targetVenue") or "",
                        "deadline": proj.get("deadline") or "",
                        "goalWords": proj.get("goalWords") or "",
                        "methodFlow": method_rel,
                        "colorVar": topic.get("colorVar") or "",
                    },
                    str(proj.get("notes") or topic.get("description") or ""),
                )
                _write_file(root, f"{folder}/project.md", project_md, index, written)
                keep.add(f"{folder}/project.md")
                for fname, key, title, body_key in [
                    ("milestones.md", "milestones", "里程碑", "note"),
                    ("experiments.md", "experiments", "實驗", "notes"),
                    ("venues.md", "venues", "目標期刊", "note"),
                    ("qa.md", "qaBank", "口試問答", "answer"),
                ]:
                    records = proj.get(key) if isinstance(proj.get(key), list) else []
                    rel = f"{folder}/{fname}"
                    _write_file(root, rel, _dump_records_md(title, records, body_key), index, written)
                    keep.add(rel)

                categories = {
                    str(cat.get("id")): cat
                    for cat in (proj.get("knowledgeCategories") or [])
                    if isinstance(cat, dict) and cat.get("id")
                }
                for card in proj.get("knowledgeItems") or []:
                    if not isinstance(card, dict) or not card.get("id"):
                        continue
                    cat = categories.get(str(card.get("categoryId") or ""), {})
                    cat_name = safe_name(cat.get("name") or card.get("categoryId") or "未分類")
                    rel = f"{folder}/knowledge/{cat_name}/{record_filename(str(card['id']), str(card.get('title') or card['id']))}"
                    card_path = root / rel
                    summary = _extract_images(str(card.get("summary") or ""), str(card["id"]), card_path, root, written, keep, managed_before)
                    extra = card.get("extraFields") if isinstance(card.get("extraFields"), list) else []
                    body_parts = [summary] if summary else []
                    if extra:
                        body_parts.append("")
                        body_parts.append("## 欄位")
                        for field in extra:
                            if isinstance(field, dict):
                                body_parts.append(f"- {field.get('key') or ''}: {field.get('val') or ''}")
                    meta = {
                        "id": card.get("id"),
                        "type": "knowledge",
                        "title": card.get("title") or "",
                        "projectId": topic_id,
                        "categoryId": card.get("categoryId") or "",
                        "category": cat.get("name") or "",
                        "tags": card.get("tags") or [],
                        "source": card.get("source") or "",
                        "pinned": bool(card.get("pinned")),
                        "updatedAt": card.get("updatedAt") or "",
                    }
                    _write_file(root, rel, dump_frontmatter(meta, "\n".join(body_parts)), index, written)
                    keep.add(rel)

            for paper in state.get("papers") or []:
                if not isinstance(paper, dict) or not paper.get("id"):
                    continue
                cite = str(paper.get("citeKey") or paper.get("id"))
                canonical = f"04-papers/{record_filename(cite, str(paper.get('title') or cite))}"
                rel = _export_record_rel(root, "04-papers", str(paper.get("id")), canonical)
                extract = paper.get("extract") if isinstance(paper.get("extract"), dict) else {}
                body_parts = []
                if paper.get("abstract"):
                    body_parts.extend(["## 摘要", str(paper.get("abstract")), ""])
                labels = [
                    ("researchQuestion", "研究問題"),
                    ("methodology", "方法"),
                    ("keyFindings", "主要發現"),
                    ("limitations", "限制"),
                    ("researchGap", "研究缺口"),
                    ("keyQuote", "關鍵引文"),
                ]
                for key, label in labels:
                    if extract.get(key):
                        body_parts.extend([f"## {label}", str(extract.get(key)), ""])
                if paper.get("aiOrganizedMarkdown"):
                    body_parts.extend(["## 精讀筆記", str(paper.get("aiOrganizedMarkdown")), ""])
                paper_path = root / rel
                body = _extract_images("\n".join(body_parts), str(paper.get("id")), paper_path, root, written, keep, managed_before)
                meta = {
                    "id": paper.get("id"),
                    "type": "paper",
                    "citeKey": paper.get("citeKey") or "",
                    "title": paper.get("title") or "",
                    "authors": paper.get("authors") or [],
                    "year": paper.get("year") or "",
                    "venue": paper.get("venue") or "",
                    "doi": paper.get("doi") or "",
                    "status": paper.get("status") or "",
                    "topicIds": paper.get("topicIds") or [],
                    "tags": paper.get("tags") or [],
                }
                _write_file(root, rel, dump_frontmatter(meta, body), index, written)
                keep.add(rel)
                _retire_duplicate_records(root, rel, "04-papers", str(paper.get("id")), index)

            for doc in state.get("docs") or []:
                if not isinstance(doc, dict):
                    continue
                for para in doc.get("paragraphs") or []:
                    if not isinstance(para, dict) or not para.get("id"):
                        continue
                    canonical = f"05-writing/paragraphs/{record_filename(str(para['id']), str(para.get('label') or para['id']))}"
                    rel = _export_record_rel(root, "05-writing/paragraphs", str(para["id"]), canonical)
                    meta = {
                        "id": para.get("id"),
                        "type": "paragraph",
                        "docId": doc.get("id") or "",
                        "docTitle": doc.get("title") or "",
                        "label": para.get("label") or "",
                        "role": para.get("role") or "",
                        "topicId": para.get("topicId") or "",
                        "status": para.get("status") or "",
                        "tags": para.get("tags") or [],
                        "secondaryTopicIds": para.get("secondaryTopicIds") or [],
                    }
                    _write_file(root, rel, dump_frontmatter(meta, str(para.get("text") or "")), index, written)
                    keep.add(rel)
                    _retire_duplicate_records(root, rel, "05-writing/paragraphs", str(para["id"]), index)

            for ms in state.get("manuscripts") or []:
                if not isinstance(ms, dict) or not ms.get("id"):
                    continue
                folder = f"05-writing/manuscripts/{safe_name(ms.get('title') or 'manuscript')}--{safe_name(str(ms['id']))}"
                meta = {
                    "id": ms.get("id"),
                    "type": "manuscript",
                    "title": ms.get("title") or "",
                    "targetVenue": ms.get("targetVenue") or "",
                    "status": ms.get("status") or "",
                }
                abstract = str(ms.get("abstract") or "")
                _write_file(root, f"{folder}/manuscript.md", dump_frontmatter(meta, abstract), index, written)
                keep.add(f"{folder}/manuscript.md")
                figures = ms.get("figuresTables") if isinstance(ms.get("figuresTables"), list) else []
                fig_lines = ["# 圖表說明", ""]
                for fig in figures:
                    if isinstance(fig, dict):
                        fig_lines.append(f"- {fig.get('label') or fig.get('id')}: {fig.get('caption') or ''}")
                _write_file(root, f"{folder}/figures.md", "\n".join(fig_lines) + "\n", index, written)
                keep.add(f"{folder}/figures.md")
                for idx, section in enumerate(ms.get("sections") or [], start=1):
                    if not isinstance(section, dict):
                        continue
                    rel = f"{folder}/{idx:02d}-{safe_name(section.get('title') or section.get('id') or 'section')}.md"
                    parts = []
                    if section.get("notes"):
                        parts.extend([str(section.get("notes")), ""])
                    for para in section.get("paragraphs") or []:
                        if not isinstance(para, dict):
                            continue
                        parts.append(f"## {para.get('title') or para.get('id') or '段落'}")
                        if para.get("id"):
                            parts.append(f"- id: {para.get('id')}")
                        for field in ("role", "topicSentence", "claim", "evidence", "transition", "status"):
                            if para.get(field):
                                parts.append(f"- {field}: {para.get(field)}")
                        parts.append("")
                        parts.append(str(para.get("text") or ""))
                        parts.append("")
                    sec_meta = {
                        "id": section.get("id") or f"sec_{idx}",
                        "type": "manuscript-section",
                        "manuscriptId": ms.get("id"),
                        "title": section.get("title") or "",
                    }
                    _write_file(root, rel, dump_frontmatter(sec_meta, "\n".join(parts)), index, written)
                    keep.add(rel)

            for rnd in state.get("rebuttals") or []:
                if not isinstance(rnd, dict) or not rnd.get("id"):
                    continue
                folder = f"06-rebuttals/{safe_name(rnd.get('journal') or 'rebuttal')}--{safe_name(str(rnd['id']))}"
                parts = [f"# {rnd.get('manuscriptTitle') or rnd.get('journal') or '審稿回覆'}", ""]
                for comment in rnd.get("comments") or []:
                    if not isinstance(comment, dict):
                        continue
                    parts.append(f"## {comment.get('code') or comment.get('id') or 'comment'}")
                    for field in ("id", "reviewer", "severity", "category", "status", "location"):
                        if comment.get(field):
                            parts.append(f"- {field}: {comment.get(field)}")
                    parts.append("")
                    parts.append("### 意見")
                    parts.append(str(comment.get("comment") or ""))
                    parts.append("")
                    parts.append("### 回覆")
                    parts.append(str(comment.get("response") or ""))
                    parts.append("")
                meta = {
                    "id": rnd.get("id"),
                    "type": "rebuttal",
                    "journal": rnd.get("journal") or "",
                    "manuscriptTitle": rnd.get("manuscriptTitle") or "",
                    "deadline": rnd.get("deadline") or "",
                }
                rel = f"{folder}/rebuttal.md"
                _write_file(root, rel, dump_frontmatter(meta, "\n".join(parts)), index, written)
                keep.add(rel)

            events = state.get("calendarEvents") if isinstance(state.get("calendarEvents"), list) else []
            if not events:
                row = kv_get(CALENDAR_KEY)
                if row and isinstance(row.get("value"), list):
                    events = [ev for ev in row["value"] if isinstance(ev, dict)]
            for ev in events:
                if not isinstance(ev, dict) or not ev.get("id"):
                    continue
                date_raw = str(ev.get("date") or "undated")
                date = date_raw if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_raw) else safe_name(date_raw, fallback="undated")
                if not date or "/" in date or "\\" in date or date in {".", ".."}:
                    date = "undated"
                canonical = f"07-calendar/{date}--{record_filename(str(ev['id']), str(ev.get('title') or ev['id']))}"
                rel = _export_record_rel(root, "07-calendar", str(ev["id"]), canonical)
                meta = {
                    "id": ev.get("id"),
                    "type": "calendar",
                    "title": ev.get("title") or "",
                    "date": ev.get("date") or "",
                    "time": ev.get("time") or "",
                    "tags": ev.get("tags") or [],
                    "topicId": ev.get("topicId") or "",
                    "done": bool(ev.get("done")),
                    "colorVar": ev.get("colorVar") or "",
                }
                _write_file(root, rel, dump_frontmatter(meta, str(ev.get("note") or "")), index, written)
                keep.add(rel)
                _retire_duplicate_records(root, rel, "07-calendar", str(ev["id"]), index)

            for board in state.get("boards") or []:
                if not isinstance(board, dict) or not board.get("id"):
                    continue
                owner = safe_name(str(board.get("topicId") or board.get("id")))
                rel = f"attachments/canvases/{owner}/{safe_name(str(board['id']))}.json"
                _write_file(root, rel, json.dumps(board, ensure_ascii=False, indent=2), index, written)
                keep.add(rel)
            for rec in state.get("excalidrawRecords") or []:
                if not isinstance(rec, dict) or not rec.get("id"):
                    continue
                owner = safe_name(str(rec.get("topicId") or rec.get("id")))
                rel = f"attachments/canvases/{owner}/{safe_name(str(rec['id']))}.excalidraw"
                _write_file(root, rel, json.dumps(rec, ensure_ascii=False, indent=2), index, written)
                keep.add(rel)

            pdf_root = root / "attachments" / "pdfs"
            if pdf_root.is_dir():
                for pdf in pdf_root.rglob("*"):
                    if pdf.is_file() and not CONFLICT_RE.search(pdf.name):
                        rel = pdf.relative_to(root).as_posix()
                        written[rel] = _hash_bytes(pdf.read_bytes())
                        keep.add(rel)
            pdf_dir = get_data_dir() / "pdfs"
            if pdf_dir.is_dir():
                for pdf in pdf_dir.iterdir():
                    if pdf.is_file():
                        owner = safe_name(pdf.stem, fallback="pdf")
                        rel = f"attachments/pdfs/{owner}/{pdf.name}"
                        dest = root / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if not dest.is_file():
                            dest.write_bytes(pdf.read_bytes())
                        written[rel] = _hash_bytes(dest.read_bytes())
                        keep.add(rel)

            # Ignore Markdown this export is about to remove, but keep an image another file still uses.
            doomed_md = {rel for rel in managed_before if rel not in keep and rel.endswith(".md")}
            for rel in _images_still_linked(root, doomed_md):
                if rel in managed_before:
                    keep.add(rel)

            # Remove only files this exporter previously managed and no longer keeps.
            for rel in managed_before:
                if rel in keep or CONFLICT_RE.search(Path(rel).name) or rel.startswith(".scholarflow/"):
                    continue
                _retire_file(root, rel, index)

            if ai_config is not None:
                state["aiConfig"] = ai_config
            save_index(_hash_tree(root), managed=keep, vault_path=root)
            return {"ok": True, "files": len(keep), "path": str(root), "kept_external": _kept_external}
        finally:
            _writing = False


def _iter_md(root: Path, prefix: str) -> Iterable[Path]:
    folder = root / prefix
    if not folder.is_dir():
        return []
    out = []
    for path in folder.rglob("*.md"):
        if path.is_file() and not CONFLICT_RE.search(path.name) and path.name != "README.md":
            out.append(path)
    return sorted(out)


def _md_record_id(root: Path, path: Path) -> str:
    meta, _ = parse_frontmatter(_read_text(path))
    if meta.get("id"):
        return str(meta.get("id"))
    # A file without an id is its own record. A shared name segment is not an id.
    return path.relative_to(root).as_posix()


def _explicit_record_id(path: Path) -> str:
    meta, _ = parse_frontmatter(_read_text(path))
    return str(meta.get("id") or "")


def _matching_record_files(root: Path, prefix: str, record_id: str) -> List[str]:
    matches = []
    for path in _iter_md(root, prefix):
        if _md_record_id(root, path) == str(record_id):
            matches.append(path.relative_to(root).as_posix())
    return sorted(matches)


def _prefer_record_rel(root: Path, matches: List[str]) -> str:
    def sort_key(rel: str) -> Tuple[float, str]:
        path = _contained_path(root, rel)
        try:
            mtime = path.stat().st_mtime if path and path.is_file() else 0.0
        except OSError:
            mtime = 0.0
        return (-mtime, rel)

    return sorted(matches, key=sort_key)[0]


def _export_record_rel(root: Path, prefix: str, record_id: str, canonical_rel: str) -> str:
    matches = _matching_record_files(root, prefix, record_id)
    if not matches:
        return canonical_rel
    return _prefer_record_rel(root, matches)


def _retire_duplicate_records(root: Path, chosen_rel: str, prefix: str, record_id: str, index: Dict[str, str]) -> None:
    chosen = _contained_path(root, chosen_rel)
    kept = chosen.read_bytes() if chosen and chosen.is_file() else b""
    for path in _iter_md(root, prefix):
        rel = path.relative_to(root).as_posix()
        if rel == chosen_rel:
            continue
        # Only an explicit shared id is the same record. Do not delete a distinct file.
        if _explicit_record_id(path) != str(record_id):
            continue
        try:
            differs = path.read_bytes() != kept
        except OSError:
            continue
        _retire_file(root, rel, index, force_copy=differs)


def import_vault(root: Optional[Path] = None, merge_previous: bool = True) -> Dict[str, Any]:
    global _applying
    root = root or active_vault_path()
    if not root:
        return {"ok": False, "reason": "inactive"}
    with vault_lock, kv_write_lock:
        _applying = True
        try:
            previous = _load_state()
            prev_items = _load_items()
            prev_ai = previous.get("aiConfig") if isinstance(previous, dict) else None
            prev_templates = previous.get("draftTemplates") if isinstance(previous, dict) else []
            state: Dict[str, Any] = {
                "topics": [],
                "papers": [],
                "docs": [],
                "projects": {},
                "rebuttals": [],
                "manuscripts": [],
                "draftTemplates": prev_templates if isinstance(prev_templates, list) else [],
                "boards": [],
                "excalidrawRecords": [],
                "calendarEvents": [],
            }
            if merge_previous and isinstance(previous, dict):
                for key, value in previous.items():
                    if key not in state and key != "aiConfig":
                        state[key] = value
            items: List[Dict[str, Any]] = []
            imported_rels: set[str] = set()
            seen_ids: set[str] = set()

            for folder, item_type in [("00-inbox", "inbox"), ("01-notes", "note"), ("02-todos", "todo")]:
                grouped: Dict[str, List[Path]] = {}
                for path in _iter_md(root, folder):
                    meta, _body = parse_frontmatter(_read_text(path))
                    item_id = str(meta.get("id") or _md_record_id(root, path))
                    grouped.setdefault(item_id, []).append(path)
                for item_id, paths in grouped.items():
                    if item_id in seen_ids:
                        continue
                    seen_ids.add(item_id)
                    chosen_rel = _prefer_record_rel(root, [path.relative_to(root).as_posix() for path in paths])
                    path = root / chosen_rel
                    meta, body = parse_frontmatter(_read_text(path))
                    imported_rels.add(chosen_rel)
                    title = str(meta.get("title") or path.stem)
                    content = _note_body_for_app(body.strip(), path, root)
                    item = {
                        "id": item_id,
                        "itemType": str(meta.get("type") or item_type),
                        "title": title,
                        "text": title,
                        "content": content,
                        "notes": content,
                        "status": meta.get("status") or "open",
                        "priority": meta.get("priority") or "medium",
                        "dueDate": meta.get("dueDate") or "",
                        "topicId": meta.get("topicId") or "",
                        "noteType": meta.get("noteType") or ("研究筆記" if item_type == "note" else ""),
                        "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else [],
                        "pinned": bool(meta.get("pinned")),
                        "kindHint": str(meta.get("type") or item_type),
                        "createdAt": meta.get("createdAt") or int(time.time() * 1000),
                        "updatedAt": meta.get("updatedAt") or int(time.time() * 1000),
                    }
                    if merge_previous:
                        item = _merge_record(_records_by_id(prev_items).get(item_id), item)
                    items.append(item)

            projects_root = root / "03-projects"
            if projects_root.is_dir():
                for folder in sorted(p for p in projects_root.iterdir() if p.is_dir()):
                    project_file = folder / "project.md"
                    meta, body = parse_frontmatter(_read_text(project_file) if project_file.is_file() else "")
                    topic_id = str(meta.get("id") or folder.name.split("--")[-1])
                    name = str(meta.get("name") or folder.name.split("--")[0])
                    topic = {
                        "id": topic_id,
                        "name": name,
                        "keywords": meta.get("keywords") if isinstance(meta.get("keywords"), list) else [],
                        "description": meta.get("description") or "",
                    }
                    if "colorVar" in meta:
                        topic["colorVar"] = meta.get("colorVar") or ""
                    if merge_previous:
                        topic = _merge_record(_records_by_id(previous.get("topics")).get(topic_id), topic)
                    state["topics"].append(topic)
                    method_rel = str(meta.get("methodFlow") or f"attachments/method-flows/{safe_name(topic_id)}/method-flow.json")
                    method_path = _contained_path(root, method_rel)
                    method_flow = {"nodes": [], "edges": []}
                    if method_path and method_path.is_file():
                        imported_rels.add(method_path.relative_to(root).as_posix())
                        try:
                            loaded = json.loads(method_path.read_text(encoding="utf-8"))
                            if isinstance(loaded, dict):
                                method_flow = loaded
                        except (OSError, json.JSONDecodeError):
                            pass
                    if project_file.is_file():
                        imported_rels.add(project_file.relative_to(root).as_posix())
                    for extra_name in ("milestones.md", "experiments.md", "venues.md", "qa.md"):
                        extra_path = folder / extra_name
                        if extra_path.is_file():
                            imported_rels.add(extra_path.relative_to(root).as_posix())
                    proj = {
                        "topicId": topic_id,
                        "phase": meta.get("phase") or "scoping",
                        "priority": meta.get("priority") or "medium",
                        "targetVenue": meta.get("targetVenue") or "",
                        "deadline": meta.get("deadline") or "",
                        "goalWords": meta.get("goalWords") or 3000,
                        "notes": _note_body_for_app(body.strip(), project_file, root) if project_file.is_file() else "",
                        "milestones": _parse_records_md(_read_text(folder / "milestones.md"), "note") if (folder / "milestones.md").is_file() else [],
                        "experiments": _parse_records_md(_read_text(folder / "experiments.md"), "notes") if (folder / "experiments.md").is_file() else [],
                        "venues": _parse_records_md(_read_text(folder / "venues.md"), "note") if (folder / "venues.md").is_file() else [],
                        "qaBank": _parse_records_md(_read_text(folder / "qa.md"), "answer") if (folder / "qa.md").is_file() else [],
                        "methodFlow": method_flow,
                        "knowledgeCategories": [],
                        "knowledgeItems": [],
                    }
                    knowledge_root = folder / "knowledge"
                    seen_cats = {}
                    if knowledge_root.is_dir():
                        for card_path in knowledge_root.rglob("*.md"):
                            if CONFLICT_RE.search(card_path.name):
                                continue
                            imported_rels.add(card_path.relative_to(root).as_posix())
                            cmeta, cbody = parse_frontmatter(_read_text(card_path))
                            cat_id = str(cmeta.get("categoryId") or "kc_ref")
                            cat_name = str(cmeta.get("category") or card_path.parent.name)
                            if cat_id not in seen_cats:
                                seen_cats[cat_id] = {"id": cat_id, "name": cat_name}
                            extra = []
                            summary_lines = []
                            in_fields = False
                            for line in cbody.splitlines():
                                if line.strip() == "## 欄位":
                                    in_fields = True
                                    continue
                                if in_fields and line.strip().startswith("- ") and ":" in line:
                                    key, val = line.strip()[2:].split(":", 1)
                                    extra.append({"key": key.strip(), "val": val.strip()})
                                elif not in_fields:
                                    summary_lines.append(line)
                            proj["knowledgeItems"].append(
                                {
                                    "id": str(cmeta.get("id") or card_path.stem.split("--")[0]),
                                    "categoryId": cat_id,
                                    "title": cmeta.get("title") or card_path.stem,
                                    "summary": _note_body_for_app("\n".join(summary_lines).strip(), card_path, root),
                                    "tags": cmeta.get("tags") if isinstance(cmeta.get("tags"), list) else [],
                                    "source": cmeta.get("source") or "",
                                    "pinned": bool(cmeta.get("pinned")),
                                    "extraFields": extra,
                                    "updatedAt": cmeta.get("updatedAt") or int(time.time() * 1000),
                                }
                            )
                    proj["knowledgeCategories"] = list(seen_cats.values())
                    if merge_previous:
                        prev_proj = previous.get("projects", {}).get(topic_id) if isinstance(previous.get("projects"), dict) else None
                        if isinstance(prev_proj, dict):
                            merged_proj = dict(prev_proj)
                            merged_proj.update(proj)
                            for key in ("milestones", "experiments", "venues", "qaBank", "knowledgeItems", "knowledgeCategories"):
                                merged_proj[key] = _merge_record_list(prev_proj.get(key), proj.get(key) or [])
                            proj = merged_proj
                    state["projects"][topic_id] = proj

            paper_labels = {
                "摘要": "abstract",
                "研究問題": "researchQuestion",
                "方法": "methodology",
                "主要發現": "keyFindings",
                "限制": "limitations",
                "研究缺口": "researchGap",
                "關鍵引文": "keyQuote",
                "精讀筆記": "aiOrganizedMarkdown",
            }
            seen_papers: set[str] = set()
            paper_groups: Dict[str, List[Path]] = {}
            for path in _iter_md(root, "04-papers"):
                meta, _body = parse_frontmatter(_read_text(path))
                paper_id = str(meta.get("id") or _md_record_id(root, path))
                paper_groups.setdefault(paper_id, []).append(path)
            for paper_id, paths in paper_groups.items():
                if paper_id in seen_papers:
                    continue
                seen_papers.add(paper_id)
                chosen_rel = _prefer_record_rel(root, [path.relative_to(root).as_posix() for path in paths])
                path = root / chosen_rel
                meta, body = parse_frontmatter(_read_text(path))
                imported_rels.add(chosen_rel)
                extract = {
                    "researchQuestion": "",
                    "methodology": "",
                    "keyFindings": "",
                    "limitations": "",
                    "researchGap": "",
                    "keyQuote": "",
                }
                paper = {
                    "id": str(meta.get("id") or path.stem.split("--")[0]),
                    "citeKey": meta.get("citeKey") or "",
                    "title": meta.get("title") or path.stem,
                    "authors": meta.get("authors") if isinstance(meta.get("authors"), list) else [],
                    "year": meta.get("year") or "",
                    "venue": meta.get("venue") or "",
                    "doi": meta.get("doi") or "",
                    "status": meta.get("status") or "",
                    "topicIds": meta.get("topicIds") if isinstance(meta.get("topicIds"), list) else [],
                    "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else [],
                    "abstract": "",
                    "extract": extract,
                    "aiOrganizedMarkdown": "",
                }
                current_key = ""
                for heading, section in split_sections(body):
                    text = _note_body_for_app(section, path, root)
                    key = paper_labels.get(heading) if heading else ""
                    if heading and not key:
                        extra = f"## {heading}\n{text}".strip()
                        if current_key == "abstract":
                            paper["abstract"] = (paper["abstract"] + "\n\n" + extra).strip()
                        elif current_key == "aiOrganizedMarkdown" or not current_key:
                            paper["aiOrganizedMarkdown"] = (paper["aiOrganizedMarkdown"] + "\n\n" + extra).strip()
                            current_key = current_key or "aiOrganizedMarkdown"
                        else:
                            extract[current_key] = (extract.get(current_key, "") + "\n\n" + extra).strip()
                        continue
                    if key:
                        current_key = key
                    if key == "abstract":
                        paper["abstract"] = text
                    elif key == "aiOrganizedMarkdown":
                        paper["aiOrganizedMarkdown"] = text
                    elif key:
                        extract[key] = text
                if merge_previous:
                    paper = _merge_record(_records_by_id(previous.get("papers")).get(paper["id"]), paper)
                    if isinstance(paper.get("extract"), dict):
                        extract_merged = dict(paper["extract"])
                        extract_merged.update(extract)
                        paper["extract"] = extract_merged
                state["papers"].append(paper)

            docs: Dict[str, Dict[str, Any]] = {}
            seen_paras: set[str] = set()
            para_groups: Dict[str, List[Path]] = {}
            for path in _iter_md(root, "05-writing/paragraphs"):
                meta, _body = parse_frontmatter(_read_text(path))
                para_id = str(meta.get("id") or _md_record_id(root, path))
                para_groups.setdefault(para_id, []).append(path)
            for para_id, paths in para_groups.items():
                if para_id in seen_paras:
                    continue
                seen_paras.add(para_id)
                chosen_rel = _prefer_record_rel(root, [path.relative_to(root).as_posix() for path in paths])
                path = root / chosen_rel
                meta, body = parse_frontmatter(_read_text(path))
                imported_rels.add(chosen_rel)
                doc_id = str(meta.get("docId") or "doc_main")
                doc = docs.setdefault(doc_id, {"id": doc_id, "title": meta.get("docTitle") or "寫作段落庫", "paragraphs": []})
                para = {
                    "id": str(meta.get("id") or path.stem.split("--")[0]),
                    "label": meta.get("label") or meta.get("title") or "",
                    "role": meta.get("role") or "",
                    "topicId": meta.get("topicId") or "",
                    "status": meta.get("status") or "",
                    "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else [],
                    "text": body.strip(),
                }
                if isinstance(meta.get("secondaryTopicIds"), list):
                    para["secondaryTopicIds"] = meta.get("secondaryTopicIds")
                if merge_previous:
                    prev_paras = []
                    for prev_doc in previous.get("docs") or []:
                        if isinstance(prev_doc, dict):
                            prev_paras.extend(prev_doc.get("paragraphs") or [])
                    para = _merge_record(_records_by_id(prev_paras).get(para["id"]), para)
                doc["paragraphs"].append(para)
            state["docs"] = list(docs.values()) or [{"id": "doc_main", "title": "寫作段落庫", "paragraphs": []}]

            ms_root = root / "05-writing" / "manuscripts"
            if ms_root.is_dir():
                for folder in sorted(p for p in ms_root.iterdir() if p.is_dir()):
                    for ms_file in folder.glob("*.md"):
                        if ms_file.is_file() and not CONFLICT_RE.search(ms_file.name):
                            imported_rels.add(ms_file.relative_to(root).as_posix())
                    meta, body = parse_frontmatter(_read_text(folder / "manuscript.md") if (folder / "manuscript.md").is_file() else "")
                    ms = {
                        "id": str(meta.get("id") or folder.name.split("--")[-1]),
                        "title": meta.get("title") or folder.name,
                        "abstract": body.strip(),
                        "targetVenue": meta.get("targetVenue") or "",
                        "status": meta.get("status") or "",
                        "sections": [],
                        "figuresTables": [],
                    }
                    figures_file = folder / "figures.md"
                    if figures_file.is_file():
                        for line in _read_text(figures_file).splitlines():
                            if line.strip().startswith("- ") and ":" in line:
                                label, caption = line.strip()[2:].split(":", 1)
                                ms["figuresTables"].append({"label": label.strip(), "caption": caption.strip()})
                    for sec_path in sorted(folder.glob("*.md")):
                        if sec_path.name in {"manuscript.md", "figures.md"} or CONFLICT_RE.search(sec_path.name):
                            continue
                        smeta, sbody = parse_frontmatter(_read_text(sec_path))
                        section = {
                            "id": smeta.get("id") or sec_path.stem,
                            "title": smeta.get("title") or sec_path.stem,
                            "notes": "",
                            "paragraphs": [],
                        }
                        current = None
                        notes_buf: List[str] = []
                        for heading, text in split_sections(sbody):
                            if not heading:
                                notes_buf.append(text)
                                continue
                            para_meta = parse_kv_block(text)
                            leftover = []
                            for line in text.splitlines():
                                stripped = line.strip()
                                if stripped.startswith("- ") and ":" in stripped:
                                    continue
                                leftover.append(line)
                            section["paragraphs"].append(
                                {
                                    "id": para_meta.get("id") or heading,
                                    "title": heading,
                                    "role": para_meta.get("role") or "",
                                    "topicSentence": para_meta.get("topicSentence") or "",
                                    "claim": para_meta.get("claim") or "",
                                    "evidence": para_meta.get("evidence") or "",
                                    "transition": para_meta.get("transition") or "",
                                    "status": para_meta.get("status") or "",
                                    "text": "\n".join(leftover).strip(),
                                }
                            )
                        section["notes"] = "\n".join(notes_buf).strip()
                        ms["sections"].append(section)
                    if merge_previous:
                        prev_ms = _records_by_id(previous.get("manuscripts")).get(ms["id"])
                        if isinstance(prev_ms, dict):
                            merged_ms = dict(prev_ms)
                            merged_ms.update(ms)
                            prev_sections = _records_by_id(prev_ms.get("sections"))
                            sections = []
                            for section in ms.get("sections") or []:
                                prev_sec = prev_sections.get(str(section.get("id") or ""))
                                merged_sec = _merge_record(prev_sec, section)
                                if isinstance(prev_sec, dict):
                                    merged_sec["paragraphs"] = _merge_record_list(prev_sec.get("paragraphs"), section.get("paragraphs") or [])
                                sections.append(merged_sec)
                            merged_ms["sections"] = sections
                            ms = merged_ms
                    state["manuscripts"].append(ms)

            reb_root = root / "06-rebuttals"
            if reb_root.is_dir():
                for folder in sorted(p for p in reb_root.iterdir() if p.is_dir()):
                    path = folder / "rebuttal.md"
                    if not path.is_file():
                        continue
                    imported_rels.add(path.relative_to(root).as_posix())
                    meta, body = parse_frontmatter(_read_text(path))
                    rnd = {
                        "id": str(meta.get("id") or folder.name.split("--")[-1]),
                        "journal": meta.get("journal") or folder.name,
                        "manuscriptTitle": meta.get("manuscriptTitle") or "",
                        "deadline": meta.get("deadline") or "",
                        "comments": [],
                    }
                    current = None
                    mode = ""
                    buf: List[str] = []

                    def flush() -> None:
                        nonlocal buf, mode, current
                        if current is not None and mode in {"comment", "response"}:
                            current["comment" if mode == "comment" else "response"] = "\n".join(buf).strip()
                        buf = []

                    for line in body.splitlines():
                        if line.startswith("## "):
                            flush()
                            if current:
                                rnd["comments"].append(current)
                            current = {"id": "", "code": line[3:].strip(), "comment": "", "response": ""}
                            mode = ""
                        elif line.startswith("### 意見"):
                            flush()
                            mode = "comment"
                        elif line.startswith("### 回覆"):
                            flush()
                            mode = "response"
                        elif current is not None and line.strip().startswith("- ") and ":" in line and mode == "":
                            key, val = line.strip()[2:].split(":", 1)
                            current[key.strip()] = val.strip()
                        elif mode:
                            buf.append(line)
                    flush()
                    if current:
                        rnd["comments"].append(current)
                    if merge_previous:
                        rnd = _merge_record(_records_by_id(previous.get("rebuttals")).get(rnd["id"]), rnd)
                    state["rebuttals"].append(rnd)

            seen_events: set[str] = set()
            event_groups: Dict[str, List[Path]] = {}
            for path in _iter_md(root, "07-calendar"):
                event_id = _md_record_id(root, path)
                event_groups.setdefault(event_id, []).append(path)
            for event_id, paths in event_groups.items():
                if event_id in seen_events:
                    continue
                seen_events.add(event_id)
                chosen_rel = _prefer_record_rel(root, [path.relative_to(root).as_posix() for path in paths])
                path = root / chosen_rel
                meta, body = parse_frontmatter(_read_text(path))
                imported_rels.add(chosen_rel)
                event = {
                    "id": event_id,
                    "title": meta.get("title") or path.stem,
                    "date": meta.get("date") or "",
                    "time": meta.get("time") or "",
                    "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else [],
                    "topicId": meta.get("topicId") or "",
                    "note": body.strip(),
                    "done": bool(meta.get("done")),
                }
                if "colorVar" in meta:
                    event["colorVar"] = meta.get("colorVar") or ""
                if merge_previous:
                    event = _merge_record(_records_by_id(previous.get("calendarEvents")).get(event["id"]), event)
                state["calendarEvents"].append(event)

            canvas_root = root / "attachments" / "canvases"
            if canvas_root.is_dir():
                for path in canvas_root.rglob("*"):
                    if not path.is_file() or CONFLICT_RE.search(path.name):
                        continue
                    if path.suffix not in {".json", ".excalidraw"}:
                        continue
                    imported_rels.add(path.relative_to(root).as_posix())
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        continue
                    if not isinstance(data, dict):
                        continue
                    if path.suffix == ".excalidraw":
                        state["excalidrawRecords"].append(data)
                    elif path.suffix == ".json":
                        state["boards"].append(data)

            if prev_ai is not None:
                state["aiConfig"] = prev_ai

            kv_put(STATE_KEY, state)
            kv_put(ITEMS_KEY, items)
            kv_put(INBOX_KEY, [item for item in items if item.get("itemType") == "inbox"])
            kv_put(CALENDAR_KEY, state["calendarEvents"])

            pdf_root = root / "attachments" / "pdfs"
            if pdf_root.is_dir():
                for pdf in pdf_root.rglob("*"):
                    if pdf.is_file() and not CONFLICT_RE.search(pdf.name):
                        imported_rels.add(pdf.relative_to(root).as_posix())
            if (root / "README.md").is_file():
                imported_rels.add("README.md")
            if _index_is_for(root):
                for rel in load_managed():
                    if not rel.startswith("attachments/images/") or CONFLICT_RE.search(Path(rel).name):
                        continue
                    path = _contained_path(root, rel)
                    if path and path.is_file():
                        imported_rels.add(rel)
            save_index(_hash_tree(root), managed=imported_rels, vault_path=root)
            return {"ok": True, "items": len(items), "topics": len(state["topics"]), "path": str(root)}
        finally:
            _applying = False


def _snapshot_before_switch() -> Dict[str, Any]:
    return create_snapshot(label="切換 Markdown 資料夾前快照", source="vault", write_file=True)


def create_account(user_name: str, location: str) -> Dict[str, Any]:
    name = str(user_name or "").strip()
    loc = str(location or "").strip()
    if not name:
        raise ValueError("請填寫使用者名稱")
    if not loc:
        raise ValueError("請選擇資料夾位置")
    parent = Path(loc).expanduser()
    if not parent.is_absolute():
        parent = (Path.cwd() / parent).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    root = parent / f"ScholarFlow-{safe_name(name, fallback='account')}"
    if root.exists() and looks_like_vault(root):
        raise ValueError("這個位置已經有 ScholarFlow 資料夾，請改用開啟既有資料夾")
    if root.exists() and not folder_is_empty_for_export(root):
        raise ValueError("目標資料夾不是空的，請改選位置或開啟既有資料夾")
    snap = _snapshot_before_switch()
    _ensure_layout(root)
    (root / "README.md").write_text(_readme(name), encoding="utf-8")
    save_config({"path": str(root.resolve()), "user_name": name, "opened_at": int(time.time() * 1000)})
    exported = export_vault(root)
    start_watcher()
    return {
        "ok": True,
        "path": str(root.resolve()),
        "user_name": name,
        "snapshot_id": snap.get("id"),
        "exported": exported,
        "tree": list_tree(root),
    }


def open_vault(path_str: str) -> Dict[str, Any]:
    raw = str(path_str or "").strip()
    if not raw:
        raise ValueError("請填寫要開啟的資料夾路徑")
    root = Path(raw).expanduser()
    if not root.is_absolute():
        root = (Path.cwd() / root).resolve()
    if not root.exists():
        raise ValueError("找不到這個資料夾")
    if not root.is_dir():
        raise ValueError("請選擇資料夾，而不是檔案")
    empty = folder_is_empty_for_export(root)
    if not empty and not looks_like_vault(root):
        raise ValueError("這個資料夾已有其他檔案，且不是 ScholarFlow 資料夾")
    previous = active_vault_path()
    same_vault = bool(previous and previous.resolve() == root.resolve())
    snap = _snapshot_before_switch()
    cfg = load_config()
    user_name = str(cfg.get("user_name") or "")
    readme = root / "README.md"
    if readme.is_file():
        meta, _ = parse_frontmatter(_read_text(readme))
        user_name = str(meta.get("userName") or user_name)
    save_config({"path": str(root.resolve()), "user_name": user_name, "opened_at": int(time.time() * 1000)})
    if empty:
        _ensure_layout(root)
        if not readme.is_file():
            (root / "README.md").write_text(_readme(user_name or "ScholarFlow"), encoding="utf-8")
        result = export_vault(root)
        mode = "exported"
    else:
        result = import_vault(root, merge_previous=same_vault)
        mode = "imported"
    start_watcher()
    return {
        "ok": True,
        "path": str(root.resolve()),
        "user_name": user_name,
        "snapshot_id": snap.get("id"),
        "mode": mode,
        "result": result,
        "tree": list_tree(root),
    }


def on_store_write(key: str) -> None:
    if _applying or not is_active():
        return
    if key not in RESEARCH_KEYS and key != STATE_KEY:
        return
    try:
        result = export_vault()
        if result.get("kept_external"):
            import_vault()
    except Exception:
        pass


def scan_once() -> Dict[str, Any]:
    global _last_scan_sig
    if _writing or _applying or not is_active():
        return {"ok": False, "changed": False}
    root = active_vault_path()
    if not root:
        return {"ok": False, "changed": False}
    files = {}
    for path in root.rglob("*"):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            try:
                files[rel] = _hash_bytes(path.read_bytes())
            except OSError:
                continue
    sig = json.dumps(files, sort_keys=True)
    index = load_index()
    changed = any(index.get(rel) != digest for rel, digest in files.items() if not rel.startswith(".scholarflow/"))
    missing = any(rel not in files for rel in index if not rel.startswith(".scholarflow/"))
    if not changed and not missing:
        _last_scan_sig = sig
        return {"ok": True, "changed": False}
    if sig == _last_scan_sig:
        return {"ok": True, "changed": False}
    imported = import_vault(root)
    _last_scan_sig = sig
    return {"ok": True, "changed": True, "imported": imported}


def _watch_loop() -> None:
    while not _watcher_stop.wait(0.7):
        try:
            scan_once()
        except Exception:
            continue


def start_watcher() -> None:
    global _watcher_thread
    if not is_active():
        return
    if _watcher_thread and _watcher_thread.is_alive():
        return
    _watcher_stop.clear()
    _watcher_thread = threading.Thread(target=_watch_loop, name="scholarflow-vault-watch", daemon=True)
    _watcher_thread.start()


def stop_watcher() -> None:
    _watcher_stop.set()


def resume_if_configured() -> None:
    if is_active():
        start_watcher()
        try:
            scan_once()
        except Exception:
            pass
