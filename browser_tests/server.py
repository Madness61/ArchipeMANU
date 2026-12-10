"""Ephemeral HTTP server with real Flask routes and mock AP extraction/generation.

This entry point refuses all roots except a marked OS temporary directory. It
never attaches to an existing server, imports an APWorld, or runs ap_runner.py.
"""
import argparse
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import tempfile
import time
import zipfile

from .fixtures import GAME, SLUG, PASSWORD, ROOT_MARKER, schema, world_bytes


def checked_root(path):
    root = Path(path)
    resolved = root.resolve()
    if (not root.is_absolute() or root.is_symlink() or resolved.parent != Path(tempfile.gettempdir()).resolve()
            or not resolved.name.startswith("archipemanu-browser-")
            or not (resolved/".browser-test-root").is_file()
            or (resolved/".browser-test-root").read_text(encoding="utf-8") != ROOT_MARKER):
        raise ValueError("Browser server requires a marked, disposable OS temporary directory.")
    return resolved


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root",required=True)
    parser.add_argument("--port",type=int,default=0)
    args = parser.parse_args()
    root = checked_root(args.root)
    # Set every runtime path BEFORE importing the application or config module.
    os.environ.update(HUB_DATA=str(root), AP_HOME=str(root/"ap"), AP_SOURCE=str(root/"ap"/"source"),
                      AP_PYTHON=str(root/"ap"/"not-an-executable"), HUB_PASSWORD="",
                      HUB_COOKIE_SECURE="0",HUB_TRUSTED_APWORLDS="1")
    from werkzeug.serving import make_server
    from werkzeug.security import generate_password_hash
    import yaml
    from hub import ap_bridge, config, db, stats, yamlgen
    from hub.app import create_app

    for path in (config.DATA,config.DB_PATH.parent,config.APWORLDS,config.SCHEMAS,config.SESSIONS,config.AP_SOURCE):
        if not path.resolve().is_relative_to(root):
            raise RuntimeError("Test isolation violation")
    config.ensure_dirs()
    config.AP_SOURCE.mkdir(parents=True,exist_ok=True)
    (config.AP_SOURCE / "Generate.py").write_text("# Browser fixture: --skip_output", encoding="utf-8")
    if not (config.SCHEMAS/'index.json').exists():
        (config.SCHEMAS/"index.json").write_text(json.dumps({"games":{},"failed":{},"ap_version":"0.6.8"}),encoding="utf-8")
    allowed = {hashlib.sha256(world_bytes(v)).hexdigest():v for v in ("1.0.0","1.1.0")}

    def mock_extract(args,timeout,*,control=None,workspace=None):
        if args[0] == "round-preview":
            out = Path(args[args.index("--out") + 1])
            players = Path(args[args.index("--players") + 1])
            assert control and workspace.is_relative_to(root / "check_previews" / "_work")
            assert out.is_relative_to(workspace.parent) and players.is_relative_to(workspace.parent)
            documents = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in players.glob("*.yaml")]
            counts = [dict(slot=doc["name"], game=doc["game"], checks=2) for doc in documents]
            (out / "round_preview.json").write_text(json.dumps(counts), encoding="utf-8")
            (root / "round-preview-calls.json").write_text(json.dumps(documents), encoding="utf-8")
            return True, "Test-only preview. No APWorld executed."
        if args[0] == "preview":
            out=Path(args[args.index("--out")+1])
            players=Path(args[args.index("--players")+1])
            if not out.resolve().is_relative_to(root) or not players.resolve().is_relative_to(root):
                raise RuntimeError("Preview escaped disposable test root")
            doc=yaml.safe_load((players/'standard.yaml').read_text(encoding='utf-8'))
            assert doc['game']==GAME
            (out/'check_preview.json').write_text(json.dumps(dict(source='archipelago_standard_probe',game=GAME,checks=2,seed=20261110)),encoding='utf-8')
            (root/'check-preview-calls.txt').write_text('test-only preview',encoding='utf-8')
            return True,"Test-only count; no real APWorld executed."
        if args[0] != "extract":
            raise RuntimeError("No real Archipelago subprocess is allowed in browser tests")
        out = Path(args[args.index("--out")+1])
        if not out.resolve().is_relative_to(root):
            raise RuntimeError("Extraction path escaped test root")
        out.mkdir(parents=True)
        index = {"games":{},"failed":{},"ap_version":"0.6.8"}
        for file in config.APWORLDS.glob("*.apworld"):
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            if digest not in allowed:
                return False,"Only the known inert browser-test APWorld is accepted"
            version = allowed[digest]
            (out/f"{SLUG}.json").write_text(json.dumps(schema(version)),encoding="utf-8")
            index["games"][SLUG] = {"game":GAME,"version":version,"custom":True}
        # Exercise the real queued/running status and browser refresh behavior.
        time.sleep(0.25)
        (out/"index.json").write_text(json.dumps(index),encoding="utf-8")
        logging.info("MOCK schema extraction: %s games",len(index["games"]))
        return True,"Mock extraction of known inert APWorld; no Python world code executed."

    def mock_generate(players,out,spoiler,race,expected_worlds=None,rom_uploads=None,*,control):
        from hub.integrations import generation_process
        control.start()
        if not players.resolve().is_relative_to(root) or not out.resolve().is_relative_to(root):
            raise RuntimeError("Generator path escaped test root")
        for module,digest in (expected_worlds or {}).items():
            assert module == SLUG and digest in allowed
            assert hashlib.sha256((config.APWORLDS/f"{module}.apworld").read_bytes()).hexdigest() == digest
        documents = []
        payloads = {}
        for file in sorted(players.glob("*.yaml")):
            payloads[file.name] = file.read_text(encoding="utf-8")
            document = yaml.safe_load(payloads[file.name])
            assert document["game"] == GAME
            assert not yamlgen.validate_values(schema("1.0.0"),document[GAME])
            documents.append(document)
        assert documents
        with (root/"generation_calls.jsonl").open("a",encoding="utf-8") as log:
            log.write(json.dumps({"yamls":payloads,"spoiler":spoiler,"race":race})+"\n")
        stage_path = root / 'generation-stage.json'
        stage = json.loads(stage_path.read_text(encoding='utf-8')) if stage_path.exists() else {}
        (control.root / 'generation-events').write_text('prepare\ngenerate\n', encoding='ascii')
        if control.cancelled.wait(min(8, max(0, stage.get('delay', 0)))):
            (out / 'AP_INCOMPLETE.zip').write_bytes(b'partial')
            raise generation_process.GenerationError('cancelled')
        if stage.get('fail'):
            with (control.root / 'generation-events').open('a', encoding='ascii') as events:
                events.write('rom_missing_error\n')
            (control.root / 'generator.log').write_text('Synthetic private diagnostic output', encoding='utf-8')
            raise generation_process.GenerationError('rom_missing_error')
        slots = [{"id":i,"name":doc["name"],"game":GAME} for i,doc in enumerate(documents,1)]
        placements,details = [],[]
        for slot in slots:
            for offset,(item,kind,recipient) in enumerate([
                ("Key","progression",slot["id"]%len(slots)+1),
                ("Potion","useful",slot["id"]%len(slots)+1),
            ]):
                placements.append((slot["id"],recipient,kind))
                details.append({"finder":slot["id"],"recipient":recipient,"category":kind,
                                "item_id":offset+1,"location_id":slot["id"]*10+offset,
                                "item":item,"location":"Chest" if offset==0 else "Boss"})
            if stage.get("large_finder_seed"):
                catalog = [("Progressive Glove", "progression"), ("Greater Tao Fruit", "useful"),
                           ("Rupees (20)", "filler"), ("Ice Trap", "trap")]
                for index in range(240):
                    item_index = index % len(catalog)
                    item, kind = catalog[item_index]
                    recipient = slot["id"] if index % 8 < 4 else slot["id"] % len(slots) + 1
                    placements.append((slot["id"], recipient, kind))
                    details.append(dict(finder=slot["id"], recipient=recipient, category=kind, item_id=100+item_index,
                                        location_id=1000+index, item=item,
                                        location=f"Ancient Foundry (Monitoring): Upper Platform Chest {index+1:03}"))
        if not race:
            distribution = stats.aggregate_placements(slots,placements)
            (out/"item_distribution.json").write_text(json.dumps(distribution),encoding="utf-8")
            (out/"item_placements.json").write_text(json.dumps({"source":distribution["source"],"placements":details}),encoding="utf-8")
        archive = out/"AP_BROWSER_TEST.zip"
        with zipfile.ZipFile(archive,"w") as z:
            z.writestr("AP_BROWSER_TEST.archipelago",b"Mock seed; not a playable multiworld")
            for name,text in payloads.items():
                z.writestr("configs/"+name,text.encode("utf-8"))
            for slot in slots:
                patch_data=io.BytesIO()
                with zipfile.ZipFile(patch_data,'w') as patch_archive:
                    patch_archive.writestr('archipelago.json',json.dumps(dict(game=GAME,player=slot['id'],player_name=slot['name'])))
                z.writestr(f"{slot['name']}.aptest",patch_data.getvalue())
        logging.info("MOCK generated %s with %s slots",archive.name,len(slots))
        return True,"Simulated browser-test generation, no Archipelago worker used.",archive

    ap_bridge._run = mock_extract
    ap_bridge.generate = mock_generate
    # Empty schema cache already exists, so startup cannot launch extraction.
    ap_bridge.ap_ready = lambda: True
    # WebHost fixtures: external network access is never used.
    from types import SimpleNamespace
    from email.utils import formatdate
    from hub import ap_console, live_api, live_store
    def live_stage():
        path = root / "live-stage.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    live_store.time = SimpleNamespace(time=lambda: time.time() + live_stage().get("offset", 0))
    native_socket = ap_console.open_socket
    def local_socket(host, port, secure):
        # Official-host port rotation tests still use only local protocol servers.
        if host == 'archipelago.gg' and port in live_stage().get('local_ports', []):
            host = '127.0.0.1'
        if host != '127.0.0.1':
            raise ValueError('Browser tests cannot connect to an external AP server.')
        return native_socket(host, port, secure)
    ap_console.open_socket = local_socket
    def mock_webhost(endpoint, identifier):
        stage = live_stage()
        if stage.get("fail"):
            raise live_api.APIError("Die Archipelago-API ist vorübergehend nicht erreichbar.")
        if identifier not in ("AAECAwQFBgcICQoLDA0ODw", "EBESExQVFhcYGRobHB0eHw"):
            raise live_api.APIError("Unbekannter Testraum.", "not_found")
        with (root / "live-api-calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"endpoint": endpoint, "identifier": identifier}) + "\n")
        advanced = bool(stage.get("advance"))
        payloads = {
            "room_status": {"tracker": "EBESExQVFhcYGRobHB0eHw", "players": [["Alice", GAME], ["Bob", GAME]],
                            "last_port": stage.get('port',38281),
                            "last_activity": formatdate(time.time() - (7300 if stage.get('paused') else 0), usegmt=True),
                            "timeout": 7200},
            "static_tracker": {
                "groups": [], "player_game": [{"team": 0, "player": p, "game": GAME} for p in (1, 2)],
                "player_locations_total": [{"team": 0, "player": p, "total_locations": 5} for p in (1, 2)]},
            "tracker": {
                "aliases": [{"team": 0, "player": p, "alias": None} for p in (1, 2)],
                "player_checks_done": [{"team": 0, "player": 1, "locations": [1001, 1002] if advanced else [1001]},
                                       {"team": 0, "player": 2, "locations": [2001]}],
                "player_items_received": [
                    {"team": 0, "player": 1, "items": [[501, 2001, 2, 1]]},
                    {"team": 0, "player": 2, "items": [[502, 1001, 1, 2], [503, 1002, 1, 0]] if advanced else [[502, 1001, 1, 2]]}],
                "player_status": [{"team": 0, "player": 1, "status": 20},
                                  {"team": 0, "player": 2, "status": 30 if advanced else 20}],
                "activity_timers": [], "connection_timers": [],
                "hints": [{"spoiler": "SECRET FUTURE LOCATION"}]},
        }
        if stage.get('unknown_goal'):
            payloads['tracker']['player_status']=payloads['tracker']['player_status'][1:]
        return live_api.sanitize(endpoint, payloads[endpoint])
    live_api.fetch = mock_webhost
    def mock_wake(identifier):
        with (root / "live-api-calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"endpoint": "wake", "identifier": identifier}) + "\n")
    live_api.wake_room = mock_wake
    live_api.reachable = lambda port, seed: not live_stage().get('paused') and port in live_stage().get('local_ports', [])
    app = create_app()
    with app.app_context():
        db.execute("INSERT OR IGNORE INTO users(username,slot_name,is_admin,password_hash) VALUES ('TestAdmin','TestAdmin',1,?)",
                   (generate_password_hash(PASSWORD,method="scrypt"),))
    from hub import recording
    recording.start_supervisor()
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s",force=True)
    server = make_server("127.0.0.1",args.port,app,threaded=True)
    (root/"ready.json").write_text(json.dumps({"url":f"http://127.0.0.1:{server.server_port}"}),encoding="utf-8")
    logging.info("Isolated browser test server started; all state is disposable")
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
