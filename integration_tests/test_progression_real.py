"""Opt-in real AP generations in an isolated copy, never the Hub's data directory.

Run: python -m unittest discover -s integration_tests -v
Requires the local AP checkout and its venv; standard CI deliberately uses mocks.
"""
import hashlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

PROJECT=Path(__file__).resolve().parents[1]
AP_SOURCE=Path(os.environ.get('AP_SOURCE',Path.home()/'.ap-yaml-hub'/'Archipelago'))
AP_PYTHON=Path(os.environ.get('AP_PYTHON',Path.home()/'.ap-yaml-hub'/'venv'/'Scripts'/'python.exe'))


@unittest.skipUnless(AP_SOURCE.is_dir() and AP_PYTHON.is_file(),'Installed AP runtime required')
class RealProgressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary=tempfile.TemporaryDirectory(prefix='archipemanu-progression-integration-')
        cls.root=Path(cls.temporary.name)
        cls.source=cls.root/'ap';cls.source.mkdir()
        for p in AP_SOURCE.iterdir():
            if p.is_file() and (p.suffix in ('.py','.json') or p.name=='requirements.txt'):
                shutil.copy2(p,cls.source/p.name)
        for folder in ('worlds','data','rule_builder','apmw'):
            if (AP_SOURCE/folder).is_dir():
                shutil.copytree(AP_SOURCE/folder,cls.source/folder,ignore=shutil.ignore_patterns('__pycache__','test','tests','*.pyc'))
        (cls.source/'custom_worlds').mkdir()
        cls.custom=AP_SOURCE/'custom_worlds'/'pseudoregalia.apworld'
        if cls.custom.is_file():
            shutil.copy2(cls.custom,cls.source/'custom_worlds'/cls.custom.name)
        (cls.source/'host.yaml').write_text('{}',encoding='utf-8')
        cls.artifacts=PROJECT/'test-results'/'progression-real';cls.artifacts.mkdir(parents=True,exist_ok=True)
        cls.report=[]

    @classmethod
    def tearDownClass(cls):
        (cls.artifacts/'results.json').write_text(json.dumps(cls.report,indent=2),encoding='utf-8')
        cls.temporary.cleanup()

    def test_seed_generation_cancel_during_output_and_retry(self):
        from flask import g
        from hub import ap_bridge, config, db, mvp
        from hub.app import create_app
        from hub.services.selection import session_entries, slot_fingerprint

        data = self.root / "seed-control"
        data.mkdir()
        main_path = self.source / "Main.py"
        original_main = main_path.read_text(encoding="utf-8")
        hold = self.source / "hold-seed-output"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        self.addCleanup(main_path.write_text, original_main, encoding="utf-8")
        stage = "    logger.info(f'Beginning output...')"
        if stage not in original_main:
            self.fail("The isolated Archipelago fixture could not locate its output phase")
        main_path.write_text(original_main.replace(
            stage, stage + "\n    if __import__('os').path.isfile('hold-seed-output'):\n"
            "        __import__('time').sleep(90)\n", 1), encoding="utf-8")

        with patch.multiple(config, DATA=data, DB_PATH=data / "hub.db", APWORLDS=data / "apworlds",
                            SCHEMAS=data / "schemas", SESSIONS=data / "sessions",
                            AP_SOURCE=self.source, AP_PYTHON=AP_PYTHON, GENERATE_TIMEOUT=120), \
                patch.object(ap_bridge, "STATUS_FILE", data / "extract-status.json"):
            config.ensure_dirs()
            db.init()
            self.assertTrue(ap_bridge.extract(), ap_bridge.extract_status().get("log", "")[-2500:])
            app = create_app()
            with app.test_request_context():
                uid = db.execute("INSERT INTO users(username,slot_name) VALUES ('Host','Host')")
                g.user = db.query("SELECT * FROM users WHERE id=?", (uid,), one=True)
                sid = db.execute("INSERT INTO sessions(name,created_by) VALUES ('Seed control',?)", (uid,))
                eid = db.execute("INSERT INTO entries(session_id,user_id,game) VALUES (?,?,'shorthike')", (sid, uid))
                entry = session_entries(sid)[0]
                db.execute("UPDATE entries SET ready=1,ready_hash=? WHERE id=?", (slot_fingerprint(entry), eid))
                first, errors = mvp.begin_build(sid, 0, False)
                self.assertFalse(errors)

            def wait_for(bid, predicate, timeout):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    with db.transaction() as conn:
                        row = conn.execute("SELECT * FROM seed_builds WHERE id=?", (bid,)).fetchone()
                    if predicate(row):
                        return row
                    if row["status"] in ("failed", "cancelled", "succeeded"):
                        break
                    time.sleep(0.1)
                log = mvp._build_root(bid) / "generator.log"
                self.fail(f"Seed {bid}: {row['status']} {row['generation_reason']}\n"
                          + (log.read_text(encoding="utf-8", errors="replace")[-3500:] if log.exists() else ""))

            second = None
            try:
                root = mvp._build_root(first)
                wait_for(first, lambda row: "Archipelago erstellt die Ausgabedateien." in
                         mvp.generation_status(row)["log"], 70)
                mvp.request_generation_cancel(sid, first)
                before = wait_for(first, lambda row: row["status"] == "cancelled", 20)
                for name in ("output", "rom-work", "process-work"):
                    self.assertFalse((root / name).exists())
                self.assertTrue(list((root / "players").glob("*.yaml")))
                hold.unlink()
                with app.test_request_context():
                    g.user = db.query("SELECT * FROM users WHERE id=?", (uid,), one=True)
                    second, errors = mvp.begin_build(sid, 3, True, retry_id=first)
                    self.assertFalse(errors)
                after = wait_for(second, lambda row: row["status"] == "succeeded", 100)
                self.assertNotEqual(first, second)
                for setting in ("slots", "yamls", "spoiler", "race"):
                    self.assertEqual(json.loads(before["snapshot"])[setting], json.loads(after["snapshot"])[setting])
                with zipfile.ZipFile(mvp._build_root(second) / "output" / after["zip_name"]) as archive:
                    self.assertTrue(any(name.endswith(".archipelago") for name in archive.namelist()))
            finally:
                hold.unlink(missing_ok=True)
                for bid in (first, second):
                    if bid is not None:
                        mvp.request_generation_cancel(sid, bid)

    def test_round_preview_matches_a_real_mixed_seed_without_mutating_the_lobby(self):
        from flask import g
        from hub import ap_bridge, config, db, mvp
        from hub.app import create_app
        from hub.services import rom_library, round_preview
        from hub.services.selection import session_entries, slot_fingerprint

        data = self.root / "round-preview"
        data.mkdir()
        with patch.multiple(config, DATA=data, DB_PATH=data / "hub.db", APWORLDS=data / "apworlds",
                            SCHEMAS=data / "schemas", SESSIONS=data / "sessions",
                            AP_SOURCE=self.source, AP_PYTHON=AP_PYTHON, GENERATE_TIMEOUT=120), \
                patch.object(ap_bridge, "STATUS_FILE", data / "extract-status.json"), \
                patch.object(ap_bridge, "trusted_custom_execution", return_value=True):
            config.ensure_dirs()
            db.init()
            self.assertTrue(ap_bridge.extract(), ap_bridge.extract_status().get("log", "")[-2500:])
            app = create_app()
            with app.test_request_context():
                alice = db.execute("INSERT INTO users(username,slot_name) VALUES ('Alice','Alice')")
                bob = db.execute("INSERT INTO users(username,slot_name) VALUES ('Bob','Bob')")
                chris = db.execute("INSERT INTO users(username,slot_name) VALUES ('Chris','Chris')")
                g.user = db.query("SELECT * FROM users WHERE id=?", (alice,), one=True)
                sid = db.execute("INSERT INTO sessions(name,created_by) VALUES ('Mixed preview',?)", (alice,))
                for uid, slug, options in [
                    (alice, "checksfinder", {"start_inventory": {"Map Width": 1}}),
                    (bob, "shorthike", {"goal": 0, "coins_in_shops": 1, "golden_feathers": 19}),
                    # AP 0.6.8 declares an empty mapping as the default for this OptionList.
                    (chris, "sm", {"varia_custom_preset": []}),
                ]:
                    db.execute("INSERT INTO lobby_members(session_id,user_id) VALUES (?,?)", (sid, uid))
                    db.execute("""INSERT INTO entries(session_id,user_id,game,option_overrides)
                                  VALUES (?,?,?,?)""", (sid, uid, slug, db.dumps(options)))
                selected, files, errors = mvp.preflight(sid, require_ready=False)
                self.assertEqual(errors, [])
                self.assertIn("Map Width: 1", dict(files)["Alice.yaml"])
                self.assertIn("golden_feathers: 19", dict(files)["Bob.yaml"])
                roms = rom_library.statuses(s["game"] for s in selected)
                self.assertEqual(roms["sm"]["state"], rom_library.NONE)
                self.assertTrue(roms["sm"]["capability"]["candidates"])
                root_before = {p.name for p in self.source.iterdir()}
                self.assertEqual(round_preview.status(sid, selected, files, roms, start=True)["state"], "waiting")
                deadline = time.monotonic() + 130
                while time.monotonic() < deadline:
                    result = round_preview.status(sid, selected, files, roms)
                    if result["state"] not in ("waiting", "running"):
                        break
                    time.sleep(.15)
                self.assertEqual(result["state"], "ready", result)
                self.assertEqual(set(result["counts"]), {"Alice", "Bob", "Chris"})
                self.assertGreater(result["counts"]["Chris"], 0)
                self.assertNotEqual(result["counts"]["Alice"], result["counts"]["Bob"])
                self.assertEqual(root_before, {p.name for p in self.source.iterdir()})
                self.assertFalse(list((data / "check_previews" / "_work").iterdir()))
                self.assertFalse((config.SESSIONS / "_seeds").exists())
                self.assertEqual(db.query("SELECT COUNT(*) AS n FROM seed_builds", one=True)["n"], 0)
                self.assertFalse(db.query("SELECT locked FROM sessions WHERE id=?", (sid,), one=True)["locked"])
                self.assertTrue(all(not e["ready"] for e in session_entries(sid)))
                for entry in session_entries(sid):
                    db.execute("UPDATE entries SET ready=1,ready_hash=? WHERE id=?",
                               (slot_fingerprint(entry), entry["id"]))
                bid, errors = mvp.begin_build(sid, 0, False)
                self.assertEqual(errors, [])
                self.assertIsNotNone(bid)

            deadline = time.monotonic() + 130
            while time.monotonic() < deadline:
                with db.transaction() as conn:
                    row = conn.execute("SELECT * FROM seed_builds WHERE id=?", (bid,)).fetchone()
                if row["status"] in ("failed", "cancelled", "succeeded"):
                    break
                time.sleep(.15)
            self.assertEqual(row["status"], "succeeded", row["generation_reason"])
            snapshot = db.loads(row["snapshot"])
            summary = round_preview.generated_summary(snapshot["slots"], mvp._build_distribution(row, snapshot),
                                                      snapshot.get("round_preview"))
            self.assertEqual(summary["preview"], result["counts"])
            self.assertEqual(summary["checks"], result["counts"])
            self.report.append(dict(game="ChecksFinder + A Short Hike + Super Metroid", trial=summary["preview"],
                                    seed=summary["checks"]))

    def run_game(self,game,slug,options='{}'):
        root=self.root/slug;root.mkdir()
        players=root/'players';players.mkdir()
        (players/'probe.yaml').write_text(f'name: Probe\ngame: {game}\n{game}: {options}\n',encoding='utf-8')
        output=root/'output';output.mkdir()
        env={k:v for k,v in os.environ.items() if not k.startswith(('HUB_','AP_'))}
        env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        args=[str(AP_PYTHON),str(PROJECT/'ap_runner.py'),'generate','--players',str(players),'--out',str(output),'--seed','20261116','--spoiler','0']
        generated=subprocess.run(args,cwd=self.source,env=env,capture_output=True,timeout=180)
        (self.artifacts/(slug+'-generation.log')).write_bytes(generated.stdout+generated.stderr)
        self.assertEqual(generated.returncode,0,generated.stdout[-2000:]+generated.stderr[-2000:])
        self.assertTrue(list(output.glob('AP_*.zip')))
        manifest=json.loads((output/'progression_seed.json').read_text(encoding='utf-8'))
        model=manifest['model']
        checks=[l['id'] for l in model['locations'] if type(l['id']) is int and l['item'] and type(l['item']['id']) is int]
        live=dict(slot=1,team=0,checked=[],missing=checks,received=[dict(item=i['id'],location=-2,player=0,flags=i['flags'])
             for i in model['precollected']['1'] if type(i['id']) is int])
        request=dict(manifest=manifest,players=str(players),output=str(root/'replay'),live=live,hide=[])
        replay=subprocess.run([str(AP_PYTHON),str(PROJECT/'progression_worker.py')],input=json.dumps(request).encode(),
                              cwd=self.source,env=env,capture_output=True,timeout=100)
        (self.artifacts/(slug+'-worker.json')).write_bytes(replay.stdout)
        (self.artifacts/(slug+'-worker.log')).write_bytes(replay.stderr)
        self.assertEqual(replay.returncode,0,replay.stderr[-2000:])
        result=json.loads(replay.stdout)
        if result['state']!='ready':
            # A diagnostic evaluation uses the same isolated source, never a live room.
            diagnostic=subprocess.run([str(AP_PYTHON),'-c',
                'import sys,json;sys.path.insert(0,'+repr(str(PROJECT))+');from progression_worker import evaluate;evaluate(json.load(sys.stdin))'],
                input=json.dumps(request).encode(),cwd=self.source,env=env,capture_output=True,timeout=100)
            (self.artifacts/(slug+'-diagnostic.log')).write_bytes(diagnostic.stdout+diagnostic.stderr)
            if result.get('reason')=='runtime_changed':
                diff=subprocess.run([str(AP_PYTHON),'-c',
                    'import sys,json,os;sys.path.insert(0,'+repr(str(PROJECT))+');from progression_model import runtime_details;json.dump(runtime_details(os.getcwd()),sys.stdout)'],
                    cwd=self.source,env=env,capture_output=True,timeout=30)
                actual=json.loads(diff.stdout);expected=manifest.get('runtime_details',{})
                (self.artifacts/(slug+'-runtime-difference.json')).write_text(json.dumps({k:dict(expected=expected.get(k),actual=actual[k]) for k in actual if actual[k]!=expected.get(k)},indent=2),encoding='utf-8')
        self.assertEqual(result['state'],'ready',result)
        self.assertEqual(result['verified_model'],manifest['model_hash'])
        gains=[len(r['new_checks']) for r in result['singles']]
        self.assertNotIn('combinations',result)
        self.assertNotIn('necessity',result)
        self.assertEqual(gains,sorted(gains,reverse=True))
        self.assertEqual(result['singles_tested'],len(result['singles']))
        self.assertEqual(result['singles_complete'],result['singles_tested']==result['candidates_total'])
        # Separate real reconstruction and completion analysis, explicitly requested.
        goal_request=dict(request,mode='goal')
        goal=subprocess.run([str(AP_PYTHON),str(PROJECT/'progression_worker.py')],input=json.dumps(goal_request).encode(),
                            cwd=self.source,env=env,capture_output=True,timeout=100)
        (self.artifacts/(slug+'-goal.json')).write_bytes(goal.stdout)
        goal_data=json.loads(goal.stdout)
        self.assertEqual(goal_data['state'],'ready',goal_data)
        self.assertIn('necessity',goal_data)
        self.assertEqual(goal_data['singles'],[])
        self.report.append(dict(game=game,static=manifest['static']['state'],checks=len(checks),reachable=len(result['reachable']),
                                best_single=max(gains,default=0),single_complete=result['singles_complete'],
                                types_tested=result['singles_tested'],types_total=result['candidates_total'],
                                necessary=sum(r['verdict']=='necessary' for r in goal_data['necessity']),verified=result['verified_model']))
        if slug=='checksFinder':
            self.verify_hub_api(root,players,output,manifest,live)
        if slug in ('checksFinder', 'nine_sols'):
            module = model['players'][0]['module']
            added = self.source/'custom_worlds'/f'{module}_added.apworld'
            # A later archive must be excluded before the AP loader can even open it.
            if slug == 'checksFinder':
                added = self.source/'custom_worlds'/f'{module}.apworld'
            added.write_bytes(b'Not an APWorld ZIP')
            try:
                replay = subprocess.run(
                    [str(AP_PYTHON), str(PROJECT/'progression_worker.py')],
                    input=json.dumps(dict(request, hide=[module] if slug == 'checksFinder' else [])).encode(),
                    cwd=self.source, env=env, capture_output=True, timeout=100)
                self.assertEqual(replay.returncode, 0, replay.stderr[-2000:])
                self.assertNotIn(added.name.encode(), replay.stderr)
                self.assertEqual(json.loads(replay.stdout), result)
            finally:
                added.unlink()
        # The reconstructed seed must refuse changed original evidence.
        bad=dict(request,manifest={**manifest,'model_hash':'0'*64})
        invalid=subprocess.run([str(AP_PYTHON),str(PROJECT/'progression_worker.py')],input=json.dumps(bad).encode(),cwd=self.source,env=env,capture_output=True,timeout=100)
        self.assertEqual(json.loads(invalid.stdout)['reason'],'reconstruction_mismatch')
        if slug=='pseudoregalia':
            installed=self.source/'custom_worlds'/'pseudoregalia.apworld'
            disabled=installed.with_suffix('.disabled')
            installed.rename(disabled)
            try:
                missing=subprocess.run([str(AP_PYTHON),str(PROJECT/'progression_worker.py')],input=json.dumps(request).encode(),cwd=self.source,env=env,capture_output=True,timeout=100)
                self.assertEqual(json.loads(missing.stdout)['reason'],'runtime_changed')
            finally:
                disabled.rename(installed)

    def verify_hub_api(self,root,players,output,manifest,live):
        from hub import config,db,progression,ap_bridge
        from hub.app import create_app
        from werkzeug.security import generate_password_hash
        data=root/'hub-data'
        overrides=dict(DATA=data,DB_PATH=data/'hub.db',SESSIONS=data/'sessions',SCHEMAS=data/'schemas',
                       APWORLDS=data/'apworlds',AP_SOURCE=self.source,AP_PYTHON=AP_PYTHON)
        with patch.multiple(config,**overrides),patch.object(ap_bridge,'start_extract'):
            app=create_app();app.config.update(TESTING=True)
            with app.app_context():
                uid=db.execute("INSERT INTO users(username,slot_name,password_hash,is_admin) VALUES ('Probe','Probe',?,1)",(generate_password_hash('p'),))
                sid=db.execute("INSERT INTO sessions(name,created_by,locked) VALUES ('Real integration',?,1)",(uid,))
                snapshot=dict(race=False,yamls=manifest['yamls'],slots=[dict(slot='Probe',player_id=uid,game='checksFinder',game_name='ChecksFinder')])
                stats=json.loads((output/'item_distribution.json').read_text(encoding='utf-8'))
                bid=db.execute("INSERT INTO seed_builds(session_id,status,snapshot,stats_json,created_at) VALUES (?,'succeeded',?,?,'today')",(sid,db.dumps(snapshot),db.dumps(stats)))
                hid=db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'127.0.0.1',1234,?,'today')",(bid,uid))
                db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',(bid,'Probe',hid,uid,db.dumps(live),time.time()))
            folder=config.SESSIONS/'_seeds'/str(bid)
            shutil.copytree(players,folder/'players');shutil.copytree(output,folder/'output')
            client=app.test_client();client.get('/login')
            with client.session_transaction() as cookie:csrf=cookie['_csrf']
            def post(url,values):return client.post(url,data={**values,'_csrf':csrf})
            self.assertEqual(post('/login',dict(username='Probe',password='p')).status_code,302)
            # Login rotates CSRF/session credentials.
            with client.session_transaction() as cookie:csrf=cookie['_csrf']
            url=f'/sessions/{sid}/builds/{bid}/progression'
            self.assertEqual(post(url+'/analysis',dict(automatic='1')).status_code,403)
            self.assertEqual(post(url+'/consent',dict(reveal='1')).status_code,200)
            self.assertEqual(client.get(url+'/analysis?automatic=1').json['state'],'idle')
            queued = post(url+'/analysis',dict(automatic='1')).json
            self.assertEqual(queued['state'],'loading')
            self.assertEqual(post(url+'/analysis',dict(automatic='1')).json['signature'],queued['signature'])
            deadline=time.monotonic()+110
            while time.monotonic()<deadline:
                value=client.get(url+'/analysis').json
                if value['state']!='loading':break
                time.sleep(.1)
            self.assertEqual(value['state'],'ready',value)
            self.assertEqual(len(value['reachable']),6)
            self.assertTrue(value['singles'][0]['items'][0]['placements'])
            self.assertEqual(client.get(url+'/analysis').json['verified_model'],manifest['model_hash'])
            self.assertTrue(client.get(url+'/analysis',query_string={'known':value['revision']}).json['unchanged'])
            # A genuinely received placed item changes the inventory cache key.
            loc=next(l for l in manifest['model']['locations'] if l['item'] and l['item']['flags']&1 and type(l['id']) is int)
            updated={**live,'received':live['received']+[dict(item=loc['item']['id'],location=loc['id'],player=1,flags=loc['item']['flags'])],
                     'checked':[loc['id']],'missing':[i for i in live['missing'] if i!=loc['id']]}
            with app.app_context():
                db.execute('UPDATE progression_live SET payload=? WHERE build_id=?',(db.dumps(updated),bid))
            self.assertEqual(client.get(url+'/analysis').json['state'],'idle')
            self.assertEqual(post(url+'/analysis',dict(automatic='1')).json['state'],'loading')
            deadline=time.monotonic()+110
            while time.monotonic()<deadline:
                fresh=client.get(url+'/analysis').json
                if fresh['state']!='loading':break
                time.sleep(.1)
            self.assertEqual(fresh['state'],'ready',fresh)
            self.assertEqual(len(fresh['reachable']),len(value['reachable']))

            # The WebHost tracker reports the same checks and deliveries without the start inventory.
            with app.app_context():
                observed_at = time.time()
                db.execute("""INSERT INTO live_rooms(build_id,room_id,tracker_id,active,room_json,created_at)
                              VALUES (?,'room','tracker',1,?,?)""",
                           (bid, db.dumps(dict(players=[['Probe','ChecksFinder']])), observed_at))
                static = dict(player_game=[dict(team=0,player=1,game='ChecksFinder')],
                              player_locations_total=[dict(team=0,player=1,total_locations=len(live['missing']))])
                dynamic = dict(player_checks_done=[dict(team=0,player=1,locations=updated['checked'])],
                               player_items_received=[dict(team=0,player=1,items=[updated['received'][-1]])])
                for endpoint, payload in [('static_tracker', static), ('tracker', dynamic)]:
                    db.execute('INSERT INTO live_api_cache(endpoint,identifier,payload,fetched_at) VALUES (?,?,?,?)',
                               (endpoint, 'tracker', db.dumps(payload), observed_at))
            self.assertEqual(post(url+'/analysis',dict(automatic='1')).json['state'],'loading')
            deadline=time.monotonic()+110
            while time.monotonic()<deadline:
                tracker=client.get(url+'/analysis').json
                if tracker['state']!='loading':break
                time.sleep(.1)
            self.assertEqual(tracker['state'],'ready',tracker)
            for key in ('reachable', 'verified_model', 'singles_tested'):
                self.assertEqual(tracker[key], fresh[key])
            for tracker_item, console_item in zip(tracker['singles'], fresh['singles'], strict=True):
                for key in ('new_checks', 'new_regions'):
                    self.assertEqual(tracker_item[key], console_item[key])
                for key in ('name', 'count', 'locations'):
                    self.assertEqual(tracker_item['items'][0][key], console_item['items'][0][key])

    def test_01_checks_finder(self):
        self.run_game('ChecksFinder','checksFinder','{start_inventory: {Map Width: 1}}')

    def test_02_meritous(self):
        self.run_game('Meritous','meritous')

    def test_03_custom_pseudoregalia(self):
        if not self.custom.is_file():
            self.skipTest('Pseudoregalia custom APWorld not installed')
        self.run_game('Pseudoregalia','pseudoregalia')

    def test_08_nine_sols_after_later_apworld_installation(self):
        source = AP_SOURCE/'custom_worlds'/'nine_sols.apworld'
        if not source.is_file():
            self.skipTest('Nine Sols custom APWorld not installed')
        archive = self.source/'custom_worlds'/source.name
        shutil.copy2(source, archive)
        try:
            self.run_game('Nine Sols', 'nine_sols')
        finally:
            archive.unlink()

    def test_nine_sols_analysis_with_alttp_compound_prizes(self):
        from hub import config
        from hub.services.item_finder import manifest

        source = AP_SOURCE / 'custom_worlds' / 'nine_sols.apworld'
        if not source.is_file():
            self.skipTest('Nine Sols custom APWorld not installed')
        archive = self.source / 'custom_worlds' / source.name
        shutil.copy2(source, archive)
        self.addCleanup(archive.unlink)
        root = self.root / 'compound-prizes'
        build = root / '_seeds' / '1'
        players, output = build / 'players', build / 'output'
        players.mkdir(parents=True)
        output.mkdir()
        for name, game in (('Link', 'A Link to the Past'), ('Yi', 'Nine Sols')):
            (players / f'{name}.yaml').write_text(f'name: {name}\ngame: {game}\n{game}: {{}}\n', encoding='utf-8')
        env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        generation = subprocess.run(
            [str(AP_PYTHON), str(PROJECT / 'ap_runner.py'), 'generate', '--players', str(players),
             '--out', str(output), '--seed', '20261116', '--spoiler', '0', '--skip-output'],
            cwd=self.source, env=env, capture_output=True, timeout=180,
        )
        self.assertEqual(generation.returncode, 0, (generation.stdout + generation.stderr)[-3000:])
        with patch.object(config, 'SESSIONS', root):
            evidence = manifest({'id': 1})
        self.assertIsNotNone(evidence)
        model = evidence['model']
        self.assertTrue(any(isinstance(loc['id'], list) and isinstance(loc['item']['id'], list)
                            for loc in model['locations'] if loc['item']))
        player = next(row['id'] for row in model['players'] if row['game'] == 'Nine Sols')
        missing = [loc['id'] for loc in model['locations'] if loc['player'] == player
                   and type(loc['id']) is int and loc['item'] and type(loc['item']['id']) is int]
        received = [dict(item=item['id'], location=-2, player=0, flags=item['flags'])
                    for item in model['precollected'][str(player)] if type(item['id']) is int]
        request = dict(manifest=evidence, players=str(players), output=str(root / 'replay'), hide=[],
                       live=dict(slot=player, team=0, checked=[], missing=missing, received=received))
        replay = subprocess.run([str(AP_PYTHON), str(PROJECT / 'progression_worker.py')],
                                input=json.dumps(request).encode(), cwd=self.source, env=env,
                                capture_output=True, timeout=120)
        self.assertEqual(replay.returncode, 0, replay.stderr[-3000:])
        result = json.loads(replay.stdout)
        self.assertEqual(result['state'], 'ready', result.get('reason'))
        self.assertEqual(result['verified_model'], evidence['model_hash'])

    def test_04_dark_souls_basin_redundancy_with_real_access_options(self):
        if not (self.source/'worlds'/'dark_souls_3').is_dir():
            self.skipTest('Dark Souls III APWorld not installed')
        env={k:v for k,v in os.environ.items() if not k.startswith(('HUB_','AP_'))}
        env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        process=subprocess.run([str(AP_PYTHON),str(PROJECT/'integration_tests'/'ds3_recommendations_probe.py')],
            input=json.dumps(dict(root=str(self.root/'ds3-probe'))).encode(),cwd=self.source,env=env,
            capture_output=True,timeout=180)
        (self.artifacts/'ds3-probe.log').write_bytes(process.stderr)
        self.assertEqual(process.returncode,0,process.stderr[-3000:])
        data=json.loads(process.stdout)
        (self.artifacts/'ds3-recommendations.json').write_text(json.dumps(data,indent=2),encoding='utf-8')
        self.assertEqual(len(data),2)

    def test_06_native_rom_multiworld_and_local_fallback(self):
        from contextlib import ExitStack
        from flask import Flask
        from werkzeug.datastructures import FileStorage
        from hub import ap_bridge, config, db
        from hub.services import rom_library, round_preview, rounds
        from rom_fixture import apworld

        root = self.root / "rom-flow"
        players = root / "players"
        players.mkdir(parents=True)
        managed = b"First original synthetic dump"
        also_valid = b"Another valid synthetic dump for the first world"
        fallback = b"Second synthetic game's original"
        games = {"fixture_red": ("Fixture Red", (managed, also_valid)), "fixture_blue": ("Fixture Blue", (fallback,))}
        for slug, (game, _) in games.items():
            (players / f"{slug}.yaml").write_text(f"name: {slug}\ngame: {game}\n{game}: {{}}\n", encoding="utf-8")
        local_red = root / "local-red.bin"
        local_blue = self.source / "local-blue.bin"
        self.addCleanup(local_blue.unlink, missing_ok=True)
        local_red.write_bytes(also_valid)
        local_blue.write_bytes(fallback)
        host = self.source / "host.yaml"
        host_configuration = {
            "fixture_red_options": {"rom_file": str(local_red)},
            "fixture_blue_options": {"rom_file": local_blue.name},
        }
        host.write_text(json.dumps(host_configuration), encoding="utf-8")
        with ExitStack() as context:
            for key, value in {
                "AP_SOURCE": self.source, "AP_PYTHON": AP_PYTHON, "DATA": root, "APWORLDS": root / "apworlds",
                "SCHEMAS": root / "schemas", "SESSIONS": root / "sessions", "DB_PATH": root / "hub.db",
            }.items():
                context.enter_context(patch.object(config, key, value))
            context.enter_context(patch.object(ap_bridge, "STATUS_FILE", root / "extract-status.json"))
            app = Flask(__name__)
            app.teardown_appcontext(db.close)
            context.enter_context(app.app_context())
            config.ensure_dirs()
            db.init()
            rounds.migrate()
            for index, (slug, (game, samples)) in enumerate(games.items()):
                ap_bridge.store_apworld(apworld(slug, game, 98765499 + index, *samples))
            self.assertTrue(ap_bridge.extract(), ap_bridge.extract_status().get("log"))
            for slug in ("alttp", "smw", "lufia2ac", "mmbn3", "yoshisisland", "oot", "tloz", "soe"):
                with self.subTest(slug=slug):
                    self.assertEqual(ap_bridge.schema(slug)["rom"]["mode"], "required")
            for slug in ("sm", "smz3", "pokemon_rb", "checksfinder"):
                with self.subTest(slug=slug):
                    self.assertEqual(ap_bridge.schema(slug)["rom"]["mode"], "none")
            status = rom_library.statuses(games)
            self.assertTrue(all(row["fields"][0]["local"] for row in status.values()), status)
            self.assertEqual(status["fixture_red"]["capability"]["executable_settings"], ["executable"])
            with db.transaction() as conn:
                user_id = conn.execute("INSERT INTO users(username,slot_name,is_admin) VALUES ('Fixture','Fixture',1)").lastrowid
            rom_library.upload("fixture_red", "rom_file", status["fixture_red"]["capability"]["revision"],
                               FileStorage(io.BytesIO(managed), filename="my-copy.bin"), user_id)

            local_blue.unlink()
            ok, log, archive = ap_bridge.generate(players, root / "missing", 0, False)
            self.assertFalse(ok)
            self.assertIsNone(archive)
            self.assertIn("Fixture Blue: Keine kompatible Basis-ROM verfügbar", log)
            local_blue.write_bytes(fallback)

            files = [(f"{slug}.yaml", (players / f"{slug}.yaml").read_text(encoding="utf-8")) for slug in games]
            slots = [dict(slot=slug, game=slug, game_name=game, player_id=index, configuration_hash="fixture",
                          game_version=ap_bridge.schema(slug)["version"],
                          apworld_sha256=ap_bridge.schema(slug)["world_sha256"])
                     for index, (slug, (game, _)) in enumerate(games.items(), 1)]
            status = rom_library.statuses(games)
            self.assertTrue(status["fixture_red"]["fields"][0]["stored"])
            self.assertTrue(status["fixture_blue"]["fields"][0]["local"])
            key, runtime = round_preview._inputs(slots, round_preview.yaml_hashes(files), status)
            preview = round_preview._run(1, key, runtime, slots, files, status, round_preview._Probe())
            self.assertEqual(preview, dict(state="ready", counts={slug: 1 for slug in games}))

            ok, log, archive = ap_bridge.generate(players, root / "generated", 0, False)
            self.assertTrue(ok, log)
            with zipfile.ZipFile(archive) as seed:
                self.assertEqual(len(seed.namelist()), 3, seed.namelist())
                for slug in games:
                    name = next(name for name in seed.namelist() if name.endswith(".ap" + slug))
                    with zipfile.ZipFile(io.BytesIO(seed.read(name))) as slot:
                        self.assertEqual(set(slot.namelist()), {"archipelago.json", "delta.bsdiff4"})
                    patch_path = root / f"{slug}.patch"
                    patch_path.write_bytes(seed.read(name))
                    original = root / f"{slug}-test.bin"
                    original.write_bytes(managed if slug == "fixture_red" else fallback)
                    result = root / f"{slug}-result.bin"
                    # The real AP delta encoder/decoder round trips the patch with the expected base.
                    decoded = subprocess.run(
                        [str(AP_PYTHON), "-c", "import bsdiff4,io,pathlib,sys,zipfile;"
                         "original,patch,out=map(pathlib.Path,sys.argv[1:]);"
                         "out.write_bytes(bsdiff4.patch(original.read_bytes(),zipfile.ZipFile(patch).read('delta.bsdiff4')))",
                         str(original), str(patch_path), str(result)], cwd=self.source, capture_output=True, timeout=30)
                    self.assertEqual(decoded.returncode, 0, decoded.stderr)
                    self.assertEqual(result.read_bytes(), original.read_bytes() + b"-patched")
            self.assertEqual(local_red.read_bytes(), also_valid)
            self.assertEqual(local_blue.read_bytes(), fallback)
            self.assertEqual(host.read_text(encoding="utf-8"), json.dumps(host_configuration))

    def test_07_native_alttp_patch_from_local_test_rom(self):
        test_rom = os.environ.get("HUB_AP_TEST_ALTTP_ROM")
        if not test_rom or not Path(test_rom).is_file():
            self.skipTest("HUB_AP_TEST_ALTTP_ROM must point to a lawfully supplied Japanese 1.0 test ROM")

        from hub.integrations import roms
        root = self.root / "alttp-rom"
        players = root / "players"
        output = root / "output"
        working = root / "working"
        for folder in (players, output, working):
            folder.mkdir(parents=True)
        (players / "probe.yaml").write_text("name: ROMProbe\ngame: A Link to the Past\nA Link to the Past: {}\n",
                                          encoding="utf-8")
        original = Path(test_rom).resolve()
        metadata = roms.file_metadata(original)
        shutil.copyfile(original, working / metadata["sha256"])
        plan = dict(blobs=str(working), mappings={}, protected=[metadata],
                    uploads=[dict(metadata, slug="alttp", setting="rom_file", extension=".sfc")])
        plan_path = working / "rom-plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        result = subprocess.run([str(AP_PYTHON), str(PROJECT / "ap_runner.py"), "generate",
                                 "--players", str(players), "--out", str(output),
                                 "--seed", "20261116", "--spoiler", "0", "--rom-plan", str(plan_path)],
                                cwd=self.source, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-5000:])
        archive = next(output.glob("AP_*.zip"))
        with zipfile.ZipFile(archive) as seed:
            patch_file = next(name for name in seed.namelist() if name.endswith(".aplttp"))
            with zipfile.ZipFile(io.BytesIO(seed.read(patch_file))) as slot:
                self.assertIn("delta.bsdiff4", slot.namelist())
        roms.assert_archive_safe(archive, [metadata])
        self.assertEqual(roms.file_metadata(original), metadata)

    def test_group_progression_with_real_cross_world_seed(self):
        from hub import ap_bridge, config, db
        from hub.app import create_app
        from werkzeug.security import generate_password_hash

        root = self.root / 'group-progression'
        players, output = root / 'players', root / 'output'
        players.mkdir(parents=True)
        output.mkdir()
        names = ('GroupA', 'GroupB')
        for name in names:
            (players / f'{name}.yaml').write_text(
                f'name: {name}\ngame: ChecksFinder\nChecksFinder:\n  non_local_items: [Map Width, Map Height, Map Bombs]\n',
                encoding='utf-8')
        env = {key: value for key, value in os.environ.items() if not key.startswith(('HUB_', 'AP_'))}
        env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        generated = subprocess.run(
            [str(AP_PYTHON), str(PROJECT/'ap_runner.py'), 'generate', '--players', str(players),
             '--out', str(output), '--seed', '20261118', '--spoiler', '0'],
            cwd=self.source, env=env, capture_output=True, timeout=180)
        (self.artifacts/'group-generation.log').write_bytes(generated.stdout + generated.stderr)
        self.assertEqual(generated.returncode, 0)
        evidence = json.loads((output/'progression_seed.json').read_text(encoding='utf-8'))
        data = root/'hub-data'
        with patch.multiple(config, DATA=data, DB_PATH=data/'hub.db', SESSIONS=data/'sessions',
                            SCHEMAS=data/'schemas', APWORLDS=data/'apworlds',
                            AP_SOURCE=self.source, AP_PYTHON=AP_PYTHON), patch.object(ap_bridge, 'start_extract'):
            app = create_app()
            app.config.update(TESTING=True)
            with app.app_context():
                slots = []
                for name in names:
                    uid = db.execute('INSERT INTO users(username,slot_name,password_hash) VALUES (?,?,?)',
                                     (name, name, generate_password_hash('p')))
                    slots.append(dict(slot=name, game='checksFinder', game_name='ChecksFinder', player_id=uid))
                sid = db.execute("INSERT INTO sessions(name,created_by,locked) VALUES ('Group progression',?,1)",
                                 (slots[0]['player_id'],))
                snap = dict(race=False, slots=slots, yamls=evidence['yamls'])
                stats = (output/'item_distribution.json').read_text(encoding='utf-8')
                bid = db.execute("INSERT INTO seed_builds(session_id,status,snapshot,stats_json,created_at) "
                                 "VALUES (?,'succeeded',?,?,'today')", (sid, db.dumps(snap), stats))
                hid = db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) "
                                 "VALUES (?,'127.0.0.1',1234,?,'today')", (bid, slots[0]['player_id']))
                uids = {slot['slot']: slot['player_id'] for slot in slots}
                for player in evidence['model']['players']:
                    pid = player['id']
                    missing = [loc['id'] for loc in evidence['model']['locations']
                               if loc['player'] == pid and type(loc['id']) is int]
                    live = dict(slot=pid, team=0, checked=[], missing=missing, received=[])
                    db.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                               (bid, player['name'], hid, uids[player['name']], db.dumps(live), time.time()))
            folder = config.SESSIONS/'_seeds'/str(bid)
            shutil.copytree(players, folder/'players')
            shutil.copytree(output, folder/'output')
            client = app.test_client()
            client.get('/login')

            def post(path, **values):
                with client.session_transaction() as session:
                    csrf = session['_csrf']
                return client.post(path, data=dict(_csrf=csrf, **values))

            self.assertEqual(post('/login', username=names[0], password='p').status_code, 302)
            url = f'/sessions/{sid}/builds/{bid}/progression'
            self.assertEqual(post(url+'/consent', reveal='1').status_code, 200)
            self.assertEqual(client.get(url+'/group').json['counts']['unknown'], 50)
            self.assertEqual(post(url+'/group').status_code, 200)
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                result = client.get(url+'/group').json
                states = {slot['state'] for slot in result['slots']}
                if states == {'ready'} or 'unsupported' in states:
                    break
                if states <= {'idle', 'ready'}:
                    self.assertEqual(post(url+'/group').status_code, 200)
                time.sleep(.25)
            self.assertEqual(states, {'ready'}, result['slots'])
            self.assertEqual(result['counts'], dict(reachable=10, unreachable=40, unknown=0))
            for row in result['rows']:
                self.assertNotEqual(row['finder_slot'], row['recipient_slot'])
                self.assertEqual(row['gain'], dict(checks=1, regions=0))

    def test_05_shared_console_with_real_archipelago_multiserver(self):
        """Real AP seed/server, one reader and two automatically mapped writers."""
        from hub import config,db,ap_bridge,ap_console,recording
        from hub.app import create_app
        from werkzeug.security import generate_password_hash
        root=self.root/'console-protocol';root.mkdir()
        players=root/'players';players.mkdir();output=root/'output';output.mkdir()
        for name in ('NativeA','NativeB'):
            (players/(name+'.yaml')).write_text(f'name: {name}\ngame: ChecksFinder\nChecksFinder: {{}}\n',encoding='utf-8')
        env={k:v for k,v in os.environ.items() if not k.startswith(('HUB_','AP_'))}
        env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        generated=subprocess.run([str(AP_PYTHON),str(PROJECT/'ap_runner.py'),'generate','--players',str(players),
                                  '--out',str(output),'--seed','20261118','--spoiler','0'],cwd=self.source,
                                 env=env,capture_output=True,timeout=180)
        (self.artifacts/'console-generation.log').write_bytes(generated.stdout+generated.stderr)
        self.assertEqual(generated.returncode,0,generated.stderr[-2000:])
        seed=next(output.glob('AP_*.zip'))
        model=json.loads((output/'progression_seed.json').read_text(encoding='utf-8'))['model']
        target=next(location for location in model['locations'] if location['player']==2 and location['item']
                    and location['item']['player']==2 and type(location['item']['id']) is int)
        live_check, missed_check = [location['id'] for location in model['locations'] if location['player']==1
            and location['item'] and location['item']['player']==1 and type(location['id']) is int][:2]
        placed = next(row for row in json.loads((output/'item_placements.json').read_text(encoding='utf-8'))['placements']
                      if row['finder'] == 1 and row['location_id'] == live_check)
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1',0));port=reservation.getsockname()[1]
        data=root/'hub-data'
        overrides=dict(DATA=data,DB_PATH=data/'hub.db',SESSIONS=data/'sessions',SCHEMAS=data/'schemas',
                       APWORLDS=data/'apworlds',AP_SOURCE=self.source,AP_PYTHON=AP_PYTHON)
        with (self.artifacts/'console-native-server.log').open('wb') as log:
            server=subprocess.Popen([str(AP_PYTHON),str(self.source/'MultiServer.py'),str(seed),'--host','127.0.0.1',
                                     '--port',str(port),'--hint_cost','0','--disable_save'],cwd=self.source,env=env,
                                    stdin=subprocess.PIPE,stdout=log,stderr=subprocess.STDOUT)
            try:
                with patch.multiple(config,**overrides),patch.object(ap_bridge,'start_extract'):
                    app=create_app();app.config.update(TESTING=True)
                    with app.app_context():
                        for name in ('SiteA','SiteB'):
                            db.execute('INSERT INTO users(username,slot_name,password_hash) VALUES (?,?,?)',
                                       (name,name,generate_password_hash('p')))
                        sid=db.execute("INSERT INTO sessions(name,created_by,locked) VALUES ('Native console',1,1)")
                        db.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (?,2)',(sid,))
                        snapshot=dict(slots=[dict(slot='NativeA',game='checksFinder',game_name='ChecksFinder',player_id=1),
                                             dict(slot='NativeB',game='checksFinder',game_name='ChecksFinder',player_id=2)])
                        bid=db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at,seed_name,stats_json) VALUES (?,'succeeded',?,'today',?,?)",
                                       (sid,db.dumps(snapshot),seed.stem,(output/'item_distribution.json').read_text(encoding='utf-8')))
                        shutil.copytree(output, config.SESSIONS/'_seeds'/str(bid)/'output')
                        db.execute("INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at) VALUES (?,'127.0.0.1',?,1,'today')",(bid,port))
                        endpoint = db.query('SELECT * FROM hosted_rooms',one=True)
                        db.execute('''INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,transport,automatic,updated_at)
                                      VALUES (?,?,1,'NativeB','saved-reader','ws',1,0)''', (bid,endpoint['id']))
                        reader=recording.ensure(db.query('SELECT * FROM seed_builds',one=True),db.query('SELECT * FROM hosted_rooms',one=True),transport='ws')
                    def wait(predicate):
                        deadline=time.monotonic()+30
                        while time.monotonic()<deadline:
                            if predicate():return
                            self.assertIsNone(server.poll(),'Native AP server stopped unexpectedly')
                            time.sleep(.05)
                        self.fail('Native AP protocol timed out: '+reader.state+' '+reader.error)
                    wait(lambda:reader.state=='connected' and reader.catalog_ready and reader.hint_seen is not None)
                    self.assertEqual((reader.slot_name,reader.slot,reader.uuid), ('NativeA',1,'saved-reader'))
                    self.assertTrue(reader.items_synced)
                    self.assertEqual(reader.received, [])
                    clients=[app.test_client(),app.test_client()]
                    def post(client,path,body):
                        client.get('/login')
                        with client.session_transaction() as session:csrf=session['_csrf']
                        return client.post(path,data=dict(_csrf=csrf,**body))
                    base=f'/sessions/{sid}/builds/{bid}/console'
                    self.assertEqual(post(clients[0],'/login',dict(username='SiteA',password='p')).status_code,302)
                    self.assertEqual(post(clients[1],'/login',dict(username='SiteB',password='p')).status_code,302)
                    progression_url = f'/sessions/{sid}/builds/{bid}/progression'
                    cooperation_url = progression_url + '/cooperation'
                    self.assertEqual(post(clients[0], progression_url+'/consent', dict(reveal='1')).status_code, 200)
                    self.assertEqual(post(clients[0], cooperation_url, dict(action='bookmark', location=live_check)).status_code, 200)
                    self.assertEqual(post(clients[0], cooperation_url, dict(action='create_task', kind='item', slot='NativeA',
                                     item=placed['item_id'], finder=1, location=live_check)).status_code, 200)
                    self.assertEqual(clients[0].get(cooperation_url).json['tasks'][0]['received'], 0)
                    personal_url = base + '/personal'
                    first_visit = clients[0].get(personal_url).json
                    self.assertTrue(first_visit['first'])
                    self.assertEqual(post(clients[0], personal_url, dict(action='seen',
                                     acknowledgement=first_visit['acknowledgement'])).status_code, 200)
                    self.assertEqual(post(clients[0], personal_url, {'action':'preferences','progression.site':'1',
                                     'other.site':'1','requests.site':'1'}).status_code, 200)
                    notice_cursor = clients[0].get(base+'/data?notices=1').json['notice_cursor']
                    def events():
                        return clients[0].get(base+'/data').json['events']
                    self.assertFalse(any('Itemaufzeichnung gestartet' in row['text'] for row in events()))
                    diagnostics = clients[0].get(base+'/data').json['technical_events']
                    self.assertEqual(sum('Itemaufzeichnung gestartet' in row['text'] for row in diagnostics), 1)
                    handshake = dict(cmd='Connect', password=None, game='', name='ArchipeMANU',
                                     uuid='real-protocol-probe', version=dict(major=0,minor=6,build=8,**{'class':'Version'}),
                                     items_handling=0, tags=['Tracker'], slot_data=False)
                    with ap_console.open_socket('127.0.0.1', port, False) as wire:
                        self.assertEqual(json.loads(wire.recv(timeout=5))[0]['cmd'], 'RoomInfo')
                        wire.send(json.dumps([handshake]))
                        refusal, = json.loads(wire.recv(timeout=5))
                        self.assertEqual(refusal['cmd'], 'ConnectionRefused')
                        self.assertIn('InvalidSlot', refusal['errors'])
                        wire.send(json.dumps([{**handshake, 'name':'NativeA', 'game':'ChecksFinder', 'tags':['AP']}]))
                        wait(lambda:any('NativeA (Team #1) playing ChecksFinder has joined' in row['text'] for row in events()))
                        previous = reader.connected_at
                        reader.wire.close(1012)
                        presence = {}
                        deadline = time.monotonic() + 15
                        while presence.keys() != {'Join', 'Part'} and time.monotonic() < deadline:
                            for packet in json.loads(wire.recv(timeout=max(.1, deadline-time.monotonic()))):
                                if ap_console.reader_presence(packet):
                                    presence[packet['type']] = packet
                        self.assertEqual(set(presence), {'Join', 'Part'})
                        self.assertCountEqual(presence['Join']['tags'], ['Tracker', 'ArchipeMANU-Reader', 'ArchipeMANU-Hintergrundleser', 'DeathLink'])
                        self.assertIn('NativeA (Team #1) tracking ChecksFinder has joined', presence['Join']['data'][0]['text'])
                        self.assertNotIn('tags', presence['Part'])
                        self.assertIn('NativeA (Team #1) has stopped tracking the game', presence['Part']['data'][0]['text'])
                        self.assertIn('ArchipeMANU-Hintergrundleser', presence['Part']['data'][0]['text'])
                        wait(lambda: reader.catalog_ready and reader.connected_at > previous and reader.hint_seen is not None)
                    wait(lambda:any('NativeA (Team #1) has left the game' in row['text'] for row in events()))
                    self.assertFalse(any(ap_console.READER_TAGS[1] in row['text'] or row.get('connection_role') == 'reader'
                                         for row in events()))
                    self.assertFalse(any('Itemaufzeichnung unterbrochen' in row['text'] for row in events()))
                    diagnostics = clients[0].get(base+'/data').json['technical_events']
                    self.assertEqual(sum('Itemaufzeichnung unterbrochen' in row['text'] for row in diagnostics), 1)
                    with ap_console.open_socket('127.0.0.1', port, False) as wire:
                        self.assertEqual(json.loads(wire.recv(timeout=5))[0]['cmd'], 'RoomInfo')
                        wire.send(json.dumps([{**handshake, 'name':'NativeB', 'game':'ChecksFinder', 'tags':['AP','DeathLink']}]))
                        def receive(kind):
                            deadline = time.monotonic() + 10
                            while time.monotonic() < deadline:
                                for packet in json.loads(wire.recv(timeout=max(.1, deadline-time.monotonic()))):
                                    if packet.get('type')==kind or packet.get('cmd')==kind:
                                        return packet
                            self.fail(f'No real AP packet for {kind}')
                        receive('Connected')
                        # Only disposable test clients send bounces. The Hub reader receives only.
                        death_url = f'/sessions/{sid}/builds/{bid}/live/deathlinks'
                        def deaths():
                            return clients[0].get(death_url).json
                        bounce = dict(cmd='Bounce', tags=['DeathLink'],
                                      data=dict(source='NativeB',time=1800000000.125,cause='NativeB fell'))
                        with ap_console.open_socket('127.0.0.1',port,False) as other:
                            json.loads(other.recv(timeout=5))
                            other.send(json.dumps([{**handshake, 'name':'NativeA','game':'ChecksFinder',
                                                    'uuid':'other-game-client','tags':['DeathLink']}]))
                            def other_receive(cmd):
                                deadline=time.monotonic()+10
                                while time.monotonic()<deadline:
                                    for packet in json.loads(other.recv(timeout=5)):
                                        if packet.get('cmd')==cmd:return packet
                                self.fail('Missing second recipient packet: '+cmd)
                            other_receive('Connected')
                            def slot_presence(client, name):
                                return client.get(base + '/data').json['slot_status'].get(name, {})
                            wait(lambda: slot_presence(clients[0], 'NativeA').get('state') == 'connected')
                            self.assertIn('joined_at', slot_presence(clients[0], 'NativeA'))
                            self.assertEqual(slot_presence(clients[1], 'NativeA'), {'state': 'connected'})
                            other.send(json.dumps([dict(cmd='ConnectUpdate', tags=[])]))
                            wait(lambda: any(row.get('packet_type') == 'TagsChanged' and 'NativeA' in row['text']
                                             for row in events()))
                            self.assertEqual(slot_presence(clients[0], 'NativeA')['state'], 'connected')
                            other.send(json.dumps([dict(cmd='ConnectUpdate', tags=['DeathLink'])]))
                            with ap_console.open_socket('127.0.0.1', port, False) as second:
                                json.loads(second.recv(timeout=5))
                                second.send(json.dumps([{**handshake, 'name': 'NativeA', 'game': 'ChecksFinder',
                                                         'uuid': 'second-game-client', 'tags': ['AP']}]))
                                deadline = time.monotonic() + 8
                                while time.monotonic() < deadline:
                                    if any(packet.get('cmd') == 'Connected' for packet in json.loads(second.recv(timeout=5))):
                                        break
                                else:
                                    self.fail('Second native game client could not connect')
                            wait(lambda: any(row.get('packet_type') == 'Part' and 'NativeA' in row['text'] for row in events()))
                            self.assertEqual(slot_presence(clients[0], 'NativeA')['state'], 'connected')
                            start = time.time()
                            other.send(json.dumps([dict(cmd='LocationChecks', locations=[live_check])]))
                            def delivery(location):
                                return next((row for row in events() if row.get('delivery', {}).get('location', {}).get('id') == location), None)
                            wait(lambda: (row := delivery(live_check)) and row.get('receipt_index') == 0)
                            wait(lambda: clients[0].get(cooperation_url+'?view=checks').json['checks'][0]['status'] == 'checked')
                            confirmed = clients[0].get(cooperation_url).json['tasks'][0]
                            self.assertEqual((confirmed['found'], confirmed['received'], confirmed['status']), (1, 1, 'open'))
                            notices = clients[0].get(base+'/data', query_string={'notices':'1',
                                **{'notice_'+key: value for key, value in notice_cursor.items()}}).json
                            self.assertIn('requests', {row['kind'] for row in notices['notice_events']})
                            self.assertEqual(sum(row['kind'] in ('progression','other') for row in notices['notice_events']), 1)
                            self.assertEqual(clients[0].get(personal_url).json['counts']['requests'], 1)
                            original = delivery(live_check)
                            self.assertEqual(original['source'], 'live')
                            self.assertGreaterEqual(original['at'], start)
                            self.assertIsNone(original['found_at'])
                            wire.send(json.dumps([bounce]))
                            self.assertEqual(receive('Bounced')['data'],bounce['data'])
                            self.assertEqual(other_receive('Bounced')['data'],bounce['data'])
                            wait(lambda:deaths()['total']==1)
                            wire.send(json.dumps([bounce,bounce]))
                            receive('Bounced');receive('Bounced')
                            other.send(json.dumps([{**bounce,'data':dict(source='NativeA',time=1800000000.125)}]))
                            receive('Bounced')
                            wait(lambda:deaths()['total']==2)
                            self.assertCountEqual(deaths()['ranking'],[dict(slot='NativeA',count=1),dict(slot='NativeB',count=1)])
                            wire.send(json.dumps([{**bounce,'data':dict(source='In-game character',time=1800000001)}]))
                            receive('Bounced')
                            wait(lambda:deaths()['total']==3)
                            previous=reader.connected_at
                            with patch.object(ap_console,'RETRY_BASE',2):
                                reader.wire.close(1012)
                                wait(lambda:reader.state!='connected')
                                gap_start = time.time()
                                other.send(json.dumps([dict(cmd='LocationChecks',locations=[missed_check])]))
                                other_receive('RoomUpdate')
                                wire.send(json.dumps([{**bounce,'data':dict(source='Missed while offline',time=1800000002)}]))
                                receive('Bounced')
                            wait(lambda:reader.state=='connected' and reader.connected_at>previous and reader.hint_seen is not None)
                            self.assertEqual(slot_presence(clients[0], 'NativeA')['state'], 'stale')
                            wait(lambda: delivery(missed_check) is not None)
                            recovered = delivery(missed_check)
                            self.assertEqual(recovered['receipt_index'], 1)
                            self.assertEqual(recovered['source'], 'received_items')
                            self.assertEqual(clients[0].get(personal_url).json['synchronized'], 1)
                            self.assertIsNone(recovered['found_at'])
                            self.assertGreaterEqual(recovered['synchronized_at'], gap_start)
                            self.assertEqual(original, delivery(live_check))
                            self.assertEqual(sum(row['kind']=='items' for row in events()), 2)
                            wire.send(json.dumps([bounce,{**bounce,'data':dict(source='NativeB',time=1800000003)}]))
                            receive('Bounced');receive('Bounced')
                            wait(lambda:deaths()['total']==4)
                            self.assertEqual(deaths()['ranking'][0],dict(slot='NativeB',count=2))
                            self.assertEqual(deaths()['unresolved'],[dict(source='In-game character',count=1)])
                            self.assertGreaterEqual(deaths()['gap_count'],1)
                            self.assertEqual(clients[1].get(death_url).json['total'],4)
                            wire.send(json.dumps([dict(cmd='Say',text='!alias NativeAlias')]))
                            wait(lambda:reader.deathlink_aliases.get(2)=='NativeAlias (NativeB)')
                            wire.send(json.dumps([{**bounce,'data':dict(source='NativeAlias (NativeB)',time=1800000004)}]))
                            receive('Bounced')
                            wait(lambda:deaths()['total']==5)
                            self.assertEqual(deaths()['ranking'][0],dict(slot='NativeB',count=3))
                            wire.send(json.dumps([dict(cmd='Say',text='!alias')]))
                            wait(lambda:reader.deathlink_aliases.get(2)=='NativeB')
                            self.report.append(dict(protocol='real MultiServer DeathLink',recipients=3,recorded=5,
                                                    deduplicated=True,reconnect_gap=True,unresolved=1))
                        item_name=target['item']['name']
                        invalid='ThisIsNotARealChecksFinderItemABCXYZ'
                        for text, result in ((f'!hint {item_name}','Hint'), (f'!hint {invalid}','CommandResult'),
                                             ('!players','CommandResult')):
                            wire.send(json.dumps([dict(cmd='Say',text=text)]))
                            reply=receive(result)
                            if text.endswith(invalid):
                                external_error=reply['data'][0]['text']
                        wire.send(json.dumps([dict(cmd='Say',text=None)]))
                        receive('InvalidPacket')
                        wait(lambda:any(row.get('packet_type')=='CommandResult' for row in events()))
                        expected_hint=f"[Hint]: NativeB's {item_name} is at {target['name']} in NativeB's World"
                        for client in clients:
                            self.assertFalse(any(row.get('packet_type') == 'Hint' for row in client.get(base+'/data').json['events']))
                            self.assertEqual(post(client, personal_url, dict(action='hints', mode='all')).status_code, 200)
                            rows=client.get(base+'/data').json['events']
                            hint, = [row for row in rows if row.get('packet_type')=='Hint' and row['text']==expected_hint]
                            request, = [row for row in rows if row['text']==f'NativeB: !hint {item_name}']
                            roster, = [row for row in rows if row.get('packet_type')=='CommandResult']
                            self.assertEqual(hint['visibility'], 'team')
                            self.assertEqual(roster['visibility'], 'team')
                            self.assertLess(request['id'], hint['id'])
                            self.assertLess(hint['id'], roster['id'])
                            self.assertFalse(any(row['text']==external_error or row.get('packet_type')=='InvalidPacket'
                                                 for row in rows))
                        self.assertEqual(sum(value.thread.is_alive() for value in ap_console._clients.values()),1)
                        # Complete one goal while the reader is offline. The live
                        # event cannot be recovered, but the verified slot status can.
                        previous = reader.connected_at
                        with patch.object(ap_console, 'RETRY_BASE', 3):
                            reader.wire.close(1012)
                            wait(lambda: reader.state != 'connected')
                            wire.send(json.dumps([dict(cmd='StatusUpdate', status=30)]))
                            receive('Goal')
                        round_summary = f'/sessions/{sid}/builds/{bid}/live/data?summary=1'
                        wait(lambda: reader.connected_at > previous and
                             any(player['name'] == 'NativeB' and player['goal'] is True
                                 for player in clients[0].get(round_summary).json['players']))
                        with ap_console.open_socket('127.0.0.1', port, False) as native:
                            json.loads(native.recv(timeout=5))
                            native.send(json.dumps([{**handshake, 'name': 'NativeA', 'game': 'ChecksFinder',
                                                     'uuid': 'native-goal-client', 'tags': ['AP']}]))
                            wait(lambda: slot_presence(clients[0], 'NativeA').get('state') == 'connected')
                            native.send(json.dumps([dict(cmd='StatusUpdate', status=30)]))
                            wait(lambda: clients[0].get(round_summary).json['goals_reached'])
                        with app.app_context():
                            self.assertIsNone(db.query('SELECT completed_at FROM seed_builds WHERE id=?', (bid,), one=True)['completed_at'])
                    for client,slot in zip(clients,('NativeA','NativeB')):
                        self.assertEqual(post(client,base+'/command',dict(text=f'/hint {invalid}')).status_code,202)
                        wait(lambda:any(row.get('packet_type')=='CommandResult' and row.get('actor',{}).get('slot')==slot
                                        for row in client.get(base+'/data').json['events']))
                        self.assertTrue(any(row['text']==external_error and row['visibility']=='personal'
                                            for row in client.get(base+'/data').json['events']))
                    own=[{row['id'] for row in client.get(base+'/data').json['events'] if row['visibility']=='personal'} for client in clients]
                    self.assertFalse(own[0]&own[1])
                    self.assertEqual(post(clients[1],base+'/command',dict(text='native shared chat')).status_code,202)
                    wait(lambda:any('native shared chat' in row['text'] for row in clients[0].get(base+'/data').json['events']))
                    for client in clients:
                        chat=[row for row in client.get(base+'/data').json['events'] if 'native shared chat' in row['text'] and row['kind']=='chat']
                        self.assertEqual(len(chat),1);self.assertEqual(chat[0]['visibility'],'team')
                    self.assertEqual(sum(value.thread.is_alive() for value in ap_console._clients.values()),3)
                    with self.assertRaises(ValueError):reader.handle_command('forbidden')
                    from hub.services import round_comparison, round_recap
                    with app.app_context():
                        finished = datetime.now(timezone.utc).isoformat()
                        db.execute('UPDATE seed_builds SET completed_at=? WHERE id=?', (finished, bid))
                        archived = db.query('SELECT * FROM seed_builds WHERE id=?', (bid,), one=True)
                        reference = db.execute("""INSERT INTO seed_builds(session_id,status,snapshot,created_at,completed_at)
                            VALUES (?,'succeeded',?,'2026-01-01',?)""", (sid, archived['snapshot'], finished))
                        user = db.query('SELECT * FROM users WHERE id=1', one=True)
                        history = round_recap.personal_history(user)
                        self.assertEqual((history['total'], history['played']), (2,1))
                        comparison = round_comparison.compare(user, archived, [str(bid),str(reference)])
                        observed, missing = comparison['columns']
                        self.assertTrue(observed['gap'])
                        self.assertGreaterEqual(observed['deaths'], 3)
                        self.assertIsNone(missing['deaths'])
                        self.assertIsNone(missing['checks'])
                        self.assertEqual(observed['checks'], round_recap.presentation(archived)['summary']['checks'])
                    self.report.append(dict(game='ChecksFinder x2',protocol='real MultiServer',readers=1,authorized_writers=2,
                                            shared_hint_and_roster=True, private_replies=True,
                                            neutral_slot_rejected=True, real_same_slot_join_and_part=True))
            finally:
                ap_console.stop_all()
                server.terminate()
                try:server.wait(5)
                except subprocess.TimeoutExpired:server.kill();server.wait(5)
                if server.stdin:server.stdin.close()
