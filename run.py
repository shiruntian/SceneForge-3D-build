#!/usr/bin/env python
"""Start the SceneForge workbench.

    python run.py                # http://127.0.0.1:8770
    python run.py --port 8780 --no-browser
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uvicorn  # noqa: E402

from scene_forge.api import app  # noqa: E402


def serve(host: str, port: int, reload: bool) -> None:
    """Run uvicorn on Windows' selector loop.

    uvicorn forces ProactorEventLoop on Windows; its accept path can die with
    WinError 64 when a browser drops keep-alive connections, which silently
    stops the server. The selector loop does not have that failure mode.
    """
    config = uvicorn.Config(
        "scene_forge.api:app" if reload else app,
        host=host,
        port=port,
        log_level="info",
        loop="asyncio",
        reload=reload,
    )
    config.get_loop_factory = lambda: asyncio.SelectorEventLoop
    uvicorn.Server(config).run()


def main() -> int:
    ap = argparse.ArgumentParser(description="SceneForge 场景铸造台")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--reload", action="store_true")
    args = ap.parse_args()
    url = f"http://{args.host}:{args.port}/"
    if not args.no_browser:
        threading.Timer(1.4, lambda: webbrowser.open(url)).start()
    print(f"\n  铸景 SceneForge  ·  {url}\n")
    serve(args.host, args.port, args.reload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
