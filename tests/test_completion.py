"""Verified slot goals and administrative archival have independent lifecycles."""
import json
import unittest
import zipfile

import test_mvp as fixtures
from hub import config, db, live_store, mvp
from hub.services.console_journal import record_goal


class CompletionTests(unittest.TestCase):
    setUp = fixtures.MVPTests.setUp
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def seed(self, sid=None, hosted=True, status="succeeded", race=False, duplicate=False):
        self.post("/login", {"username": "Host"})
        self.friend = self.app.test_client()
        self.post("/login", {"username": "Friend"}, client=self.friend)
        with self.app.app_context():
            if sid is None:
                sid = db.execute("INSERT INTO sessions(name,created_by,locked) VALUES ('Finish test',1,1)")
                for uid in (1, 2):
                    db.execute("INSERT INTO lobby_members(session_id,user_id) VALUES (?,?)", (sid, uid))
            slots = [dict(player_id=uid, slot=name, game="test_world", game_name="Test World", game_version="1.0.0")
                     for uid, name in ((1, "Host"), (2, "Friend"))]
            if duplicate:
                slots.append({**slots[0], "slot": "Host2"})
            bid = db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at,zip_name) VALUES (?,?,?,?,?)",
                             (sid, status, json.dumps(dict(slots=slots, race=race)), mvp.utc_now(), "AP_TEST.zip"))
            if hosted:
                db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,?,?,?,?)",
                           (bid, "archipelago.gg", 38281, 1, mvp.utc_now()))
            folder = config.SESSIONS / "_seeds" / str(bid) / "output"
            folder.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(folder / "AP_TEST.zip", "w") as archive:
                archive.writestr("AP_TEST.archipelago", "test")
        return sid, bid, f"/sessions/{sid}/builds/{bid}"

    def state(self, bid):
        with self.app.app_context():
            return dict(db.query("SELECT * FROM seed_builds WHERE id=?", (bid,), one=True))

    def record(self, bid, slot, synchronized=False):
        with self.app.app_context():
            endpoint = db.query('SELECT id FROM hosted_rooms WHERE build_id=?', (bid,), one=True)
            record_goal(config.DB_PATH, bid, endpoint['id'], slot, synchronized=synchronized)

    def test_verified_goal_completion_uses_every_snapshot_slot_and_keeps_recording_open(self):
        sid, bid, url = self.seed(duplicate=True)
        self.record(bid, 'Host', synchronized=True)
        self.record(bid, 'Friend')
        with self.app.app_context():
            db.execute("INSERT INTO seed_completions(build_id,user_id,finished_at) VALUES (?,1,?)", (bid, mvp.utc_now()))
        summary = self.client.get(url + '/live/data?summary=1').json
        self.assertEqual((summary['goals'], summary['known_goals'], summary['goals_reached']), (2, 2, False))
        self.assertEqual(self.post(url + '/finish', {'finished': '1'}).status_code, 410)
        self.record(bid, 'Host2')
        summary = self.client.get(url + '/live/data?summary=1').json
        self.assertTrue(summary['goals_reached'])
        self.assertIsNone(self.state(bid)['completed_at'])
        self.assertIn(b'Alle Spielziele erreicht', self.client.get(url + '/play').data)
        self.assertIn(b'Alle Spielziele erreicht', self.client.get('/seeds').data)
        self.assertIn(b'Finish test', self.client.get('/profile?state=completed').data)
        self.assertIn(b'data-phase="running"', self.client.get(f'/sessions/{sid}').data)
        with self.app.app_context():
            self.assertEqual(db.query('SELECT COUNT(*) AS n FROM seed_completions', one=True)['n'], 1)

    def test_archival_preserves_unknown_goals_and_history(self):
        sid, bid, url = self.seed()
        self.post(url + '/archive', {})
        self.assertTrue(self.state(bid)['completed_at'])
        self.assertIn(b'Archiviert', self.client.get('/seeds').data)
        page = self.client.get(f'/sessions/{sid}')
        self.assertIn(b'Historischer Zielstatus unvollst', page.data)
        self.assertIn(b'data-phase="completed"', page.data)
        self.assertIn(b'data-completed="1"', page.data)
        self.assertNotIn(b'>Verbindung speichern</button>', page.data)
        self.assertEqual(self.client.get(url + '/live/data?summary=1').json['known_goals'], 0)
        download = self.client.get(url + '/download')
        self.assertEqual(download.status_code, 200)
        download.close()
        self.assertEqual(self.post(url + '/hosting', {'host': 'archipelago.gg', 'port': '38281'}).status_code, 409)

    def test_archival_requires_manager_csrf_and_successful_seed(self):
        sid, _, url = self.seed()
        outsider = self.app.test_client()
        self.post('/login', {'username': 'Visitor'}, client=outsider)
        self.assertEqual(self.post(url + '/archive', {}, client=outsider).status_code, 403)
        self.assertEqual(self.post(url + '/archive', {}, client=self.friend).status_code, 403)
        self.assertEqual(self.client.post(url + '/archive').status_code, 403)
        for status in ('running', 'failed'):
            _, _, other = self.seed(sid=sid, status=status)
            self.assertEqual(self.post(other + '/archive', {}).status_code, 409)
        _, _, unhosted = self.seed(sid=sid, hosted=False)
        self.assertEqual(self.post(unhosted + '/archive', {}).status_code, 302)

    def test_completed_latest_connection_does_not_resurrect_old_seed(self):
        sid, _, old = self.seed()
        _, bid, current = self.seed(sid=sid)
        _, _, another = self.seed()
        self.post(current + "/archive", {})
        target = self.client.get("/active-lobby")
        self.assertEqual(target.status_code, 302)
        self.assertTrue(target.location.endswith(another + "/play"))
        self.assertTrue(self.state(bid)["completed_at"])
        self.assertEqual(self.client.get(old + "/play").status_code, 200)

    def test_archiving_old_seed_or_reopened_lobby_does_not_close_new_preparation(self):
        sid, bid, old = self.seed()
        _, _, current = self.seed(sid=sid)
        self.post(old + "/archive", {})
        self.assertTrue(self.state(bid)["completed_at"])
        with self.app.app_context():
            self.assertIsNone(db.query("SELECT completed_at FROM sessions WHERE id=?", (sid,), one=True)["completed_at"])
        self.post(f"/sessions/{sid}/lock", {})
        self.post(current + "/archive", {})
        with self.app.app_context():
            room = db.query("SELECT locked,completed_at FROM sessions WHERE id=?", (sid,), one=True)
            self.assertFalse(room["locked"])
            self.assertIsNone(room["completed_at"])

    def test_deleted_account_slots_still_count_and_seed_deletion_cleans_confirmations(self):
        _, bid, _ = self.seed()
        with self.app.app_context():
            db.execute("DELETE FROM users WHERE id=2")
            db.execute("INSERT INTO seed_completions(build_id,user_id,finished_at) VALUES (?,1,?)", (bid, mvp.utc_now()))
        self.record(bid, 'Host')
        with self.app.app_context():
            self.assertFalse(live_store.goals_reached(self.state(bid)))
        self.record(bid, 'Friend')
        with self.app.app_context():
            self.assertTrue(live_store.goals_reached(self.state(bid)))
        self.assertEqual(self.post(f"/admin/seeds/{bid}/delete", {}).status_code, 302)
        with self.app.app_context():
            self.assertFalse(db.query("SELECT 1 FROM seed_completions WHERE build_id=?", (bid,), one=True))


if __name__ == "__main__":
    unittest.main()
