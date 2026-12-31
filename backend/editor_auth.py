"""Local token for ScholarFlow record-editor routes."""
from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

from fastapi import Header, HTTPException

from .config import get_data_dir

TOKEN_ENV = "SCHOLARFLOW_EDITOR_TOKEN"
TOKEN_FILENAME = "editor_token"


def token_path() -> Path:
    return get_data_dir() / TOKEN_FILENAME


def get_editor_token() -> str:
    env_token = os.environ.get(TOKEN_ENV, "").strip()
    if env_token:
        return env_token
    path = token_path()
    if path.is_file():
        saved = path.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


def _extract_token(authorization: str | None, header_token: str | None) -> str:
    if header_token and header_token.strip():
        return header_token.strip()
    raw = (authorization or "").strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def require_editor_token(
    authorization: str | None = Header(default=None),
    x_scholarflow_token: str | None = Header(default=None, alias="X-ScholarFlow-Token"),
) -> None:
    expected = get_editor_token()
    provided = _extract_token(authorization, x_scholarflow_token)
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Missing or invalid editor token")
