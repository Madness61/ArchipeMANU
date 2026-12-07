"""Saved YAMLs can be removed independently of their immutable contents."""
import unittest
from unittest.mock import patch

import test_mvp as fixtures
from hub import ap_bridge, db


class TemplateDeletionTests(unittest.TestCase):
    setUpBase = fixtures.MVPTests.setUp
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def setUp(self):
        self.setUpBase()
        self.post('/login', {'username': 'Host'})
        self.friend = self.app.test_client()
        self.post('/login', {'username': 'Friend'}, client=self.friend)
        self.other = self.app.test_client()
        self.post('/login', {'username': 'Other'}, client=self.other)

    def imported(self, shared=True):
        response = self.post('/import', {
            'text': 'name: Friend\ndescription: Saved YAML\ngame: Test World\nTest World:\n  goal: collect\n',
            'shared': '1' if shared else ''}, client=self.friend)
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            return dict(db.query('SELECT * FROM templates ORDER BY id DESC', one=True))

    def test_import_has_delete_actions_but_remains_immutable(self):
        row = self.imported()
        tid = row['id']
        page = self.friend.get('/games/test_world?tab=templates').get_data(as_text=True)
        self.assertIn(f'action="/templates/{tid}/delete"', page)
        self.assertNotIn(f'href="/templates/{tid}/edit"', page)
        self.assertIn(f'/templates/{tid}/source', page)
        profile = self.friend.get('/profile').get_data(as_text=True)
        self.assertIn(f'action="/templates/{tid}/delete"', profile)
        self.assertIn('name="return_to" value="profile"', profile)
        self.assertIn('data-confirm="Vorlage „Saved YAML“ löschen?"', profile)
        response = self.post(f'/templates/{tid}/delete', {'return_to': 'profile'}, client=self.friend)
        self.assertEqual(response.location, '/profile#my-templates')
        with self.app.app_context():
            self.assertIsNone(db.query('SELECT * FROM templates WHERE id=?', (tid,), one=True))
        self.assertEqual(self.friend.get(f'/templates/{tid}/source').status_code, 404)
        self.assertNotIn(f'action="/templates/{tid}/delete"', self.friend.get('/profile').get_data(as_text=True))

    def test_regular_saved_template_has_the_same_visible_delete_action(self):
        self.post('/games/test_world/templates/new', {'name': 'My saved settings'}, client=self.friend)
        with self.app.app_context():
            tid = db.query('SELECT id FROM templates', one=True)['id']
        page = self.friend.get('/games/test_world?tab=templates').get_data(as_text=True)
        self.assertIn(f'action="/templates/{tid}/delete"', page)
        self.assertIn(f'href="/templates/{tid}/edit"', page)
        self.assertEqual(self.post(f'/templates/{tid}/delete', {}, client=self.friend).location, '/games/test_world?tab=templates')

    def test_delete_is_owner_or_admin_only_authenticated_post_and_csrf_protected(self):
        row = self.imported()
        url = f"/templates/{row['id']}/delete"
        self.assertNotIn(f'action="{url}"', self.other.get('/games/test_world?tab=templates').get_data(as_text=True))
        self.assertNotIn('Saved YAML', self.other.get('/profile').get_data(as_text=True))
        self.assertEqual(self.post(url, {}, client=self.other).status_code, 403)
        self.assertEqual(self.friend.post(url, data={}).status_code, 403)
        self.assertEqual(self.friend.get(url).status_code, 405)
        self.assertIn(self.app.test_client().post(url).status_code, (302, 403))
        with self.app.app_context():
            self.assertEqual(dict(db.query('SELECT * FROM templates', one=True)), row)
        self.assertEqual(self.post(url, {}).status_code, 302)
        with self.app.app_context():self.assertIsNone(db.query('SELECT * FROM templates', one=True))

    def test_open_round_blocks_deletion_and_closed_history_survives_default_cleanup(self):
        row = self.imported()
        tid = row['id']
        snapshot = db.dumps(dict(ref=f't:{tid}', game='test_world', label='Saved YAML', values={'goal': 'collect'}, requires={}))
        build_snapshot = db.dumps(dict(slots=[dict(game='test_world', values={'goal': 'collect'})]))
        with self.app.app_context():
            sid = db.execute("INSERT INTO sessions(name,created_by) VALUES ('Existing round',2)")
            eid = db.execute("INSERT INTO entries(session_id,user_id,game,template_ref,template_snapshot) VALUES (?,2,'test_world',?,?)", (sid, f't:{tid}', snapshot))
            bid = db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at) VALUES (?,'succeeded',?,'today')", (sid, build_snapshot))
            db.execute("INSERT INTO game_defaults(game,template_ref) VALUES ('test_world',?)", (f't:{tid}',))
        response = self.post(f'/templates/{tid}/delete', {'return_to': 'profile'}, client=self.friend, follow_redirects=True)
        self.assertIn('Ersetze sie dort zuerst', response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(dict(db.query('SELECT * FROM templates', one=True)), row)
            self.assertIsNotNone(db.query('SELECT * FROM game_defaults', one=True))
            db.execute('UPDATE sessions SET locked=1 WHERE id=?', (sid,))
        self.post(f'/templates/{tid}/delete', {}, client=self.friend)
        with self.app.app_context():
            self.assertIsNone(db.query('SELECT * FROM templates', one=True))
            self.assertIsNone(db.query('SELECT * FROM game_defaults', one=True))
            self.assertEqual(db.query('SELECT template_snapshot FROM entries WHERE id=?', (eid,), one=True)['template_snapshot'], snapshot)
            self.assertEqual(db.query('SELECT snapshot FROM seed_builds WHERE id=?', (bid,), one=True)['snapshot'], build_snapshot)

    def test_unloaded_game_can_be_deleted_from_profile_and_external_return_is_ignored(self):
        row = self.imported(shared=False)
        with patch.object(ap_bridge, 'schema', return_value=None):
            response = self.post(f"/templates/{row['id']}/delete", {}, client=self.friend, follow_redirects=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn('Vorlage gelöscht.', response.get_data(as_text=True))
        row = self.imported()
        response = self.post(f"/templates/{row['id']}/delete", {'return_to': 'https://example.org/'}, client=self.friend)
        self.assertEqual(response.location, '/games/test_world?tab=templates')
