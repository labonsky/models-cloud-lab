import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard


def inventory():
    return [
        {"format": "Basalt", "files": [{"path": "A-01.basalt"}, {"path": "A-02.basalt"}]},
        {"format": "Basalt", "files": [{"path": "A-STQ.basalt"}]},
        {"format": "GGUF", "files": [{"path": "sub/B.gguf"}]},
    ]


class RuntimeTest(unittest.TestCase):
    def test_exact_mappings_and_launcher(self):
        with tempfile.TemporaryDirectory() as work:
            proc = Path(work)
            for pid, name, group, file in [
                ("9000001", "basalt", dashboard.BASALT_GROUP, "A-02.basalt"),
                ("9000002", "llama-server", "/user.slice", "sub/B.gguf"),
                ("9000003", "viewer", "/user.slice", "A-STQ.basalt"),
            ]:
                directory = proc / pid
                directory.mkdir()
                (directory / "comm").write_text(name + "\n")
                (directory / "cgroup").write_text("0::" + group + "\n")
                (directory / "maps").write_text(
                    f"0-1 r--p 0 00:01 1 /models/{file}\n0-1 r--p 0 00:01 2 /old/models/A-STQ.basalt\n")
            with patch.object(dashboard, "health", return_value=True):
                self.assertEqual(dashboard.running(Path("/models"), proc),
                                 ({"sub/B.gguf"}, {"A-02.basalt"}, True))

    @patch.object(dashboard, "scan", side_effect=lambda root: inventory())
    def test_runtime_changes(self, scan):
        for result, states, warning in [
            ((set(), set(), False), [False, False, False], False),
            ((set(), {"A-02.basalt"}, False), [False, False, False], False),
            (({"sub/B.gguf"}, {"A-02.basalt"}, True), [True, False, True], False),
            ((set(), {"A-STQ.basalt"}, True), [False, True, False], False),
            ((set(), {"A-STQ.basalt"}, None), [False, None, False], True),
            ((set(), set(), True), [None, None, False], True),
        ]:
            with self.subTest(result=result), patch.object(dashboard, "running", return_value=result):
                data = dashboard.snapshot()
                self.assertEqual([row["loaded"] for row in data["models"]], states)
                self.assertEqual(bool(data["warning"]), warning)
        with patch.object(dashboard, "running", side_effect=PermissionError):
            data = dashboard.snapshot()
            self.assertTrue(data["warning"])
            self.assertTrue(all(row["loaded"] is None for row in data["models"]))

    @patch.object(http.client, "HTTPConnection")
    def test_only_explicit_health(self, connection):
        conn = connection.return_value
        response = conn.getresponse.return_value
        for status, body, expected in [(200, b'{"loaded":true}', True), (200, b'{"loaded":false}', False),
                                       (503, b'{"loaded":true}', None), (200, b'{"loaded":"true"}', None),
                                       (200, b'incomplete', None)]:
            response.status = status
            response.read.return_value = body
            self.assertIs(dashboard.health(), expected)
        conn.request.side_effect = TimeoutError
        self.assertIsNone(dashboard.health())
        conn.request.assert_called_with("GET", "/health")
        self.assertEqual(conn.close.call_count, 6)


class HttpTest(unittest.TestCase):
    def setUp(self):
        server = dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        silent = patch.object(dashboard.Handler, "log_error")
        silent.start()
        self.addCleanup(silent.stop)

    def request(self, method, path, status):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request(method, path)
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            if status == 200:
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
            return response.read()
        finally:
            conn.close()

    def test_assets_and_permissions(self):
        for path, (name, _) in dashboard.ASSETS.items():
            self.assertEqual(self.request("GET", path, 200), (dashboard.STATIC / name).read_bytes())
        self.assertEqual(self.request("HEAD", "/", 200), b"")
        for path in ["/api-key", "/../dashboard.py", "/models/A.basalt", "/%2e%2e/README.md"]:
            self.request("GET", path, 404)
        self.request("POST", "/api/models", 501)

    def test_inventory_failure_and_recovery(self):
        with patch.object(dashboard, "snapshot", side_effect=[OSError, {"models": []}]):
            self.request("GET", "/api/models", 503)
            self.assertEqual(json.loads(self.request("GET", "/api/models?refresh", 200)), {"models": []})
