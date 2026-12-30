"""Background Scheduler, Deadline Scanner, Weekly PhD Meeting Report Generator & Multi-Channel Notifier."""
from __future__ import annotations

import asyncio
import datetime as dt
import smtplib
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional

import httpx

from .calendar_service import collect_all_events
from .config import load_settings
from .database import (
    add_notification,
    create_snapshot,
    get_db_stats,
    get_primary_state,
    get_unified_items,
    list_notifications,
    save_weekly_report,
)


async def push_external_message(title: str, body: str) -> List[str]:
    """Push alert or weekly report to configured Telegram Bot / Webhook / SMTP Email."""
    cfg = load_settings()
    delivered: List[str] = []

    async with httpx.AsyncClient(timeout=12.0) as client:
        # 1. Generic Webhook (Slack / Discord / n8n / Make / Feishu)
        webhook = str(cfg.get("webhook_url") or "").strip()
        if webhook:
            try:
                payload = {"text": f"**{title}**\n\n{body}", "content": f"**{title}**\n\n{body}", "title": title, "body": body}
                r = await client.post(webhook, json=payload)
                if 200 <= r.status_code < 300:
                    delivered.append("webhook")
            except Exception:
                pass

        # 2. Telegram Bot
        tg_tok = str(cfg.get("telegram_bot_token") or "").strip()
        tg_chat = str(cfg.get("telegram_chat_id") or "").strip()
        if tg_tok and tg_chat:
            try:
                r = await client.post(
                    f"https://api.telegram.org/bot{tg_tok}/sendMessage",
                    json={"chat_id": tg_chat, "text": f"📌 {title}\n\n{body[:3500]}"},
                )
                if r.status_code == 200:
                    delivered.append("telegram")
            except Exception:
                pass

    # 3. SMTP Email
    smtp_host = str(cfg.get("smtp_host") or "").strip()
    smtp_user = str(cfg.get("smtp_user") or "").strip()
    smtp_pass = str(cfg.get("smtp_pass") or "").strip()
    smtp_to = str(cfg.get("smtp_to") or "").strip()
    if smtp_host and smtp_to:
        try:
            def _send_mail() -> None:
                msg = MIMEText(body, "plain", "utf-8")
                msg["Subject"] = f"[ScholarFlow] {title}"
                msg["From"] = smtp_user or "scholarflow@localhost"
                msg["To"] = smtp_to
                with smtplib.SMTP(smtp_host, int(cfg.get("smtp_port") or 587), timeout=12) as srv:
                    srv.starttls()
                    if smtp_user and smtp_pass:
                        srv.login(smtp_user, smtp_pass)
                    srv.sendmail(msg["From"], [smtp_to], msg.as_string())

            await asyncio.to_thread(_send_mail)
            delivered.append("email")
        except Exception:
            pass

    return delivered


async def scan_upcoming_deadlines(push_external: bool = False) -> Dict[str, Any]:
    """Scan all platform events for upcoming deadlines within configured window."""
    cfg = load_settings()
    window_days = max(1, int(cfg.get("deadline_alert_days") or 7))
    today = dt.date.today()
    events = collect_all_events()
    upcoming: List[Dict[str, Any]] = []

    for ev in events:
        if ev.get("done"):
            continue
        try:
            d = dt.date.fromisoformat(ev["date"])
        except ValueError:
            continue
        delta = (d - today).days
        if -1 <= delta <= window_days:
            upcoming.append({**ev, "days_left": delta})

    existing_titles = {n["title"] for n in list_notifications(limit=60)}
    created = 0
    for u in upcoming:
        tag = "已逾期" if u["days_left"] < 0 else ("今日截止" if u["days_left"] == 0 else f"剩 {u['days_left']} 天")
        title = f"⏰ [{tag}] {u['title']}"
        if title in existing_titles:
            continue
        body = f"日期：{u['date']}（{u['category']}）\n{u.get('description', '')}".strip()
        channels = await push_external_message(title, body) if push_external else []
        add_notification(
            kind="deadline",
            level="urgent" if u["days_left"] <= 2 else "warn",
            title=title,
            body=body,
            due_date=u["date"],
            delivered_channels=",".join(channels),
        )
        created += 1

    return {"window_days": window_days, "upcoming_count": len(upcoming), "new_alerts": created, "upcoming": upcoming}


