"""Seed-wide finder, consent/identity guards, observations and bounded job cache."""
from concurrent.futures import Future
import hashlib
import json
import subprocess
import time
from unittest.mock import patch
import unittest

import test_mvp as fixtures
from hub import ap_bridge, config, db, progression


class FinderTests(unittest.TestCase):
    setUpBase,tearDown,post=fixtures.MVPTests.setUp,fixtures.MVPTests.tearDown,fixtures.MVPTests.post

    def setUp(self):
        self.setUpBase()
        self.post('/login',{'username':'Host'})
        self.friend=self.app.test_client(); self.post('/login',{'username':'Friend'},client=self.friend)
        self.outsider=self.app.test_client(); self.post('/login',{'username':'Other'},client=self.outsider)
        self.players=[dict(id=1,name='Host',game='Game A'),dict(id=2,name='Friend',game='Game B')]
        self.rows=[dict(finder=f,recipient=r,location_id=n,item_id=i,category=c,item=item,location=loc)
                   for f,r,n,i,c,item,loc in [(1,2,10,50,'progression','Key','Tower'),
                       (2,1,20,51,'progression','Sword','Cave'),(2,1,21,51,'progression','Sword','Garden'),
                       (1,1,11,52,'useful','Potion','Village'),(2,2,22,53,'trap','Boo','Basement'),
                       (2,2,23,54,'filler','Coin','Roof')]]
        from hub.stats import aggregate_placements
        summary=aggregate_placements(self.players,[(r['finder'],r['recipient'],r['category']) for r in self.rows])
        with self.app.app_context():
            self.sid=db.execute("INSERT INTO sessions(name,created_by,locked) VALUES ('Finder',1,1)")
            db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (?,2)',(self.sid,))
            snap=dict(slots=[dict(slot='Host',game_name='Game A',game='a',player_id=1),
                             dict(slot='Friend',game_name='Game B',game='b',player_id=2)],race=False)
            self.bid=db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at,stats_json) VALUES (?,'succeeded',?,'today',?)",(self.sid,db.dumps(snap),db.dumps(summary)))
            self.hid=db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'127.0.0.1',1234,1,'today')",(self.bid,))
        self.output=config.SESSIONS/'_seeds'/str(self.bid)/'output';self.output.mkdir(parents=True)
        self.output.joinpath('item_placements.json').write_text(db.dumps(dict(source=summary['source'],placements=self.rows)),encoding='utf-8')
        self.url=f'/sessions/{self.sid}/builds/{self.bid}/progression'

    def grant(self,client=None):
        self.assertEqual(self.post(self.url+'/consent',{'reveal':'1'},client=client).status_code,200)

    def test_bookmarks_preserve_privacy_and_follow_current_server_checks(self):
        url = self.url + '/cooperation'
        self.assertEqual(self.client.get(url + '?view=checks').status_code, 403)
        self.grant()
        self.grant(self.friend)
        self.assertEqual(self.outsider.get(url).status_code, 403)
        self.assertEqual(self.friend.get(url + '?view=checks&slot=Host').status_code, 403)
        self.assertEqual(self.client.post(url, data={'action': 'bookmark', 'location': 10}).status_code, 403)
        self.assertEqual(self.post(url, {'action': 'bookmark', 'location': 20}).status_code, 404)
        self.assertTrue(self.post(url, {'action': 'bookmark', 'location': 10}).json['marked'])
        self.assertTrue(self.post(url, {'action': 'bookmark', 'location': 10}).json['marked'])
        self.assertTrue(self.post(url, dict(action='edit_check', location=10, mark='tried', note='Private route')).json['marked'])
        self.assertEqual(self.friend.get(url + '?view=checks').json['checks'], [])
        self.assertNotIn(b'Private route', self.friend.get(url).data)
        status_url = url + '?view=checks'
        memo, = self.client.get(status_url).json['checks']
        self.assertEqual((memo['status'], memo['mark'], memo['note']), ('unknown', 'tried', 'Private route'))
        with self.app.app_context():
            live = dict(checked=[10], missing=[11], received=[])
            db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)', (self.bid, 'Host', self.hid, 1, db.dumps(live), time.time()))
        self.assertEqual(self.client.get(status_url).json['checks'][0]['status'], 'checked')
        with self.app.app_context():
            live['synchronized'] = False
            db.execute('UPDATE progression_live SET payload=?,observed_at=? WHERE build_id=?',
                       (db.dumps(live), time.time() - 600, self.bid))
        stale, = self.client.get(status_url).json['checks']
        self.assertEqual((stale['status'], stale['stale'], stale['reachable']), ('checked', True, None))
        with self.app.app_context():
            live.update(checked=[], missing=[10, 11], synchronized=True)
            db.execute('UPDATE progression_live SET payload=?,observed_at=? WHERE build_id=?', (db.dumps(live), time.time(), self.bid))
        self.assertEqual(self.client.get(status_url).json['checks'][0]['status'], 'open')
        self.assertFalse(self.post(url, {'action': 'forget', 'location': 10}).json['marked'])
        self.assertEqual(self.client.get(status_url).json['checks'], [])

    def test_bookmark_uses_seed_area_even_for_checked_or_unobserved_locations(self):
        from progression_model import digest

        self.grant()
        url = self.url + '/cooperation'
        self.post(url, {'action': 'bookmark', 'location': 10})
        model = dict(players=self.players, locations=[
            dict(player=1, id=10, name='Tower', region='Castle exterior', item=None),
            dict(player=2, id=10, name='Tower', region='Another world', item=None),
        ])
        evidence = dict(version=1, source='archipelago_generated_logic', seed=123, model=model,
                        model_hash=digest(model), yamls={})
        self.output.joinpath('progression_seed.json').write_text(db.dumps(evidence), encoding='utf-8')
        with self.app.app_context():
            db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                       (self.bid, 'Host', self.hid, 1, db.dumps(dict(checked=[10], missing=[], received=[])), time.time()-600))
        check, = self.client.get(url + '?view=checks').json['checks']
        self.assertEqual((check['status'], check['region'], check['reachable']), ('checked', 'Castle exterior', None))
        evidence['model_hash'] = 'corrupt'
        self.output.joinpath('progression_seed.json').write_text(db.dumps(evidence), encoding='utf-8')
        self.assertIsNone(self.client.get(url + '?view=checks').json['checks'][0]['region'])

    def test_group_progression_reuses_slot_jobs_and_only_shares_verified_gains(self):
        from progression_model import digest

        url = self.url + '/group'
        tasks = self.url + '/cooperation'
        self.assertEqual(self.client.get(url).status_code, 403)
        self.grant()
        self.grant(self.friend)
        self.assertEqual(self.outsider.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, data={}).status_code, 403)
        model = dict(players=self.players, locations=[
            dict(player=row['finder'], id=row['location_id'], item=dict(player=row['recipient'], id=row['item_id']))
            for row in self.rows
        ])
        evidence = dict(version=1, source='archipelago_generated_logic', seed=123, model=model,
                        model_hash=digest(model), yamls={})
        self.output.joinpath('progression_seed.json').write_text(db.dumps(evidence), encoding='utf-8')
        with self.app.app_context():
            snap = db.loads(db.query('SELECT snapshot FROM seed_builds WHERE id=?', (self.bid,), one=True)['snapshot'])
            snap['yamls'] = {}
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(snap), self.bid))
            for uid, name, missing in [(1, 'Host', [10, 11]), (2, 'Friend', [20, 21, 22, 23])]:
                db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                           (self.bid, name, self.hid, uid,
                            db.dumps(dict(slot=uid, checked=[], missing=missing, received=[])), time.time()))

        def finish(work):
            future = Future()
            work()
            future.set_result(None)
            return future

        def analyze(payload):
            uid = payload['live']['slot']
            targets = [dict(id=loc, name=str(loc)) for loc in payload['live']['missing']]
            singles = [dict(items=[dict(name='Sword', count=1, locations=[
                dict(finder=2, location_id=20), dict(finder=2, location_id=21),
            ])], new_checks=[11], new_regions=['Caves'])] if uid == 1 else []
            return dict(state='ready', targets=targets, reachable=targets[:1], singles=singles,
                        singles_complete=uid == 1, private_details='omitted')

        with (patch.object(progression._pool, 'submit', side_effect=finish) as submit,
              patch.object(progression, 'run_worker', side_effect=analyze),
              patch.object(ap_bridge, 'ap_ready', return_value=True),
              patch.object(ap_bridge, 'trusted_custom_execution', return_value=True)):
            self.assertEqual(self.client.get(url).json['counts'], dict(reachable=0, unreachable=0, unknown=3))
            submit.assert_not_called()
            self.assertEqual(self.post(url, {}).status_code, 200)
            self.assertEqual(submit.call_count, 2)
            response = self.friend.get(url)
            self.assertNotIn(b'private_details', response.data)
            sword, key = response.json['rows']
            self.assertEqual((sword['finder_slot'], sword['recipient_slot'], sword['gain']),
                             ('Friend', 'Host', dict(checks=1, regions=1)))
            self.assertEqual((key['item'], key['gain']), ('Key', None))
            unavailable, = self.client.get(url + '?reachability=unreachable').json['rows']
            self.assertEqual(unavailable['location_id'], 21)
            request = dict(action='create_group_task', kind='item', slot='Host', item=51, finder=2, location=20)
            self.assertEqual(self.post(tasks, request | {'location': 21}, client=self.friend).status_code, 409)
            self.assertEqual(self.post(tasks, request | {'item': 50}, client=self.friend).status_code, 409)
            for _ in range(2):
                self.assertEqual(self.post(tasks, request, client=self.friend).status_code, 200)
            task, = self.client.get(tasks).json['tasks']
            self.assertEqual((task['slot'], task['title']), ('Host', 'Sword'))
            self.assertNotIn('world', task)
            self.assertNotIn('location', task)
            self.assertEqual(self.client.get(self.url + '/analysis?slot=Host&overview=1').json['state'], 'ready')
            self.post(url, {}, client=self.friend)
            self.assertEqual(submit.call_count, 2)
            with self.app.app_context():
                db.execute("UPDATE progression_live SET observed_at=? WHERE slot_name='Friend'", (time.time()-301,))
            unknown = self.client.get(url + '?reachability=unknown').json
            self.assertEqual([row['reachability'] for row in unknown['rows']], ['unknown', 'unknown'])
            self.assertEqual(self.post(tasks, request, client=self.friend).status_code, 409)
            self.post(self.url + '/consent', {'reveal': '0'}, client=self.friend)
            self.assertEqual(self.friend.get(url).status_code, 403)

    def test_shared_task_exact_copy_receipt_and_voluntary_assignment(self):
        from hub.services.console_journal import record

        url = self.url + '/cooperation'
        self.grant()
        self.grant(self.friend)
        specific = dict(action='create_task', kind='item', slot='Host', item=51, finder=2, location=20)
        self.assertEqual(self.post(url, specific).status_code, 200)
        self.assertEqual(self.post(url, specific, client=self.friend).status_code, 400)
        task, = self.friend.get(url).json['tasks']
        self.assertEqual((task['title'], task['found'], task['received']), ('Sword', 0, 0))
        self.assertNotIn('world', task)
        self.assertNotIn('location', task)
        with self.app.app_context():
            payload = dict(type='item', sender='Friend', recipient='Host', sender_game='Game B', recipient_game='Game A', item_id=51)
            record(config.DB_PATH, self.bid, None, 'items', dict(payload, location_id=21, source='received_items'), hosted_id=self.hid)
        self.assertEqual(self.friend.get(url).json['tasks'][0]['received'], 0)
        with self.app.app_context():
            record(config.DB_PATH, self.bid, None, 'items', dict(payload, location_id=20, source='live'), hosted_id=self.hid)
        evidence = self.friend.get(url).json['tasks'][0]
        self.assertEqual((evidence['found'], evidence['sent'], evidence['received'], evidence['fulfilled']), (1, 1, 0, False))
        with self.app.app_context():
            record(config.DB_PATH, self.bid, None, 'items', dict(payload, location_id=20, source='received_items'), hosted_id=self.hid)
        self.assertEqual(self.friend.get(url).json['tasks'][0]['received'], 1)
        key = {'task': task['id']}
        self.assertEqual(self.post(url, key | {'action': 'take'}, client=self.friend).status_code, 200)
        self.assertEqual(self.post(url, key | {'action': 'take'}).status_code, 400)
        self.assertEqual(self.post(url, key | {'action': 'withdraw'}, client=self.friend).status_code, 400)
        self.assertEqual(self.post(url, key | {'action': 'comment', 'note': 'I can help'}, client=self.friend).status_code, 200)
        self.assertEqual(self.client.get(url + f'?view=comments&task={task["id"]}').json['comments'][0]['note'], 'I can help')
        self.assertEqual(self.post(url, key | {'action': 'status', 'status': 'done'}, client=self.friend).status_code, 200)
        self.assertEqual(self.client.get(url).json['open_count'], 0)
        self.post(self.url + '/consent', {'reveal': '0'})
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_bookmarks_report_new_reachability_only_across_verified_snapshots_in_one_run(self):
        from hub.services.console_journal import record

        url = self.url + '/cooperation'
        self.grant()
        self.assertEqual(self.post(url, {'action': 'bookmark', 'location': 10}).status_code, 200)
        now = time.time()
        targets = [{'id': 10, 'region': 'Tower'}]
        previous = dict(state='ready', targets=targets, reachable=[], bookmark_scope=db.dumps([self.hid, None]))
        current = dict(previous, reachable=targets, signature='current')
        with self.app.app_context():
            db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                       (self.bid, 'Host', self.hid, 1, db.dumps(dict(checked=[], missing=[10, 11], received=[])), now))
            for signature, result, at in [('previous', previous, now-20), ('current', current, now+1)]:
                db.execute('''INSERT INTO progression_jobs(build_id,user_id,slot_name,signature,state,result,created_at)
                           VALUES (?,1,'Host',?,'ready',?,?)''', (self.bid, signature, db.dumps(result), at))
        with patch.object(progression, 'job', return_value=current):
            self.assertEqual(self.client.get(url+'?view=checks').json['newly_reachable'], 1)
            with self.app.app_context():
                record(config.DB_PATH, self.bid, None, 'system', dict(public_type='ObservationReset', player_slot='Host'),
                       hosted_id=self.hid, observed_at=now-10)
            self.assertEqual(self.client.get(url+'?view=checks').json['newly_reachable'], 0)
        with patch.object(progression, 'job', return_value=dict(state='unsupported', inventory_stale=True)):
            self.assertIsNone(self.client.get(url+'?view=checks').json['checks'][0]['reachable'])

    def test_other_worlds_question_reuses_items_and_requires_explicit_consent(self):
        url = self.url + '/items?recipient=Host&focus=others'
        self.assertEqual(self.client.get(url).status_code, 403)
        with patch.object(progression._pool, 'submit') as submit:
            self.grant()
            result = self.client.get(url).json
            self.assertEqual([row['name'] for row in result['rows']], ['Sword'])
            self.assertEqual(result['rows'][0]['total'], 2)
            self.assertEqual({copy['finder'] for copy in result['rows'][0]['copies']}, {'Friend'})
            self.assertEqual(self.friend.get(url).status_code, 403)
            submit.assert_not_called()

    def test_global_search_and_explicit_location_filter_do_not_mix(self):
        with patch.object(progression._pool,'submit') as submit:
            page=self.client.get(self.url)
            self.assertEqual(page.status_code,200)
            self.assertNotIn(b'Garden',page.data)
            self.assertEqual(self.client.get(self.url+'/items').status_code,403)
            self.grant()
            for text,count in [('Sword',2),('Game B',3),('Garden',0),('Friend',3),('not present',0)]:
                data=self.client.get(self.url+'/items',query_string={'q':text}).json
                self.assertEqual(data['total'],count,text)
            self.assertEqual(self.client.get(self.url+'/items?owner=mine').json['total'],3)
            for category,count in [('progression',3),('useful',1),('filler',1),('trap',1)]:
                self.assertEqual(self.client.get(self.url+'/items?category='+category).json['total'],count)
            self.assertEqual(self.friend.get(self.url+'/items').status_code,403)
            submit.assert_not_called()

    def test_compact_search_pagination_is_bounded_and_spoiler_gated(self):
        self.assertEqual(self.client.get(self.url+'/items?limit=2').status_code,403)
        self.grant()
        first=self.client.get(self.url+'/items?limit=2').json
        second=self.client.get(self.url+'/items?limit=2&page=2').json
        self.assertEqual((first['total'],first['pages'],len(first['rows'])),(6,3,2))
        self.assertFalse({row['id'] for row in first['rows']} & {row['id'] for row in second['rows']})
        for value in ('-1','0','51','abc'):
            self.assertEqual(self.client.get(self.url+'/items?limit='+value).status_code,400)

    def test_journal_receipt_confirms_only_the_matching_found_copy(self):
        from hub.services.console_journal import record
        with self.app.app_context():
            item = dict(type='item',sender='Friend',recipient='Host',sender_game='Game B',
                        recipient_game='Game A',item_id=51,source='live')
            record(config.DB_PATH,self.bid,None,'items',
                   dict(item,location_id=20,receipt_observed_at=120),hosted_id=self.hid,observed_at=110)
            record(config.DB_PATH,self.bid,None,'items',
                   dict(item,location_id=21),hosted_id=self.hid,observed_at=111)
        self.grant()
        copies = self.client.get(self.url+'/items?q=Sword').json['rows']
        self.assertEqual([(copy['check_status'], copy['receipt_status'], copy['receipt_at']) for copy in copies],
                         [('checked', 'received', 120), ('checked', 'unknown', None)])
        self.assertEqual([copy['state'] for copy in copies], ['received', 'found'])
        params = dict(q='Sword', category='progression', finder_player='Friend', recipient_player='Host',
                      status='checked', limit=1)
        for receipt, location in [('received', 'Cave'), ('unknown', 'Garden')]:
            data = self.client.get(self.url+'/items', query_string=dict(params, receipt=receipt)).json
            self.assertEqual((data['total'], data['pages'], data['rows'][0]['location']), (1, 1, location))
        data = self.client.get(self.url+'/items', query_string=dict(params, receipt='not_received')).json
        self.assertEqual(data['rows'], [])
        self.assertEqual(self.client.get(self.url+'/items?finder_player=Missing').status_code, 400)
        self.assertEqual(self.client.get(self.url+'/items?q=Cave').json['total'], 0)
        self.assertEqual(self.client.get(self.url+'/items?location=Cave').json['rows'][0]['location'], 'Cave')
        self.assertEqual(self.client.get(self.url+'/items?receipt=checked').status_code, 400)

    def test_player_world_filters_combine_with_receipt_views(self):
        from hub.services.console_journal import record

        with self.app.app_context():
            record(config.DB_PATH, self.bid, None, 'items', dict(
                type='item', sender='Friend', recipient='Host', sender_game='Game B', recipient_game='Game A',
                item_id=51, location_id=20, source='received_items'), hosted_id=self.hid, observed_at=120)
        other = self.url+'/items?recipient=Host&world=other'
        outgoing = self.url+'/items?recipient=Friend&world=outgoing'
        for url in (other, outgoing):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.grant()
        for url in (other, outgoing):
            received = self.client.get(url+'&focus=received').json
            self.assertEqual(received['counts'], dict(open=0, received=1, unknown=1))
            self.assertEqual([copy['location'] for copy in received['rows'][0]['copies']], ['Cave'])
            self.assertEqual(self.client.get(url+'&focus=open').json['rows'], [])
            unknown = self.client.get(url+'&focus=unknown').json
            self.assertEqual([copy['location'] for copy in unknown['rows'][0]['copies']], ['Garden'])
            self.assertEqual(self.client.get(url+'&focus=unknown&q=Missing').json['counts']['unknown'], 0)

    def test_player_sheet_groups_exact_copies_and_preserves_spoiler_permissions(self):
        with self.app.app_context():
            inventory = dict(checked=[10], missing=[11], received=[dict(item=51, location=20, player=2, flags=1)])
            db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                       (self.bid, 'Host', self.hid, 1, db.dumps(inventory), time.time()))
        url = self.url + '/items?recipient=Host'
        grouped = self.friend.get(url).json['rows']
        self.assertEqual(grouped, [dict(name='Sword', total=2, received=1, not_received=1, unknown=0,found=0,recipient='Host')])
        self.assertEqual(self.friend.get(url + '&q=Cave').json['total'], 0)
        self.assertEqual(self.friend.get(url + '&receipt=not_received').json['rows'], grouped)
        self.assertEqual(self.friend.get(url + '&receipt=unknown').json['rows'], [])
        self.assertEqual(self.outsider.get(url).status_code, 403)
        self.assertEqual(self.client.get(self.url + '/items?recipient=Unknown').status_code, 400)
        self.grant(self.friend)
        copies = self.friend.get(url).json['rows'][0]['copies']
        self.assertEqual([(copy['finder'], copy['location'], copy['status']) for copy in copies],
                         [('Friend', 'Cave', 'received'), ('Friend', 'Garden', 'not_received')])
        self.assertNotIn('copies', self.client.get(url).json['rows'][0])
        self.assertEqual(self.friend.get(self.url + '/analysis?slot=Host').status_code, 403)
        with self.app.app_context():
            snapshot = db.loads(db.query('SELECT snapshot FROM seed_builds WHERE id=?', (self.bid,), one=True)['snapshot'])
            snapshot['race'] = True
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(snapshot), self.bid))
        self.assertEqual(self.friend.get(url).status_code, 403)

    def test_help_and_found_views_are_spoiler_gated_and_never_start_analysis(self):
        from hub.services.console_journal import record
        with self.app.app_context():
            record(config.DB_PATH, self.bid,None,'items',
                dict(type='item',sender='Friend',recipient='Host',sender_game='Game B',recipient_game='Game A',
                     item_id=51,location_id=20,source='live'),hosted_id=self.hid)
        url = self.url+'/items?recipient=Friend&focus=help'
        with patch.object(progression._pool,'submit') as submit:
            hidden=self.client.get(url).json
            self.assertEqual(hidden['rows'],[])
            self.assertNotIn('help',hidden['counts'])
            self.grant()
            help_rows=self.client.get(url).json['rows']
            self.assertEqual(help_rows[0]['recipient'],'Host')
            self.assertEqual(help_rows[0]['found'],1)
            found=self.client.get(self.url+'/items?recipient=Host&focus=found').json
            self.assertEqual(found['rows'][0]['name'],'Sword')
            self.assertTrue(all(copy['check_status']=='checked' for copy in found['rows'][0]['copies']))
            submit.assert_not_called()

    def test_useful_items_require_owned_slot_and_spoiler_consent(self):
        url = self.url + '/items?recipient=Host'
        useful = url + '&focus=useful'
        self.grant(self.friend)
        with patch.object(progression, 'job', return_value=dict(state='ready', singles=[
                dict(items=[dict(name='Sword', count=1)], new_checks=[10], new_regions=['Town'])
        ])) as job:
            self.assertEqual(self.client.get(useful).status_code, 403)
            self.assertEqual(self.friend.get(useful).status_code, 403)
            self.grant()
            self.assertEqual(self.client.get(url + '&focus=open').status_code, 200)
            job.assert_not_called()
            data = self.client.get(useful).json
            self.assertEqual(data['analysis_state'], 'ready')
            self.assertEqual(data['rows'][0]['effect'], dict(checks=1, regions=1))
            job.assert_called_once()
            self.assertEqual(job.call_args.args[1]['slot'], 'Host')
            self.assertEqual(job.call_args.args[2:], (1,))

    def test_observed_checks_and_exact_receipts_are_distinct_and_copies_stay_separate(self):
        now=time.time()
        with self.app.app_context():
            for name,pid,payload in [('Host',1,dict(slot=1,team=0,received=[dict(item=51,location=20,player=2,flags=1)],checked=[10],missing=[11])),
                                     ('Friend',2,dict(slot=2,team=0,received=[],checked=[20,21],missing=[22,23]))]:
                db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',(self.bid,name,self.hid,pid,db.dumps(payload),now))
        self.grant()
        data=self.client.get(self.url+'/items?q=Sword').json['rows']
        self.assertEqual([r['check_status'] for r in data],['checked','checked'])
        self.assertEqual([r['receipt_status'] for r in data],['received','not_received'])
        self.assertTrue(all(r['check_at']==now for r in data))
        self.assertEqual(self.client.get(self.url+'/items?status=checked').json['total'],3)
        self.assertEqual(self.client.get(self.url+'/items?status=unchecked').json['total'],3)
        with self.app.app_context():
            db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'127.0.0.1',3456,1,'later')",(self.bid,))
        self.assertEqual(self.client.get(self.url+'/items?status=unknown').json['total'],6)

    def test_player_item_focus_separates_found_unconfirmed_received_and_unknown(self):
        with self.app.app_context():
            db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                       (self.bid, 'Friend', self.hid, 2, db.dumps(dict(checked=[20], missing=[], received=[])), time.time()))
        url = self.url + '/items?recipient=Host&focus='
        hidden = self.client.get(url + 'open').json
        self.assertEqual(hidden['counts'], dict(open=0, received=0, unknown=2))
        self.assertEqual(hidden['rows'], [])
        unknown = self.client.get(url + 'unknown').json['rows'][0]
        self.assertEqual(unknown['states'], {'found': 1, 'unknown': 1})
        self.assertNotIn('copies', unknown)
        self.grant()
        found = self.client.get(url + 'found').json['rows'][0]['copies'][0]
        self.assertEqual((found['finder'], found['check_status'], found['status']), ('Friend', 'checked', 'unknown'))
        with self.app.app_context():
            db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                       (self.bid, 'Host', self.hid, 1,
                        db.dumps(dict(checked=[], missing=[], received=[dict(item=51, location=20, player=2)])), time.time()))
        self.assertEqual(self.client.get(url + 'received').json['rows'][0]['copies'][0]['check_status'], 'checked')
        self.assertEqual(self.client.get(url + 'open').json['rows'][0]['states'], {'unreceived': 1})
        self.assertEqual(self.client.get(url + 'invalid').status_code, 400)

    def test_overview_reads_only_cached_general_analysis_for_owned_slot_with_consent(self):
        url = self.url + '/analysis?overview=1&slot=Host'
        self.assertEqual(self.client.get(url).status_code, 403)
        self.grant(self.friend)
        self.assertEqual(self.friend.get(url).status_code, 403)
        self.grant()
        with patch.object(progression, 'job', return_value=dict(
                state='ready', observed_at=time.time(), reachable=[dict(id=11, name='Village', region='Town')],
                singles_complete=True)) as job:
            result = self.client.get(url).json
            self.assertEqual(result['next_check'], 'Village')
            self.assertEqual(result['reachable_count'], 1)
            self.assertNotIn('static', result)
            self.assertEqual(job.call_args.args[3:], (False, None, 'items'))
            self.assertEqual(self.post(url, {'slot': 'Host'}).status_code, 400)
            job.assert_called_once()

        with patch.object(progression, 'job', return_value=dict(
                state='ready', reachable=[], singles_complete=False, singles=[
                    dict(items=[dict(name='Sword', count=1, locations=[dict(finder=2, location_id=20)])],
                         new_checks=[10], new_regions=['Town'])
                ])):
            result = self.client.get(url).json
            self.assertEqual(result['next_item'], dict(name='Sword', checks=1, regions=1))
            self.assertFalse(result['singles_complete'])

    def test_historical_missing_corrupt_placements_and_completed_round(self):
        self.grant()
        self.assertEqual(self.client.get(self.url+'/analysis').json['reason'],'historical_seed')
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET completed_at='today' WHERE id=?",(self.bid,))
        self.assertEqual(self.client.get(self.url+'/items').json['total'],6)
        self.output.joinpath('item_placements.json').write_text('{"placements":[]}',encoding='utf-8')
        self.assertFalse(self.client.get(self.url+'/items').json['available'])

    def test_cross_world_journal_proves_a_find_and_only_exact_receipts(self):
        from hub.services.console_journal import record
        with self.app.app_context():
            base = dict(type='item', sender='Friend', recipient='Host', item_id=51)
            record(config.DB_PATH, self.bid, None, 'items', dict(base, location_id=20, source='live'),
                   hosted_id=self.hid)
            record(config.DB_PATH, self.bid, None, 'items', dict(base, location_id=21, source='received_items'),
                   hosted_id=self.hid)
            record(config.DB_PATH, self.bid, None, 'items', dict(base, location_id=21, source='live'),
                   hosted_id=self.hid)
            record(config.DB_PATH, self.bid, None, 'items', dict(base, location_id=22, item_id=53, source='live'),
                   hosted_id=self.hid)  # The recorded recipient does not match this placement.
        self.grant()
        rows = self.client.get(self.url + '/items?q=Sword').json['rows']
        self.assertEqual([row['check_status'] for row in rows], ['checked', 'checked'])
        self.assertEqual([row['receipt_status'] for row in rows], ['unknown', 'received'])
        self.assertEqual(self.client.get(self.url + '/items?q=Boo').json['rows'][0]['check_status'], 'unknown')
        with self.app.app_context():
            db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'127.0.0.1',3456,1,'later')",(self.bid,))
        self.assertEqual(self.client.get(self.url + '/items?status=unknown').json['total'], 6)

    def test_auth_csrf_own_slot_consent_revocation_race_and_direct_urls(self):
        self.assertEqual(self.app.test_client().get(self.url+'/items').status_code,401)
        self.assertEqual(self.outsider.get(self.url+'/state').status_code,403)
        self.assertEqual(self.client.post(self.url+'/consent',data={'reveal':'1'}).status_code,403)
        self.grant()
        self.assertEqual(self.client.get(self.url+'/analysis?slot=Friend').status_code,403)
        self.assertEqual(self.client.post(self.url+'/analysis').status_code,403)
        for args in ('category=bad','status=bad','owner=bad','page=0','page=x'):
            self.assertEqual(self.client.get(self.url+'/items?'+args).status_code,400)
        self.post(self.url+'/consent',{'reveal':'0'})
        self.assertEqual(self.client.get(self.url+'/items').status_code,403)
        self.grant()
        with self.app.app_context():
            snap=db.loads(db.query('SELECT snapshot FROM seed_builds WHERE id=?',(self.bid,),one=True)['snapshot']);snap['race']=True
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?',(db.dumps(snap),self.bid))
        for suffix in ('','/state','/items','/analysis','/cooperation','/group'):
            self.assertEqual(self.client.get(self.url+suffix).status_code,403)
        self.assertEqual(self.post(self.url+'/analysis',{}).status_code,403)

    def test_cache_invalidates_on_inventory_or_target_and_get_never_starts_job(self):
        self.grant()
        data=dict(manifest={'seed':1},yamls={},live={'received':[]},observed_at=time.time())
        def submit(fn):
            future=Future();fn();future.set_result(None);return future
        with patch.object(progression,'prepare',side_effect=lambda *a:(dict(data),None)), \
             patch.object(progression,'manifest',return_value=None), \
             patch.object(progression._pool,'submit',side_effect=submit) as submitted, \
             patch.object(progression,'run_worker',return_value=dict(state='unsupported',reason='item_links')) as worker, \
             patch.object(ap_bridge,'ap_ready',return_value=True),patch.object(ap_bridge,'trusted_custom_execution',return_value=True):
            self.assertEqual(self.client.get(self.url+'/analysis').json['state'],'idle')
            submitted.assert_not_called()
            self.assertEqual(self.post(self.url+'/analysis',{}).json['state'],'loading')
            self.assertEqual(self.client.get(self.url+'/analysis').json['reason'],'item_links')
            self.post(self.url+'/analysis',{})
            self.assertEqual(worker.call_count,1)
            data['observed_at'] += 10
            self.post(self.url+'/analysis',{})
            self.assertEqual(worker.call_count,1, 'A newer observation of unchanged inventory must reuse the cached analysis')
            data['live']={'received':[{'item':1}]}
            self.assertEqual(self.client.get(self.url+'/analysis').json['state'],'idle')
            self.post(self.url+'/analysis',{})
            self.post(self.url+'/analysis',{'target_kind':'location','target_id':'20'})
            self.assertEqual(worker.call_count,3)

    def test_worker_timeout_returns_safe_fallback_without_details(self):
        with patch('hub.progression.subprocess.run',side_effect=subprocess.TimeoutExpired('private command',90)):
            result=progression.run_worker(dict(yamls={},manifest={}))
        self.assertEqual(result,dict(state='unsupported',reason='timeout'))

    def test_automatic_work_reuses_matching_jobs_and_respects_generation_lock(self):
        self.grant()
        second = self.app.test_client()
        self.post('/login', {'username':'Host'}, client=second)
        data = dict(manifest={'seed':1}, yamls={}, live={'checked':[]}, observed_at=time.time())
        url = self.url+'/analysis'
        pending = Future()
        self.addCleanup(pending.cancel)
        with (
            patch.object(progression, 'prepare', side_effect=lambda *a:(dict(data), None)),
            patch.object(progression, 'manifest', return_value=None),
            patch.object(progression._pool, 'submit', return_value=pending) as submitted,
        ):
            self.assertEqual(self.post(url, {'automatic':'1'}, client=second).status_code, 403)
            self.grant(second)
            self.assertEqual(self.client.get(url+'?automatic=1').json['state'], 'idle')
            with ap_bridge.ap_lock:
                self.assertEqual(self.post(url, {'automatic':'1'}).json['state'], 'busy')
            submitted.assert_not_called()
            first = self.post(url, {'automatic':'1'}).json
            self.assertEqual(first['state'], 'loading')
            self.assertEqual(self.post(url, {'automatic':'1'}, client=second).json['signature'], first['signature'])
            data['live'] = {'checked':[10]}
            result = second.get(url+'?automatic=1').json
            self.assertEqual(result['state'], 'waiting')
            self.assertNotEqual(result['signature'], first['signature'])
            self.assertEqual(self.post(url, {'automatic':'1'}).json['state'], 'waiting')
            submitted.assert_called_once()
            with self.app.app_context():
                db.execute("UPDATE progression_jobs SET state='unsupported', result=?, finished_at=?",
                           (db.dumps(dict(state='unsupported', reason='worker_failed')), time.time()-30))
            data['live'] = {'checked':[]}
            self.assertEqual(self.post(url, {'automatic':'1'}).json['reason'], 'worker_failed')
            submitted.assert_called_once()
            self.assertEqual(self.post(url, {}).json['state'], 'loading')
            self.assertEqual(submitted.call_count, 2)

    def test_theoretical_steps_report_known_checks_and_skip_unchanged_payload(self):
        self.grant()
        with self.app.app_context():
            db.execute("INSERT INTO progression_live VALUES (?,?,?,?,?,?)",
                       (self.bid, 'Host', self.hid, 1,
                        db.dumps(dict(checked=[10], missing=[11], received=[])), time.time()))
        evidence = dict(model=dict(players=self.players), static=dict(complete=True, spheres=[
            dict(unreachable=False, locations=[dict(player=2, id=20, name='Cave')]),
            dict(unreachable=False, locations=[dict(player=1, id=10, name='Tower'),
                                               dict(player=1, id=11, name='Village'),
                                               dict(player=1, id=[12,13], name='Compound')])
        ]))
        with (
            patch.object(progression, 'job', side_effect=lambda *args, **kwargs: dict(state='idle')),
            patch.object(progression, 'manifest', return_value=evidence),
        ):
            data = self.client.get(self.url+'/analysis').json
            empty, step = data['static']['spheres']
            self.assertEqual(empty['locations'], [])
            self.assertEqual(step['number'], 2)
            self.assertEqual([loc['check_status'] for loc in step['locations']], ['checked', 'unchecked', 'unknown'])
            current = self.client.get(self.url+'/analysis', query_string={'known':data['revision']}).json
            self.assertTrue(current['unchanged'])
            self.assertNotIn('static', current)

    def test_goal_description_and_observed_completion_do_not_claim_theoretical_completion(self):
        self.grant()
        from hub import live_store
        with self.app.app_context():
            snapshot = db.loads(db.query('SELECT snapshot FROM seed_builds WHERE id=?', (self.bid,), one=True)['snapshot'])
            snapshot['slots'][0]['values'] = dict(goal='collect')
            db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(snapshot), self.bid))
        with patch.object(progression, 'job', return_value=dict(state='idle')), \
             patch.object(live_store, 'round_summary', return_value=dict(players=[dict(name='Host',goal=False,stale=False)])):
            data = self.client.get(self.url+'/analysis?mode=goal').json
            self.assertEqual(data['goal_name'], 'collect')
            self.assertIs(data['goal_reached'], False)
            self.assertNotIn('goal_reachable', data)
            for value in ('random', {'collect':50,'boss':50}, None):
                with self.app.app_context():
                    snapshot['slots'][0]['values']['goal'] = value
                    db.execute('UPDATE seed_builds SET snapshot=? WHERE id=?', (db.dumps(snapshot), self.bid))
                self.assertIsNone(self.client.get(self.url+'/analysis?mode=goal').json['goal_name'])

    def test_goal_mode_requires_explicit_post_and_has_independent_cache(self):
        self.grant()
        data=dict(manifest={'seed':1},yamls={},live={'received':[]},observed_at=time.time())
        def submit(fn):
            future=Future();fn();future.set_result(None);return future
        def evaluate(payload):
            return dict(state='ready',mode=payload['mode'],singles=[],necessity=[])
        with patch.object(progression,'prepare',side_effect=lambda *a:(dict(data),None)), \
             patch.object(progression,'manifest',return_value=None), \
             patch.object(progression._pool,'submit',side_effect=submit) as submitted, \
             patch.object(progression,'run_worker',side_effect=evaluate) as worker, \
             patch.object(ap_bridge,'ap_ready',return_value=True),patch.object(ap_bridge,'trusted_custom_execution',return_value=True):
            self.assertEqual(self.client.get(self.url+'/analysis?mode=goal').json['state'],'idle')
            submitted.assert_not_called()
            self.assertEqual(self.post(self.url+'/analysis',{}).json['state'],'loading')
            self.assertEqual(self.client.get(self.url+'/analysis').json['mode'],'items')
            self.assertEqual(self.client.get(self.url+'/analysis?mode=goal').json['state'],'idle')
            self.assertEqual(worker.call_count,1)
            self.assertEqual(self.post(self.url+'/analysis',{'mode':'goal'}).json['state'],'loading')
            self.assertEqual(self.client.get(self.url+'/analysis?mode=goal').json['mode'],'goal')
            self.assertEqual(self.client.get(self.url+'/analysis').json['mode'],'items')
            self.assertEqual(worker.call_count,2)
            self.assertEqual(self.client.get(self.url+'/analysis?mode=pairs').status_code,400)
            self.assertEqual(self.post(self.url+'/analysis',{'mode':'pairs'}).status_code,400)

    def test_old_algorithm_cache_is_not_reused_for_current_recommendations(self):
        from progression_model import digest
        data=dict(manifest={'seed':1},yamls={},live={'received':[]},observed_at=time.time())
        old={k:v for k,v in data.items() if k!='observed_at'};old['target']=None
        with self.app.app_context():
            db.execute('''INSERT INTO progression_jobs(build_id,user_id,slot_name,signature,state,result,created_at,finished_at)
                          VALUES (?,1,'Host',?,'ready',?,?,?)''',
                       (self.bid,digest(old),db.dumps(dict(state='ready',old_algorithm=True)),time.time(),time.time()))
        self.grant()
        with patch.object(progression,'prepare',side_effect=lambda *args:(dict(data),None)), \
             patch.object(progression,'manifest',return_value=None),patch.object(progression._pool,'submit') as start:
            response=self.client.get(self.url+'/analysis').json
            self.assertEqual(response['state'],'idle')
            self.assertNotIn('old_algorithm',response)
            start.assert_not_called()

    def test_verified_webhost_cache_supplies_checks_and_receipts_without_polling(self):
        now=time.time()
        with self.app.app_context():
            db.execute("INSERT INTO live_rooms(build_id,room_id,tracker_id,active,room_json,created_at) VALUES (?,'room','tracker',1,?,?)",
                       (self.bid,db.dumps(dict(players=[[p['name'],p['game']] for p in self.players])),now))
            static=dict(player_game=[dict(team=0,player=p['id'],game=p['game']) for p in self.players],
                        player_locations_total=[dict(team=0,player=1,total_locations=2),dict(team=0,player=2,total_locations=4)])
            dynamic=dict(player_checks_done=[dict(team=0,player=1,locations=[10]),dict(team=0,player=2,locations=[20])],
                player_items_received=[dict(team=0,player=1,items=[[51,20,2,1]]),dict(team=0,player=2,items=[])])
            for name,payload in [('static_tracker',static),('tracker',dynamic)]:
                db.execute('INSERT INTO live_api_cache(endpoint,identifier,payload,fetched_at) VALUES (?,?,?,?)',(name,'tracker',db.dumps(payload),now))
        self.grant()
        from hub import live_api
        with patch.object(live_api,'fetch') as network:
            data=self.client.get(self.url+'/items?q=Sword').json['rows']
            self.assertEqual([r['check_status'] for r in data],['checked','unchecked'])
            self.assertEqual([r['receipt_status'] for r in data],['received','not_received'])
            with self.app.app_context():
                db.execute('UPDATE live_rooms SET room_json=?',(db.dumps(dict(players=[['Wrong','Game A'],['Friend','Game B']])),))
            self.assertTrue(all(r['check_status']=='unknown' for r in self.client.get(self.url+'/items').json['rows']))
            network.assert_not_called()

    def test_stale_inventory_reports_its_observation_without_reusing_results(self):
        self.grant()
        at = time.time() - 301
        model = dict(players=self.players, locations=[
            dict(player=row['finder'], id=row['location_id'], item=dict(player=row['recipient'], id=row['item_id']))
            for row in self.rows
        ])
        with patch.object(progression, 'manifest', return_value=dict(model=model)), \
             patch.object(progression, 'observations', return_value={1: (dict(synchronized=True), at, 'console')}), \
             patch.object(progression._pool, 'submit') as submit:
            data = self.client.get(self.url + '/analysis').json
            self.assertEqual((data['state'], data['reason']), ('unsupported', 'inventory_missing'))
            self.assertEqual(data['observed_at'], at)
            self.assertTrue(data['inventory_stale'])
            self.assertNotIn('reachable', data)
            submit.assert_not_called()

    def test_static_manifest_checksum_and_missing_yaml_fail_closed(self):
        from progression_model import digest
        model=dict(players=self.players,locations=[dict(player=r['finder'],id=r['location_id'],item=dict(player=r['recipient'],id=r['item_id'])) for r in self.rows])
        evidence=dict(version=1,source='archipelago_generated_logic',seed=123,model=model,model_hash=digest(model),yamls={'a.yaml':hashlib.sha256(b'test').hexdigest()})
        self.output.joinpath('progression_seed.json').write_text(db.dumps(evidence),encoding='utf-8')
        with self.app.app_context():
            self.assertIsNotNone(progression.manifest(db.query('SELECT * FROM seed_builds WHERE id=?',(self.bid,),one=True)))
        evidence['model']['players'][0]['name']='Changed'
        self.output.joinpath('progression_seed.json').write_text(db.dumps(evidence),encoding='utf-8')
        with self.app.app_context():
            self.assertIsNone(progression.manifest(db.query('SELECT * FROM seed_builds WHERE id=?',(self.bid,),one=True)))

    def test_analysis_accepts_compound_ids_in_reconstruction_data(self):
        from progression_model import digest

        locations = [
            dict(player=row['finder'], id=row['location_id'], item=dict(player=row['recipient'], id=row['item_id']))
            for row in self.rows
        ]
        prize = dict(player=2, id=[100, 200], item=dict(player=2, id=[300, 400]))
        model = dict(players=self.players, locations=[*locations, prize])
        evidence = dict(version=1, source='archipelago_generated_logic', seed=123, model=model, yamls={})
        path = self.output / 'progression_seed.json'
        self.grant()

        def analysis_reason():
            evidence['model_hash'] = digest(model)
            path.write_text(db.dumps(evidence), encoding='utf-8')
            return self.client.get(self.url + '/analysis').json['reason']

        self.assertEqual(analysis_reason(), 'inventory_missing')
        prize['item']['id'] = [300, True]
        self.assertEqual(analysis_reason(), 'historical_seed')
