"""Recording consent, restart recovery and evidence from real localhost AP sockets."""
import json
import time
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_ap_console as fixtures
import test_live_dashboard as live_fixtures
from hub import ap_console, db, live_api, live_store, recording


class SharedRoomTests(unittest.TestCase):
    """Automatic reader and independently authorized writers, on real local sockets."""
    setUp,tearDown,post=fixtures.ConsoleTests.setUp,fixtures.ConsoleTests.tearDown,fixtures.ConsoleTests.post
    wait_for,state=fixtures.ConsoleTests.wait_for,fixtures.ConsoleTests.state

    def room(self, **kwargs):
        with self.app.app_context():
            build=db.query('SELECT * FROM seed_builds WHERE id=?',(self.bid,),one=True)
            endpoint=db.query('SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1',(self.bid,),one=True)
            return recording.ensure(build,endpoint,transport='ws',**kwargs)

    def test_automatic_room_has_one_reader_for_many_visitors_and_public_chat(self):
        reader=self.room()
        self.wait_for(lambda:reader.state=='connected' and reader.catalog_ready)
        with ThreadPoolExecutor(max_workers=8) as pool:
            readers=list(pool.map(lambda _:self.room(),range(16)))
        self.assertTrue(all(value is reader for value in readers))
        self.assertEqual(len([p for p in self.server.packets if p['cmd']=='Connect']),1)
        self.assertEqual(self.state()['recording']['reader_name'], 'ArchipeMANU-Hintergrundleser')
        packet=dict(cmd='PrintJSON',type='Chat',team=0,slot=2,message='Hello everyone',
                    data=[dict(type='player_id',text='2'),dict(text=': Hello everyone')])
        self.server.send(self.server.clients[0],[packet,dict(cmd='PrintJSON',type='Hint',data=[dict(text='PRIVATE')]),
                                                  dict(cmd='Print',text='PRIVATE PRINT')])
        self.wait_for(lambda:any('Hello everyone' in row['text'] for row in self.state()['events']))
        first=[row for row in self.state()['events'] if row['visibility']=='team']
        other=[row for row in self.state(self.friend)['events'] if row['visibility']=='team']
        common=lambda rows:[(row['id'],row['kind'],row['text'],row['at'],row.get('delivery')) for row in rows]
        self.assertEqual(common(first),common(other))
        self.assertFalse(any('PRIVATE' in row['text'] for row in first))
        with self.assertRaises(ValueError):reader.handle_command('!hint Key')
        self.assertEqual([p['text'] for p in self.server.packets if p['cmd'] == 'Say'], ['!status'])

    def test_reader_label_keeps_old_presence_recognizable_without_renaming_players(self):
        variants = [list(ap_console.READER_TAGS), [*ap_console.READER_TAGS,'DeathLink'],
                    list(reversed(recording.Recorder.connect_tags))]
        for tags in variants:
            with self.subTest(tags=tags):
                self.assertTrue(ap_console.reader_presence(dict(cmd='PrintJSON',type='Join',tags=tags)))
                text = f'Host (Team #1) has stopped tracking the game. Client(0.6.8), {tags!r}.'
                self.assertTrue(ap_console.reader_presence(dict(cmd='PrintJSON',type='Part',data=[dict(text=text)])))
        self.assertFalse(ap_console.reader_presence(dict(cmd='PrintJSON',type='Join',tags=['Tracker'])))
        reader = self.room()
        self.wait_for(lambda:reader.state=='connected' and reader.catalog_ready)
        self.assertEqual(reader.slot_name, 'Host')
        self.assertEqual([reader.players[i]['name'] for i in (1,2)], ['Host','Friend'])
        self.assertFalse(any(p['cmd'] == 'ConnectUpdate' or p['cmd'] == 'Say' and p['text'] != '!status'
                             for p in self.server.packets))

    def test_receipt_batches_preserve_live_evidence_and_keep_distinct_packet_boundaries(self):
        self.server.before_connected = [dict(cmd='PrintJSON', type='ItemSend', receiving=1, item=[501,1001,2,1])]
        reader = self.room()
        self.wait_for(lambda: reader.catalog_ready and reader.items_synced)
        original, = self.state(query='?kind=items')['events']
        self.assertEqual(original['source'], 'live')
        self.assertLessEqual(original['at'], reader.connected_at)
        self.assertIsNone(original['found_at'])
        self.assertEqual(original['receipt_index'], 0)
        self.assertNotIn('synchronized_at', original)

        first = [[502, location, 2, 0] for location in range(2001,2007)]
        second = [[502, location, 2, 0] for location in range(2007,2014)]
        self.server.send(self.server.clients[0], [
            dict(cmd='ReceivedItems', index=1, items=first),
            dict(cmd='ReceivedItems', index=7, items=second),
        ])
        self.wait_for(lambda: len(self.state(query='?kind=items')['events']) == 14)
        rows = self.state(query='?kind=for_me')['events']
        self.assertEqual(len(rows), 14)
        self.assertEqual(rows[0], original)
        self.assertEqual([row['receipt_index'] for row in rows], list(range(14)))
        self.assertEqual({row['source'] for row in rows[1:]}, {'received_items'})
        self.assertEqual({row['found_at'] for row in rows[1:]}, {None})
        self.assertEqual({row['synchronized_at'] for row in rows[1:]}, {rows[1]['at']})
        self.assertEqual({row['sync_batch'] for row in rows[1:7]}, {rows[6]['id']})
        self.assertEqual({row['sync_batch'] for row in rows[7:]}, {rows[-1]['id']})
        self.assertEqual([row['sync_count'] for row in rows[1:]], [6] * 6 + [7] * 7)
        friend_rows = self.state(self.friend, query='?kind=from_me')['events']
        self.assertEqual([row['id'] for row in friend_rows], [row['id'] for row in rows])
        self.assertEqual(self.state(query='?kind=others')['events'], [])
        match, = self.state(query='?q=Check+%232001')['events']
        self.assertEqual(match['id'], rows[1]['id'])

    def test_commands_automatically_use_own_slots_and_replies_stay_private(self):
        self.server.suppress_empty_receipts=True  # Real AP omits empty initial/Sync packets.
        reader=self.room();self.wait_for(lambda:reader.state=='connected')
        for client in (self.client,self.friend):
            self.assertEqual(self.post(self.url+'/personal', dict(action='hints', mode='all'), client=client).status_code, 200)
            self.assertEqual(self.post(self.url+'/command',dict(text='/hint Progression Key'),client=client).status_code,202)
        self.wait_for(lambda:len(self.server.commands)==2)
        self.assertCountEqual(self.server.commands,[('Host','!hint Progression Key'),('Friend','!hint Progression Key')])
        self.wait_for(lambda:any('Privater Hinweis für Host' in row['text'] for row in self.state()['events']))
        self.wait_for(lambda:any('Privater Hinweis für Friend' in row['text'] for row in self.state(self.friend)['events']))
        for client,name,other in ((self.client,'Host','Friend'),(self.friend,'Friend','Host')):
            rows=self.state(client)['events']
            reply=next(row for row in rows if f'Privater Hinweis für {name}' in row['text'])
            self.assertEqual(reply['actor']['slot'],name)
            self.assertFalse(any(f'Privater Hinweis für {other}' in row['text'] for row in rows))
        self.assertEqual(self.post(self.url+'/command',dict(text='Hello room')).status_code,202)
        self.wait_for(lambda:any('Hello room' in row['text'] for row in self.state(self.friend)['events']))
        for client in (self.client,self.friend):
            chat=[row for row in self.state(client)['events'] if row['kind']=='chat' and 'Hello room' in row['text']]
            self.assertEqual(len(chat),1)
            self.assertEqual(chat[0]['visibility'],'team')
        self.assertFalse(any(row['kind']=='sent' and 'Hello room' in row['text'] for row in self.state()['events']))
        self.assertEqual(len([p for p in self.server.packets if p['cmd']=='Connect']),3)
        self.assertTrue(recording.worker(self.bid) is reader)

    def test_hint_updates_are_shared_once_after_baseline_and_private_packets_stay_scoped(self):
        host_key, friend_key = '_read_hints_0_1', '_read_hints_0_2'
        historic = dict(receiving_player=1, finding_player=2, item=501, location=1001, **{'class':'Hint'})
        hint = dict(receiving_player=2, finding_player=1, item=502, location=1002, **{'class':'Hint'})
        self.server.hints[host_key] = [historic]
        reader = self.room()
        self.wait_for(lambda: reader.hint_seen is not None)
        self.assertEqual([p['keys'] for p in self.server.packets if p['cmd']=='SetNotify'], [[host_key, friend_key, '_read_client_status_0_1', '_read_client_status_0_2']])
        self.assertEqual(self.post(self.url+'/command', dict(text='Writer ready')).status_code, 202)
        self.wait_for(lambda: len(self.server.commands)==1)
        writer = self.server.clients[1]
        self.server.send(writer, [dict(cmd='PrintJSON', type='Hint', receiving=2, item=[502,1002,1,0],
                                       data=[dict(text='Private duplicate')]),
                                  dict(cmd='InvalidPacket', text='Personal protocol error')])
        self.wait_for(lambda: any(row['text']=='Personal protocol error' for row in self.state()['events']))
        self.assertFalse(any(row['text']=='Private duplicate' for row in self.state()['events']))
        self.assertEqual(self.post(self.url+'/personal', dict(action='hints', mode='all')).status_code, 200)
        self.assertTrue(any(row['text']=='Private duplicate' for row in self.state()['events']))
        self.assertEqual(self.post(self.url+'/personal', dict(action='hints', mode='none')).status_code, 200)
        self.server.send(self.server.clients[0], [
            dict(cmd='PrintJSON', type='Chat', team=0, slot=2, message='!hint Potion'),
            dict(cmd='SetReply', key='unrelated', value=[hint]),
            dict(cmd='SetReply', key=host_key, value=[historic, hint]),
            dict(cmd='SetReply', key=friend_key, value=[dict(hint, found=True)]),
            dict(cmd='PrintJSON', type='CommandResult', data=[dict(text='Private reader reply')]),
            dict(cmd='PrintJSON', type='Chat', team=0, slot=2, message='!"ADMIN" /option password test-secret'),
            dict(cmd='PrintJSON', type='AdminCommandResult', data=[dict(text='Admin test-secret')]),
            dict(cmd='PrintJSON', data=[dict(text='Team #1 has completed all of their games! Congratulations!')]),
        ])
        self.wait_for(lambda: any(row.get('packet_type')=='TeamGoal' for row in self.state()['events']))
        for client in (self.client, self.friend):
            self.assertFalse(any(row.get('packet_type') == 'Hint' for row in self.state(client)['events']))
            self.assertEqual(self.post(self.url+'/personal', dict(action='hints', mode='all'), client=client).status_code, 200)
            rows = self.state(client)['events']
            shared, = [row for row in rows if row.get('packet_type')=='Hint']
            self.assertEqual(shared['visibility'], 'team')
            self.assertEqual(shared['text'], "[Hint]: Friend's Potion is at Deep Cave - Boss in Host's World")
            self.assertLess(next(row['id'] for row in rows if row['text']=='Friend: !hint Potion'), shared['id'])
            self.assertNotIn('test-secret', str(rows))
            self.assertNotIn('Private reader reply', str(rows))
        self.assertFalse(any(row.get('packet_type')=='InvalidPacket' for row in self.state(self.friend)['events']))

    def test_reader_tag_and_same_slot_public_events_during_authentication(self):
        self.server.announce_joins = True
        self.server.before_connected = [
            dict(cmd='PrintJSON', type=kind, team=0, slot=1, data=[dict(text=text)], **extra)
            for kind, extra, text in (
                ('Join', {'tags': ['AP']}, 'Real player joined the same slot'),
                ('Join', {'tags': ['Tracker']}, 'Another tracker joined the same slot'),
                ('Part', {}, "Host (Team #1) has stopped tracking the game. Client(0.6.8), ['Tracker']."),
                ('Part', {}, "Host (Team #1) has left the game. Client(0.6.8), ['AP']."),
            )
        ]
        reader_part = "Host (Team #1) has stopped tracking the game. Client(0.6.8), ['ArchipeMANU-Reader', 'Tracker']."
        self.server.before_connected.append(dict(cmd='PrintJSON', type='Part', team=0, slot=1,
                                                  data=[dict(text=reader_part)]))
        reader = self.room()
        self.wait_for(lambda: reader.state == 'connected' and reader.catalog_ready)
        connect = next(packet for packet in self.server.packets if packet['cmd'] == 'Connect')
        self.assertCountEqual(connect['tags'], ['Tracker', 'ArchipeMANU-Reader', 'ArchipeMANU-Hintergrundleser', 'DeathLink'])
        for client in (self.client, self.friend):
            data = self.state(client)
            events = data['events']
            self.assertFalse(any('Itemaufzeichnung gestartet' in entry['text'] for entry in events))
            self.assertEqual(sum('Itemaufzeichnung gestartet' in entry['text'] for entry in data['technical_events']), 1)
            self.assertFalse(any(entry.get('connection_role') == 'reader' or
                                 entry['text'] in ('Host tracking has joined.', reader_part) for entry in events))
            for packet in self.server.before_connected[:-1]:
                event, = (entry for entry in events if entry['text'] == packet['data'][0]['text'])
                self.assertNotIn('connection_role', event)
                self.assertEqual(event['visibility'], 'team')

    def test_old_textonly_join_remains_readable_as_text_client(self):
        original = "Friend (Team #1) viewing Test World has joined. Client(0.6.8), ['TextOnly']."
        with self.app.app_context():
            endpoint = db.query('SELECT id FROM hosted_rooms', one=True)['id']
        ap_console.record(self.path/'hub.db', self.bid, None, 'system',
                          dict(parts=[dict(text=original)], public_type='Join', player_slot='Friend'), hosted_id=endpoint)
        event, = self.state()['events']
        self.assertEqual(event['connection_role'], 'text_client')
        self.assertEqual(event['server_text'], original)
        self.assertEqual(event['text'], 'Archipelago-Textclient verbunden.')

    def test_legacy_reader_moves_to_host_slot_and_retains_uuid_after_restart(self):
        with self.app.app_context():
            endpoint = db.query('SELECT id FROM hosted_rooms', one=True)['id']
            db.execute('''INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,transport,updated_at)
                          VALUES (?,?,1,'Friend','saved-reader','ws',0)''', (self.bid, endpoint))
        first = self.room()
        self.wait_for(lambda: first.catalog_ready)
        self.assertEqual((first.slot_name, first.uuid, first.automatic), ('Host', 'saved-reader', True))
        ap_console.stop_all()
        with self.app.app_context():
            db.execute('UPDATE console_recordings SET lease_until=0')
        recording.resume_due(automatic=True)
        reader = recording.worker(self.bid)
        self.wait_for(lambda: reader.catalog_ready)
        connections = [packet for packet in self.server.packets if packet['cmd'] == 'Connect']
        self.assertEqual(len(connections), 2)
        for packet in connections:
            self.assertEqual((packet['name'], packet['uuid']), ('Host', 'saved-reader'))
            self.assertCountEqual(packet['tags'], ['Tracker', 'ArchipeMANU-Reader', 'ArchipeMANU-Hintergrundleser', 'DeathLink'])

    def test_existing_automatic_reader_moves_to_host_slot_on_resume(self):
        with self.app.app_context():
            endpoint = db.query('SELECT id FROM hosted_rooms', one=True)['id']
            db.execute('''INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,transport,automatic,state,updated_at)
                          VALUES (?,?,1,'Friend','saved-reader','ws',1,'action_required',0)''', (self.bid, endpoint))
        recording.resume_due(automatic=True)
        reader = recording.worker(self.bid)
        self.assertIsNotNone(reader)
        self.wait_for(lambda: reader.catalog_ready)
        connect = next(packet for packet in self.server.packets if packet['cmd'] == 'Connect')
        self.assertEqual((connect['name'], connect['uuid']), ('Host', 'saved-reader'))
        self.assertEqual(reader.user_id, 1)
        self.assertIs(self.room(), reader)

    def test_active_reader_changes_slot_with_in_memory_password(self):
        self.server.password = 'Room-secret'
        with self.app.app_context():
            snapshot = db.loads(db.query('SELECT snapshot FROM seed_builds', one=True)['snapshot'])
            without_host = dict(snapshot, slots=[dict(s, player_id=2) for s in reversed(snapshot['slots'])])
            db.execute('UPDATE seed_builds SET snapshot=?', (db.dumps(without_host),))
        first = self.room(password=self.server.password)
        self.wait_for(lambda: first.catalog_ready)
        self.assertEqual(first.slot_name, 'Friend')
        with self.app.app_context():
            db.execute('UPDATE seed_builds SET snapshot=?', (db.dumps(snapshot),))
        reader = self.room()
        self.wait_for(lambda: reader.catalog_ready)
        self.assertFalse(first.thread.is_alive())
        self.assertEqual((reader.slot_name, reader.uuid), ('Host', first.uuid))
        self.assertIs(self.room(), reader)
        self.assertEqual([p['name'] for p in self.server.packets if p['cmd'] == 'Connect'], ['Friend', 'Host'])

    def test_saved_fallback_slot_is_retained_when_host_has_no_game(self):
        with self.app.app_context():
            snapshot = db.loads(db.query('SELECT snapshot FROM seed_builds', one=True)['snapshot'])
            snapshot['slots'][0]['player_id'] = 2
            db.execute('UPDATE seed_builds SET snapshot=?', (db.dumps(snapshot),))
            endpoint = db.query('SELECT id FROM hosted_rooms', one=True)['id']
            db.execute('''INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,transport,automatic,updated_at)
                          VALUES (?,?,1,'Friend','saved-reader','ws',1,0)''', (self.bid, endpoint))
        reader = self.room()
        self.wait_for(lambda: reader.catalog_ready)
        self.assertEqual((reader.slot_name, reader.uuid), ('Friend', 'saved-reader'))

    def test_invalid_saved_reader_slot_is_reselected_from_seed(self):
        with self.app.app_context():
            endpoint = db.query('SELECT id FROM hosted_rooms', one=True)['id']
            db.execute('''INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,transport,automatic,state,updated_at)
                          VALUES (?,?,1,'Missing slot','saved-reader','ws',1,'action_required',0)''', (self.bid, endpoint))
        reader = self.room()
        self.assertIsNotNone(reader)
        self.wait_for(lambda: reader.catalog_ready)
        self.assertEqual(reader.slot_name, 'Host')

    def test_reader_prefers_the_hosts_verified_slot_over_seed_order(self):
        with self.app.app_context():
            snapshot = db.loads(db.query('SELECT snapshot FROM seed_builds', one=True)['snapshot'])
            snapshot['slots'].reverse()
            db.execute('UPDATE seed_builds SET snapshot=?', (db.dumps(snapshot),))
        reader = self.room()
        self.wait_for(lambda: reader.state == 'connected')
        self.assertEqual(reader.slot_name, 'Host')

    def test_automatic_retries_keep_one_outage_warning_and_current_diagnostics(self):
        original = ap_console.connect_transport
        failed = False

        def connect(host, port, secure, **kwargs):
            if failed:
                raise ConnectionRefusedError()
            return original(host, port, secure, **kwargs)

        with patch.object(ap_console, 'connect_transport', side_effect=connect), \
                patch.object(ap_console, 'RETRY_BASE', .01), patch.object(ap_console, 'RETRY_MAX', .03), \
                patch.object(ap_console, 'GUARD_SECONDS', .1), patch.object(recording.Recorder, 'coverage_recovery_seconds', .2):
            reader = self.room()
            self.wait_for(lambda: reader.state == 'connected' and reader.catalog_ready)
            failed = True
            self.server.interrupt()
            self.wait_for(lambda: reader.retry_attempt >= 6)
            data = self.state()
            self.assertEqual(data['room_connection']['state'], 'temporarily_unavailable')
            self.assertIn('Der Server lehnt die Verbindung ab', data['room_connection']['error'])
            self.assertGreaterEqual(data['room_connection']['retry_attempt'], 6)
            self.assertIsNotNone(data['room_connection']['next_retry_at'])
            self.assertEqual(sum('Itemaufzeichnung unterbrochen' in row['text'] for row in data['technical_events']), 1)
            self.assertFalse(any('Weitere Versuche' in row['text'] or 'Automatische Wiederverbindung' in row['text']
                                 for row in data['events']))
            failed = False
            self.wait_for(lambda: reader.state == 'connected' and reader.catalog_ready)
            self.wait_for(lambda: self.state()['recording']['state'] == 'active')
            data = self.state()
            self.assertEqual(data['room_connection']['retry_attempt'], 0)
            self.assertEqual(sum('Itemaufzeichnung fortgesetzt' in row['text'] for row in data['technical_events']), 1)

    def test_short_lived_reconnects_keep_single_gap_until_stable(self):
        self.server.announce_joins = True
        with patch.object(ap_console, 'RETRY_BASE', .01), patch.object(ap_console, 'GUARD_SECONDS', .1), \
                patch.object(recording.Recorder, 'coverage_recovery_seconds', 2):
            reader = self.room()
            self.wait_for(lambda: reader.catalog_ready)
            for _ in range(3):
                previous = reader.connected_at
                self.server.interrupt()
                self.wait_for(lambda: reader.catalog_ready and reader.connected_at > previous)
            self.wait_for(lambda: self.state()['recording']['state'] == 'active')
            data = self.state()
            events = data['events']
            for notice in ('Itemaufzeichnung gestartet', 'Itemaufzeichnung unterbrochen', 'Itemaufzeichnung fortgesetzt'):
                self.assertFalse(any(notice in entry['text'] for entry in events))
                self.assertEqual(sum(notice in entry['text'] for entry in data['technical_events']), 1)
            self.assertFalse(any(entry.get('connection_role') == 'reader' or 'tracking has joined' in entry['text']
                                 for entry in events))

    def test_automatic_commands_reject_foreign_slots_and_spectator_writes(self):
        reader=self.room();self.wait_for(lambda:reader.state=='connected')
        self.assertEqual(self.post(self.url+'/command',dict(text='/hint Key',slot='Friend')).status_code,403)
        self.assertEqual(self.client.post(self.url+'/command',data=dict(text='/hint Key')).status_code,403)
        spectator=self.app.test_client();self.post('/login',dict(username='Spectator'),client=spectator)
        with self.app.app_context():
            uid=db.query("SELECT id FROM users WHERE username='Spectator'",one=True)['id']
            db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (?,?)',(self.sid,uid))
        self.assertEqual(spectator.get(self.url+'/data').status_code,200)
        self.assertEqual(self.post(self.url+'/command',dict(text='/hint Key',slot='Host'),client=spectator).status_code,403)
        self.assertEqual(self.post(self.url+'/recording/start',dict(automatic='1'),client=spectator).status_code,403)
        self.assertFalse(self.server.commands)

    def test_writer_does_not_supply_shared_events_or_recording_coverage(self):
        reader = self.room()
        self.wait_for(lambda: reader.catalog_ready)
        version = self.state()['catalog_version']
        self.assertEqual(self.post(self.url + '/command', {'text': '/hint Key'}).status_code, 202)
        self.wait_for(lambda: self.server.commands == [('Host', '!hint Key')])
        self.assertEqual(self.state()['catalog_version'], version)
        self.assertEqual(self.post(self.url + '/recording/stop', {}).status_code, 200)
        self.wait_for(lambda: not reader.thread.is_alive())
        self.assertEqual(self.state()['state'], 'connected')
        self.assertEqual(self.state()['recording']['state'], 'interrupted')
        writer, = self.server.clients
        self.server.send(writer, [
            dict(cmd='PrintJSON', type='Chat', data=[dict(text='No shared reader')]),
            dict(cmd='PrintJSON', type='ItemSend', receiving=2, item=[502, 1002, 1, 0]),
        ])
        self.assertEqual(self.post(self.url + '/command', {'text': '/hint Potion'}).status_code, 202)
        self.wait_for(lambda: len(self.server.commands) == 2)
        rows = self.state()['events']
        self.assertFalse(any('No shared reader' in row['text'] or
                             row.get('delivery', {}).get('item_id') == 502 for row in rows))

    def test_host_can_supply_password_while_previous_reader_is_still_opening(self):
        self.server.password = 'Room secret'
        opening = threading.Event()
        release = threading.Event()
        connect = ap_console.connect_transport

        def delayed(*args, **kwargs):
            if not opening.is_set():
                opening.set()
                if not release.wait(10):
                    raise TimeoutError
            return connect(*args, **kwargs)

        with patch.object(ap_console, 'connect_transport', side_effect=delayed):
            old = self.room()
            self.assertTrue(opening.wait(5))
            # The previous reader is in its handshake and needs longer than the
            # two seconds used to stop an ordinary TextOnly client.
            close = old.close
            timer = threading.Timer(2.3, release.set)

            def stop_old():
                close()
                if timer.ident is None:
                    timer.start()

            try:
                with patch.object(old, 'close', side_effect=stop_old):
                    response = self.post(self.url + '/recording/start',
                                         dict(automatic='1', password=self.server.password, transport='ws'))
                self.assertEqual(response.status_code, 202, response.get_json())
                reader = recording.worker(self.bid)
                self.wait_for(lambda: reader.state == 'connected')
                self.assertFalse(old.thread.is_alive())
                self.assertEqual(len([packet for packet in self.server.packets if packet['cmd'] == 'Connect']), 1)
            finally:
                release.set()
                if timer.ident is not None:
                    timer.join(5)

    def test_password_is_supplied_once_by_host_and_reused_for_writers(self):
        self.server.password='One room secret'
        first=self.room();self.wait_for(lambda:first.state=='action_required')
        response=self.post(self.url+'/recording/start',dict(automatic='1',password=self.server.password,transport='ws'))
        self.assertEqual(response.status_code,202)
        reader=recording.worker(self.bid);self.wait_for(lambda:reader.state=='connected')
        self.assertEqual(self.post(self.url+'/command',dict(text='/hint Key'),client=self.friend).status_code,202)
        self.wait_for(lambda:('Friend','!hint Key') in self.server.commands)
        with self.app.app_context():
            stored=json.dumps(dict(db.query('SELECT * FROM console_recordings',one=True)))
            stored+=' '.join(row['payload'] for row in db.query('SELECT payload FROM console_events'))
        self.assertNotIn(self.server.password,stored)
        ap_console.stop_all()
        with self.app.app_context():
            db.execute('UPDATE console_recordings SET lease_until=0')
        recording.resume_due(automatic=True)
        self.assertEqual(self.state()['recording']['console_state'],'action_required')
        self.assertEqual(self.post(self.url+'/command',dict(text='/hint Key'),client=self.friend).status_code,409)

    def test_host_without_game_can_manage_reader_but_cannot_impersonate_player(self):
        self.server.names=('Friend',);self.server.history={1:[]};self.server.emit_live=False
        with self.app.app_context():
            snapshot=db.loads(db.query('SELECT snapshot FROM seed_builds',one=True)['snapshot'])
            snapshot['slots']=snapshot['slots'][1:]
            db.execute('UPDATE seed_builds SET snapshot=?',(db.dumps(snapshot),))
        reader=self.room();self.wait_for(lambda:reader.state=='connected')
        self.assertEqual(reader.slot_name,'Friend')
        self.assertEqual(self.post(self.url+'/recording/start',dict(automatic='1',transport='ws')).status_code,202)
        self.assertEqual(self.post(self.url+'/command',dict(text='/hint Key')).status_code,403)

    def test_restart_retains_uuid_history_and_cross_process_lease(self):
        reader=self.room();self.wait_for(lambda:reader.state=='connected' and reader.items_synced)
        self.wait_for(lambda:bool(self.state(query='?kind=items')['events']))
        original=self.state(query='?kind=items')['events'][0]['id']
        ap_console.stop_all()
        with self.app.app_context():
            db.execute("UPDATE console_recordings SET lease_owner='other-worker',lease_until=?",(time.time()+60,))
        before=len(self.server.packets);recording.resume_due(automatic=True)
        self.assertEqual(len(self.server.packets),before)
        self.assertIsNone(recording.worker(self.bid))
        with self.app.app_context():db.execute('UPDATE console_recordings SET lease_until=0')
        recording.resume_due(automatic=True)
        restored=recording.worker(self.bid);self.wait_for(lambda:restored.state=='connected')
        self.assertEqual(restored.uuid,reader.uuid)
        self.assertEqual(self.state(query='?kind=items')['events'][0]['id'],original)
        self.assertFalse(self.server.commands)

    def test_wrong_seed_and_race_never_authorize_commands(self):
        self.server.seed='OTHER_SEED'
        reader=self.room();self.wait_for(lambda:reader.state=='action_required')
        self.assertFalse(any(p['cmd']=='Connect' for p in self.server.packets))
        with self.app.app_context():
            snapshot=db.loads(db.query('SELECT snapshot FROM seed_builds',one=True)['snapshot']);snapshot['race']=True
            db.execute('UPDATE seed_builds SET snapshot=?',(db.dumps(snapshot),))
        self.assertIsNone(self.room())
        self.assertEqual(self.post(self.url+'/command',dict(text='/hint Key')).status_code,403)
        self.assertFalse(self.server.commands)

    def test_explicit_pause_of_automatic_reader_is_respected(self):
        reader=self.room();self.wait_for(lambda:reader.state=='connected')
        self.assertEqual(self.post(self.url+'/recording/stop',{}).status_code,200)
        self.wait_for(lambda:not reader.thread.is_alive())
        with self.app.app_context():
            db.execute("UPDATE console_recordings SET slot='Friend'")
        recording.resume_due(automatic=True)
        self.assertFalse(self.state()['recording']['enabled'])
        self.assertEqual(len([packet for packet in self.server.packets if packet['cmd']=='Connect']),1)

    def test_room_change_never_passes_previous_password_to_new_endpoint(self):
        from browser_tests.fake_ap import FakeAP
        self.server.password='Only for original room'
        reader=self.room(password=self.server.password);self.wait_for(lambda:reader.state=='connected')
        with FakeAP() as other:
            with self.app.app_context():
                db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'127.0.0.1',?,1,'later')",
                           (self.bid,other.port))
            self.assertEqual(self.post(self.url+'/command',dict(text='/hint Key')).status_code,202)
            self.wait_for(lambda:bool(other.commands))
            hello=next(packet for packet in other.packets if packet['cmd']=='Connect')
            self.assertIsNone(hello['password'])
            self.assertEqual(other.commands,[('Host','!hint Key')])

    def test_additive_migration_keeps_legacy_recording_policy_and_journal(self):
        with self.app.app_context():
            build=db.query('SELECT * FROM seed_builds',one=True);endpoint=db.query('SELECT * FROM hosted_rooms',one=True)
            current=recording.enable(build,endpoint,1,'Host',transport='ws')
        self.wait_for(lambda:current.state=='connected');ap_console.stop_all()
        with self.app.app_context():
            db.execute('ALTER TABLE console_recordings DROP COLUMN automatic')
            before=dict(db.query('SELECT * FROM console_recordings',one=True))
            events=db.query('SELECT COUNT(*) AS n FROM console_events',one=True)['n']
            recording.migrate();recording.migrate()
            after=dict(db.query('SELECT * FROM console_recordings',one=True))
            self.assertEqual(after.pop('automatic'),0)
            self.assertEqual(before,after)
            self.assertEqual(db.query('SELECT COUNT(*) AS n FROM console_events',one=True)['n'],events)


