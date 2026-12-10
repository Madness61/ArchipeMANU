"""Round records describe attributed observations, never estimated performance."""
import unittest

import test_mvp as fixtures
from test_live_dashboard import responses, TRACKER_ID, ROOM_URL
from hub import db, live_store
from hub.services import deathlinks, round_recap


class RoundRecapTests(unittest.TestCase):
    setUp = fixtures.MVPTests.setUp
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def prepare(self):
        self.post('/login', {'username': 'Host'})
        self.friend = self.app.test_client()
        self.post('/login', {'username': 'Friend'}, client=self.friend)
        self.post('/sessions', {'name': 'Frozen evening'})
        self.slots = [dict(slot=name, player_id=uid, game='test_world', game_name='Test World',
                           values={'difficulty': uid + 3, 'goal': 'collect'}, requires={})
                      for uid, name in ((1, 'Host'), (2, 'Friend'))]
        with self.app.app_context():
            self.bid = db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at) VALUES (1,'succeeded',?,CURRENT_TIMESTAMP)",
                                  (db.dumps(dict(slots=self.slots)),))
            db.execute('UPDATE sessions SET locked=1 WHERE id=1')
            db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (1,2)')
            self.hid = db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'localhost',38281,1,CURRENT_TIMESTAMP)", (self.bid,))

    def build(self):
        return db.query('SELECT * FROM seed_builds WHERE id=?', (self.bid,), one=True)

    def event(self, payload, at=100, user=None, kind='system'):
        db.execute('INSERT INTO console_events(build_id,hosted_id,user_id,kind,payload,observed_at) VALUES (?,?,?,?,?,?)',
                   (self.bid, self.hid, user, kind, db.dumps(payload), at))

    def test_records_deduplicate_deliveries_keep_ties_and_ignore_private_hints(self):
        self.prepare()
        with self.app.app_context():
            for sender, recipient, location, flags in [('Host', 'Friend', 1, 1), ('Host', 'Friend', 2, 4), ('Friend', 'Host', 3, 1)]:
                item = dict(type='item', sender=sender, recipient=recipient, location_id=location,
                            item_id=location, flags=flags, sender_game='Test World', recipient_game='Test World')
                self.event(item, kind='items')
                self.event(dict(item, source='received_items'), kind='items')
            for name in ('Host', 'Friend'):
                self.event(dict(public_type='Goal', player_slot=name))
            self.event(dict(public_type='Hint', hint_key='public', parts=[dict(player_slot='Host')]))
            self.event(dict(public_type='Hint', hint_key='private', parts=[dict(player_slot='Friend')]), user=2)
            for index in range(2):
                db.execute('INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,observed_at) VALUES (?,?,?,?,?,?)',
                           (self.bid, str(index), 'Friend', 'Friend', index + 100, index + 100))
            result = round_recap.presentation(self.build())
        records = {r['key']: r for r in result['records']}
        self.assertEqual(len(records), 9)
        self.assertEqual(result['sends'], 3)
        self.assertEqual(records['helper']['winners'], [['Host']])
        self.assertEqual(records['helper']['value'], 2)
        self.assertEqual(records['progression']['winners'], [['Friend'], ['Host']])
        self.assertEqual(records['traps']['value'], 1)
        self.assertEqual(records['trap_magnet']['winners'], [['Friend']])
        self.assertEqual(records['magnet']['value'], 2)
        self.assertEqual(records['duo']['winners'], [['Friend', 'Host']])
        self.assertEqual(records['duo']['value'], 3)
        self.assertEqual(records['hints']['winners'], [['Host']])
        self.assertEqual(records['first_goal']['winners'], [['Friend'], ['Host']])
        self.assertEqual(records['deathlinks']['value'], 2)
        self.assertNotIn('check_gain', records)

    def test_statistics_merge_observations_and_protect_details(self):
        self.prepare()
        url = f'/sessions/1/builds/{self.bid}/live/data'
        with self.app.app_context():
            fixture = responses()
            dynamic = fixture['tracker']
            dynamic['player_items_received'][0]['items'] += [
                [501, 2001, 2, 1], [800, 2001, 3, 0], [801, 3888, 2, 4], [802, -9, 2, 1],
            ]
            dynamic['player_items_received'][1]['items'] += [[600, 2001, 2, 4]]
            lid = live_store.attach(self.bid, ROOM_URL, 1)
            db.execute("UPDATE hosted_rooms SET host='archipelago.gg',room_url=? WHERE id=?", (ROOM_URL, self.hid))
            db.execute("UPDATE live_rooms SET tracker_id=?,last_success=150,room_json=? WHERE id=?",
                       (TRACKER_ID, db.dumps(fixture['room_status']), lid))
            db.execute("INSERT INTO live_api_cache(endpoint,identifier,payload,fetched_at) VALUES ('tracker',?,?,150)",
                       (TRACKER_ID, db.dumps(dynamic)))
            db.execute("INSERT INTO live_api_cache(endpoint,identifier,payload,fetched_at) VALUES ('static_tracker',?,?,150)",
                       (TRACKER_ID, db.dumps(fixture['static_tracker'])))
            self.event(dict(type='item', sender='Friend', recipient='Host', item_id=501, location_id=2001,
                            flags=1), at=110, kind='items')
            self.event(dict(type='item', sender='Host', recipient='Friend', item_id=303, location_id=12,
                            flags=None), at=120, kind='items')
            self.event(dict(type='item', sender='Host', recipient='Friend', item_id=999, location_id=14,
                            flags=0), at=130, user=2, kind='items')
        payload = self.client.get(url + '?recap=1&statistics=1').json
        exchange = payload['exchange']
        self.assertEqual((exchange['foreign'], exchange['attributed'], exchange['progression']), (3, 4, 1))
        self.assertEqual(payload['duo']['value'], 3)
        self.assertFalse(exchange['partial'])
        self.assertNotIn('deliveries', payload)
        details = url + '?detail=items&finder=Host&recipient=Friend'
        rows = self.friend.get(details).json['rows']
        self.assertEqual({row['kind'] for row in rows}, {'unknown', 'useful'})
        self.assertEqual({row['name'] for row in rows}, {'Item #303', 'Item #502'})
        same = self.client.get(url + '?recap=1&statistics=1&recap_version=' + payload['recap_version']).json
        self.assertNotIn('exchange', same)
        with self.app.app_context():
            db.execute("UPDATE hosted_rooms SET host='localhost' WHERE id=?", (self.hid,))
        manual = self.client.get(url + '?recap=1&statistics=1').json
        self.assertTrue(manual['manual_endpoint'])
        self.assertFalse(manual['mixed_runs'])
        self.assertEqual((manual['exchange']['foreign'], manual['exchange']['attributed']), (2, 2))
        self.assertEqual(manual['tracker_slots'], {})
        self.assertEqual(manual['history'], [])
        with self.app.app_context():
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(dict(slots=self.slots, race=True)), self.bid))
        race = self.client.get(url + '?recap=1&statistics=1').json
        self.assertIsNone(race['exchange'])
        self.assertIsNone(race['deathlinks']['total'])
        self.assertEqual(self.friend.get(details).status_code, 403)
        self.assertEqual(self.friend.get(url.replace('/data', '/deathlinks?activity=1')).status_code, 403)

    def test_record_suppression_keeps_history_across_tracker_segments(self):
        self.prepare()
        with self.app.app_context():
            lid = live_store.attach(self.bid, ROOM_URL, 1)
            db.execute("UPDATE hosted_rooms SET host='archipelago.gg',room_url=? WHERE id=?", (ROOM_URL, self.hid))
            db.execute("UPDATE live_rooms SET room_json=? WHERE id=?",
                       (db.dumps({'players': [['Host', 'Test World'], ['Friend', 'Test World']]}), lid))
            for stamp, segment, counts in [(1, 1, (1, 5)), (2, 1, (5, 7))]:
                players = [dict(name=name, checks=count) for name, count in zip(('Host', 'Friend'), counts)]
                db.execute('INSERT INTO live_snapshots(live_id,observed_at,source_at,segment,payload) VALUES (?,?,?,?,?)',
                           (lid, stamp, stamp, segment, db.dumps({'players': players})))
            result = round_recap.presentation(self.build())
            self.assertFalse(result['history_notice'])
            self.assertNotIn('check_gain', {row['key'] for row in result['records']})
            for stamp, counts in [(3, (100, 100)), (4, (100, 101))]:
                players = [dict(name=name, checks=count) for name, count in zip(('Host', 'Friend'), counts)]
                db.execute('INSERT INTO live_snapshots(live_id,observed_at,source_at,segment,payload) VALUES (?,?,?,?,?)',
                           (lid, stamp, stamp, 2, db.dumps({'players': players})))
            reset = round_recap.presentation(self.build())
            self.assertTrue(reset['history_notice'])
            self.assertEqual(reset['records'], [])
            self.assertEqual(len(db.query('SELECT id FROM live_snapshots')), 4)
            db.execute("UPDATE live_rooms SET room_json='{}' WHERE id=?", (lid,))
            self.assertFalse(round_recap.presentation(self.build())['history_notice'])

    def test_zero_deathlinks_remain_observation_counts_and_race_hides_records(self):
        self.prepare()
        with self.app.app_context():
            db.execute('INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,observed_at) VALUES (?,?,?,?,?,?)',
                       (self.bid, 'one', 'Friend', 'Friend', 100, 200))
            result = deathlinks.presentation(self.build(), now=300)
            self.assertEqual({p['slot']: p['count'] for p in result['players']}, {'Friend': 1, 'Host': 0})
            self.assertEqual(result['timeline'][-1]['counts'], {'Host': 0, 'Friend': 1})
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(dict(slots=self.slots, race=True)), self.bid))
            hidden = round_recap.presentation(self.build())
        self.assertEqual(hidden['records'], [])
        self.assertIsNone(hidden['sends'])
        self.assertIsNone(hidden['deaths'])

    def test_historical_clone_uses_frozen_players_and_settings(self):
        self.prepare()
        with self.app.app_context():
            db.execute('UPDATE sessions SET locked=0,race=1 WHERE id=1')
            db.execute('DELETE FROM lobby_members WHERE session_id=1 AND user_id=2')
            db.execute("INSERT INTO entries(session_id,user_id,game,option_overrides) VALUES (1,1,'different_world','{}')")
        response = self.post('/sessions/1/clone', {'build_id': self.bid})
        self.assertEqual(response.status_code, 302)
        sid = int(response.location.rsplit('/', 1)[1])
        with self.app.app_context():
            entries = db.query('SELECT * FROM entries WHERE session_id=? ORDER BY user_id', (sid,))
            self.assertEqual([row['user_id'] for row in entries], [1, 2])
            self.assertEqual([row['game'] for row in entries], ['test_world', 'test_world'])
            self.assertEqual([db.loads(row['option_overrides']) for row in entries], [slot['values'] for slot in self.slots])
            self.assertTrue(all(not row['ready'] for row in entries))
            self.assertEqual(db.query('SELECT race FROM sessions WHERE id=?', (sid,), one=True)['race'], 0)
            self.assertEqual(db.loads(self.build()['snapshot'])['slots'], self.slots)
        self.assertEqual(self.post('/sessions/1/clone', {'build_id': 'bad'}).status_code, 400)

    def test_completed_round_recap_keeps_manual_and_server_goals_separate(self):
        self.prepare()
        url = f'/sessions/1/builds/{self.bid}/play'
        self.assertNotIn('id="round-player-completion"', self.client.get(url).text)
        with self.app.app_context():
            db.execute("INSERT INTO seed_completions(build_id,user_id,finished_at) VALUES (?,1,'historical')", (self.bid,))
        self.assertEqual(self.post(f'/sessions/1/builds/{self.bid}/archive', {}).status_code, 302)
        page = self.client.get(url).text
        self.assertIn('id="round-recap"', page)
        self.assertIn('Zielstatus unbekannt', page)
        self.assertNotIn('data-record="first_goal"', page)

    def test_local_recap_refresh_and_reopened_lobby_keep_access_boundaries(self):
        self.prepare()
        url = f'/sessions/1/builds/{self.bid}/live/refresh'
        self.assertEqual(self.post(url, {}).status_code, 404)
        refreshed = self.post(url + '?recap=1', {})
        self.assertEqual(refreshed.status_code, 200)
        self.assertIn('id="round-recap"', refreshed.json['recap_html'])
        self.assertEqual(refreshed.headers['Cache-Control'], 'no-store')
        outsider = self.app.test_client()
        self.post('/login', {'username': 'Outsider'}, client=outsider)
        with self.app.app_context():
            db.execute('UPDATE sessions SET locked=0 WHERE id=1')
            db.execute("UPDATE seed_builds SET completed_at='2026-11-29T12:00:00+00:00' WHERE id=?", (self.bid,))
        page = outsider.get(f'/sessions/1?build={self.bid}')
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('id="round-recap"', page.text)
        self.assertEqual(self.post('/sessions/1/clone', {'build_id': self.bid}, client=outsider).status_code, 403)

    def test_live_records_share_deathlink_counts_and_skip_unchanged_rendering(self):
        self.prepare()
        url = f'/sessions/1/builds/{self.bid}/live/data?recap=1'
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers['Cache-Control'], 'no-store')
        version = first.json['recap_version']
        same = self.client.get(url + '&recap_version=' + version).json
        self.assertNotIn('recap_html', same)
        with self.app.app_context():
            db.execute('INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,observed_at) VALUES (?,?,?,?,?,?)',
                       (self.bid, 'new', 'Host', 'Host', 100, 200))
        changed = self.client.get(url + '&recap_version=' + version).json
        self.assertNotEqual(changed['recap_version'], version)
        self.assertEqual(changed['deathlinks']['total'], 1)
        self.assertIn('data-record="deathlinks"', changed['recap_html'])
        self.assertIn('#live-deathlink-ranking', changed['recap_html'])

    def test_changed_room_link_on_same_custom_address_does_not_merge_records(self):
        self.prepare()
        with self.app.app_context():
            self.event(dict(type='item', sender='Host', recipient='Friend', location_id=1,
                            item_id=1, flags=1, sender_game='Test World', recipient_game='Test World'), kind='items')
            self.assertTrue(round_recap.presentation(self.build())['records'])
            db.execute('UPDATE hosted_rooms SET room_url=? WHERE id=?',
                       ('https://archipelago.gg/room/AAECAwQFBgcICQoLDA0ODw', self.hid))
            db.execute('''INSERT INTO hosted_rooms(build_id,host,port,room_url,entered_by,created_at)
                VALUES (?,'localhost',38281,?,1,CURRENT_TIMESTAMP)''',
                       (self.bid, 'https://archipelago.gg/room/EBESExQVFhcYGRobHB0eHw'))
            recap = round_recap.presentation(self.build())
            self.assertTrue(recap['history_notice'])
            self.assertEqual(recap['records'], [])
            self.assertEqual(len(db.query('SELECT id FROM console_events')), 1)
