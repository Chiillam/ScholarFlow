#!/usr/bin/env python3
"""One-command launcher for ScholarFlow Local Python FastAPI Backend."""
from __future__ import annotations

import argparse
import os
import threading
import time
import webbrowser

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Start ScholarFlow Local FastAPI Server")
    parser.add_argument("--host", default=os.environ.get("SCHOLARFLOW_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SCHOLARFLOW_PORT", "8000")))
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser window")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}/"
    from backend.editor_auth import get_editor_token, token_path

    get_editor_token()
    print(f"\n✨ ScholarFlow Local Backend starting at {url}")
    print(f"📘 API Docs: {url}docs")
    print(f"📅 ICS Calendar Feed: {url}api/calendar/feed.ics")
    print(f"🔑 AI editor token file: {token_path()}")
    print("   Send it as Authorization: Bearer <token> or X-ScholarFlow-Token.\n")

    if not args.no_browser:
        def _open() -> None:
            time.sleep(1.2)
            try:
                webbrowser.open(url)
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run("backend.main:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
