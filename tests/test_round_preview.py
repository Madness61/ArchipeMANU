"""Round probe isolation, invalidation and permissions."""
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import ap_runner
import test_mvp as fixtures
from hub import ap_bridge, check_preview, config, db, mvp
from hub.integrations import generation_process
from hub.services import round_preview


class RoundPreviewTests(unittest.TestCase):
    setUp = fixtures.MVPTests.setUp
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def lobby(self):
        self.post("/login", {"username": "Host"})
        with self.app.app_context():
            sid = db.execute("INSERT INTO sessions(name,created_by) VALUES ('Preview', 1)")
            db.execute("INSERT INTO lobby_members(session_id,user_id) VALUES (?,1)", (sid,))
            db.execute("INSERT INTO entries(session_id,user_id,game) VALUES (?,1,'test_world')", (sid,))
        return sid

    def runtime(self):
        runtime = self.path / "AP"
        runtime.mkdir()
        (runtime / "Generate.py").write_text("# --skip_output", encoding="utf-8")
        python = runtime / "python"
        python.touch()
        return patch.multiple(config, AP_SOURCE=runtime, AP_PYTHON=python)

    def test_preview_requires_manager_to_start_and_does_not_require_readiness(self):
        sid = self.lobby()
        url = f"/sessions/{sid}/preview"
        headers = {"Accept": "application/json"}
        self.assertEqual(self.app.test_client().get(url, headers=headers).status_code, 401)
        guest = self.app.test_client()
        self.post("/login", {"username": "Guest"}, guest)
        self.assertEqual(guest.get(url, headers=headers).status_code, 403)
        with self.app.app_context():
            db.execute("INSERT INTO lobby_members(session_id,user_id) VALUES (?,2)", (sid,))
            db.execute("INSERT INTO entries(session_id,user_id,game) VALUES (?,2,'test_world')", (sid,))
        self.assertEqual(self.post(url, {}, guest, headers=headers).status_code, 403)
        self.assertEqual(self.client.post(url, headers=headers).status_code, 403)
        with patch.object(round_preview, "status", return_value={"state": "waiting"}) as status:
            response = self.post(url, {}, headers=headers)
            self.assertEqual(response.json["state"], "waiting")
            self.assertTrue(status.call_args.kwargs["start"])
            self.assertEqual(len(status.call_args.args[2]), 2)
            race = self.post(url, {"race": "1"}, headers=headers)
            self.assertEqual(race.json["state"], "race")
            status.assert_called_once()
        with self.app.app_context():
            self.assertTrue(all(not row["ready"] for row in db.query("SELECT ready FROM entries")))
            self.assertFalse(db.query("SELECT locked FROM sessions", one=True)["locked"])
            self.assertEqual(db.query("SELECT COUNT(*) AS n FROM seed_builds", one=True)["n"], 0)

    def test_configuration_runtime_and_apworld_changes_invalidate_a_cached_preview(self):
        sid = self.lobby()
        with self.runtime(), patch.object(ap_bridge, "ap_ready", return_value=True), self.app.test_request_context():
            slots, files, errors = mvp.preflight(sid, require_ready=False)
            self.assertFalse(errors)
            hashes = round_preview.yaml_hashes(files)
            archive = config.APWORLDS / "test_world.apworld"
            archive.write_bytes(b"fixture archive")
            with patch.object(ap_bridge, "trusted_custom_execution", return_value=True):
                key, _ = round_preview._inputs(slots, hashes, {})
                row = dict(slot=slots[0]["slot"], game="Test World", checks=12)
                cache = round_preview._path(sid)
                cache.parent.mkdir()
                cache.write_text(json.dumps(dict(version=1, key=key, rows=[row])), encoding="utf-8")
                self.assertEqual(round_preview.status(sid, slots, files, {})["counts"], {row["slot"]: 12})
                self.assertEqual(round_preview.matching(sid, slots, hashes, {})["rows"], [row])
                random = [(name, text + "  goal: random\n") for name, text in files]
                self.assertEqual(round_preview.status(sid, slots, random, {})["state"], "stale")
                self.assertIsNone(round_preview.matching(sid, slots, round_preview.yaml_hashes(random), {}))
                shifted = [dict(slots[0], player_id=99)]
                self.assertEqual(round_preview.status(sid, shifted, files, {})["state"], "stale")
                archive.write_bytes(b"new APWorld")
                self.assertEqual(round_preview.status(sid, slots, files, {})["state"], "stale")
                archive.write_bytes(b"fixture archive")
                (config.AP_SOURCE / "Generate.py").write_text("# revised --skip_output", encoding="utf-8")
                self.assertIsNone(round_preview.matching(sid, slots, hashes, {}))

    def test_worker_deduplicates_and_yields_to_generation_and_cleans_private_files(self):
        sid = self.lobby()
        entered = threading.Event()
        paths = []
        def worker(args, timeout, *, control, workspace):
            paths.append(control.root)
            self.assertTrue(workspace.is_dir())
            entered.set()
            if control.cancelled.wait(5):
                raise generation_process.GenerationError("cancelled")
            raise generation_process.GenerationError("timeout")

        with self.runtime(), patch.object(ap_bridge, "ap_ready", return_value=True), \
                patch.object(ap_bridge, "_run", side_effect=worker) as run, self.app.test_request_context():
            slots, files, _ = mvp.preflight(sid, require_ready=False)
            identity = (str(config.DATA), "round", sid)
            self.assertEqual(round_preview.status(sid, slots, files, {}, start=True)["state"], "waiting")
            future = check_preview._jobs[identity]
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(round_preview.status(sid, slots, files, {}, start=True)["state"], "running")
                self.assertIs(check_preview._jobs[identity], future)
            finally:
                round_preview.yield_to_generation()
                self.assertEqual(future.result(timeout=10)["reason"], "cancelled")
                with check_preview._lock:
                    check_preview._jobs.pop(identity, None)
                    round_preview._probes.pop(identity, None)
            run.assert_called_once()
            self.assertFalse(paths[0].exists())
            self.assertFalse(ap_bridge.ap_lock.locked())
            self.assertFalse(round_preview._path(sid).exists())

    def test_timeout_removes_workspace_and_never_publishes_checks(self):
        sid = self.lobby()
        def time_out(args, timeout, *, control, workspace):
            self.assertTrue(control.root.is_dir())
            raise generation_process.GenerationError("timeout")

        with self.runtime(), patch.object(ap_bridge, "ap_ready", return_value=True), \
                patch.object(ap_bridge, "_run", side_effect=time_out), self.app.test_request_context():
            slots, files, _ = mvp.preflight(sid, require_ready=False)
            self.assertEqual(round_preview.status(sid, slots, files, {}, start=True)["state"], "waiting")
            identity = (str(config.DATA), "round", sid)
            future = check_preview._jobs[identity]
            self.assertEqual(future.result(timeout=10), dict(state="failed", reason="timeout", game=None))
            with check_preview._lock:
                check_preview._jobs.pop(identity, None)
                round_preview._probes.pop(identity, None)
            self.assertFalse(round_preview._path(sid).exists())
            self.assertEqual(list((config.DATA / "check_previews" / "_work").iterdir()), [])
            self.assertFalse(ap_bridge.ap_lock.locked())

    def test_rom_worker_failure_shows_game_and_safe_reason(self):
        sid = self.lobby()
        error = "rom_review_error:test_world"

        def worker(args, timeout, *, control, workspace):
            path = control.root / "generation-events"
            path.write_text(f"rom\nrom_review_error:C:/private/File\n{error}\n", encoding="ascii")
            events, _ = generation_process.events(control.root)
            self.assertEqual(events, ["rom", error])
            raise generation_process.GenerationError(events[-1])

        with self.runtime(), patch.object(ap_bridge, "ap_ready", return_value=True), \
                patch.object(ap_bridge, "_run", side_effect=worker):
            url = f"/sessions/{sid}/preview"
            headers = {"Accept": "application/json"}
            response = self.post(url, {}, headers=headers)
            self.assertEqual(response.json["state"], "waiting")
            identity = (str(config.DATA), "round", sid)
            try:
                check_preview._jobs[identity].result(timeout=10)
                result = self.client.get(url, headers=headers).json
                self.assertEqual(result["state"], "failed")
                self.assertIn("Test World", result["html"])
                self.assertIn("Die ROM-Anforderungen dieser APWorld-Version müssen geprüft werden.", result["html"])
                self.assertNotIn("C:/private", result["html"])
            finally:
                with check_preview._lock:
                    check_preview._jobs.pop(identity, None)
                    round_preview._probes.pop(identity, None)

    def test_incomplete_worker_payload_and_item_links_cannot_be_counted_as_regular_slots(self):
        slots = [dict(slot="A", game_name="Game A"), dict(slot="B", game_name="Game B")]
        self.assertIsNone(round_preview._counts([dict(slot="A", game="Game A", checks=1)], slots))
        locations = [
            SimpleNamespace(player=p, address=address, item=SimpleNamespace(player=r, code=code))
            for p, r, address, code in ((1, 2, 1, 2), (2, 2, 1, 2),
                                       (1, 3, 2, 2), (3, 1, 2, 2), (1, 1, None, 2), (1, 1, 2, None))
        ]
        world = SimpleNamespace(player_ids=[1, 2], get_filled_locations=lambda: locations)
        self.assertEqual(list(ap_runner.countable_placements(world)), locations[:2])
