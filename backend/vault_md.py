"""Minimal YAML frontmatter and Markdown helpers for ScholarFlow vault files."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)
SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
WHITESPACE_RE = re.compile(r"\s+")


def safe_name(text: str, fallback: str = "untitled", max_len: int = 60) -> str:
    raw = SAFE_NAME_RE.sub("-", str(text or "").strip())
    raw = WHITESPACE_RE.sub("-", raw).strip(" .-")
    if not raw:
        raw = fallback
    return raw[:max_len]


def record_filename(record_id: str, title: str, suffix: str = ".md") -> str:
    rid = safe_name(record_id, fallback="id", max_len=40)
    name = safe_name(title, fallback="untitled")
    return f"{rid}--{name}{suffix}"


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    if text == "" or text == "null" or text == "~":
        return ""
    if text in {"true", "True"}:
        return True
    if text in {"false", "False"}:
        return False
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        inner = text[1:-1]
        if text.startswith('"'):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return inner
        return inner
    if text.startswith("[") and text.endswith("]"):
        try:
            return json.loads(text.replace("'", '"'))
        except json.JSONDecodeError:
            inner = text[1:-1].strip()
            if not inner:
                return []
            return [part.strip().strip("'\"") for part in inner.split(",") if part.strip()]
    if re.fullmatch(r"-?\d+", text):
        try:
            return int(text)
        except ValueError:
            return text
    if re.fullmatch(r"-?\d+\.\d+", text):
        try:
            return float(text)
        except ValueError:
            return text
    return text


def parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    raw = str(text or "")
    match = FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw
    meta: Dict[str, Any] = {}
    current_list: Optional[str] = None
    for line in match.group(1).splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        if current_list and line.startswith("  - "):
            meta.setdefault(current_list, [])
            if isinstance(meta[current_list], list):
                meta[current_list].append(_parse_scalar(line[4:]))
            continue
        current_list = None
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if value == "":
            meta[key] = []
            current_list = key
        else:
            meta[key] = _parse_scalar(value)
    return meta, match.group(2)


def _dump_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if value is None:
        return '""'
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    text = str(value)
    if text == "" or any(ch in text for ch in ":#{}[]&*!|>'\"%@`\n") or text.strip() != text:
        return json.dumps(text, ensure_ascii=False)
    return text


def dump_frontmatter(meta: Dict[str, Any], body: str = "") -> str:
    lines = ["---"]
    for key, value in meta.items():
        if value is None:
            continue
        if isinstance(value, list) and value and all(not isinstance(item, (dict, list)) for item in value):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {_dump_scalar(item)}")
        else:
            lines.append(f"{key}: {_dump_scalar(value)}")
    lines.append("---")
    body_text = str(body or "").rstrip() + ("\n" if str(body or "").strip() else "")
    return "\n".join(lines) + "\n" + body_text


def split_sections(body: str) -> List[Tuple[str, str]]:
    sections: List[Tuple[str, str]] = []
    current = ""
    buf: List[str] = []
    for line in str(body or "").splitlines():
        if line.startswith("## "):
            if current or buf:
                sections.append((current, "\n".join(buf).strip()))
            current = line[3:].strip()
            buf = []
        else:
            buf.append(line)
    if current or buf:
        sections.append((current, "\n".join(buf).strip()))
    return sections


def parse_kv_block(text: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            stripped = stripped[2:]
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip()
        if key:
            out[key] = _parse_scalar(value)
    return out
