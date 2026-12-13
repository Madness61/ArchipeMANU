import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from auth_helpers import provision_user, TEST_PASSWORD
from test_mvp import SCHEMA
from hub import ap_bridge, config, db
from hub.app import create_app
from hub.integrations import roms
from hub.services import rom_library


ORIGINAL = b"Original synthetic test payload"
OTHER = b"Different synthetic test payload"
REVISION = "a" * 64


def requirement(key, *variants):
    return dict(key=key, default=f"{key}.bin", extensions=[".bin"], snes=False, md5=[],
                sha256=[hashlib.sha256(data).hexdigest() for data in variants],
                label="USA · 1.0", location="user")


class ROMLibraryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        scripts = self.root / "ap"
        scripts.mkdir()
        for key, value in {
            "DATA": self.root, "DB_PATH": self.root / "hub.db", "APWORLDS": self.root / "apworlds",
            "SCHEMAS": self.root / "schemas", "SESSIONS": self.root / "sessions", "AP_SOURCE": scripts,
        }.items():
            override = patch.object(config, key, value)
            override.start()
            self.addCleanup(override.stop)
        # A pre-existing DB stays usable after the additive migration.
        with sqlite3.connect(config.DB_PATH) as conn:
            conn.executescript(db.SCHEMA.split("CREATE TABLE IF NOT EXISTS rom_files", 1)[0])
            conn.execute("INSERT INTO users(username,slot_name) VALUES ('Legacy','Legacy')")
        conn.close()
        config.ensure_dirs()
        self.schemas = {}
        self.add_game("test_world", "Test World", [requirement("rom_file", ORIGINAL, OTHER)])
        self.add_game("second", "Second", [requirement("rom_file", ORIGINAL)])
        self.add_game("client_only", "Client only", [], mode="none")
        self.write_schemas()
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.admin = self.account("Admin", admin=True)
        self.trusted = self.account("Trusted", trusted=True)
        self.player = self.account("Player")

    def add_game(self, slug, name, requirements, mode="required", revision=REVISION):
        self.schemas[slug] = {**SCHEMA, "slug": slug, "game": name,
                              "rom": dict(mode=mode, group=slug + "_options", candidates=requirements, revision=revision)}

    def write_schemas(self):
        self.host = config.AP_SOURCE / "host.yaml"
        settings = dict(settings=[str(self.host)], user=str(config.AP_SOURCE), local=str(config.AP_SOURCE))
        games = {slug: {k: schema[k] for k in ("game", "version")} for slug, schema in self.schemas.items()}
        for slug, schema in self.schemas.items():
            ap_bridge._schema_cache.pop(str(config.SCHEMAS / f"{slug}.json"), None)
            (config.SCHEMAS / f"{slug}.json").write_text(json.dumps(schema), encoding="utf-8")
        ap_bridge._schema_cache.pop(str(config.SCHEMAS / "index.json"), None)
        (config.SCHEMAS / "index.json").write_text(json.dumps(dict(games=games, rom_host_paths=settings)), encoding="utf-8")

    def account(self, username, admin=False, trusted=False):
        provision_user(self.app, username, is_admin=admin)
        if trusted:
            with db.transaction() as conn:
                conn.execute("UPDATE users SET is_trusted=1 WHERE username=?", (username,))
        client = self.app.test_client()
        self.post(client, "/login", {"username": username, "password": TEST_PASSWORD})
        return client

    def post(self, client, url, fields=None):
        client.get("/login")
        with client.session_transaction() as state:
            csrf = state["_csrf"]
        return client.post(url, data={"_csrf": csrf, **(fields or {})}, headers={"Accept": "application/json"})

    def upload(self, client, data=ORIGINAL, slug="test_world", name="../../original.bin", key="rom_file"):
        return self.post(client, f"/games/{slug}/rom", {
            "setting": key, "revision": self.schemas[slug]["rom"]["revision"], "lawful": "1",
            "rom": (io.BytesIO(data), name),
        })

    def state(self, slug):
        with self.app.app_context():
            return rom_library.statuses([slug])[slug]

    def test_permissions_integrity_persistence_and_shared_content(self):
        self.assertEqual(self.state("test_world")["state"], rom_library.MISSING)
        self.assertNotIn(b'id="base-rom"', self.player.get("/games/client_only").data)
        self.assertEqual(self.upload(self.player).status_code, 403)
        self.assertEqual(self.admin.post("/games/test_world/rom").status_code, 403)
        self.assertEqual(self.upload(self.admin, b"wrong bytes").status_code, 400)
        self.assertEqual(self.upload(self.admin, name="original.exe").status_code, 400)
        self.assertFalse(list(rom_library.directory().glob("[!.]*")))
        self.assertEqual(self.upload(self.trusted).status_code, 200)
        self.assertEqual(self.upload(self.trusted, OTHER).status_code, 403)
        self.assertEqual(self.upload(self.trusted, slug="second").status_code, 200)
        digest = hashlib.sha256(ORIGINAL).hexdigest()
        self.assertEqual([path.name for path in rom_library.directory().iterdir()], [digest])
        self.assertEqual(self.player.get("/games/test_world/rom").status_code, 405)
        self.assertEqual(self.player.get(f"/static/roms/{digest}").status_code, 404)
        with self.app.app_context():
            rows = rom_library.catalog(db.get())
            self.assertEqual(len(rows), 2)
            self.assertTrue(all("/" not in row["filename"] and row["uploader"] == "Trusted" for row in rows))
        db.init()
        self.assertEqual(self.state("second")["state"], rom_library.AVAILABLE)
        self.assertIn(b"Trusted", self.admin.get("/admin?rom_game=test_world").data)
        self.assertNotIn(b"original.bin", self.player.get("/games/test_world").data)
        self.assertEqual(self.post(self.trusted, "/admin/roms/test_world/rom_file/delete").status_code, 403)
        self.post(self.admin, "/admin/roms/test_world/rom_file/delete")
        self.assertEqual(self.state("test_world")["state"], rom_library.AVAILABLE)
        self.post(self.admin, "/admin/roms/second/rom_file/delete")
        self.assertFalse((rom_library.directory() / digest).exists())
        with db.transaction() as conn:
            self.assertEqual(conn.execute("SELECT slot_name FROM users WHERE username='Legacy'").fetchone()[0], "Legacy")

    def test_installation_offers_managed_upload_with_a_compatible_local_rom(self):
        original = config.AP_SOURCE / 'local.bin'
        original.write_bytes(ORIGINAL)
        self.host.write_text('test_world_options:\n  rom_file: local.bin\n', encoding='utf-8')
        page = '/games/test_world?tab=installation'
        local = self.trusted.get(page).text
        self.assertIn('Lokale Archipelago-Konfiguration', local)
        self.assertIn('Verwaltete ROM hinterlegen', local)
        self.assertNotIn('data-rom-upload', self.player.get(page).text)
        self.assertEqual(self.upload(self.trusted, OTHER).status_code, 200)
        managed = self.admin.get(page).text
        self.assertIn('Verwaltete ROM-Bibliothek', managed)
        self.assertIn('Verwaltete ROM ersetzen', managed)
        self.assertNotIn('data-rom-upload', self.trusted.get(page).text)
        self.assertEqual(original.read_bytes(), ORIGINAL)

    def test_multiple_inputs_local_fallback_and_version_change(self):
        self.add_game("test_world", "Test World", [requirement("rom_file", ORIGINAL), requirement("extra", OTHER)])
        self.write_schemas()
        file = config.AP_SOURCE / "fallback.bin"
        file.write_bytes(OTHER)
        self.host.write_text("test_world_options:\n  extra: fallback.bin\n", encoding="utf-8")
        self.assertEqual(self.state("test_world")["state"], rom_library.MISSING)
        self.assertEqual(self.upload(self.admin).status_code, 200)
        state = self.state("test_world")
        self.assertEqual(state["state"], rom_library.AVAILABLE)
        self.assertTrue(state["fields"][1]["local"])
        self.add_game("test_world", "Test World", [requirement("rom_file", OTHER)], revision="b" * 64)
        self.write_schemas()
        self.assertEqual(self.state("test_world")["state"], rom_library.INCOMPATIBLE)
        self.assertEqual(self.upload(self.admin, OTHER).status_code, 200)
        self.assertEqual(self.state("test_world")["state"], rom_library.AVAILABLE)
        self.assertEqual(file.read_bytes(), OTHER)

    def test_manual_mapping_requires_admin_and_the_current_revision(self):
        self.add_game("test_world", "Test World", [], mode="review")
        self.schemas["test_world"]["rom"]["executable_settings"] = ["executable"]
        self.write_schemas()
        self.assertEqual(self.state("test_world")["state"], rom_library.REVIEW)
        fields = {"mode": "required", "revision": REVISION,
                  "requirements": f"base_rom | .bin | {hashlib.sha256(ORIGINAL).hexdigest()} | Japan 1.0"}
        endpoint = "/admin/roms/test_world/mapping"
        self.assertEqual(self.post(self.trusted, endpoint, fields).status_code, 403)
        executable = {**fields, "requirements": fields["requirements"].replace("base_rom", "executable")}
        self.post(self.admin, endpoint, executable)
        self.assertEqual(self.state("test_world")["state"], rom_library.REVIEW)
        self.assertEqual(self.post(self.admin, endpoint, fields).status_code, 303)
        self.assertEqual(self.upload(self.trusted, key="base_rom").status_code, 200)
        self.assertEqual(self.state("test_world")["state"], rom_library.AVAILABLE)
        self.add_game("test_world", "Test World", [], mode="none", revision="b" * 64)
        self.write_schemas()
        self.assertEqual(self.state("test_world")["state"], rom_library.REVIEW)
        self.assertEqual(self.upload(self.admin, key="base_rom").status_code, 409)

    def test_worker_plan_is_removed_after_success_or_abort(self):
        players = self.root / "players"
        players.mkdir()
        output = self.root / "output"
        for success in (True, False):
            plans = []

            def run(args, timeout):
                plan = Path(args[args.index("--rom-plan") + 1])
                self.assertTrue(plan.is_file())
                plans.append(plan)
                if success:
                    (output / "AP_TEST.zip").touch()
                return success, "worker result"

            with patch.object(ap_bridge, "_run", run):
                ok, _, archive = ap_bridge.generate(players, output, 0, False)
            self.assertEqual(ok, success)
            self.assertEqual(archive is not None, success)
            self.assertFalse(plans[0].parent.exists())

    def test_unknown_host_rom_does_not_block_known_missing_rom_still_does(self):
        self.assertFalse(rom_library.blocks_generation(dict(state='review', fields=[])))
        self.assertTrue(rom_library.blocks_generation(self.state('test_world')))
        self.assertFalse(rom_library.blocks_generation(self.state('client_only')))

    def test_lobby_preflight_and_mutations_while_a_generation_is_running(self):
        room = self.post(self.admin, "/sessions", {"name": "ROM round"}).location
        self.post(self.admin, room + "/entries", {"game": "test_world", "ready": "1"})
        with db.transaction() as conn:
            eid = conn.execute("SELECT id FROM entries").fetchone()[0]
        self.post(self.admin, f"/entries/{eid}/ready", {"ready": "1"})
        with patch.object(ap_bridge, 'ap_ready', return_value=True):
            page = self.admin.get(room).text
            self.assertIn('ROM fehlt', page)
            self.assertIn('data-preview-start', page)
            self.assertIn('disabled>Seed generieren', page)
        started = threading.Event()
        released = threading.Event()
        finished = threading.Event()

        def fake_generate(players, output, spoiler, race, expected_worlds=None, rom_uploads=None, *, control):
            try:
                control.start()
                self.assertEqual(rom_uploads, [hashlib.sha256(ORIGINAL).hexdigest()])
                started.set()
                self.assertTrue(released.wait(10))
                file = output / "AP_TEST.zip"
                with zipfile.ZipFile(file, "w") as archive:
                    archive.writestr("AP_TEST.archipelago", "test")
                return True, "", file
            finally:
                finished.set()

        with patch.object(ap_bridge, "ap_ready", return_value=True), patch.object(ap_bridge, "generate", fake_generate):
            self.post(self.admin, room + "/generate", {"spoiler": "0"})
            with db.transaction() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM seed_builds").fetchone()[0], 0)
            self.assertEqual(self.upload(self.admin).status_code, 200)
            self.assertIn("ROM verfügbar", self.admin.get(room).get_data(as_text=True))
            self.post(self.admin, room + "/generate", {"spoiler": "0"})
            try:
                self.assertTrue(started.wait(5), self.admin.get(room).get_data(as_text=True)[-5000:])
                self.assertEqual(self.upload(self.admin, OTHER).status_code, 409)
                self.assertEqual(self.upload(self.trusted, slug="second").status_code, 200)
                self.post(self.admin, "/admin/roms/second/rom_file/delete")
                self.assertTrue(self.state("second")["uploads"])
            finally:
                released.set()
                finished.wait(5)
        for _ in range(100):
            with db.transaction() as conn:
                if conn.execute("SELECT status FROM seed_builds").fetchone()[0] == "succeeded":
                    break
            time.sleep(.025)
        else:
            self.fail("Generation did not complete")
        self.post(self.admin, "/admin/roms/second/rom_file/delete")
        self.assertFalse(self.state("second")["uploads"])


class ROMValidationTests(unittest.TestCase):
    def test_snes_header_and_nested_archive_guard(self):
        payload = b"\x05" * 1024
        headered = b"H" * 512 + payload
        rule = {**requirement("rom_file", payload), "extensions": [".sfc"], "snes": True}
        metadata = roms.fingerprint(io.BytesIO(headered))
        self.assertTrue(roms.matches(rule, metadata, ".sfc"))
        with tempfile.TemporaryDirectory() as temp:
            outer = Path(temp) / "AP_fixture.zip"
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as patch_zip:
                patch_zip.writestr("disguised.bin", payload)
            with zipfile.ZipFile(outer, "w") as seed:
                seed.writestr("player.aptest", inner.getvalue())
            with self.assertRaisesRegex(ValueError, "enthält eine Basis-ROM"):
                roms.assert_archive_safe(outer, [metadata])
