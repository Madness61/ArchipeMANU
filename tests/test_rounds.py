"""Central round navigation and conservative personal patch attribution."""
import hashlib
import io
import json
import re
import zipfile
import unittest
from unittest.mock import patch

import test_mvp as fixtures
from hub import config, db, mvp, rounds


class RoundTests(unittest.TestCase):
    setUp = fixtures.MVPTests.setUp
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def seed(self):
        self.post('/login', {'username':'Host'})
        self.post('/sessions', {'name':'One central round'})
        with self.app.app_context():
            slots=[dict(slot='Host',player_id=1,game='test_world',game_name='Test World',game_version='1.0')]
            bid=db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at,seed_name,zip_name) VALUES (1,'succeeded',?,CURRENT_TIMESTAMP,'AP_TEST','AP_TEST.zip')",(json.dumps({'slots':slots}),))
            db.execute('UPDATE sessions SET locked=1 WHERE id=1')
        return bid, slots

    def test_presence_is_private_expires_and_counts_accounts_once(self):
        from hub.services import presence
        self.post('/login', {'username': 'Host'})
        self.post('/sessions', {'name': 'Friends'})
        other = self.app.test_client()
        self.post('/login', {'username': 'Friend'}, client=other)
        url = '/api/presence'
        self.assertEqual(self.client.post(url).status_code, 403)

        def pulse(client):
            return self.post(url, {'round': ['1', '999'], 'user_id': 2}, client=client).json['rounds']

        self.assertEqual(pulse(self.client), {'1': [1]})
        self.assertEqual(pulse(other), {})
        with self.app.app_context():
            db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (1,2)')
        self.assertEqual(pulse(other), {'1': [1, 2]})
        self.assertEqual(pulse(other), {'1': [1, 2]})
        with patch.object(presence, 'time') as clock:
            import time
            clock.monotonic.return_value = time.monotonic() + presence.TTL + 1
            self.assertEqual(pulse(self.client), {'1': [1]})
        with self.app.app_context():
            db.execute("UPDATE sessions SET completed_at='done' WHERE id=1")
        self.assertEqual(pulse(self.client), {})

    def test_presence_in_running_round_respects_frozen_team_and_archive(self):
        bid, _ = self.seed()
        observer = self.app.test_client()
        self.post('/login', {'username': 'Friend'}, client=observer)
        with self.app.app_context():
            db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (1,2)')
        url = '/api/presence'
        self.assertEqual(self.post(url, {'round': 1}).json['rounds'], {'1': [1]})
        self.assertEqual(self.post(url, {'round': 1}, client=observer).json['rounds'], {})
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET completed_at='done' WHERE id=?", (bid,))
        self.assertEqual(self.post(url, {'round': 1}).json['rounds'], {})

    def test_one_dashboard_card_two_main_links_and_four_round_areas(self):
        bid,slots=self.seed()
        page=self.client.get('/').get_data(as_text=True)
        self.assertEqual(page.count('data-round-id="1"'),1)
        nav=page.split('id="main-navigation"',1)[1].split('</nav>',1)[0]
        self.assertEqual(nav.count('<a '),2)
        self.assertEqual(nav.count('aria-current="page"'),1)
        for url in ('/rounds','/lobbies',f'/sessions/1',f'/sessions/1/builds/{bid}/play'):
            self.assertEqual(self.client.get(url).status_code,200,url)
        for url in ('/sessions/1',f'/sessions/1/builds/{bid}/play'):
            page=self.client.get(url).get_data(as_text=True)
            self.assertIn('id="round-center"',page)
            self.assertEqual(page.count('data-round-panel='),4)
            for area in ('data-round-panel="play"','data-round-panel="players"','data-round-panel="setup"','data-round-panel="manage"'):
                self.assertIn(area,page)
            self.assertNotIn('data-round-panel="more"',page)
            self.assertIn('Spieler &amp; Items', page)
            self.assertIn('id="slot-1">Host',page)

    def test_reopened_lobby_prioritizes_preparation_and_explicit_history_keeps_seed(self):
        bid,_=self.seed()
        self.post('/sessions/1/lock',{})
        page=self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('data-phase="preparation"',page)
        self.assertIn('id="game-selection"',page)
        self.assertIn('data-phase="setup"',self.client.get(f'/sessions/1?build={bid}').get_data(as_text=True))
        self.assertEqual(self.client.get('/sessions/1?build=999').status_code,404)

    def test_setup_default_and_frozen_directory_ignore_later_lobby_changes(self):
        from flask import g
        bid, _ = self.seed()
        with self.app.app_context():
            db.execute("INSERT INTO entries(session_id,user_id,game) VALUES (1,1,'missing_world')")
            db.execute("UPDATE users SET slot_name='Changed' WHERE id=1")
            g.user = db.query('SELECT * FROM users WHERE id=1', one=True)
            room = rounds.catalog()[0]
        self.assertEqual(room['game_names'], ['Test World'])
        self.assertEqual(room['participants'], [dict(name='Host', user_id=1, game='Test World', ready=False)])
        self.assertEqual(room['member_count'], 1)
        page = self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('data-default-view="setup"', page)
        directory = self.client.get('/rounds').get_data(as_text=True)
        self.assertNotIn('<h2>Generierung</h2>', directory)
        self.assertNotIn('<h2>Laufend</h2>', directory)

    def test_original_yaml_download_uses_selected_seed_and_slot(self):
        bid, slots = self.seed()
        self.post('/sessions/1/lock', {})
        friend = self.app.test_client()
        self.post('/login', {'username': 'Friend'}, client=friend)
        with self.app.app_context():
            uid = db.query("SELECT id FROM users WHERE username='Friend'", one=True)['id']
            db.execute("INSERT INTO lobby_members(session_id,user_id) VALUES (1,?)", (uid,))
            slots += [dict(slots[0], slot='Host2'), dict(slots[0], slot='Friend', player_id=uid)]
            files = {slot['slot'] + '.yaml':
                     f"name: {slot['slot']}\ngame: Test World\nTest World:\n  speed: 3\n".encode()
                     for slot in slots}
            snapshot = dict(slots=slots, yamls={name: hashlib.sha256(data).hexdigest()
                                               for name, data in files.items()})
            db.execute("UPDATE seed_builds SET snapshot=?,completed_at='past' WHERE id=?",
                       (db.dumps(snapshot), bid))
            db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at) VALUES (1,'succeeded',?,'today')",
                       (db.dumps(dict(slots=slots[:1])),))
            db.execute("UPDATE users SET slot_name='Different now' WHERE id=1")
        folder = config.SESSIONS / '_seeds' / str(bid) / 'players'
        folder.mkdir(parents=True)
        for name, data in files.items():
            (folder / name).write_bytes(data)
        base = f'/sessions/1/builds/{bid}'
        self.assertIn('Spieler-YAMLs', friend.get(f'/sessions/1?build={bid}').get_data(as_text=True))
        download = friend.get(base + '/yamls/1')
        self.assertEqual(download.data, files['Host2.yaml'])
        self.assertIn('Host2.yaml', download.headers['Content-Disposition'])
        self.assertIn('no-store', download.headers['Cache-Control'])
        self.assertEqual(friend.get(base + '/yamls/2').data, files['Friend.yaml'])
        with zipfile.ZipFile(io.BytesIO(friend.get(base + '/yamls.zip').data)) as archive:
            self.assertEqual({name: archive.read(name) for name in archive.namelist()}, files)

        (folder / 'Host2.yaml').write_bytes(files['Host2.yaml'] + b'# altered')
        (folder / 'Host.yaml').unlink()
        for suffix in ('/yamls/0', '/yamls/1', '/yamls.zip', '/yamls/3', '/yamls/../../hub.db'):
            self.assertEqual(friend.get(base + suffix).status_code, 404, suffix)
        self.assertIn('verifiziert', friend.get(base + '/yamls/1').get_data(as_text=True))
        outsider = self.app.test_client()
        self.post('/login', {'username': 'Outsider'}, client=outsider)
        self.assertEqual(outsider.get(base + '/yamls/2').status_code, 403)

        sensitive = files['Friend.yaml'] + b'  access_token: secret-value\n'
        (folder / 'Friend.yaml').write_bytes(sensitive)
        snapshot['yamls']['Friend.yaml'] = hashlib.sha256(sensitive).hexdigest()
        with self.app.app_context():
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(snapshot), bid))
        blocked = friend.get(base + '/yamls/2')
        self.assertEqual(blocked.status_code, 403)
        self.assertNotIn(b'secret-value', blocked.data)
        (folder / 'Friend.yaml').write_bytes(files['Friend.yaml'])
        snapshot['yamls']['Friend.yaml'] = hashlib.sha256(files['Friend.yaml']).hexdigest()
        with self.app.app_context():
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(dict(snapshot, race=True)), bid))
        self.assertEqual(friend.get(base + '/yamls/2').status_code, 403)
        self.assertEqual(outsider.get(base + '/yamls.zip').status_code, 403)

    def test_patch_identity_uses_manifest_or_exact_generator_name_never_substrings(self):
        bid,slots=self.seed()
        output=config.SESSIONS/'_seeds'/str(bid)/'output'
        output.mkdir(parents=True)
        def patch(name,player=17):
            data=io.BytesIO()
            with zipfile.ZipFile(data,'w') as z:
                z.writestr('archipelago.json',json.dumps(dict(game='Test World',player=player,player_name=name)))
            return data.getvalue()
        with zipfile.ZipFile(output/'AP_TEST.zip','w') as archive:
            archive.writestr('renamed.apssr',patch('Host'))
            archive.writestr('someone-Host.apssr',patch('Other'))
            archive.writestr('AP_TEST_P17_Host.apdelta',b'legacy patch')
            archive.writestr('AP_TEST_P1_Host.apdelta',b'wrong player id')
            archive.writestr('Host_Spoiler.txt',b'SECRET')
        with self.app.app_context():
            build=db.query('SELECT * FROM seed_builds WHERE id=?',(bid,),one=True)
            files=mvp.artifact_files(bid,build['zip_name'])
            result=rounds.personal_files(build,slots,files,dict(players=[dict(id=17,name='Host',game='Test World')]))
            self.assertEqual([a['name'] for a in result['Host']],['renamed.apssr','AP_TEST_P17_Host.apdelta'])

    def test_completed_round_has_no_prepare_or_host_connection_forms(self):
        bid,_=self.seed()
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET completed_at='done' WHERE id=?",(bid,))
        page=self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('data-phase="completed"',page)
        self.assertNotIn('id="select-game"',page)
        self.assertNotIn('id="round-host-connection"',page)
        self.assertNotIn('id="round-slot-connect"',page)
        self.assertIn('Gemeinsame Spieldateien',page)

    def test_successful_round_prioritizes_console_and_race_hides_it(self):
        bid, slots = self.seed()
        waiting = self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('id="ap-console"', waiting)
        self.assertIn('id="console-no-server" ', waiting)
        self.post(f'/sessions/1/builds/{bid}/hosting',{'host':'archipelago.gg','port':'49537'})
        page=self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('id="ap-console"',page)
        self.assertLess(page.index('id="ap-console"'),page.index('id="prepare-games"'))
        self.assertIn('id="console-command-menu"',page)
        self.assertIn('data-insert-command="/hint "',page)
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET snapshot=? WHERE id=?",(json.dumps(dict(slots=[],race=True)),bid))
        self.assertNotIn('id="ap-console"',self.client.get('/sessions/1').get_data(as_text=True))
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET snapshot=?,completed_at='done' WHERE id=?",(json.dumps(dict(slots=slots)),bid))
        archive = self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('id="ap-console"', archive)
        self.assertIn('data-archived="1"', archive)
        self.assertNotIn('id="console-command"', archive)

    def test_current_generation_failure_overrides_legacy_success_and_keeps_settings(self):
        bid, slots = self.seed()
        with self.app.app_context():
            failed = db.execute("""INSERT INTO seed_builds(session_id,status,snapshot,log,created_at,generation_reason)
                VALUES (1,'failed',?,?,'now','rom_missing_error')""",
                                (db.dumps(dict(slots=slots, spoiler=3, race=True)), 'FileNotFoundError: missing ROM'))
            db.execute("UPDATE sessions SET gen_status='done',gen_file='old.zip' WHERE id=1")
        page = self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('data-build-status="failed"', page)
        self.assertIn('Die Generierung ist fehlgeschlagen. Einstellungen bleiben erhalten.', page)
        self.assertIn('Eine kompatible Basis-ROM fehlt.', page)
        self.assertNotIn('FileNotFoundError', page)
        self.assertIn(f'/builds/{failed}/retry', page)
        self.assertIn(f'/builds/{failed}/edit', page)
        self.assertNotIn('id="generate-round"', page)
        self.assertNotIn('id="round-setup"', page)
        self.assertNotIn('old.zip', page)
        self.assertEqual(self.client.get(f'/sessions/1/builds/{failed}/download').status_code, 404)
        with self.app.app_context():
            self.assertEqual(db.query('SELECT status FROM seed_builds WHERE id=?', (bid,), one=True)['status'], 'succeeded')

    def test_generation_redirect_selects_exact_attempt_and_progress(self):
        self.seed()
        with patch.object(mvp, 'begin_build', return_value=(42, [])):
            response = self.post('/sessions/1/generate', {'spoiler':'3'})
        self.assertTrue(response.location.endswith('/sessions/1?build=42#gen'), response.location)

    def test_generation_error_does_not_guess_cause_from_general_log_output(self):
        bid, _ = self.seed()
        with self.app.app_context():
            row = dict(db.query('SELECT * FROM seed_builds WHERE id=?', (bid,), one=True))
            for log in ('ROM loaded successfully\nFillError: no valid placements',
                        'ROM loaded successfully\nRuntimeError: not enough memory',
                        'FileNotFoundError: required ROM missing'):
                failed = dict(row, status='failed', log=log, generation_reason='')
                self.assertIn('Ursache konnte nicht bestimmt werden', mvp.generation_status(failed)['reason'])
            self.assertIn('Itemverteilung', mvp.generation_status(dict(failed, generation_reason='fill_error'))['reason'])
            rom_failure = dict(failed, generation_reason='rom_incompatible_error:test_world')
            details = mvp.generation_status(rom_failure, diagnostics=True)
            self.assertIn('Validierung nicht bestanden', details['reason'])
            self.assertEqual(details['game'], dict(name='Test World', slug='test_world'))
            self.assertIsNone(mvp.generation_status(rom_failure, diagnostics=False)['game'])

    def test_participant_summary_validates_readiness_and_includes_unselected_members(self):
        self.seed()
        self.post('/login', {'username':'Friend'}, client=self.app.test_client())
        with self.app.app_context():
            db.execute('UPDATE sessions SET locked=0 WHERE id=1')
            db.execute("INSERT INTO entries(session_id,user_id,game,ready,ready_hash) VALUES (1,1,'test_world',1,'stale')")
            db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (1,2)')
            people = rounds.participants(1)
        self.assertEqual(people, [dict(name='Host', user_id=1, game='Test World', ready=False), dict(name='Friend', user_id=2, game=None, ready=False)])
        page = self.client.get('/rounds').get_data(as_text=True)
        self.assertIn('Host</strong>', page)
        self.assertIn('Friend</strong>', page)
        self.assertIn('Noch kein Spiel ausgewählt', page)

    def test_participant_readiness_is_only_rendered_during_preparation_without_changing_data(self):
        bid, _ = self.seed()
        self.post('/login', {'username':'Friend'}, client=self.app.test_client())
        from hub.services.selection import session_entries, slot_fingerprint
        with self.app.app_context():
            eid = db.execute("INSERT INTO entries(session_id,user_id,game,ready) VALUES (1,1,'test_world',1)")
            db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (1,2)')
            fingerprint = slot_fingerprint(session_entries(1)[0])
            db.execute('UPDATE entries SET ready_hash=? WHERE id=?', (fingerprint, eid))
            before = [dict(row) for row in db.query('SELECT * FROM entries ORDER BY id')]
        states = [(0, 'succeeded', None, True), (1, 'queued', None, True),
                  (1, 'running', None, True), (1, 'failed', None, True),
                  (1, 'succeeded', None, False), (1, 'succeeded', 'done', False)]
        for locked, status, completed, preparing in states:
            with self.subTest(locked=locked, status=status, completed=completed):
                with self.app.app_context():
                    db.execute('UPDATE sessions SET locked=? WHERE id=1', (locked,))
                    db.execute('UPDATE seed_builds SET status=?,completed_at=? WHERE id=?', (status, completed, bid))
                for url in ('/rounds', '/lobbies', '/'):
                    page = self.client.get(url).get_data(as_text=True)
                    people = re.search(r'<ul class="round-participants\b[^>]*>(.*?)</ul>', page, re.S).group(1)
                    self.assertIn('Host</strong>', people)
                    self.assertIn('Test World', people)
                    if preparing:
                        self.assertIn('Friend</strong>', people)
                        self.assertIn('Noch kein Spiel ausgewählt', people)
                        self.assertIn('>Bereit</span>', people)
                        self.assertIn('>Nicht bereit</span>', people)
                    else:
                        self.assertNotIn('Friend</strong>', people)
                        self.assertNotIn('Noch kein Spiel ausgewählt', people)
                        self.assertNotIn('class="chip ', people)
                        self.assertNotIn('bereit', people.lower())
                with self.app.app_context():
                    self.assertEqual(before, [dict(row) for row in db.query('SELECT * FROM entries ORDER BY id')])

    def test_host_defaults_custom_address_and_global_progress_location(self):
        bid, _ = self.seed()
        page = self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('name="host" value="archipelago.gg"', page)
        self.assertLess(page.index('id="round-team-title"'), page.index('id="round-play"'))
        self.assertLess(page.index('id="round-host-connection"'), page.index('id="round-manage"'))
        response = self.post(f'/sessions/1/builds/{bid}/hosting', {'host':'my-server.example','port':'1234'})
        self.assertTrue(response.location.endswith('#play'))
        page = self.client.get('/sessions/1').get_data(as_text=True)
        self.assertIn('name="host" value="my-server.example"', page)

    def test_saving_same_server_keeps_journal_identity_but_new_server_is_distinct(self):
        bid, _ = self.seed()
        url = f'/sessions/1/builds/{bid}/hosting'
        form = dict(host='custom.example', port='1234')
        self.post(url, form)
        with self.app.app_context():
            first = db.query('SELECT id FROM hosted_rooms', one=True)['id']
            db.execute("INSERT INTO progression_live(build_id,hosted_id,slot_name,user_id,payload,observed_at) VALUES (?,?,?,1,'{}',1)", (bid, first, 'Host'))
        self.post(url, dict(form, confirmed='1'))
        with self.app.app_context():
            rows = db.query('SELECT id,confirmed FROM hosted_rooms')
            self.assertEqual([(r['id'], r['confirmed']) for r in rows], [(first, 1)])
            self.assertEqual(db.query('SELECT hosted_id FROM progression_live', one=True)['hosted_id'], first)
        self.post(url, dict(form, port='4321'))
        with self.app.app_context():
            self.assertEqual(len(db.query('SELECT id FROM hosted_rooms')), 2)

    def test_room_link_can_automatically_resolve_port_without_inventing_one(self):
        bid, _ = self.seed()
        link = 'https://archipelago.gg/room/AAECAwQFBgcICQoLDA0ODw'
        from hub import live_routes, live_store
        with patch.object(live_routes, 'collector'):
            response = self.post(f'/sessions/1/builds/{bid}/hosting', {'host':'archipelago.gg','room_url':link})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertTrue(live_store.current(bid)['auto_host'])
            self.assertIsNone(db.query('SELECT * FROM hosted_rooms WHERE build_id=?', (bid,), one=True))
            for form in ({'host':'custom.example','room_url':link}, {'host':'archipelago.gg','room_url':link,'manual_port':'1'}):
                with self.assertRaises(ValueError):
                    mvp.parse_room_form(form)
