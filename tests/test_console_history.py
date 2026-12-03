"""Complete stored search and DeathLink reads retain console access boundaries."""
import unittest

import test_mvp as fixtures
from hub import config, db
from hub.services.console_journal import migrate, record


class ConsoleHistoryTests(unittest.TestCase):
    setUp = fixtures.MVPTests.setUp
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def prepare(self):
        self.post('/login', {'username': 'Host'})
        self.post('/sessions', {'name': 'History'})
        with self.app.app_context():
            snapshot = {'slots': [dict(slot='Host', game='test_world', game_name='Test World', player_id=1)]}
            bid = db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at) VALUES (1,'succeeded',?,CURRENT_TIMESTAMP)", (db.dumps(snapshot),))
            db.execute('UPDATE sessions SET locked=1 WHERE id=1')
        return bid, f'/sessions/1/builds/{bid}/console/data'

    def test_search_finds_old_named_events_without_disclosing_private_answers(self):
        bid, url = self.prepare()
        self.post('/login', {'username': 'Friend'}, client=self.app.test_client())
        with self.app.app_context():
            record(config.DB_PATH, bid, None, 'chat', {'text': 'Ancient Älter Needle'})
            for i in range(150):
                record(config.DB_PATH, bid, None, 'chat', {'text': f'Recent {i}'})
            record(config.DB_PATH, bid, 2, 'chat', {'text': 'Private Needle'})
        self.assertFalse(any('Ancient' in row['text'] for row in self.client.get(url).json['events']))
        result = self.client.get(url, query_string={'q': 'älter needle'}).json
        self.assertEqual([row['text'] for row in result['events']], ['Ancient Älter Needle'])
        self.assertFalse(any('Private' in row['text'] for row in self.client.get(url, query_string={'q': 'Needle'}).json['events']))
        self.assertEqual(self.client.get(url, query_string={'q': 'x' * 101}).status_code, 400)

    def test_deathlinks_use_existing_journal_and_independent_pagination(self):
        bid, url = self.prepare()
        with self.app.app_context():
            for i in range(105):
                db.execute('INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,cause,observed_at) VALUES (?,?,?,?,?,?,?)',
                           (bid, str(i), 'Host', 'Host', 100 + i, '<img> fell' if i == 0 else 'fell', 200 + i))
        first = self.client.get(url, query_string={'kind': 'deathlinks'}).json
        self.assertEqual(first['events'], [])
        self.assertEqual(len(first['deathlinks']), 100)
        oldest = first['deathlinks'][0]['id']
        previous = self.client.get(url, query_string={'kind': 'deathlinks', 'death_before': oldest}).json
        self.assertEqual(len(previous['deathlinks']), 5)
        self.assertIn('<img>', previous['deathlinks'][0]['text'])
        self.assertEqual(len(self.client.get(url, query_string={'q': '<img>'}).json['deathlinks']), 1)
        self.assertEqual(self.client.get(url, query_string={'death_after': -1}).status_code, 400)
        with self.app.app_context():
            self.assertEqual(db.query('SELECT COUNT(*) AS n FROM console_events', one=True)['n'], 0)
            db.execute("UPDATE seed_builds SET snapshot=? WHERE id=?", (db.dumps({'race': True, 'slots': []}), bid))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(url, query_string={'death_after': -1}).status_code, 403)

    def test_live_filter_and_batch_counts_are_applied_before_pagination(self):
        bid, url = self.prepare()
        item = dict(type='item', item_id=42, sender='Host', recipient='Host',
                    sender_game='Test World', recipient_game='Test World')
        with self.app.app_context():
            record(config.DB_PATH, bid, None, 'items', dict(item, location_id=1), observed_at=10)
            record(config.DB_PATH, bid, None, 'chat', {'text': 'Earlier chat'})
            record(config.DB_PATH, bid, None, 'items', dict(item, location_id=2, source='received_items'))
            for i in range(120):
                record(config.DB_PATH, bid, None, 'items', dict(item, location_id=1000+i,
                    sender='Host' if i < 105 else 'Friend', source='received_items', sync_batch=124, sync_count=120))
            record(config.DB_PATH, bid, None, 'system', {'text': 'Goal reached', 'public_type': 'Goal'})
            db.execute('INSERT INTO deathlink_events(build_id,event_key,source,death_time,observed_at) VALUES (?,?,?,?,?)',
                       (bid, 'death', 'Host', 12, 12))
            db.execute('DROP INDEX console_sync_batch')
            migrate()
            migrate()

        page = self.client.get(url, query_string={'source': 'live'}).json
        self.assertEqual([row['kind'] for row in page['events']], ['items', 'chat', 'system'])
        self.assertEqual(page['events'][0]['at'], 10)
        self.assertEqual(len(page['deathlinks']), 1)
        self.assertEqual(self.client.get(url, query_string={'source': 'live', 'q': 'Check #2'}).json['events'], [])
        legacy, = self.client.get(url, query_string={'q': 'Check #2'}).json['events']
        self.assertEqual(legacy['source'], 'received_items')
        self.assertNotIn('sync_batch', legacy)
        self.assertEqual(self.client.get(url, query_string={'source': 'bogus'}).status_code, 400)

        newest = self.client.get(url, query_string={'kind': 'from_me'}).json['events']
        self.assertEqual(len(newest), 100)
        self.assertEqual({row['sync_count'] for row in newest}, {105})
        older = self.client.get(url, query_string={'kind': 'from_me', 'before': newest[0]['id']}).json['events']
        self.assertEqual(len(older), 7)
        self.assertEqual(newest[0]['sync_first'], older[2]['id'])
        matches = self.client.get(url, query_string={'q': 'Check #10'}).json['events']
        self.assertEqual(len(matches), 100)
        self.assertTrue(all('sync_batch' not in row for row in matches))
