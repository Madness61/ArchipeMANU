"""MVP integration tests against Flask with fake Archipelago metadata."""
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch

from hub import ap_bridge, config, mvp, yamlgen
from hub.app import create_app
from auth_helpers import provision_user, TEST_PASSWORD


SCHEMA = {
    "game": "Test World", "slug": "test_world", "version": "1.0.0",
    "presets": {}, "items": [], "locations": [],
    "options": [
        {"key": "goal", "kind": "choice", "name": "Goal", "default": "boss",
         "choices": [["boss", "Boss"], ["collect", "Collect"]],
         "group": "Game Options", "simple": True, "doc": ""},
        {"key": "difficulty", "kind": "range", "name": "Difficulty", "default": 3,
         "min": 1, "max": 10, "group": "Game Options", "simple": True,
         "doc": "", "special": {}}
    ],
}
INDEX = {"ap_version": "0.6.8", "games": {"test_world": {"game": "Test World", "version": "1.0.0"}}}


class MVPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.patches = [
            patch.object(config, "DATA", self.path),
            patch.object(config, "APWORLDS", self.path / "apworlds"),
            patch.object(config, "SCHEMAS", self.path / "schemas"),
            patch.object(config, "SESSIONS", self.path / "sessions"),
            patch.object(config, "DB_PATH", self.path / "hub.db"),
            patch.object(ap_bridge, "ap_ready", return_value=False),
            patch.object(ap_bridge, "schema", side_effect=lambda slug: SCHEMA if slug == "test_world" else None),
            patch.object(ap_bridge, "index", return_value=INDEX),
        ]
        for p in self.patches:
            p.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def post(self, url, data, client=None, **kwargs):
        client = client or self.client
        if url == "/login" and "username" in data:
            provision_user(self.app, data["username"], is_admin=data["username"] == "Host")
            data = {**data, "password": TEST_PASSWORD}
        client.get("/login")
        with client.session_transaction() as sess:
            csrf = sess["_csrf"]
        return client.post(url, data={**data, "_csrf": csrf}, **kwargs)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_full_lobby_readiness_and_rejection_on_not_ready(self):
        self.post("/login", {"username": "Host"})
        with self.app.app_context():
            from hub import db
            sid = db.execute("INSERT INTO sessions(name,created_by) VALUES (?,?)", ("Test", 1))
            eid = db.execute("INSERT INTO entries(session_id,user_id,game,template_ref) VALUES (?,?,?,?)",
                             (sid,1,"test_world","default"))
        page = self.client.get(f"/sessions/{sid}")
        self.assertEqual(page.status_code, 200, page.data[:200])
        self.assertIn(b"Spielslot verwalten", page.data)
        opt = self.client.get(f"/entries/{eid}/options")
        self.assertEqual(opt.status_code, 200, opt.data[:200])
        changed = self.post(f"/entries/{eid}/options", {
            "_r": ["goal", "difficulty"], "o.goal": "collect", "o.difficulty": "6"
        }, follow_redirects=True)
        self.assertEqual(changed.status_code, 200)
        with self.app.app_context():
            from hub import db
            row = db.query("SELECT option_overrides,ready FROM entries WHERE id=?", (eid,), one=True)
            self.assertEqual(json.loads(row["option_overrides"]), {"goal": "collect", "difficulty": 6})
            self.assertEqual(row["ready"], 0)
        with patch.object(ap_bridge, "list_apworld_versions", return_value=[]):
            with self.app.test_request_context():
                pass
            # Preflight depends on Flask g; request context is supplied below.
            with self.app.test_request_context():
                from flask import g
                from hub import db
                g.user = db.query("SELECT * FROM users WHERE username='Host'", one=True)
                chosen, yamls, problems = mvp.preflight(sid)
            self.assertTrue(any("bereit" in p.lower() for p in problems))
        self.post(f"/entries/{eid}/ready", {"ready": "1"})
        with self.app.app_context():
            from hub import db
            self.assertEqual(db.query("SELECT ready FROM entries WHERE id=?", (eid,), one=True)["ready"], 1)
            with patch.object(ap_bridge, "list_apworld_versions", return_value=[]):
                slots, files, failures = mvp.preflight(sid)
                self.assertFalse(failures)
                self.assertEqual(len(files), 1)
                self.assertIn("collect", files[0][1])

    def test_invitation_works_and_does_not_grant_host(self):
        self.post("/login", {"username": "Host"})
        with self.app.app_context():
            from hub import db
            sid = db.execute("INSERT INTO sessions(name,created_by) VALUES (?,?)", ("Friends", 1))
        with self.app.test_request_context():
            pass
        # Create a protected invitation and join from a separate browser session.
        created = self.post(f"/sessions/{sid}/invite", {})
        self.assertEqual(created.status_code, 302)
        with self.client.session_transaction() as sess:
            notices = [msg for _kind, msg in sess.get("_flashes", [])]
        invitation = next(msg for msg in notices if "/invite/" in msg)
        token = invitation.rsplit("/invite/", 1)[1].split()[0]
        other = self.app.test_client()
        self.post("/login", {"username": "Friend"}, client=other)
        self.assertEqual(other.get(f"/sessions/{sid}").status_code, 200)  # open lobbies are visible
        self.assertEqual(other.get(f"/sessions/{sid}/choose").status_code, 302)  # not joined yet
        invite = other.get(f"/invite/{token}")
        self.assertEqual(invite.status_code, 200)
        accepted = self.post(f"/invite/{token}", {}, client=other)
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(other.get(f"/sessions/{sid}").status_code, 200)
        with self.app.app_context():
            from hub import db
            user = db.query("SELECT is_admin FROM users WHERE username=?", ("Friend",), one=True)
            self.assertEqual(user["is_admin"], 0)

    def test_seed_snapshot_download_and_manual_hosting(self):
        self.post("/login", {"username": "Host"})
        with self.app.app_context():
            from hub import db
            sid = db.execute("INSERT INTO sessions(name,created_by) VALUES (?,?)", ("Seed Test",1))
            db.execute("""INSERT INTO entries(session_id,user_id,game,template_ref,ready,option_overrides)
                VALUES (?,?,?,?,?,?)""", (sid,1,"test_world","default",0,'{"goal":"collect"}'))
        self.post("/entries/1/ready", {"ready":"1"})
        def fake_generate(players, out, spoiler, race, expected_worlds=None, rom_uploads=None, *, control):
            control.start()
            out.mkdir(parents=True, exist_ok=True)
            result = out / "AP_TEST.zip"
            with zipfile.ZipFile(result, "w") as z:
                z.writestr("AP_TEST.archipelago", "fake")
                z.writestr("Test_Player.apdelta", "patch payload")
            return True, "Fake generation passed", result
        with patch.object(ap_bridge, "ap_ready", return_value=True), \
             patch.object(ap_bridge, "list_apworld_versions", return_value=[]), \
             patch.object(ap_bridge, "generate", side_effect=fake_generate):
            response = self.post(f"/sessions/{sid}/generate", {"spoiler":"1"})
            self.assertEqual(response.status_code, 302)
            for _ in range(100):
                with self.app.app_context():
                    from hub import db
                    build = db.query("SELECT * FROM seed_builds WHERE session_id=?", (sid,), one=True)
                    if build and build["status"] in ("succeeded", "failed"):
                        break
                time.sleep(.03)
            self.assertIsNotNone(build)
            self.assertEqual(build["status"], "succeeded", build["log"])
            snapshot = json.loads(build["snapshot"])
            self.assertEqual(snapshot["slots"][0]["game"], "test_world")
            self.assertTrue(snapshot["yamls"])
            zip_download = self.client.get(f"/sessions/{sid}/builds/{build['id']}/download")
            self.assertEqual(zip_download.status_code, 200)
            self.assertIn(b"PK", zip_download.data[:2])
            zip_download.close()
            hosting = self.post(f"/sessions/{sid}/builds/{build['id']}/hosting", {
                "room_url": "https://archipelago.gg/room/example",
                "host": "archipelago.gg", "port": "38281", "confirmed":"1"
            })
            self.assertEqual(hosting.status_code, 302)
            play = self.client.get(f"/sessions/{sid}/builds/{build['id']}/play")
            self.assertEqual(play.status_code, 200, play.data[:200])
            self.assertIn(b"38281", play.data)
            self.assertIn(b"Test_Player.apdelta", play.data)
            asset = self.client.get(f"/sessions/{sid}/builds/{build['id']}/assets/1")
            self.assertEqual(asset.data, b"patch payload")
            with self.app.app_context():
                from hub import db
                stored = db.query("SELECT * FROM hosted_rooms WHERE build_id=?", (build["id"],), one=True)
                self.assertEqual(stored["confirmed"], 1)
                self.assertEqual(stored["port"], 38281)

    def test_weights_and_room_validation(self):
        choice = {"key": "goal", "kind": "choice",
                  "choices": [["boss", "Boss"], ["collect", "Collect"]], "default": "boss"}
        self.assertIn("goal", yamlgen.validate_values(
            {"options": [choice], "items": [], "locations": []},
            {"goal": {"boss": 0, "collect": 0}}))
        self.assertEqual({}, yamlgen.validate_values(
            {"options": [choice], "items": [], "locations": []},
            {"goal": {"boss": 10, "collect": 0}}))
        form = {"room_url": "https://archipelago.gg/room/example", "host": "archipelago.gg", "port": "38281"}
        self.assertEqual(mvp.parse_room_form(form)[2], 38281)
        for bad in (
            {"room_url":"https://evil.com/room/test","host":"archipelago.gg","port":"38281"},
            {"room_url":"","host":"bad host","port":"38281"},
            {"room_url":"","host":"archipelago.gg","port":"99999"},
        ):
            with self.assertRaises(ValueError):
                mvp.parse_room_form(bad)

    def test_host_slot_editor_uses_owner_profile_and_slot_name(self):
        self.post("/login", {"username": "Host"})
        friend = self.app.test_client()
        self.post("/login", {"username": "Friend"}, client=friend)
        from hub import db
        with self.app.app_context():
            sid = db.execute("INSERT INTO sessions(name,created_by) VALUES ('Owner',1)")
            eid = db.execute("INSERT INTO entries(session_id,user_id,game) VALUES (?,2,'test_world')", (sid,))
            db.execute("UPDATE users SET overrides=? WHERE id=1", ('{"progression_balancing":1}',))
            db.execute("UPDATE users SET overrides=? WHERE id=2", ('{"progression_balancing":9}',))
        option = {"key":"progression_balancing", "kind":"range", "name":"Balance", "default":5,
                  "min":0, "max":10, "group":"Game Options", "simple":True, "doc":"", "special":{}}
        schema = {**SCHEMA, "options": SCHEMA["options"] + [option]}
        with patch.object(ap_bridge, "schema", return_value=schema):
            page = self.client.get(f"/entries/{eid}/options")
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(b"name: Friend", page.data)
            response = self.post(f"/entries/{eid}/options", {"_action": "preview"})
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"name: Friend", response.data)
            self.assertIn(b"progression_balancing: 9", response.data)


if __name__ == "__main__":
    unittest.main()
