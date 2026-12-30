"""RFC 5545 iCalendar (.ics) Feed Generator syncing all ScholarFlow deadlines, milestones, journals, todos & custom events."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List

from .database import get_primary_state, get_unified_items, kv_get


def normalize_ymd(raw: Any) -> str:
    s = str(raw or "").strip()
    m = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def collect_all_events() -> List[Dict[str, Any]]:
    """Aggregate dated events from all ScholarFlow platforms stored in SQLite."""
    events: List[Dict[str, Any]] = []
    state = get_primary_state()
    topics = state.get("topics") or []
    proj_map = state.get("projects") or {}

    for t in topics:
        tid = t.get("id", "")
        tname = t.get("name", tid)
        proj = proj_map.get(tid) or {}
        venue_dates = set()

        for ms in proj.get("milestones") or []:
            ymd = normalize_ymd(ms.get("dueDate"))
            if not ymd:
                continue
            events.append(
                {
                    "uid": f"ms-{tid}-{ms.get('id', ymd)}@scholarflow.local",
                    "kind": "milestone",
                    "category": "研究里程碑",
                    "title": f"[{tname[:12]}] {ms.get('title', '里程碑')}",
                    "date": ymd,
                    "time": "",
                    "done": ms.get("status") == "done",
                    "description": f"專案：{tname}\n狀態：{ms.get('status', 'todo')}\n備註：{ms.get('note', '')}",
                }
            )

        for idx, v in enumerate(proj.get("venues") or []):
            fd = normalize_ymd(v.get("fullDue"))
            if fd:
                venue_dates.add(fd)
                events.append(
                    {
                        "uid": f"venue-full-{tid}-{v.get('id', idx)}@scholarflow.local",
                        "kind": "venue",
                        "category": "期刊截稿",
                        "title": f"📮 {v.get('name', '目標期刊')} 全文截稿",
                        "date": fd,
                        "time": "",
                        "done": v.get("status") == "已錄取",
                        "description": f"專案：{tname}\n分區：{v.get('tier', '')}\n備註：{v.get('notes', '')}",
                    }
                )
            ad = normalize_ymd(v.get("abstractDue"))
            if ad:
                events.append(
                    {
                        "uid": f"venue-abs-{tid}-{v.get('id', idx)}@scholarflow.local",
                        "kind": "venue_abstract",
                        "category": "摘要截稿",
                        "title": f"📝 {v.get('name', '目標期刊')} 摘要截稿",
                        "date": ad,
                        "time": "",
                        "done": v.get("status") == "已錄取",
                        "description": f"專案：{tname}\n分區：{v.get('tier', '')}",
                    }
                )

        dl = normalize_ymd(proj.get("deadline"))
        if dl and dl not in venue_dates:
            events.append(
                {
                    "uid": f"proj-dl-{tid}@scholarflow.local",
                    "kind": "deadline",
                    "category": "專案截稿",
                    "title": f"🎯 {tname} 目標截稿日",
                    "date": dl,
                    "time": "",
                    "done": False,
                    "description": f"專案目標截稿日：{tname}",
                }
            )

        for idx, exp in enumerate(proj.get("experiments") or []):
            ed = normalize_ymd(exp.get("date"))
            if ed:
                events.append(
                    {
                        "uid": f"exp-{tid}-{exp.get('id', idx)}@scholarflow.local",
                        "kind": "experiment",
                        "category": "實驗紀錄",
                        "title": f"🧪 {exp.get('name') or exp.get('title') or '實驗紀錄'}",
                        "date": ed,
                        "time": "",
                        "done": True,
                        "description": f"專案：{tname}\n{exp.get('notes') or exp.get('summary') or ''}",
                    }
                )

    for idx, reb in enumerate(state.get("rebuttals") or []):
        rd = normalize_ymd(reb.get("dueDate") or reb.get("deadline"))
        if rd:
            events.append(
                {
                    "uid": f"rebuttal-{reb.get('id', idx)}@scholarflow.local",
                    "kind": "rebuttal",
                    "category": "審稿回覆截稿",
                    "title": f"📩 審稿回覆截稿：{reb.get('title') or reb.get('venue') or '修訂稿'}",
                    "date": rd,
                    "time": "",
                    "done": reb.get("status") == "submitted",
                    "description": f"期刊：{reb.get('venue', '')}\n狀態：{reb.get('status', '')}",
                }
            )

    # Unified Todos / Notes with dueDate
    for it in get_unified_items():
        if it.get("status") == "archived":
            continue
        dd = normalize_ymd(it.get("dueDate"))
        if not dd:
            continue
        prefix = "✅" if it.get("itemType") == "todo" else "📌"
        events.append(
            {
                "uid": f"unified-{it.get('id', dd)}@scholarflow.local",
                "kind": it.get("itemType", "todo"),
                "category": "統一待辦清單",
                "title": f"{prefix} {it.get('title') or it.get('text') or '待辦事項'}",
                "date": dd,
                "time": "",
                "done": it.get("status") == "done",
                "description": str(it.get("content") or it.get("notes") or "")[:500],
            }
        )

    # Custom Calendar Events (scholarflow_calendar_v1)
    cal_row = kv_get("scholarflow_calendar_v1")
    cal_val = cal_row["value"] if cal_row else {}
    custom_list = cal_val.get("events", []) if isinstance(cal_val, dict) else (cal_val if isinstance(cal_val, list) else [])
    for idx, ev in enumerate(custom_list):
        cd = normalize_ymd(ev.get("date"))
        if not cd:
            continue
        events.append(
            {
                "uid": f"custom-{ev.get('id', idx)}@scholarflow.local",
                "kind": "custom",
                "category": ",".join(ev.get("tags") or ["自訂行程"]),
                "title": ev.get("title") or "研究行程",
                "date": cd,
                "time": str(ev.get("time") or "").strip(),
                "done": bool(ev.get("done")),
                "description": str(ev.get("note") or ev.get("notes") or ""),
            }
        )

    events.sort(key=lambda e: (e["date"], e["time"]))
    return events


def _ics_escape(s: str) -> str:
    return (
        str(s or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def generate_ics_feed(calendar_name: str = "ScholarFlow 博士研究行程") -> str:
    """Generate RFC 5545 .ics calendar feed compatible with Apple Calendar, Google Calendar, and Outlook."""
    events = collect_all_events()
    dtstamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//ScholarFlow//PhD Research Workflow Backend//ZH",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(calendar_name)}",
        "X-WR-TIMEZONE:Asia/Taipei",
    ]

    for ev in events:
        ymd_compact = ev["date"].replace("-", "")
        t_match = re.match(r"^(\d{1,2}):(\d{2})$", ev.get("time") or "")
        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{ev['uid']}")
        lines.append(f"DTSTAMP:{dtstamp}")
        if t_match:
            hh, mm = int(t_match.group(1)), int(t_match.group(2))
            start_dt = dt.datetime.strptime(f"{ev['date']} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M")
            end_dt = start_dt + dt.timedelta(hours=1)
            lines.append(f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}")
            lines.append(f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}")
        else:
            d0 = dt.date.fromisoformat(ev["date"])
            d1 = d0 + dt.timedelta(days=1)
            lines.append(f"DTSTART;VALUE=DATE:{ymd_compact}")
            lines.append(f"DTEND;VALUE=DATE:{d1.strftime('%Y%m%d')}")
        summary = ("[已完成] " if ev["done"] else "") + ev["title"]
        lines.append(f"SUMMARY:{_ics_escape(summary)}")
        if ev.get("description"):
            lines.append(f"DESCRIPTION:{_ics_escape(ev['description'])}")
        if ev.get("category"):
            lines.append(f"CATEGORIES:{_ics_escape(ev['category'])}")
        if not ev["done"] and ev["kind"] in {"venue", "venue_abstract", "deadline", "rebuttal", "milestone", "todo"}:
            lines.extend(
                [
                    "BEGIN:VALARM",
                    "ACTION:DISPLAY",
                    "TRIGGER:-P1D",
                    f"DESCRIPTION:明日提醒：{_ics_escape(ev['title'])}",
                    "END:VALARM",
                ]
            )
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
