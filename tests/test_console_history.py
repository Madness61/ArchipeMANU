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

    def test_stream_scope_excludes_private_material_and_searches_only_public_projection(self):
        bid, url = self.prepare()
        with self.app.app_context():
            record(config.DB_PATH, bid, 1, 'chat', {'text': 'Private response'})
            record(config.DB_PATH, bid, None, 'chat', {'text': 'Public chat'})
            record(config.DB_PATH, bid, None, 'system', {'text': 'Protected hint', 'public_type': 'Hint'})
            record(config.DB_PATH, bid, None, 'items', dict(type='item', item_id=42, location_id=8, source='live',
                sender='Host', recipient='Host', sender_game='Test World', recipient_game='Test World'))
            db.execute("INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,cause,observed_at) VALUES (?,?,?,?,?,?,?)",
                       (bid, 'death', 'Host', 'Host', 1, 'Protected cause', 1))
            db.execute("INSERT INTO round_tasks(build_id,created_by,slot,kind,title,created_at,stream_safe) VALUES (?,1,'Host','free','Explicit share',1,1)", (bid,))
            db.execute("INSERT INTO round_tasks(build_id,created_by,slot,kind,title,created_at) VALUES (?,1,'Host','free','Private task',1)", (bid,))
        response = self.client.get(url + '?stream=1&notices=1&diagnosis=1&dashboard=1')
        self.assertEqual(response.status_code, 200)
        for secret in (b'Private response', b'Protected hint', b'Check #8', b'Protected cause', b'Private task'):
            self.assertNotIn(secret, response.data)
        for key in ('diagnosis', 'server', 'technical_events', 'notice_events', 'players'):
            self.assertNotIn(key, response.json)
        self.assertEqual([row['text'] for row in response.json['events']], ['Public chat', 'Host → Host · Item #42'])
        self.assertEqual(response.json['stream_tasks'][0]['title'], 'Explicit share')
        self.assertEqual(self.client.get(url + '?stream=1&chat=0&kind=chat').json['events'], [])
        self.assertEqual(self.client.get(url + '?stream=1&q=Check%20%238').json['events'], [])
        self.assertEqual(self.client.get(url + '?stream=1&kind=for_me').status_code, 400)
        page = self.client.get(url.removesuffix('/data') + '?popout=1&stream=1').data
        self.assertNotIn(b'id="console-command"', page)
        self.assertNotIn(b'id="console-notifications"', page)
        self.assertNotIn(b'id="console-player-connection"', page)

    def test_quiet_log_preserves_commands_for_filters_and_search(self):
        bid, url = self.prepare()
        for kind, payload in [('chat', dict(parts=[dict(text='Host'), dict(text=': !status')])),
                              ('system', dict(public_type='CommandResult', text='roster')),
                              ('chat', dict(text='Ask about !status'))]:
            record(config.DB_PATH, bid, None, kind, payload)
        def messages(**params):
            return [row['text'] for row in self.client.get(url, query_string=params).json['events']]
        self.assertEqual(messages(quiet=1), ['Ask about !status'])
        self.assertIn('roster', messages(quiet=1, kind='system'))
        self.assertIn('Host: !status', messages(quiet=1, q='!status'))
        self.assertIn('roster', messages())

    def test_visit_cursor_and_notifications_distinguish_new_sends_from_synchronized_items(self):
        bid, url = self.prepare()
        personal = url.removesuffix('/data') + '/personal'
        item = dict(type='item', item_id=42, location_id=8, flags=1, sender='Host', recipient='Host',
                    sender_game='Test World', recipient_game='Test World')
        first = self.client.get(personal).json
        with self.app.app_context():
            self.assertIsNone(db.query('SELECT * FROM round_visits', one=True))
        self.assertTrue(first['first'])
        self.assertEqual(self.post(personal, dict(action='seen', acknowledgement=first['acknowledgement'])).status_code, 200)
        self.assertEqual(self.post(personal, {'action': 'preferences', 'progression.site': '1'}).status_code, 200)
        cursor = self.client.get(url + '?notices=1').json['notice_cursor']
        with self.app.app_context():
            record(config.DB_PATH, bid, None, 'items', dict(item, source='live'))
            record(config.DB_PATH, bid, None, 'items', dict(item, location_id=9, source='received_items'))
            record(config.DB_PATH, bid, 1, 'system', dict(text='Private'))
        notice = self.client.get(url, query_string={'notices': '1', **{'notice_'+key: value for key, value in cursor.items()}}).json
        event, = notice['notice_events']
        self.assertEqual(event['kind'], 'progression')
        self.assertNotIn('Check', event['text'])
        delta = self.client.get(personal).json
        self.assertEqual(delta['counts'], {'progression': 1})
        self.assertEqual(delta['synchronized'], 1)
        self.assertEqual(self.client.get(personal).json['counts'], delta['counts'])
        self.assertEqual(self.post(personal, dict(action='seen', acknowledgement=delta['acknowledgement'])).status_code, 200)
        self.assertEqual(self.post(personal, dict(action='seen', acknowledgement=first['acknowledgement'])).status_code, 200)
        self.assertEqual(self.client.get(personal).json['counts'], {})

    def test_hint_filter_uses_structured_recipient_for_search_and_history(self):
        bid, url = self.prepare()
        personal = url.removesuffix('/data') + '/personal'
        with self.app.app_context():
            for recipient in ('Host', 'Friend', None):
                record(config.DB_PATH, bid, None, 'system', dict(
                    public_type='Hint', hint_recipient=recipient, text='Placement for ' + str(recipient)))
            record(config.DB_PATH, bid, None, 'chat', dict(text='A public chat about a placement'))
        def messages(**params):
            return [event['text'] for event in self.client.get(url, query_string=params).json['events']]
        self.assertEqual(messages(q='placement'), ['A public chat about a placement'])
        self.assertEqual(self.post(personal, dict(action='hints', mode='own')).status_code, 200)
        self.assertEqual(messages(q='placement'), ['Placement for Host', 'A public chat about a placement'])
        self.assertEqual(self.post(personal, dict(action='hints', mode='all')).status_code, 200)
        self.assertEqual(len(messages(q='placement', before=4)), 3)
        self.assertEqual(messages(stream='1'), ['A public chat about a placement'])
        self.assertEqual(self.post(personal, dict(action='hints', mode='none')).status_code, 200)
        self.assertEqual(messages(q='placement'), ['A public chat about a placement'])

    def test_large_visit_acknowledges_only_processed_rows_and_ignores_stale_window(self):
        bid, url = self.prepare()
        personal = url.removesuffix('/data') + '/personal'
        first = self.client.get(personal).json
        self.post(personal, dict(action='seen', acknowledgement=first['acknowledgement']))
        with self.app.app_context(), db.transaction() as conn:
            item = dict(type='item', item_id=42, flags=1, sender='Host', recipient='Host',
                        sender_game='Test World', recipient_game='Test World', source='live')
            for location in range(5003):
                record(config.DB_PATH, bid, None, 'items', dict(item, location_id=location), transaction=conn)
        batch = self.client.get(personal).json
        self.assertTrue(batch['more'])
        self.assertEqual(batch['counts'], {'progression': 5000})
        self.post(personal, dict(action='seen', acknowledgement=batch['acknowledgement']))
        rest = self.client.get(personal).json
        self.assertFalse(rest['more'])
        self.assertEqual(rest['counts'], {'progression': 3})
        self.post(personal, dict(action='seen', acknowledgement=batch['acknowledgement']))
        self.assertEqual(self.client.get(personal).json['counts'], rest['counts'])
        self.post(personal, dict(action='seen', acknowledgement=rest['acknowledgement']))
        self.assertEqual(self.client.get(personal).json['counts'], {})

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
        params = dict(pending_death=str(oldest), death_after=first['deathlink_cursor'])
        updated = self.client.get(url, query_string=params).json
        self.assertEqual(updated['supplied_causes'], {str(oldest): 'fell'})
        self.assertEqual(updated['deathlinks'], [])
        stream = self.client.get(url, query_string=dict(params, stream=1)).json
        self.assertNotIn('supplied_causes', stream)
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
