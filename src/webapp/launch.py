"""Open the app with one click: ``python -m src.webapp.launch``, what the desktop icon runs
(``scripts/create_desktop_icon.ps1``). It opens the browser on the app, starting the server first unless one is up; the
server then runs in this window, and closing the window stops it."""
from __future__ import annotations

import json
import threading
import time
import urllib.request
import webbrowser
from typing import Any, Callable

from .__main__ import main as serve_app
from .settings import WebSettings


def address(host: str, port: int) -> str:
    """The URL a browser on this computer opens: a server bound to every address is reached on the local one."""
    return f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"


def is_up(url: str) -> bool:
    """Whether the app itself, not another program on its port, answers at *url*."""
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=2) as resp:
            body = json.load(resp)
    except (OSError, ValueError):
        return False
    return isinstance(body, dict) and "db_exists" in body


def run(url: str, up: Callable[[str], bool] = is_up, serve: Callable[[], Any] = lambda: serve_app([]),
        show: Callable[[str], Any] = webbrowser.open, pause: float = 0.3, tries: int = 200) -> None:
    """Show *url*, once the server answers; *serve* runs it here (and returns when it stops) unless one is *up*."""
    if up(url):
        show(url)
        return

    def show_when_up() -> None:
        for _ in range(tries):
            if up(url):
                show(url)
                return
            time.sleep(pause)

    threading.Thread(target=show_when_up, daemon=True).start()
    serve()


if __name__ == "__main__":
    print("Stock DB is starting; the browser opens when it is ready. Close this window to stop the app.")
    settings = WebSettings.from_env()
    run(address(settings.host, settings.port))
