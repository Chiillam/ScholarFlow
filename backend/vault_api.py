"""HTTP routes for ScholarFlow Markdown vault accounts."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .vault import (
    create_account,
    open_vault,
    resolve_vault_file,
    scan_once,
    vault_status,
)

router = APIRouter(prefix="/api/vault", tags=["vault"])


class VaultCreatePayload(BaseModel):
    user_name: str
    location: str


class VaultOpenPayload(BaseModel):
    path: str


@router.get("")
def api_vault_status() -> Dict[str, Any]:
    return vault_status()


@router.post("/create")
def api_vault_create(payload: VaultCreatePayload) -> Dict[str, Any]:
    try:
        return create_account(payload.user_name, payload.location)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/open")
def api_vault_open(payload: VaultOpenPayload) -> Dict[str, Any]:
    try:
        return open_vault(payload.path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/scan")
def api_vault_scan() -> Dict[str, Any]:
    return scan_once()


@router.get("/file")
def api_vault_file(rel: str = Query(..., min_length=1)) -> FileResponse:
    try:
        target = resolve_vault_file(rel)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="找不到附件")
    return FileResponse(str(target), headers={"Cache-Control": "no-cache"})
