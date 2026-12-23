"""Exercise live snapshots, permissions and an isolated restore through the hub."""
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from hub import ap_bridge, apworld_library, config, db, runtime
from hub.app import create_app
from hub.restore_backup import restore
from hub.host_transfer import generate_key, import_archive
from hub.services import artifact_changes, backups
from hub.services.backup_format import InvalidBackup, readonly
from hub.services.console_journal import record
from test_apworld_library import make_world
import test_mvp as fixtures


class BackupTests(unittest.TestCase):
    tearDown = fixtures.MVPTests.tearDown
    post = fixtures.MVPTests.post

    def setUp(self):
        fixtures.MVPTests.setUp(self)
        ap_source = self.path / "isolated-ap"
        ap_source.mkdir()
        for patcher in (
            patch.dict(os.environ, {"HUB_BACKUP_DIR": ""}),
            patch.object(config, "AP_SOURCE", ap_source),
        ):
            patcher.start()
            self.patches.append(patcher)
        self.post("/login", {"username": "Host"})
        self.client.get("/admin")  # Also exercises the existing APWorld DB initialization.
        self.assertEqual(self.client.get("/admin/backups/status").json["phase"], "ready")

    def file(self, name, data):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def finished(self, phase="success"):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status = self.client.get("/admin/backups/status").json
            if status["phase"] not in backups.ACTIVE:
                self.assertEqual(status["phase"], phase, status)
                # The worker may still be removing its private staging directory.
                try:
                    with backups._lock(backups.location()):
                        return status
                except backups.Busy:
                    pass
            time.sleep(0.02)
        self.fail("Backup job did not finish")

    def fixtures(self):
        player = self.app.test_client()
        self.post("/login", {"username": "Player"}, client=player)
        old = apworld_library.store(make_world(b"# fixture_old"))
        world = apworld_library.store(make_world(b"# fixture_current"))
        community_yaml = b"name: Example\ngame: Test World\nTest World: {}\n"
        self.file(f"community/{world['sha256']}/options.yaml", community_yaml)
        original = b"name: Host\ngame: Test World\nTest World:\n  difficulty: 4\n"
        self.file("sessions/_seeds/1/players/Host.yaml", original)
        output = self.file("sessions/_seeds/1/output/AP_TEST.zip", b"")
        with ZipFile(output, "w") as seed:
            seed.writestr("AP_TEST.archipelago", b"synthetic seed")
            seed.writestr("AP_TEST.aptest", b"synthetic patch")
        rom = b"synthetic test data only" * 100
        sha = hashlib.sha256(rom).hexdigest()
        self.file(f"roms/{sha}", rom)
        self.file("roms/.upload-incomplete", b"temporary ROM")
        self.file("sessions/_seeds/1/rom-work/base.bin", b"temporary ROM")
        self.file("sessions/_seeds/1/process-work/process", b"temporary PID")
        self.file("sessions/_seeds/2/output/AP_PARTIAL.zip", b"incomplete")
        self.file("sessions/_seeds/2/players/Host.yaml", original)
        self.file("schemas.new/Test.json", b"temporary")
        self.file("check_previews/_work/scratch/seed.zip", b"temporary")
        self.file("check_previews/cached.json", b"{}")
        self.file("isolated-ap/host.yaml", b"server_options: {}\n")
        self.file("isolated-ap/custom_worlds/manual.apworld", make_world(module="manual"))
        self.file("isolated-ap/Utils.py", b'__version__ = "0.6.8"\n')
        self.file("_backups/archipemanu-backup.zip", b"excluded older file")
        with self.app.app_context():
            db.execute("INSERT INTO templates(game,name,created_by,shared) VALUES ('test_world','Private Test',1,0)")
            db.execute("INSERT INTO templates(game,name,created_by,shared) VALUES ('test_world','Shared Test',2,1)")
            db.execute("INSERT INTO sessions(name,created_by,locked) VALUES ('History',1,1)")
            db.execute("INSERT INTO entries(session_id,user_id,game,selected_apworld_sha) VALUES (1,1,'test_world',?)",
                       (world["sha256"],))
            snapshot = dict(version=3, slots=[dict(player_id=1, slot="Host", game="test_world",
                           game_name="Test World", apworld_sha256=world["sha256"])],
                           yamls={"Host.yaml": hashlib.sha256(original).hexdigest()})
            db.execute("""INSERT INTO seed_builds(session_id,status,snapshot,zip_name,seed_name,stats_json,created_at)
                          VALUES (1,'succeeded',?,'AP_TEST.zip','AP_TEST',?,CURRENT_TIMESTAMP)""",
                       (db.dumps(snapshot), db.dumps({"items": {"Test World": 42}})))
            db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at) VALUES (1,'failed','{}',CURRENT_TIMESTAMP)")
            db.execute("INSERT INTO rom_files VALUES (?,?,?,?,?)", (sha, "m", "hm", sha, len(rom)))
            db.execute("""INSERT INTO game_roms(slug,setting,sha256,filename,extension,uploader)
                          VALUES ('test_world','rom',?,'fixture.bin','.bin','Host')""", (sha,))
            db.execute("""INSERT INTO community_games(sha256,module,display_name,created_by,yaml_file,yaml_sha256)
                          VALUES (?,'test_world','Test World',1,?,?)""",
                       (world["sha256"], world["sha256"], hashlib.sha256(community_yaml).hexdigest()))
            record(config.DB_PATH, 1, None, "chat", {"text": "Restored console message"})
            db.execute("""INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,cause,observed_at)
                          VALUES (1,'example','Test','Host',0,'Test cause',0)""")
            db.execute("""INSERT INTO check_bookmarks(build_id,user_id,slot,location_id,mark,note,created_at)
                          VALUES (1,1,'Host',10,'tried','Private checkpoint',0)""")
            task = db.execute("""INSERT INTO round_tasks(build_id,created_by,slot,kind,title,created_at)
                                 VALUES (1,1,'Host','free','Shared task',0)""")
            db.execute("INSERT INTO round_task_comments(task_id,user_id,note,created_at) VALUES (?,2,'Shared note',0)", (task,))
            db.execute("INSERT INTO round_visits(build_id,user_id,seen_at,cursor,progress) VALUES (1,1,1,?,?)",
                       (db.dumps({'events': 4, 'deaths': 3, 'analysis': 0}), db.dumps({'checks': {'Host': 2}})))
        return original, output, rom, sha, old, world

    def test_round_trip_with_live_journal_and_real_http_reads(self):
        original, output, rom, sha, old, world = self.fixtures()
        with closing(sqlite3.connect(config.DB_PATH)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            writer.execute("INSERT INTO game_defaults VALUES ('in_flight','default')")
            self.assertEqual(self.post("/admin/backups", {}).status_code, 302)
            job = self.finished()
            writer.commit()
        path = backups.location() / job["id"] / backups.ARCHIVE
        with tempfile.TemporaryDirectory() as isolated:
            target = Path(isolated) / "restored"
            manifest = restore(path, target)
            archived = manifest["files"]
            self.assertIn(f"data/apworlds/_versions/{old['sha256']}.apworld", archived)
            self.assertIn("ap-config/settings-0/host.yaml", archived)
            self.assertIn("ap-config/custom_worlds/manual.apworld", archived)
            self.assertNotIn("data/isolated-ap/Utils.py", archived)
            self.assertIn("data/check_previews/cached.json", archived)
            self.assertIn("data/sessions/_seeds/2/players/Host.yaml", archived)
            self.assertFalse(any("rom-work" in name or "process-work" in name or "AP_PARTIAL" in name
                                 or name.startswith("data/_backups/") or name.endswith(("-wal", "-shm"))
                                 or ".upload-" in name or "schemas.new" in name or "/_work/" in name for name in archived))
            new_data = target / "data"
            self.assertEqual((new_data / "secret.key").read_bytes(), (self.path / "secret.key").read_bytes())
            self.assertEqual((new_data / "roms" / sha).read_bytes(), rom)
            self.assertEqual((new_data / "sessions/_seeds/1/players/Host.yaml").read_bytes(), original)
            with closing(readonly(new_data / "hub.db")) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT name,shared FROM templates ORDER BY id").fetchall(),
                                 [("Private Test", 0), ("Shared Test", 1)])
                self.assertEqual(conn.execute("SELECT selected_apworld_sha FROM entries").fetchone()[0], world["sha256"])
                self.assertEqual(conn.execute("SELECT sha256 FROM game_roms").fetchone()[0], sha)
                self.assertEqual(json.loads(conn.execute("SELECT stats_json FROM seed_builds WHERE id=1").fetchone()[0]),
                                 {"items": {"Test World": 42}})
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM deathlink_events").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT mark,note FROM check_bookmarks").fetchone(), ('tried', 'Private checkpoint'))
                self.assertEqual(conn.execute("SELECT title FROM round_tasks").fetchone()[0], 'Shared task')
                self.assertEqual(conn.execute("SELECT note FROM round_task_comments").fetchone()[0], 'Shared note')
                self.assertEqual(db.loads(conn.execute("SELECT cursor FROM round_visits").fetchone()[0])['events'], 4)
                self.assertIsNone(conn.execute("SELECT 1 FROM game_defaults WHERE game='in_flight'").fetchone())
            with ExitStack() as stack:
                for key, path in dict(DATA=new_data, DB_PATH=new_data / "hub.db", APWORLDS=new_data / "apworlds",
                                      SCHEMAS=new_data / "schemas", SESSIONS=new_data / "sessions").items():
                    stack.enter_context(patch.object(config, key, path))
                restored = create_app().test_client()
                restored.get("/login")
                with restored.session_transaction() as session:
                    csrf = session["_csrf"]
                login = restored.post("/login", data={"username": "Host", "password": fixtures.TEST_PASSWORD, "_csrf": csrf})
                self.assertEqual(login.status_code, 302)
                with restored.get("/sessions/1/builds/1/download") as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data, output.read_bytes())
                with restored.get(f"/games/community/{world['sha256']}/yaml") as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(b"name: Example", response.data)
                console = restored.get("/sessions/1/builds/1/console/data?q=Restored")
                self.assertEqual(console.json["events"][0]["text"], "Restored console message")
                self.assertEqual(restored.get("/sessions/1/builds/1/stats", follow_redirects=True).status_code, 200)
            with self.assertRaises(FileExistsError):
                restore(path, target)

    def test_encrypted_host_handover_with_and_without_roms(self):
        original, output, rom, sha, old, world = self.fixtures()
        self.file("schemas/index.json", b'{"games": {}, "rom_host_paths": {"user": "old-host"}}')
        self.post("/admin/backups", {"kind": "transfer", "recipient": "invalid"})
        self.assertEqual(self.client.get("/admin/backups/status").json["phase"], "ready")
        for include in (False, True):
            with self.subTest(include_roms=include), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                recipient = generate_key(root)
                with patch.object(runtime, "ARCHIPELAGO", "0.6.8"):
                    if not include:
                        loose = self.file("old-files/base.sfc", b"unmanaged fixture")
                        self.post("/admin/backups", dict(kind="transfer", recipient=recipient))
                        self.assertIn("base.sfc", self.finished("failed")["error"])
                        loose.unlink()
                    self.post("/admin/backups", dict(kind="transfer", recipient=recipient,
                                                     confirm_roms="yes" if include else ""))
                    job = self.finished()
                folder = backups.location() / ("transfer-" + job["id"])
                sealed, = folder.iterdir()
                self.assertTrue(sealed.read_bytes().startswith(b"age-encryption.org/v1"))
                source = root / "runtime/Archipelago"
                source.mkdir(parents=True)
                (source / "Generate.py").touch()
                with patch.object(config, "AP_SOURCE", source):
                    with self.assertRaisesRegex(ValueError, "Prüfsumme"):
                        import_archive(root, sealed, "0" * 64)
                    with self.assertRaisesRegex(ValueError, "Archipelago-Version"):
                        import_archive(root, sealed, job["sha256"])
                    shutil.copy(self.path / "isolated-ap/Utils.py", source)
                    data = import_archive(root, sealed, job["sha256"])
                    with self.assertRaises(FileExistsError):
                        import_archive(root, sealed, job["sha256"])
                self.assertTrue((source / "custom_worlds/manual.apworld").is_file())
                self.assertEqual((data / "roms" / sha).is_file(), include)
                self.assertNotIn("rom_host_paths", json.loads((data / "schemas/index.json").read_text("utf-8")))
                self.assertEqual((data / "sessions/_seeds/1/players/Host.yaml").read_bytes(), original)
                self.assertTrue((data / f"apworlds/_versions/{old['sha256']}.apworld").is_file())
                with closing(readonly(data / "hub.db")) as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM game_roms").fetchone()[0], int(include))
                with ExitStack() as stack:
                    for key, path in dict(DATA=data, DB_PATH=data / "hub.db", APWORLDS=data / "apworlds",
                                          SCHEMAS=data / "schemas", SESSIONS=data / "sessions").items():
                        stack.enter_context(patch.object(config, key, path))
                    client = create_app().test_client()
                    client.get("/login")
                    with client.session_transaction() as session:
                        csrf = session["_csrf"]
                    client.post("/login", data={"username": "Host", "password": fixtures.TEST_PASSWORD, "_csrf": csrf})
                    self.assertEqual(client.get("/admin").status_code, 200)
                    with client.get("/sessions/1/builds/1/download") as response:
                        self.assertEqual(response.data, output.read_bytes())
                    events = client.get("/sessions/1/builds/1/console/data?q=Restored").json
                    self.assertEqual(events["events"][0]["text"], "Restored console message")
                    self.assertEqual(client.get("/sessions/1/builds/1/stats", follow_redirects=True).status_code, 200)

    def test_backup_busy_file_changes_and_existing_archive_preserved(self):
        self.fixtures()
        self.post("/admin/backups", {})
        first = self.finished()
        entered, release = threading.Event(), threading.Event()
        inventory = backups._inventory

        def pause(*args):
            result = inventory(*args)
            entered.set()
            release.wait(5)
            return result

        with patch.object(backups, "_inventory", side_effect=pause):
            self.post("/admin/backups", {})
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(backups.Busy):
                    backups.start("create")
                with self.assertRaises(backups.Busy):
                    backups.delete(first["id"])
                with artifact_changes.changing():
                    self.file("check_previews/cached.json", b'{"updated":true}')
                    apworld_library.activate(apworld_library.list_versions()[-1]["sha256"])
                record(config.DB_PATH, 1, None, "chat", {"text": "Recording continued during backup"})
            finally:
                release.set()
            self.assertIn("während", self.finished("failed")["error"])
        self.assertEqual(backups.overview()[2], 1)

    def test_pending_generation_and_storage_errors(self):
        with self.app.app_context():
            db.execute("INSERT INTO sessions(name,created_by) VALUES ('Queued',1)")
            db.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at) VALUES (1,'queued','{}',CURRENT_TIMESTAMP)")
        self.post("/admin/backups", {})
        self.assertIn("Generierung", self.finished("failed")["error"])
        with self.app.app_context():
            db.execute("UPDATE seed_builds SET status='failed'")
        with patch.object(shutil, "disk_usage", return_value=shutil._ntuple_diskusage(100, 100, 0)):
            self.post("/admin/backups", {})
            self.assertIn("Speicherplatz", self.finished("failed")["error"])
        with patch.object(backups, "private_dir", side_effect=PermissionError()):
            response = self.post("/admin/backups", {}, follow_redirects=True)
            self.assertIn("Dateizugriff verweigert".encode(), response.data)
        self.assertEqual(backups.overview()[2], 0)

    def test_interrupted_job_and_corruption_with_admin_actions(self):
        root = backups._vault()
        work = root / (".work-" + "0" * 32)
        work.mkdir()
        backups._write(root / "job.json", dict(phase="copying", operation="create", started="2026-01-01T00:00:00+00:00", id="0"*32))
        self.assertEqual(backups.status()["phase"], "failed")
        self.post("/admin/backups", {})
        job = self.finished()
        self.assertFalse(work.exists())
        path = root / job["id"] / backups.ARCHIVE
        self.post(f"/admin/backups/{job['id']}/verify", {})
        self.assertEqual(self.finished()["id"], job["id"])
        path.write_bytes(b"corrupted")
        self.assertEqual(backups.details(job["id"])["integrity"], "unverified")
        self.post(f"/admin/backups/{job['id']}/verify", {})
        self.finished("failed")
        self.assertEqual(backups.details(job["id"])["integrity"], "failed")
        self.assertEqual(self.post(f"/admin/backups/{job['id']}/delete", {}).status_code, 400)
        self.assertTrue(path.exists())
        self.post(f"/admin/backups/{job['id']}/delete", {"confirm": "yes"})
        self.assertFalse(path.exists())

    def test_missing_references_paths_and_authorization(self):
        self.assertEqual(self.client.post("/admin/backups").status_code, 403)
        player = self.app.test_client()
        self.post("/login", {"username": "Player"}, client=player)
        self.assertEqual(self.post("/admin/backups", {}, client=player).status_code, 403)
        self.assertEqual(player.get("/admin/backups/status").status_code, 403)
        self.assertNotIn(str(config.DATA).encode(), player.get("/").data)
        self.assertEqual(self.post("/admin/backups/not-a-backup/delete", {"confirm": "yes"}).status_code, 404)
        for directory in (self.path, config.AP_SOURCE, config.ROOT / "hub/static"):
            with patch.dict(os.environ, HUB_BACKUP_DIR=str(directory)):
                with self.assertRaises(InvalidBackup):
                    backups.location()
        self.fixtures()
        (self.path / "sessions/_seeds/1/players/Host.yaml").write_bytes(b"changed")
        self.post("/admin/backups", {})
        self.assertIn("Datenbankreferenz", self.finished("failed")["error"])
        self.assertEqual(backups.overview()[2], 0)

    def test_large_files_stream_and_file_replacement_proceeds_between_reads(self):
        path = self.file("large-seed-fixture", b"0123456789abcdef" * 512_000).resolve()
        entered, release = threading.Event(), threading.Event()
        chunk = backups._chunk

        def pause(source, *rest):
            block = chunk(source, *rest)
            if source == path:
                entered.set()
                release.wait(5)
            return block

        with patch.object(backups, "_chunk", side_effect=pause):
            self.post("/admin/backups", {})
            try:
                self.assertTrue(entered.wait(5))
                with artifact_changes.changing():
                    replacement = self.file("replacement", b"replacement")
                    replacement.replace(path)
            finally:
                release.set()
            self.assertIn("während", self.finished("failed")["error"])
        self.file("large-seed-fixture", b"0123456789abcdef" * 512_000)
        self.post("/admin/backups", {})
        job = self.finished()
        with ZipFile(backups.location() / job["id"] / backups.ARCHIVE) as archive:
            self.assertEqual(archive.getinfo("data/large-seed-fixture").file_size, path.stat().st_size)

    def test_external_destination_path_and_unsafe_archive_members(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, HUB_BACKUP_DIR=str(Path(folder) / "vault")):
            self.post("/admin/backups", {})
            job = self.finished()
            archive = backups.location() / job["id"] / backups.ARCHIVE
            with ZipFile(archive) as original:
                manifest = json.loads(original.read("manifest.json"))
                self.assertNotIn(str(self.path), json.dumps(manifest))
            corrupt = Path(folder) / "path-traversal.zip"
            with ZipFile(archive) as original, ZipFile(corrupt, "w") as crafted:
                for name in original.namelist():
                    if name != "manifest.json":
                        crafted.writestr(name, original.read(name))
                manifest["files"]["data/../escaped"] = dict(size=1, sha256=hashlib.sha256(b"x").hexdigest())
                crafted.writestr("data/../escaped", b"x")
                crafted.writestr("manifest.json", json.dumps(manifest))
            with self.assertRaises(InvalidBackup):
                restore(corrupt, Path(folder) / "restore")
            self.assertFalse((Path(folder) / "escaped").exists())


class RuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "Git not installed")
    def test_checkout_change_does_not_replace_process_build(self):
        original = runtime.BUILD
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()

            def git(*args):
                subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

            git("init", "-b", "main")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "Fixture")
            (root / "app.txt").write_text("one")
            git("add", "app.txt")
            git("commit", "-m", "first")
            with patch.object(config, "ROOT", root):
                initial = runtime.checkout()
                self.assertEqual(initial.branch, "main")
                self.assertFalse(initial.dirty)
                git("switch", "-c", "experiment")
                (root / "app.txt").write_text("two")
                dirty = runtime.checkout()
                self.assertTrue(dirty.dirty)
                self.assertEqual(dirty.branch, "experiment")
                (root / "app.txt").write_text("three")
                self.assertNotEqual(dirty, runtime.checkout())
                git("commit", "-am", "second")
                self.assertNotEqual(initial.commit, runtime.checkout().commit)
                self.assertIs(runtime.BUILD, original)
            with patch.object(config, "ROOT", root / "outside"):
                self.assertFalse(runtime.checkout().commit)
        with patch.object(runtime.subprocess, "check_output", side_effect=FileNotFoundError):
            self.assertFalse(runtime.checkout().commit)
