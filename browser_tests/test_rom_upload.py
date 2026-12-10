import hashlib
import json

from playwright.sync_api import expect

from .fixtures import SLUG
from .test_players import create_lobby, login, register, select_game, upload_world
from .test_preferences import set_preference


def test_upload_on_mobile_updates_the_lobby_and_admin(actors, live_server, artifact_dir):
    player, admin = actors.alice, actors.admin
    register(player, "Alice")
    upload_world(player)
    sample = b"Original synthetic Playwright file"
    schema_file = live_server.root / "schemas" / f"{SLUG}.json"
    schema = json.loads(schema_file.read_text(encoding="utf-8"))
    schema["rom"] = dict(group="browser_options", revision=schema["world_sha256"], mode="required",
                         candidates=[dict(key="rom_file", extensions=[".bin"], label="USA · 1.0", snes=False,
                                          md5=[], sha256=[hashlib.sha256(sample).hexdigest()])])
    replacement = schema_file.with_suffix(".new")
    replacement.write_text(json.dumps(schema), encoding="utf-8")
    replacement.replace(schema_file)

    lobby = create_lobby(player, "ROM-Test")
    select_game(player)
    expect(player.locator("#round-rom-status")).to_contain_text("ROM fehlt")
    player.locator("#round-rom-status").get_by_role("link", name="ROM bereitstellen").click()
    set_preference(player, "language", "en")
    set_preference(player, "theme", "light")
    player.set_viewport_size(dict(width=390, height=844))
    panel = player.locator("#base-rom")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("ROM missing")
    expect(panel).to_contain_text("USA · 1.0")
    panel.screenshot(path=str(artifact_dir / "rom-upload-light-mobile.png"))
    form = panel.locator("form")
    field = form.locator("input[type=file]")
    field.set_input_files(dict(name="wrong.bin", mimeType="application/octet-stream", buffer=b"wrong"))
    form.get_by_role("checkbox").check()
    form.get_by_role("button", name="Upload ROM").click()
    expect(form.get_by_role("status")).to_contain_text("The checksum does not match")
    drag_data = player.evaluate_handle("""contents => {
        const drag = new DataTransfer();
        drag.items.add(new File([contents], "original.bin"));
        return drag;
    }""", sample.decode())
    form.locator("[data-rom-drop]").dispatch_event("drop", {"dataTransfer": drag_data})
    form.get_by_role("button", name="Upload ROM").click()
    expect(panel.locator("h2 + .chip")).to_have_text("ROM available")
    player.wait_for_load_state("load")
    player.goto(lobby)
    expect(player.locator("#round-rom-status")).to_contain_text("ROM available")

    live_server.restart()
    login(admin, "TestAdmin")
    admin.goto(f"/admin?rom_game={SLUG}#rom-library")
    manager = admin.locator("#rom-library")
    expect(manager).to_contain_text("original.bin")
    expect(manager).to_contain_text("Kompatibel")
    expect(manager.get_by_role("button", name="ROM ersetzen")).to_be_visible()
    manager.screenshot(path=str(artifact_dir / "rom-admin-dark-desktop.png"))
