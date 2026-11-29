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

    def test_favorites_are_personal_and_leave_game_settings_and_readiness_intact(self):
        self.prepare()
        with self.app.app_context():
            saved = dict(death_link=True, progression_balancing=70, _interface=dict(language='de', theme='light'))
            db.execute('UPDATE users SET overrides=? WHERE id=1', (db.dumps(saved),))
            db.execute("INSERT INTO entries(session_id,user_id,game,ready,ready_hash) VALUES (1,1,'test_world',1,'unchanged')")
        response = self.post('/profile', dict(_action='favorite', game='test_world', favorite='1'))
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            overrides = db.loads(db.query('SELECT overrides FROM users WHERE id=1', one=True)['overrides'])
            self.assertEqual(overrides, dict(saved, _favorites=['test_world']))
            self.assertNotIn('_favorites', db.loads(db.query('SELECT overrides FROM users WHERE id=2', one=True)['overrides']))
            row = db.query('SELECT ready,ready_hash FROM entries', one=True)
            self.assertEqual((row['ready'], row['ready_hash']), (1, 'unchanged'))
        self.assertIn('data-favorite="1"', self.client.get('/games?collection=favorites').text)
        self.assertEqual(self.post('/profile', dict(_action='favorite', game='unknown', favorite='1')).status_code, 400)
        self.assertEqual(self.client.get('/games?collection=invalid').status_code, 400)
        self.post('/profile', dict(_action='favorite', game='test_world', favorite='0'))
        with self.app.app_context():
            self.assertEqual(db.loads(db.query('SELECT overrides FROM users WHERE id=1', one=True)['overrides'])['_favorites'], [])

    def test_recent_games_require_own_frozen_slot_and_a_started_round(self):
        self.prepare()
        with self.app.app_context():
            user = db.query('SELECT * FROM users WHERE id=1', one=True)
            self.assertEqual(round_recap.group_experience(user)['test_world']['personal_last'], 0)
            db.execute("UPDATE seed_builds SET completed_at='2026-11-29T12:00:00+00:00' WHERE id=?", (self.bid,))
            experience = round_recap.group_experience(user)['test_world']
            self.assertEqual(experience['personal_last'], self.bid)
            self.assertEqual(experience['played'], 1)

    def test_wrong_tracker_room_cannot_mark_frozen_games_as_played(self):
        self.prepare()
        with self.app.app_context():
            user = db.query('SELECT * FROM users WHERE id=1', one=True)
            lid = db.execute("INSERT INTO live_rooms(build_id,room_id,created_at,room_json) VALUES (?,'wrong',1,?)",
                             (self.bid, db.dumps(dict(players=[['Other', 'Different Game']]))))
            db.execute("INSERT INTO live_snapshots(live_id,observed_at,source_at,payload) VALUES (?,1,1,?)",
                       (lid, db.dumps(dict(checks=1))))
            self.assertEqual(round_recap.group_experience(user)['test_world']['played'], 0)
            db.execute('UPDATE live_rooms SET room_json=? WHERE id=?',
                       (db.dumps(dict(players=[['Host', 'Test World'], ['Friend', 'Test World']])), lid))
            self.assertEqual(round_recap.group_experience(user)['test_world']['played'], 1)

    def test_completed_recap_cache_reuses_history_and_invalidates_new_evidence(self):
        self.prepare()
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET completed_at='2026-11-29T12:00:00+00:00' WHERE id=?", (self.bid,))
            build = self.build()
            with patch.object(round_recap, '_presentation', wraps=round_recap._presentation) as compute:
                first = round_recap.presentation(build)
                first['players'].clear()
                self.assertEqual(len(round_recap.presentation(build)['players']), 2)
                self.assertEqual(compute.call_count, 1)
                self.event(dict(type='item', sender='Host', recipient='Friend', location_id=1,
                                item_id=1, flags=1, sender_game='Test World', recipient_game='Test World'), kind='items')
                self.assertEqual(round_recap.presentation(build)['sends'], 1)
                self.assertEqual(compute.call_count, 2)

    def test_race_recap_exposes_export_without_item_or_deathlink_totals(self):
        self.prepare()
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET snapshot=?,completed_at='2026-11-29T12:00:00+00:00' WHERE id=?",
                       (db.dumps(dict(slots=self.slots, race=True)), self.bid))
        page = self.client.get(f'/sessions/1?build={self.bid}').text
        self.assertIn('data-recap-export', page)
        self.assertEqual(page.count('data-recap-metric'), 2)
        self.assertNotIn('data-record="deathlinks"', page)
        self.assertNotIn('id="ap-console"', page)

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
            self.assertEqual(result['awards'], [])
            self.assertIn('Größter Helfer', [award['title'] for award in result['provisional_awards']])
            db.execute("UPDATE seed_builds SET completed_at='2026-11-29T12:00:00+00:00' WHERE id=?", (self.bid,))
            completed = round_recap.personal_history(user)
            self.assertIn('Größter Helfer', [award['title'] for award in completed['awards']])
            self.assertEqual(completed['provisional_awards'], [])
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
