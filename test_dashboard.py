import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard
from test_inventory import GGUF


def model(*paths, name="A", kind="Basalt", size=1):
    return {"name": name, "format": kind, "files": [{"path": p, "size": size} for p in paths]}


def inventory():
    return [model("A-01.basalt", "A-02.basalt"), model("A-STQ.basalt"),
            model("sub/B.gguf", name="B", kind="GGUF")]


def tier(name, models=(), age=0):
    result = dashboard.Tier(name, "/mnt/nas/models")
    result.state = list(models), None if age is None else dashboard.time.monotonic() - age
    return result


class TierTest(unittest.TestCase):
    def test_dashboard_only_requests_warm(self):
        self.assertEqual([(t.name, str(t.root)) for t in dashboard.TIERS],
                         [("Warm", "/mnt/nas/models-warm")])
        warm, = dashboard.TIERS
        with (patch.object(warm, "requested", threading.Event()),
              patch.object(warm, "state", ([], None)),
              patch.object(dashboard, "scan", return_value=inventory()) as scan,
              patch.object(dashboard, "running", return_value=(set(), set(), False))):
            for _ in range(2):
                warm.requested.clear()
                rows = dashboard.snapshot()["models"]
                self.assertTrue(warm.requested.is_set())
                self.assertEqual(rows[0]["locations"], {"LAB": True, "Warm": None})
            self.assertEqual([c.args[0] for c in scan.call_args_list], [dashboard.ROOT] * 2)

    def test_same_copies_count_once_and_remote_only_is_listed(self):
        local = [dict(model("x.gguf", name="Foo Fine"), loaded=True)]
        warm = tier("Warm", [model("x.gguf", name="Foo Fine"), model("y.gguf", name="Foo fine")])
        cold = tier("Cold", [model("y.gguf"), model("x.gguf", size=2), model("x.gguf", kind="GGUF")])
        rows = dashboard.combine(local, [warm, cold])
        self.assertEqual([list(row["locations"].values()) for row in rows],
                         [[True, True, False], [False, True, True],
                          [False, False, True], [False, False, True]])
        self.assertEqual(list(rows[0]["locations"]), ["LAB", "Warm", "Cold"])
        self.assertEqual([row["loaded"] for row in rows], [True, False, False, False])
        self.assertEqual(rows[1]["name"], "Foo Fine")
        self.assertNotIn("loaded", warm.state[0][1])

    def test_stale_or_never_scanned_is_unknown_not_missing(self):
        old = tier("Warm", [model("y.gguf")], age=dashboard.EXPIRY + 1)
        never = tier("Cold", age=None)
        rows = dashboard.combine([model("x.gguf")], [old, never])
        self.assertEqual([list(row["locations"].values()) for row in rows],
                         [[True, None, None], [False, None, None]])

    def test_failed_scan_is_unknown_and_recovers(self):
        warm = tier("Warm", [model("x.gguf")])
        with patch.object(dashboard, "scan_nfs", side_effect=OSError("gone")):
            with self.assertLogs(level="WARNING") as logs:
                self.assertFalse(warm.poll())
                self.assertFalse(warm.poll())
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(warm.current(), ([model("x.gguf")], False))
        with patch.object(dashboard, "scan_nfs", return_value=[]):
            self.assertTrue(warm.poll())
        self.assertEqual(warm.current(), ([], True))

    def test_hanging_scan_does_not_block_requests(self):
        entered, release = threading.Event(), threading.Event()

        def hang(root):
            entered.set()
            release.wait(10)
            return []

        warm = tier("Warm", age=None)
        with (patch.object(dashboard, "scan_nfs", side_effect=hang) as scanner,
              patch.object(dashboard, "scan", return_value=inventory()),
              patch.object(dashboard, "running", return_value=(set(), set(), False)),
              patch.object(dashboard, "TIERS", [warm])):
            thread = threading.Thread(target=warm.poll)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                for _ in range(2):
                    rows = dashboard.snapshot()["models"]
                    self.assertTrue(all(row["locations"]["Warm"] is None for row in rows))
                self.assertFalse(release.is_set())
                self.assertEqual(scanner.call_count, 1)
            finally:
                release.set()
                thread.join()
            self.assertIs(dashboard.snapshot()["models"][0]["locations"]["Warm"], False)

    def test_poll_only_on_demand_and_throttle_repeated_requests(self):
        warm = tier("Warm")
        self.assertFalse(warm.requested.is_set())
        warm.current()
        self.assertTrue(warm.requested.is_set())
        with (patch.object(warm.requested, "wait", side_effect=[True, True, True, False]),
              patch.object(warm, "poll") as poll,
              patch.object(dashboard.time, "monotonic",
                           side_effect=[1, 2, 3, 3 + dashboard.POLL, 4 + dashboard.POLL])):
            warm.run()
        self.assertEqual(poll.call_count, 2)

    def test_same_total_different_shard_sizes_do_not_match(self):
        local = model("A-01.basalt", "A-02.basalt", size=5)
        other = model("A-01.basalt", "A-02.basalt")
        other["files"][1]["size"] = 9
        rows = dashboard.combine([local], [tier("Warm", [other])])
        self.assertEqual([row["locations"] for row in rows],
                         [{"LAB": True, "Warm": False}, {"LAB": False, "Warm": True}])

    def test_export_check(self):
        root = Path("/mnt/nas/models")
        line = "40 30 0:50 / {} rw,relatime shared:9 - {} {} rw,vers=4.2"
        for point, kind, source, valid in [
            ("/mnt/nas/models", "nfs4", "nas:/mnt/user/models", True),
            ("/mnt/nas/models", "nfs4", "[fd00::1]:/mnt/user/models", True),
            ("/mnt/nas", "nfs4", "nas:/tank", False),
            ("/mnt/nas/models", "nfs4", "nas:/mnt/user/models-warm", False),
            ("/mnt/nas/models", "nfs4", "nas:/tank/models", False),
            ("/mnt/nas/models", "nfs", "nas:/mnt/user/models", False),
            ("/mnt/nas/models", "autofs", "systemd-1", False),
            ("/", "ext4", "/dev/sda1", False),
        ]:
            info = "30 1 8:1 / / rw - ext4 /dev/sda1 rw\n" + line.format(point, kind, source) + "\n"
            with self.subTest(point=point, kind=kind, source=source):
                if valid:
                    dashboard.check_export(info, "40", root)
                else:
                    with self.assertRaises(OSError):
                        dashboard.check_export(info, "40", root)
        with self.assertRaises(OSError):
            dashboard.check_export(info, "41", root)

    def test_remote_scan_omits_partial_sets_and_detects_a_lost_mount(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "Part-Q8_0-00001-of-00002.gguf").write_bytes(GGUF)
            (root / "Full-Q8_0.gguf").write_bytes(GGUF)
            (root / ".staging").mkdir()
            (root / ".staging/Copy-Q8_0.gguf").write_bytes(GGUF)
            with patch.object(dashboard, "check_export"):
                self.assertEqual([row["name"] for row in dashboard.scan_nfs(root)], ["Full"])
                with patch.object(dashboard, "mount_id", side_effect=["40", "41"]):
                    with self.assertRaises(OSError):
                        dashboard.scan_nfs(root)
            with self.assertRaises(FileNotFoundError):
                dashboard.scan_nfs(root / "absent")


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
