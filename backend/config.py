"""Configuration & secure server-side settings manager for ScholarFlow Backend."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(env_path: Path) -> None:
    """Lightweight .env loader without external dependency."""
    if not env_path.is_file():
        return
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


_load_dotenv(PROJECT_ROOT / ".env")


def get_data_dir() -> Path:
    custom = os.environ.get("SCHOLARFLOW_DATA_DIR", "").strip()
    base = Path(custom).expanduser().resolve() if custom else (PROJECT_ROOT / "backend" / "data")
    base.mkdir(parents=True, exist_ok=True)
    (base / "pdfs").mkdir(parents=True, exist_ok=True)
    (base / "backups").mkdir(parents=True, exist_ok=True)
    return base


SECRET_FIELDS = {
    "llm_api_key",
    "zotero_api_key",
    "telegram_bot_token",
    "smtp_pass",
}


def _env_defaults() -> Dict[str, Any]:
    return {
        "ai_mode": os.environ.get("SCHOLARFLOW_AI_MODE", "local"),
        "llm_endpoint": os.environ.get(
            "SCHOLARFLOW_LLM_ENDPOINT", "http://127.0.0.1:11434/v1/chat/completions"
        ),
        "llm_model": os.environ.get("SCHOLARFLOW_LLM_MODEL", "llama3.1"),
        "llm_api_key": os.environ.get("SCHOLARFLOW_LLM_API_KEY", ""),
        "embed_endpoint": os.environ.get("SCHOLARFLOW_EMBED_ENDPOINT", ""),
        "embed_model": os.environ.get("SCHOLARFLOW_EMBED_MODEL", ""),
        "zotero_user_id": os.environ.get("SCHOLARFLOW_ZOTERO_USER_ID", ""),
        "zotero_api_key": os.environ.get("SCHOLARFLOW_ZOTERO_API_KEY", ""),
        "backup_interval_hours": int(os.environ.get("SCHOLARFLOW_BACKUP_INTERVAL_HOURS", "24") or 24),
        "deadline_alert_days": int(os.environ.get("SCHOLARFLOW_DEADLINE_ALERT_DAYS", "7") or 7),
        "weekly_report_enabled": True,
        "auto_backup_enabled": True,
        "webhook_url": os.environ.get("SCHOLARFLOW_WEBHOOK_URL", ""),
        "telegram_bot_token": os.environ.get("SCHOLARFLOW_TELEGRAM_BOT_TOKEN", ""),
        "telegram_chat_id": os.environ.get("SCHOLARFLOW_TELEGRAM_CHAT_ID", ""),
        "smtp_host": os.environ.get("SCHOLARFLOW_SMTP_HOST", ""),
        "smtp_port": int(os.environ.get("SCHOLARFLOW_SMTP_PORT", "587") or 587),
        "smtp_user": os.environ.get("SCHOLARFLOW_SMTP_USER", ""),
        "smtp_pass": os.environ.get("SCHOLARFLOW_SMTP_PASS", ""),
        "smtp_to": os.environ.get("SCHOLARFLOW_SMTP_TO", ""),
    }


def _settings_file() -> Path:
    return get_data_dir() / "settings.json"


def load_settings() -> Dict[str, Any]:
    cfg = _env_defaults()
    sf = _settings_file()
    if sf.is_file():
        try:
            saved = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k in cfg and v is not None:
                        cfg[k] = v
        except (OSError, json.JSONDecodeError):
            pass
    return cfg


def save_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    current = load_settings()
    for k, v in patch.items():
        if k.startswith("clear_"):
            target = k[len("clear_"):]
            if v and target in SECRET_FIELDS:
                current[target] = ""
            continue
        if k not in current:
            continue
        if k in SECRET_FIELDS:
            # Never clobber an existing secret with empty or masked placeholder
            sv = str(v or "").strip()
            if sv and not sv.startswith("••••"):
                current[k] = sv
        else:
            current[k] = v

    sf = _settings_file()
    sf.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(sf, 0o600)
    except OSError:
        pass
    return current


def mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 6:
        return "••••••"
    return "••••" + s[-4:]


def get_public_settings() -> Dict[str, Any]:
    cfg = load_settings()
    pub = dict(cfg)
    for field in SECRET_FIELDS:
        raw = str(cfg.get(field, "") or "")
        pub[f"has_{field}"] = bool(raw)
        pub[field] = mask_secret(raw)
    return pub
