"""``python -m src.webapp.launch``: what the desktop icon runs. It opens the browser on the app, starting the server
first unless one is up."""
import http.server
import json
import threading

import pytest

from src.webapp import launch


@pytest.fixture
def answer():
    """A local server whose /api/health answers *body*; yields a function giving its port."""
    servers = []

    def start(body):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_port

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_the_app_is_told_from_another_server_and_from_none(answer):
    port = answer(json.dumps({"status": "ok", "db_path": "x", "db_exists": True}).encode())
    assert launch.is_up(f"http://127.0.0.1:{port}") is True
    for body in (b"<html>", b"[]", b'{"status": "ok"}'):
        assert launch.is_up(f"http://127.0.0.1:{answer(body)}") is False
    assert launch.is_up("http://127.0.0.1:9") is False


def test_a_running_app_is_only_opened():
    opened, served = [], []
    launch.run("http://x", up=lambda url: True, serve=lambda: served.append(1), show=opened.append)
    assert opened == ["http://x"] and served == []


def test_the_browser_opens_once_the_server_started_answers():
    started, opened = threading.Event(), threading.Event()
    urls = []

    def show(url):
        assert started.is_set()
        urls.append(url)
        opened.set()

    def serve():
        started.set()
        assert opened.wait(5)

    launch.run("http://x", up=lambda url: started.is_set(), serve=serve, show=show, pause=0.01)
    assert urls == ["http://x"]


def test_the_browser_stays_shut_when_the_server_never_answers():
    opened = []
    launch.run("http://x", up=lambda url: False, serve=lambda: None, show=opened.append, pause=0.01, tries=3)
    assert opened == []


@pytest.mark.parametrize("host, url", [("127.0.0.1", "http://127.0.0.1:8000"), ("0.0.0.0", "http://127.0.0.1:8000")])
def test_the_address_opened_is_one_a_browser_can_open(host, url):
    assert launch.address(host, 8000) == url