async def generate_weekly_report(push_external: bool = False) -> Dict[str, Any]:
    """Generate a Traditional Chinese PhD Group Meeting Weekly Report from SQLite workspace data."""
    today = dt.date.today()
    start = today - dt.timedelta(days=7)
    p_start, p_end = start.isoformat(), today.isoformat()

    state = get_primary_state()
    topics = state.get("topics") or []
    papers = state.get("papers") or []
    docs = state.get("docs") or []
    proj_map = state.get("projects") or {}
    unified = get_unified_items()
    db_stats = get_db_stats()

    read_papers = [p for p in papers if p.get("status") == "read"]
    total_paras = sum(len(d.get("paragraphs") or []) for d in docs)
    total_words = sum(len(str(pr.get("text") or "")) for d in docs for pr in (d.get("paragraphs") or []))

    done_ms: List[str] = []
    open_ms: List[str] = []
    for t in topics:
        proj = proj_map.get(t.get("id", "")) or {}
        for ms in proj.get("milestones") or []:
            label = f"[{t.get('name', '')[:12]}] {ms.get('title', '')}"
            if ms.get("status") == "done":
                done_ms.append(label)
            else:
                due = f"（{ms.get('dueDate')}）" if ms.get("dueDate") else ""
                open_ms.append(f"{label}{due}")

    events = collect_all_events()
    upcoming_14: List[str] = []
    for ev in events:
        if ev.get("done"):
            continue
        try:
            delta = (dt.date.fromisoformat(ev["date"]) - today).days
            if 0 <= delta <= 14:
                upcoming_14.append(f"- **{ev['date']}**（剩 {delta} 天）· {ev['title']}（{ev['category']}）")
        except ValueError:
            continue

    open_todos = [it for it in unified if it.get("itemType") == "todo" and it.get("status") != "done" and it.get("status") != "archived"]
    notes_cnt = sum(1 for it in unified if it.get("itemType") == "note" and it.get("status") != "archived")

    stats = {
        "topics": len(topics),
        "papers_total": len(papers),
        "papers_read": len(read_papers),
        "pdfs_indexed": db_stats["pdf_documents"],
        "rag_chunks": db_stats["rag_chunks"],
        "paragraphs": total_paras,
        "draft_chars": total_words,
        "milestones_done": len(done_ms),
        "milestones_open": len(open_ms),
        "open_todos": len(open_todos),
        "notes": notes_cnt,
    }

    title = f"博士研究每週組會彙報（{p_start} ～ {p_end}）"
    md_lines = [
        f"# 📋 {title}",
        "",
        "## 1. 本週研究量化總覽",
        f"- **研究專案數**：{stats['topics']} 個（已完成里程碑 {stats['milestones_done']} 項／進行中 {stats['milestones_open']} 項）",
        f"- **文獻精讀進度**：累計 {stats['papers_total']} 篇（已精讀 {stats['papers_read']} 篇；後端 PDF 全文索引 {stats['pdfs_indexed']} 篇 / {stats['rag_chunks']} 段落）",
        f"- **學術寫作產出**：共 {stats['paragraphs']} 個寫作段落（約 {stats['draft_chars']:,} 字元）",
        f"- **筆記與待辦**：普通筆記 {stats['notes']} 篇、待完成待辦 {stats['open_todos']} 項",
        "",
        "## 2. 已完成里程碑與近期精讀文獻",
    ]
    if done_ms:
        md_lines.extend(f"- ✅ {m}" for m in done_ms[:8])
    else:
        md_lines.append("- （尚無標記完成之里程碑）")
    if read_papers:
        md_lines.append("")
        md_lines.append("**近期精讀文獻**：")
        for p in read_papers[:5]:
            md_lines.append(f"- `[@{p.get('citeKey', '')}]` {p.get('title', '')}（{p.get('year', '')}）")

    md_lines.extend(["", "## 3. 未來 14 天重要截稿與行程"])
    if upcoming_14:
        md_lines.extend(upcoming_14[:10])
    else:
        md_lines.append("- 未來 14 天內無迫切截稿項目。")

    md_lines.extend(["", "## 4. 下週優先推進清單"])
    if open_todos:
        for td in open_todos[:6]:
            due = f"（截止：{td.get('dueDate')}）" if td.get("dueDate") else ""
            md_lines.append(f"- [ ] {td.get('title') or td.get('text')}{due}")
    elif open_ms:
        for m in open_ms[:6]:
            md_lines.append(f"- [ ] {m}")
    else:
        md_lines.append("- [ ] 規劃下週精讀論文與初稿撰寫目標")

    markdown = "\n".join(md_lines)
    saved = save_weekly_report(p_start, p_end, title, markdown, stats)

    channels: List[str] = []
    if push_external:
        channels = await push_external_message(title, markdown)
    add_notification(
        kind="weekly_report",
        level="info",
        title=f"📋 已自動生成：{title}",
        body=f"累計已精讀 {stats['papers_read']} 篇文獻、{stats['paragraphs']} 寫作段落、未來 14 天有 {len(upcoming_14)} 項行程。",
        delivered_channels=",".join(channels),
    )
    saved["delivered_channels"] = channels
    return saved


class BackgroundScheduler:
    """Lightweight asyncio background loop for automated backups and deadline scanning."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task[Any]] = None
        self._stop = asyncio.Event()
        self.last_backup_at: Optional[int] = None
        self.last_scan_at: Optional[int] = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        # Initial quick scan shortly after startup
        await asyncio.sleep(3)
        while not self._stop.is_set():
            try:
                cfg = load_settings()
                now = int(dt.datetime.now().timestamp())
                # Periodic deadline scan every 6 hours
                if not self.last_scan_at or (now - self.last_scan_at) >= 6 * 3600:
                    await scan_upcoming_deadlines(push_external=False)
                    self.last_scan_at = now
                # Periodic automatic backup snapshot
                if cfg.get("auto_backup_enabled", True):
                    interval_sec = max(1, int(cfg.get("backup_interval_hours") or 24)) * 3600
                    if not self.last_backup_at or (now - self.last_backup_at) >= interval_sec:
                        create_snapshot(label="排程自動備份快照", source="scheduled", write_file=True)
                        self.last_backup_at = now
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=300)
            except asyncio.TimeoutError:
                continue


scheduler = BackgroundScheduler()