class RecordingTests(unittest.TestCase):
    setUp,tearDown,post=fixtures.ConsoleTests.setUp,fixtures.ConsoleTests.tearDown,fixtures.ConsoleTests.post
    wait_for,state,connect=fixtures.ConsoleTests.wait_for,fixtures.ConsoleTests.state,fixtures.ConsoleTests.connect

    def enable(self, **fields):
        response=self.post(self.url+'/recording/start',dict(slot='Host',transport='ws',consent='1',**fields))
        self.assertEqual(response.status_code,202,response.data)
        current=recording.worker(self.bid)
        self.wait_for(lambda:current.state in ('connected','action_required','reconnecting'))
        return current

    def test_host_consent_uses_own_slot_and_survives_logout_without_browser(self):
        self.assertFalse(self.server.packets)
        self.assertEqual(self.client.post(self.url+'/recording/start').status_code,403)
        self.assertEqual(self.post(self.url+'/recording/start',dict(slot='Host')).status_code,400)
        self.assertEqual(self.post(self.url+'/recording/start',dict(slot='Friend',consent='1')).status_code,403)
        self.assertEqual(self.post(self.url+'/recording/start',dict(slot='Friend',consent='1'),client=self.friend).status_code,403)
        current=self.enable()
        self.assertEqual(current.slot_name,'Host')
        hello = next(p for p in self.server.packets if p['cmd']=='Connect')
        self.assertFalse(hello['slot_data'])
        self.assertCountEqual(hello['tags'], ['Tracker', 'ArchipeMANU-Reader', 'ArchipeMANU-Hintergrundleser', 'DeathLink'])
        self.post('/logout',{})
        self.assertTrue(current.valid())
        self.server.interrupt()
        self.wait_for(lambda:len([p for p in self.server.packets if p['cmd']=='Connect'])>=2)
        self.wait_for(lambda:current.state=='connected')
        self.assertFalse(any(p['cmd'] in ('Say','LocationChecks','StatusUpdate','LocationScouts','Get','Set') for p in self.server.packets))

    def test_new_event_does_not_delete_history_past_old_ten_thousand_boundary(self):
        with self.app.app_context():
            endpoint=db.query('SELECT id FROM hosted_rooms WHERE build_id=?',(self.bid,),one=True)['id']
        with db.transaction() as conn:
            conn.executemany("INSERT INTO console_events(build_id,kind,payload,observed_at,hosted_id) VALUES (?,'items',?,1,?)",
                             [(self.bid,json.dumps(dict(text=f'event {i}')),endpoint) for i in range(10020)])
        ap_console.record(self.path/'hub.db',self.bid,None,'items',dict(text='new event'),hosted_id=endpoint)
        with self.app.app_context():
            self.assertEqual(db.query('SELECT COUNT(*) AS n FROM console_events',one=True)['n'],10021)
        self.assertEqual(len(self.state()['events']),100)
        self.assertEqual(self.state()['journal_limit'],None)

    def test_duplicate_start_and_multiple_readers_keep_single_event(self):
        current=self.enable()
        self.assertIs(self.enable(),current)
        self.connect();self.connect(client=self.friend)
        self.server.broadcast_item();self.server.broadcast_item()
        self.wait_for(lambda:len(self.server.clients)==3)
        self.assertEqual(len(self.state(query='?kind=items')['events']),1)
        self.assertEqual(len([p for p in self.server.packets if p['cmd']=='Connect']),3)
        self.assertEqual(self.state()['recording']['state'],'active')

    def test_legacy_delivery_and_changed_flags_do_not_duplicate_the_same_check(self):
        with self.app.app_context():
            endpoint=db.query('SELECT id FROM hosted_rooms',one=True)['id']
        ap_console.record(self.path/'hub.db',self.bid,None,'items',dict(type='item',sender='Friend',
            sender_game='Test World',recipient='Host',recipient_game='Test World',item_id=501,location_id=1001),
            key='historical-flags-based-key',hosted_id=endpoint)
        current=self.enable()
        self.wait_for(lambda:current.items_synced)
        current.packet(dict(cmd='PrintJSON',type='ItemSend',receiving=1,item=dict(item=501,location=1001,player=2,flags=0)))
        self.assertEqual(len(self.state(query='?kind=items')['events']),1)

    def test_extended_outage_marks_gap_and_eventually_resumes_without_replaying(self):
        original=ap_console.connect_transport
        outage=[False]
        failures=[]
        def connect(host,port,secure,**kwargs):
            if outage[0]:
                failures.append(time.time())
                raise ConnectionRefusedError()
            return original(host,port,secure,**kwargs)
        with patch.object(ap_console,'connect_transport',side_effect=connect),patch.object(ap_console,'RETRY_BASE',.01),patch.object(ap_console,'RETRY_MAX',.03):
            current=self.enable()
            self.wait_for(lambda:current.items_synced)
            outage[0]=True
            self.server.interrupt()
            self.wait_for(lambda:len(failures)>=6)
            self.assertEqual(current.state,'temporarily_unavailable')
            self.assertEqual(self.state()['recording']['state'],'interrupted')
            outage[0]=False
            self.wait_for(lambda:current.state=='connected' and current.items_synced)
            self.assertEqual(len(self.state(query='?kind=items')['events']),1)
            self.assertTrue(any('Itemaufzeichnung unterbrochen' in e['text'] for e in self.state()['technical_events']))
            self.assertFalse(any(p['cmd']=='Say' for p in self.server.packets))

    def test_recorder_drops_chat_hints_and_private_server_messages(self):
        current=self.enable()
        self.wait_for(lambda:bool(self.server.clients))
        self.server.send(self.server.clients[0],[dict(cmd='PrintJSON',type='Hint',data=[dict(text='PRIVATE HINT')]),
                                                dict(cmd='PrintJSON',type='Chat',data=[dict(text='PRIVATE CHAT')]),
                                                dict(cmd='Print',text='PRIVATE PRINT')])
        with self.assertRaises(ValueError):
            current.handle_command('hello')
        time.sleep(.2)
        with self.app.app_context():
            stored=' '.join(r['payload'] for r in db.query('SELECT payload FROM console_events'))
        self.assertNotIn('PRIVATE',stored)
        self.assertFalse(any(p['cmd']=='Say' for p in self.server.packets))
        self.assertTrue(current.valid())

    def test_resume_after_hub_restart_keeps_history_and_uses_existing_consent_only(self):
        first=self.enable()
        self.wait_for(lambda:first.items_synced)
        self.wait_for(lambda:len(self.state(query='?kind=items')['events'])==1)
        original=self.state(query='?kind=items')['events'][0]['id']
        ap_console.stop_all()
        self.assertIsNone(first.password)
        self.server.history[1].append([502,1002,2,0])  # Evidence available on the next sync, no live event.
        self.server.emit_live=False
        with patch.object(ap_console,'PROCESS_ID','new-isolated-hub-process'):
            with self.app.app_context():
                db.execute('UPDATE console_recordings SET lease_until=0 WHERE build_id=?',(self.bid,))
            recording.resume_due()
            current=recording.worker(self.bid)
            self.wait_for(lambda:current.state=='connected' and current.items_synced)
            self.assertEqual(current.uuid,first.uuid)
            # ReceivedItems and DataPackage are independent protocol packets.
            # A synchronized inventory can still display an honest ID fallback
            # until the catalogue is received, especially on slow CI runners.
            self.wait_for(lambda:any(e.get('delivery',{}).get('item')=='Potion'
                                     for e in self.state(query='?kind=items')['events']))
            events=self.state(query='?kind=items')['events']
            self.assertEqual([e['id'] for e in events[:1]],[original])
            self.assertEqual(len(events),2)
            restored=events[1]
            self.assertEqual((restored['source'],restored['receipt_index']),('received_items',1))
            self.assertEqual(restored['delivery']['item'],'Potion')
            self.assertGreaterEqual(restored['at'],first.connected_at)
            self.assertTrue(any('Lücke' in e['text'] for e in self.state()['technical_events']))
            ap_console.stop_all()

    def test_password_is_memory_only_and_restart_requires_explicit_reentry(self):
        self.server.password='secret room password'
        first=self.enable(password=self.server.password)
        self.wait_for(lambda:first.items_synced)
        ap_console.stop_all()
        with self.app.app_context():
            row=dict(db.query('SELECT * FROM console_recordings',one=True))
            serialized=json.dumps(row)+' '.join(r['payload'] for r in db.query('SELECT payload FROM console_events'))
        self.assertNotIn(self.server.password,serialized)
        count=len(self.server.packets)
        recording.resume_due()
        self.assertEqual(len(self.server.packets),count)
        data=self.state()['recording']
        self.assertEqual(data['console_state'],'action_required')
        self.assertIn('Raumpasswort',data['error'])
        self.assertIsNone(first.password)
        self.assertEqual(self.enable(password=self.server.password).state,'connected')

    def test_recording_lease_does_not_create_parallel_workers(self):
        self.enable()
        ap_console.stop_all()
        with self.app.app_context():
            db.execute("UPDATE console_recordings SET lease_owner='another-process',lease_until=?",(time.time()+60,))
        count=len(self.server.packets)
        recording.resume_due()
        self.assertEqual(len(self.server.packets),count)
        self.assertIsNone(recording.worker(self.bid))

    def test_persisted_connection_is_not_live_proof_after_hub_restart(self):
        self.enable()
        ap_console.stop_all()
        before_boot=time.time()-1
        with self.app.app_context():
            db.execute("UPDATE console_streams SET state='connected',heartbeat=?",(before_boot,))
            db.execute("UPDATE console_recordings SET state='connected'")
        with patch.object(ap_console,'PROCESS_STARTED',time.time()):
            status=self.state()['recording']
        self.assertEqual(status['state'],'interrupted')
        self.assertEqual(status['console_state'],'reconnecting')

    def test_switching_active_recording_actor_requires_explicit_stop(self):
        current=self.enable()
        with self.app.app_context():
            db.execute('UPDATE users SET is_admin=1 WHERE id=2')
        response=self.post(self.url+'/recording/start',dict(slot='Friend',transport='ws',consent='1'),client=self.friend)
        self.assertEqual(response.status_code,409)
        self.assertEqual(recording.worker(self.bid),current)

    def test_explicit_stop_never_resumes_and_releases_password(self):
        current=self.enable()
        self.assertEqual(self.post(self.url+'/recording/stop',{},client=self.friend).status_code,403)
        self.assertEqual(self.post(self.url+'/recording/stop',{}).status_code,200)
        self.wait_for(lambda:not current.thread.is_alive())
        recording.resume_due()
        self.assertFalse(self.state()['recording']['enabled'])
        self.assertIsNone(current.password)
        self.assertEqual(self.state()['recording']['state'],'interrupted')

    def test_room_change_or_completed_seed_never_reuses_recording_consent(self):
        with patch.object(ap_console,'GUARD_SECONDS',.05):
            current=self.enable()
            with self.app.app_context():
                db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'127.0.0.1',12345,1,'later')",(self.bid,))
            self.wait_for(lambda:not current.thread.is_alive())
            recording.resume_due()
            with self.app.app_context():
                self.assertEqual(db.query('SELECT state FROM console_recordings',one=True)['state'],'action_required')
            self.assertEqual(len([p for p in self.server.packets if p['cmd']=='Connect']),1)
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET completed_at='done' WHERE id=?",(self.bid,))
        self.assertEqual(self.post(self.url+'/recording/start',dict(slot='Host',consent='1')).status_code,409)

    def test_race_or_missing_host_slot_cannot_enable_recording(self):
        with self.app.app_context():
            metadata=db.loads(db.query('SELECT snapshot FROM seed_builds WHERE id=?',(self.bid,),one=True)['snapshot'])
            metadata['slots']=metadata['slots'][1:]
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?',(db.dumps(metadata),self.bid))
        self.assertEqual(self.post(self.url+'/recording/start',dict(slot='Friend',consent='1')).status_code,403)
        with self.app.app_context():
            metadata['race']=True
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?',(db.dumps(metadata),self.bid))
        self.assertEqual(self.post(self.url+'/recording/start',dict(slot='Host',consent='1')).status_code,403)
        self.assertFalse(self.server.packets)

    def test_api_failure_and_console_state_remain_independent(self):
        self.connect()
        live_id=live_store.attach(self.bid,live_fixtures.ROOM_URL,1,auto_host=False)
        payloads=live_fixtures.responses()
        now=time.time()
        with patch.object(live_api,'fetch',side_effect=lambda endpoint,identifier:payloads[endpoint]):
            self.assertTrue(live_store.refresh(live_id,now))
        with patch.object(live_api,'fetch',side_effect=live_api.APIError('API unavailable','rate_limited',300)):
            self.assertFalse(live_store.refresh(live_id,now+61))
        data=self.state()
        self.assertEqual(data['state'],'connected')
        self.assertEqual(data['recording']['state'],'active')
        self.assertEqual(data['webhost']['state'],'rate_limited')
        self.assertTrue(data['webhost']['stale'])
        self.assertIsNotNone(data['webhost']['last_success'])
        self.assertGreaterEqual(data['webhost']['next_update'],now+361)

    def test_working_api_never_claims_live_socket_is_connected(self):
        live_id=live_store.attach(self.bid,live_fixtures.ROOM_URL,1,auto_host=False)
        payloads=live_fixtures.responses()
        with patch.object(live_api,'fetch',side_effect=lambda endpoint,identifier:payloads[endpoint]):
            live_store.refresh(live_id)
        with patch.object(ap_console,'connect_transport',side_effect=ConnectionRefusedError()):
            self.connect()
            data=self.state()
            self.assertEqual(data['state'],'reconnecting')
            self.assertEqual(data['webhost']['state'],'ready')
            self.assertFalse(data['webhost']['stale'])
            self.assertEqual(data['recording']['state'],'not_started')

    def test_history_sync_deduplicates_and_ignores_synthetic_or_out_of_order_items(self):
        self.server.emit_live=False
        current=self.enable()
        self.wait_for(lambda:current.items_synced)
        self.wait_for(lambda:len(self.state(query='?kind=items')['events'])==1)
        before=self.state(query='?kind=items')['events'][0]
        self.server.send(self.server.clients[0],[dict(cmd='ReceivedItems',index=8,items=[[502,1002,2,0]])])
        self.wait_for(lambda:any(p['cmd']=='Sync' for p in self.server.packets))
        self.server.send(self.server.clients[0],[dict(cmd='ReceivedItems',index=0,items=[[501,1001,2,1],[502,-2,0,0]])])
        self.wait_for(lambda:len(current.received)==2)
        events=self.state(query='?kind=items')['events']
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]['id'],before['id'])

    def test_localized_hub_commands_do_not_translate_native_server_text_or_item_names(self):
        self.connect()
        self.post('/preferences',dict(language='en',theme='dark'))
        self.post(self.url+'/command',dict(text='/help'))
        self.assertTrue(any('Show all supported commands' in e['text'] for e in self.state()['events']))
        self.post(self.url+'/command',dict(text='/received'))
        self.wait_for(lambda:any('matches' in e['text'] and 'Progression Key' in e['text'] for e in self.state()['events']))
        self.post(self.url+'/command',dict(text='Speichern {v1}'))
        self.wait_for(lambda:any(e['kind']=='sent' and e['text']=='Sent to Archipelago: Speichern {v1}' for e in self.state()['events']))
        self.wait_for(lambda:any(e['kind']=='chat' and 'Host: Speichern {v1}'==e['text'] for e in self.state()['events']))
        self.assertEqual(self.post(self.url+'/recording/start',dict(slot='Friend',consent='1')).json['error'],
                         'Recording requires the host to have their own slot in this active round.')
