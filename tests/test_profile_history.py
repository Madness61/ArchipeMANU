"""Discovery and personal history use frozen, accessible evidence only."""
from copy import deepcopy
import re
import unittest
from unittest.mock import patch

import test_round_recap as fixtures
from test_mvp import SCHEMA
from hub import ap_bridge, db
from hub.services import round_recap


class ProfileHistoryTests(unittest.TestCase):
    setUp = fixtures.RoundRecapTests.setUp
    tearDown = fixtures.RoundRecapTests.tearDown
    post = fixtures.RoundRecapTests.post
    prepare = fixtures.RoundRecapTests.prepare
    build = fixtures.RoundRecapTests.build
    event = fixtures.RoundRecapTests.event

    def test_history_keeps_frozen_game_and_own_observed_records(self):
        self.prepare()
        with self.app.app_context():
            db.execute("INSERT INTO entries(session_id,user_id,game) VALUES (1,1,'changed_game')")
            self.event(dict(type='item', sender='Host', recipient='Friend', location_id=1,
                            item_id=1, flags=1, sender_game='Test World', recipient_game='Test World'), kind='items')
            user = db.query('SELECT * FROM users WHERE id=1', one=True)
            result = round_recap.personal_history(user)
            self.assertEqual(result['total'], 1)
            self.assertEqual(result['rounds'][0]['games'], ['Test World'])
            self.assertFalse(result['rounds'][0]['finished'])
            self.assertEqual(result['rounds'][0]['unknown_goals'], 1)
            self.assertIn('Größter Helfer', [award['title'] for award in result['awards']])
            self.assertEqual(round_recap.group_experience(user)['test_world']['rounds'], 1)
            self.assertNotIn('changed_game', round_recap.group_experience(user))
        page = self.client.get('/profile')
        self.assertEqual(page.status_code, 200)
        section = page.text.split('id="profile-history"', 1)[1].split('</section>', 1)[0]
        self.assertIn('Test World', section)
        self.assertNotIn('changed_game', section)

    def test_removed_members_cannot_recover_history_or_records_through_profile(self):
        self.prepare()
        with self.app.app_context():
            user = db.query('SELECT * FROM users WHERE id=2', one=True)
            self.assertEqual(round_recap.personal_history(user)['total'], 1)
            db.execute('DELETE FROM lobby_members WHERE session_id=1 AND user_id=2')
            self.assertEqual(round_recap.personal_history(user)['total'], 0)
            self.assertEqual(round_recap.group_experience(user), {})

    def test_deathlink_discovery_requires_an_actual_world_setting(self):
        self.prepare()
        def card():
            page = self.client.get('/games')
            self.assertEqual(page.status_code, 200)
            return re.search(r'<article[^>]*class="[^"]*game-card[^\"]*"[^>]*>(.*?)</article>', page.text, re.S)[1]
        with self.app.app_context():
            db.execute('UPDATE users SET overrides=? WHERE id=1', (db.dumps({'death_link': True}),))
        self.assertNotIn('DeathLink-Einstellung vorhanden', card())
        schema = deepcopy(SCHEMA)
        schema['options'].append(dict(key='death_link', name='Death Link', kind='toggle', default=False,
                                      group='Common', simple=True, doc=''))
        with patch.object(ap_bridge, 'schema', return_value=schema):
            self.assertIn('DeathLink-Einstellung vorhanden', card())

    def test_invite_header_requires_own_valid_token_and_correct_room(self):
        self.prepare()
        with self.app.app_context():
            db.execute('UPDATE sessions SET locked=0 WHERE id=1')
        self.post('/sessions/1/invite', {})
        self.assertIn('id="lobby-invite-link"', self.client.get('/sessions/1').text)
        self.assertNotIn('id="lobby-invite-link"', self.friend.get('/sessions/1').text)
        self.post('/sessions', {'name': 'Another lobby'})
        self.assertNotIn('id="lobby-invite-link"', self.client.get('/sessions/2').text)
        with self.app.app_context():
            db.execute("UPDATE lobby_invites SET expires_at='2000-01-01T00:00:00+00:00'")
        self.assertNotIn('id="lobby-invite-link"', self.client.get('/sessions/1').text)

    def test_admin_highlights_existing_recording_problem_without_new_probe(self):
        self.prepare()
        with self.app.app_context():
            db.execute("""INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,state,updated_at)
                          VALUES (?,?,1,'Host','history-test','action_required',0)""", (self.bid, self.hid))
        page = self.client.get('/admin')
        self.assertEqual(page.status_code, 200)
        system = page.text.split('id="admin-system"', 1)[1].split('</section>', 1)[0]
        self.assertIn('Frozen evening', system)
        self.assertIn('Verbindungsproblemen', system)
        self.assertIn('id="admin-games"', page.text)
        self.assertEqual(self.friend.get('/admin').status_code, 403)
