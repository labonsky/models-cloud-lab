"""Read-only model inventory for the local Tailscale Serve proxy."""

import http.client
import json
import os
import socket
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from inventory import scan


ROOT = Path.home() / ".local/share/basalt-cloud-lab/models"
STATIC = Path(__file__).parent / "static"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
PORT = 28443
BASALT_GROUP = "/system.slice/basalt-cloud-lab.service"


def health():
    # Basalt exposes loaded separately from the launch profile. No API key needed.
    conn = http.client.HTTPConnection("127.0.0.1", 18080, timeout=1.5)
    try:
        conn.request("GET", "/health")
        response = conn.getresponse()
        if response.status == 200:
            data = json.loads(response.read(65536))
            if isinstance(data, dict) and isinstance(data.get("loaded"), bool):
                return data["loaded"]
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return None


def running(root, proc=Path("/proc")):
    """Match exact weight paths, never aliases, process names alone or GPU usage."""
    mapped, managed = set(), set()
    launcher = False
    prefix = str(root) + "/"
    for pid in proc.iterdir():
        if not pid.name.isdigit():
            continue
        try:
            if pid.stat().st_uid != os.getuid() or pid.name == str(os.getpid()):
                continue
            name = (pid / "comm").read_text(errors="replace").strip().lower()
            if not name.startswith(("basalt", "llama-", "python", "vllm", "ollama", "sglang")):
                continue
            lab = (pid / "cgroup").read_text().strip().endswith(BASALT_GROUP)
            launcher |= lab
            with (pid / "maps").open(errors="surrogateescape") as mappings:
                for line in mappings:
                    if prefix in line:
                        path = line.rstrip("\n").split(None, 5)[-1]
                        if path.startswith(prefix):
                            (managed if lab else mapped).add(path[len(prefix):])
        except (FileNotFoundError, ProcessLookupError):
            continue  # Worker exited during sampling.
    return mapped, managed, health() if launcher else False


def snapshot():
    models = scan(ROOT)
    warning = None
    try:
        mapped, managed, ready = running(ROOT)
    except OSError:
        for model in models:
            model["loaded"] = None
        warning = "Engine status is unavailable."
    else:
        matched = False
        for model in models:
            files = {f["path"] for f in model["files"]}
            if files & managed:
                matched = True
                model["loaded"] = ready
            else:
                model["loaded"] = bool(files & mapped)
        if ready is None or (ready and not matched):
            warning = "Basalt is starting or its active model could not be verified."
            if not matched:
                for model in models:
                    if model["format"] == "Basalt" and not model["loaded"]:
                        model["loaded"] = None
    return {"host": socket.gethostname(), "models": models, "warning": warning,
            "scanned_at": datetime.now().astimezone().isoformat(timespec="seconds")}


class Handler(BaseHTTPRequestHandler):
    timeout = 8

    def do_GET(self):
        self.respond(True)

    def do_HEAD(self):
        self.respond(False)

    def respond(self, send_body):
        path = self.path.partition("?")[0]
        try:
            if path == "/api/models":
                body = json.dumps(snapshot(), ensure_ascii=True).encode()
                mime = "application/json"
            elif path in ASSETS:
                filename, mime = ASSETS[path]
                body = (STATIC / filename).read_bytes()
            else:
                self.send_error(404)
                return
        except OSError as exc:
            self.log_error("Inventory or asset unavailable: %s", type(exc).__name__)
            self.send_error(503, "Inventory unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        # A browser polls every ten seconds. Keep routine inventory reads out of the journal.
        pass


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.serve_forever()
