"""Generation lifecycle with real isolated subprocesses, including on Windows."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from hub import ap_bridge, config, db, mvp
from hub.integrations import generation_process
import test_mvp as fixtures

RUNNER = r'''
import argparse
from pathlib import Path
import os
import signal
import subprocess
import sys
import time
import zipfile

parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path)
parser.add_argument("--generation-root", type=Path)
parser.add_argument("--rom-plan", type=Path)
args, _ = parser.parse_known_args()
out, root = args.out, args.generation_root
(root / "generation-events").write_text("output\n", encoding="ascii")
(root / "rom-work" / "copy.rom").write_bytes(b"synthetic temporary copy")
print("password=private-fixture /private/path", flush=True)
if Path("hold-generator").exists():
    (out / "AP_PARTIAL.zip").write_bytes(b"incomplete")
    child = """
import os, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with Path(sys.argv[1]).open('ab', buffering=0) as heartbeat:
    while True:
        heartbeat.write(b'x')
        time.sleep(0.03)
"""
    subprocess.Popen([sys.executable, "-c", child, str(root / "child-heartbeat")])
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
else:
    with zipfile.ZipFile(out / "AP_COMPLETE.zip", "w") as archive:
        archive.writestr("AP_COMPLETE.archipelago", "test")
'''


class GenerationControlTests(unittest.TestCase):
    setUp = fixtures.MVPTests.setUp
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def wait_for(self, condition, timeout=16):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.05)
        self.fail("Generation condition did not become true")

    def ready_round(self, name):
        response = self.post("/sessions", {"name": name})
        sid = int(response.location.rsplit("/", 1)[1])
        self.post(f"/sessions/{sid}/entries", {"game": "test_world", "ready": "1"})
        with db.transaction() as conn:
            eid = conn.execute("SELECT id FROM entries WHERE session_id=?", (sid,)).fetchone()["id"]
        self.post(f"/entries/{eid}/ready", {"ready": "1"})
        return sid

    def status(self, sid, bid, expected):
        with db.transaction() as conn:
            row = conn.execute("SELECT * FROM seed_builds WHERE id=? AND session_id=?", (bid, sid)).fetchone()
        return row if row and row["status"] == expected else None

    def start_fixture(self):
        self.post("/login", {"username": "Host"})
        runner = self.path / "generator.py"
        runner.write_text(RUNNER, encoding="utf-8")
        for patcher in (
            patch.object(ap_bridge, "RUNNER", runner),
            patch.object(ap_bridge, "ap_ready", return_value=True),
            patch.object(config, "AP_SOURCE", self.path),
            patch.object(config, "AP_PYTHON", Path(sys.executable)),
            patch.object(config, "GENERATE_TIMEOUT", 18),
            patch.object(generation_process, "STOP_GRACE", 0.5),
        ):
            patcher.start()
            self.patches.append(patcher)

    def test_running_and_queued_cancellation_then_retry(self):
        self.start_fixture()
        sid, waiting_sid = self.ready_round("Holding"), self.ready_round("Waiting")
        hold = self.path / "hold-generator"
        hold.touch()
        observer = self.app.test_client()
        self.post("/login", {"username": "Player"}, client=observer)
        independent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"])
        first, queued = "/sessions/1/builds/1", "/sessions/2/builds/2"
        try:
            self.assertTrue(self.post("/sessions/1/generate", {"race": "1", "spoiler": "3"}).location.endswith("build=1#gen"))
            owner = mvp._build_root(1)
            child = owner / "child-heartbeat"
            self.wait_for(lambda: child.exists() and child.stat().st_size)
            with db.transaction() as conn:
                conn.execute("INSERT INTO lobby_members(session_id,user_id) VALUES (?,2)", (sid,))
            self.assertEqual(self.post("/sessions/2/generate", {"spoiler": "0"}).status_code, 302)
            self.wait_for(lambda: self.status(waiting_sid, 2, "queued"))
            queued_root = mvp._build_root(2)
            self.assertEqual(self.post(queued + "/cancel", {}).status_code, 302)
            self.wait_for(lambda: self.status(waiting_sid, 2, "cancelled"))
            self.assertTrue(generation_process.process_still_active(owner / "process-work"))
            self.assertFalse((queued_root / "generator.log").exists())

            self.assertEqual(self.client.get(first + "/cancel").status_code, 405)
            self.assertEqual(self.client.post(first + "/cancel").status_code, 403)
            self.assertEqual(self.post(first + "/cancel", {}, client=observer).status_code, 403)
            self.assertEqual(self.post(first + "/retry", {}, client=observer).status_code, 403)
            self.assertEqual(self.post("/sessions/2/builds/1/cancel", {}).status_code, 404)
            self.assertEqual(self.post(first + "/edit", {}).status_code, 409)
            payload = observer.get(first + "/status").get_json()
            self.assertEqual(payload["status"], "running")
            self.assertEqual(payload["log"], ["Archipelago erstellt die Ausgabedateien."])
            self.assertEqual(payload["diagnostics"], [])
            host_payload = self.client.get(first + "/status").get_json()
            self.assertEqual(host_payload["diagnostics"], [{
                "message": "Archipelago erstellt die Ausgabedateien.", "error": False,
            }])
            self.assertNotIn(b"private-fixture", self.client.get(first + "/status").data)
            self.assertNotIn(b"private-fixture", observer.get(first + "/status").data)
            self.assertEqual(self.client.get(first + "/download").status_code, 404)
            with db.transaction() as conn:
                conn.execute("DELETE FROM lobby_members WHERE user_id=2")

            if os.name == "nt":
                from hub.integrations.generation_windows import WindowsGeneration as scope
            else:
                scope = generation_process.PosixGeneration
            force = scope.kill
            allow_force = threading.Event()

            def kill(process):
                if not allow_force.is_set():
                    raise OSError("Temporary failure to stop the owned process tree")
                force(process)

            with patch.object(scope, "kill", kill), patch.object(generation_process, "STOP_RETRY_NOTICE", 0):
                try:
                    self.assertEqual(self.post(first + "/cancel", {}).status_code, 302)
                    self.assertEqual(self.post(first + "/cancel", {}).status_code, 302)
                    self.wait_for(lambda: self.status(sid, 1, "cancelling")["generation_reason"] == "stop_failed")
                    self.assertTrue(generation_process.process_still_active(owner / "process-work"))
                finally:
                    allow_force.set()
                original = self.wait_for(lambda: self.status(sid, 1, "cancelled"))
            self.assertIsNone(independent.poll())
            size = child.stat().st_size
            time.sleep(0.2)
            self.assertEqual(size, child.stat().st_size)
            for name in ("output", "rom-work", "process-work"):
                self.assertFalse((owner / name).exists())
            self.assertTrue(list((owner / "players").glob("*.yaml")))
            self.assertTrue((owner / "generator.log").is_file())
            self.assertEqual(self.client.get(first + "/download").status_code, 404)
            hold.unlink()
            self.assertTrue(self.post(first + "/retry", {}).location.endswith("build=3#gen"))
            new = self.wait_for(lambda: self.status(sid, 3, "succeeded"))
            old_snapshot, new_snapshot = (json.loads(row["snapshot"]) for row in (original, new))
            for key in ("slots", "yamls", "spoiler", "race"):
                self.assertEqual(old_snapshot[key], new_snapshot[key])
            self.assertEqual(self.post("/sessions/1/builds/3/cancel", {}).status_code, 302)
            self.assertIsNotNone(self.status(sid, 3, "succeeded"))
            self.assertTrue((mvp._build_root(3) / "output" / new["zip_name"]).is_file())
            self.assertFalse((queued_root / "generator.log").exists())
            self.assertEqual(self.post(first + "/retry", {}).status_code, 409)
            self.assertEqual(self.post(queued + "/edit", {}).status_code, 302)
            with db.transaction() as conn:
                self.assertEqual(conn.execute("SELECT locked FROM sessions WHERE id=2").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT ready FROM entries WHERE session_id=2").fetchone()[0], 1)
        finally:
            independent.terminate()
            independent.wait(timeout=5)
            self.post(first + "/cancel", {})
            self.post(queued + "/cancel", {})
            self.wait_for(lambda: not mvp._JOBS)

    def test_owner_exit_kills_tree_and_migration_preserves_diagnostics(self):
        self.start_fixture()
        sid = self.ready_round("Restart")
        with db.transaction() as conn:
            bid = conn.execute("""INSERT INTO seed_builds(session_id,status,snapshot,created_at)
                VALUES (?,'running',?,'now')""", (sid, '{"version":3}')).lastrowid
        root = mvp._build_root(bid)
        for name in ("output", "rom-work", "players"):
            (root / name).mkdir(parents=True, exist_ok=True)
        (root / "players" / "original.yaml").write_text("original", encoding="ascii")
        (self.path / "hold-generator").touch()
        owner_code = """
