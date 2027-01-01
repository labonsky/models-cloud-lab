"""Read-only model inventory for the local Tailscale Serve proxy."""

import http.client
import json
import logging
import os
import socket
import threading
import time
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
POLL, EXPIRY = 60, 120  # Minimum interval and maximum trusted age, in seconds.


def mount_id(fd):
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        key, _, value = line.partition(":")
        if key == "mnt_id":
            return value.strip()
    raise OSError("mount ID unavailable")


def check_export(mountinfo, mount, root):
    """Reject local directories, the autofs placeholder and unrelated exports."""
    for line in mountinfo.splitlines():
        left, _, right = line.partition(" - ")
        fields = left.split()
        if not fields or fields[0] != mount:
            continue
        kind, source = right.split()[:2]
        if (kind == "nfs4" and fields[4] == str(root)
                and source.endswith(":/mnt/user/" + root.name)):
            return
        break
    raise OSError("expected NFS4 export is not mounted")


def scan_nfs(root):
    # Opening the directory triggers an automount, stat does not. The open descriptor
    # also keeps the mount and its ID in place while scanning.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        mount = mount_id(fd)
        check_export(Path("/proc/self/mountinfo").read_text(errors="replace"), mount, root)
        models = scan(root)
        again = os.open(root, flags)
        try:
            if mount_id(again) != mount:
                raise OSError("mount changed during the scan")
        finally:
            os.close(again)
        return models
    finally:
        os.close(fd)


class Tier:
    """Remote copies, scanned by one thread. Requests only read the last result."""

    def __init__(self, name, root):
        self.name, self.root = name, Path(root)
        self.requested = threading.Event()
        self.state = [], None  # Last seen models, start time of the scan if still trusted.
        self.problem = None

    def poll(self):
        started = time.monotonic()
        try:
            self.state = scan_nfs(self.root), started
            self.problem = None
            return True
        except Exception as exc:  # The only poller of this tier must survive any scan error.
            self.state = self.state[0], None
            problem = f"{type(exc).__name__}: {exc}"
            if problem != self.problem:
                logging.warning("%s storage unknown. %s", self.name, problem)
            self.problem = problem
            return False

    def run(self):
        # No requests means no scans. A blocked hard mount occupies just this worker.
        due = 0
        while self.requested.wait():
            self.requested.clear()
            if time.monotonic() >= due:
                self.poll()
                due = time.monotonic() + POLL

    def current(self):
        self.requested.set()
        models, scanned = self.state
        return models, scanned is not None and time.monotonic() - scanned < EXPIRY


# Opening Cold would trigger its automount and could wake all four HDDs.
TIERS = [Tier("Warm", "/mnt/nas/models-warm")]


def combine(local, tiers):
    """List each variant once. Locations are True, False for missing or None for unknown."""
    sources = [("LAB", local, True)] + [(tier.name, *tier.current()) for tier in tiers]
    merged, labels = {}, {}
    for name, models, known in sources:
        for model in models:
            key = model["format"], tuple((f["path"], f["size"]) for f in model["files"])
            if key not in merged:
                merged[key] = {"loaded": False, **model,
                               "name": labels.setdefault(model["name"].casefold(), model["name"]),
                               "locations": {n: False if k else None for n, _, k in sources}}
            if known:
                merged[key]["locations"][name] = True
    return list(merged.values())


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
    return {"host": socket.gethostname(), "models": combine(models, TIERS), "warning": warning,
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
        for remote in TIERS:
            threading.Thread(target=remote.run, name=remote.name, daemon=True).start()
        server.serve_forever()
