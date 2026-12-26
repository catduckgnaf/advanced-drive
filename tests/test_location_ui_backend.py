"""Connect the real location manager to real FastAPI routes in one transition."""
import json
import subprocess
import threading
import socketserver
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from advanced_drive import core, fsops
from advanced_drive.dashboard import plugin_api


@pytest.mark.skipif(not fsops.CAN_WRITE, reason="writes need POSIX dir_fd and O_NOFOLLOW")
def test_ui_mode_transition_controls_real_saves(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    home.mkdir()
    drive = tmp_path / "documents"
    drive.mkdir()
    target = drive / "notes.txt"
    target.write_text("original\n", encoding="utf-8")
    root = {"key": "docs", "label": "Documents", "path": str(drive), "mode": "read"}
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    config = home / "config.yaml"
    config.write_text(json.dumps({"plugins": {"entries": {"advanced-drive": {
        "settings": {"roots": [root, {"label": "a" * 40, "path": str(first)},
                              {"label": "a" * 40, "path": str(second), "extra": "kept"}]}
    }}}}), encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(core, "profile_home", lambda: home)
    monkeypatch.setattr(core, "root_home", lambda: home)
    monkeypatch.setattr(core, "_profile_config", lambda: core.yaml_load(config))
    monkeypatch.setattr(core, "_root_config", lambda: core.yaml_load(config))
    app = FastAPI()
    app.include_router(plugin_api.router, prefix="/api/plugins/advanced-drive")

    with TestClient(app) as client:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_request(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                response = client.request(self.command, "/api/plugins/advanced-drive" + self.path,
                                          content=body, headers={"content-type": "application/json"})
                self.send_response(response.status_code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(response.content)

            do_GET = handle_request
            do_POST = handle_request

        socket_path = str(tmp_path / 'bridge.sock')
        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        server = Server(socket_path, Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            script = Path(__file__).with_name("location-ui-backend.mjs")
            result = subprocess.run(["node", str(script), socket_path],
                                    capture_output=True, text=True, timeout=30)
            assert result.returncode == 0, result.stdout + result.stderr
            assert target.read_text(encoding="utf-8") == "saved through route\n"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