import os, sys, threading
from pathlib import Path
from hub.integrations.generation_process import run
runner, root = map(Path, sys.argv[1:])
cmd = [sys.executable, str(runner), "--out", str(root / "output"), "--generation-root", str(root)]
run(cmd, runner.parent, os.environ, root / "process-work", 45, threading.Event(), lambda: None)
"""
        controller = subprocess.Popen([sys._base_executable, "-c", owner_code, str(ap_bridge.RUNNER), str(root)])
        try:
            heartbeat = root / "child-heartbeat"
            self.wait_for(lambda: heartbeat.exists() and heartbeat.stat().st_size)
        finally:
            controller.kill()
            controller.wait(timeout=5)
        mvp.migrate()
        row = self.wait_for(lambda: self.status(sid, bid, "failed"))
        self.assertEqual(row["generation_reason"], "restart")
        self.assertFalse((root / "output").exists())
        self.assertFalse((root / "rom-work").exists())
        self.assertTrue((root / "generator.log").is_file())
        self.assertEqual((root / "players" / "original.yaml").read_text(encoding="ascii"), "original")

    def test_timeout_removes_partial_output(self):
        self.start_fixture()
        sid = self.ready_round("Timeout")
        (self.path / "hold-generator").touch()
        with patch.object(config, "GENERATE_TIMEOUT", 2):
            self.post(f"/sessions/{sid}/generate", {})
            row = self.wait_for(lambda: self.status(sid, 1, "failed"))
        self.assertEqual(row["generation_reason"], "timeout")
        self.assertFalse((mvp._build_root(1) / "output").exists())
        self.assertFalse((mvp._build_root(1) / "rom-work").exists())
