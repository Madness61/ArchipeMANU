"""Catalog metadata and fluid desktop layout with real persistent Flask forms."""
import json
from pathlib import Path
from playwright.sync_api import expect
import yaml
from .fixtures import world_bytes, schema, GAME
from .test_players import register
from .test_players import upload_world, trust_uploader
from .test_preferences import set_preference


def test_added_games_show_game_titles_and_covers(actors, live_server, artifact_dir):
    page = actors.alice
    register(page, "HadesPlayer")
    schemas = live_server.root / "schemas"
    index_path = schemas / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    for slug, ap_game, version in (
        ("hades", "Hades", "0.16.3"),
        ("Hades2Rogue", "Hades2Rogue", "0.11.0"),
        ("mm_2ship", "2 Ship 2 Harkinian (MM)", "1.0"),
        ("nine_sols", "Nine Sols", "0.7.2"),
    ):
        world = dict(schema(version), slug=slug, game=ap_game, custom=False)
        (schemas / f"{slug}.json").write_text(json.dumps(world), encoding="utf-8")
        index["games"][slug] = {"game": ap_game, "version": version, "custom": True}
    index_path.write_text(json.dumps(index), encoding="utf-8")

    page.goto("/games")
    for title, character, genre in (
        ("Hades", "Zagreus", "Roguelike"),
        ("Hades II", "Melinoë", "Roguelike"),
        ("The Legend of Zelda: Majora’s Mask", "Link", "Action-Adventure"),
        ("Nine Sols", "Yi", "Metroidvania"),
    ):
        card = page.locator(".game-card").filter(has=page.get_by_role("heading", name=title, exact=True))
        expect(card).not_to_contain_text(character)
        detail = page.context.request.get(card.locator('.game-cover-link').get_attribute('href')).text()
        assert character in detail and genre in detail
        image = card.locator("img.game-art-image")
        image.scroll_into_view_if_needed()
        expect(image).to_have_js_property("complete", True)
        assert image.evaluate("cover => cover.naturalWidth > 0")
    page.screenshot(path=str(artifact_dir / "added-games-library.png"), full_page=True)
    page.get_by_label("Spiel suchen", exact=True).fill("Hades II")
    expect(page.locator("#library-count")).to_have_text("1 von 4 Spielen")

    page.goto("/games/Hades2Rogue")
    expect(page.get_by_role("heading", name="Hades II", exact=True)).to_be_visible()
    assert page.title().startswith("Hades II · ")
    page.get_by_role("link", name="Installation", exact=True).click()
    expect(page.locator("#game-guide")).to_contain_text("r2modman")
    page.get_by_role("navigation", name="Spielübersicht").get_by_role("link", name="Übersicht", exact=True).click()
    response = page.request.get("/games/Hades2Rogue/yaml")
    assert response.ok
    assert yaml.safe_load(response.text())["game"] == "Hades2Rogue"

    set_preference(page, "language", "en")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.get_by_role("heading", name="Hades II", exact=True)).to_be_visible()
    expect(page.locator("#game-description")).to_contain_text("Play as the witch Melinoë")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.screenshot(path=str(artifact_dir / "hades-ii-mobile-en.png"), full_page=True)


def test_game_owner_edits_title_and_cover_on_mobile(actors, artifact_dir):
    page = actors.alice
    register(page, "CoverEditor")
    upload_world(page)
    page.get_by_role("link", name="Spiel öffnen", exact=True).click()
    page.get_by_label("Spieltitel bearbeiten", exact=True).click()
    page.get_by_label("Spieltitel", exact=True).fill("Unser eigener Spieltitel")
    page.locator("#game-title").get_by_role("button", name="Speichern", exact=True).click()
    heading = page.get_by_role("heading", name="Unser eigener Spieltitel", exact=True)
    expect(heading).to_be_visible()
    assert page.title().startswith("Unser eigener Spieltitel · ")

    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_text("Titelbild hochladen", exact=True).click()
    cover = Path(__file__).resolve().parents[1] / "hub/static/game-art/hades.jpg"
    file_field = page.get_by_label("Bilddatei", exact=True)
    file_field.set_input_files(cover)
    assert file_field.bounding_box()["width"] >= 280
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.screenshot(path=str(artifact_dir / "upload-cover-mobile.png"), full_page=True)
    page.get_by_role("button", name="Titelbild speichern", exact=True).click()
    image = page.locator("#game-cover img")
    expect(image).to_have_attribute("src", "/games/browser_test_world/cover")
    expect(image).to_have_js_property("naturalWidth", 460)
    expect(heading).to_be_visible()

    page.goto("/games")
    card = page.locator(".game-card").filter(has=heading)
    expect(card).to_be_visible()
    expect(card.locator("img")).to_have_attribute("src", "/games/browser_test_world/cover")
    page.screenshot(path=str(artifact_dir / "custom-cover-library-mobile.png"), full_page=True)


def test_game_metadata_upload_edit_filters_and_full_width(actors, live_server, artifact_dir):
    page = actors.alice
    register(page, "CatalogOwner")
    trust_uploader(page)
    for width in (1440, 2560, 3840):
        page.set_viewport_size({"width": width, "height": 1080})
        bounds = page.locator("main.inner").bounding_box()
        assert abs(bounds["x"] + bounds["width"] - width) <= 2
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.screenshot(path=str(artifact_dir / f"dashboard-full-width-{width}.png"), full_page=True)

    page.goto("/games/community/add")
    page.get_by_text("Optionale Angaben", exact=True).click()
    page.get_by_label("Kurzbeschreibung", exact=True).fill("Ein Abenteuer in eurer gemeinsamen Runde.")
    page.get_by_label("Genres", exact=True).fill("Adventure, Puzzle")
    expect(page.get_by_label("Tags", exact=True)).to_have_count(0)
    page.get_by_label("APWorld-Datei auswählen oder hier ablegen", exact=True).set_input_files({
        "name": "test.apworld", "mimeType": "application/octet-stream", "buffer": world_bytes()})
    page.get_by_role("button", name="Datei hochladen und prüfen", exact=True).click()
    expect(page.get_by_text("Das Spiel kann ausgewählt werden.", exact=True)).to_be_visible(timeout=15000)
    page.locator("[data-upload-status]").get_by_role("link", name="Spielebibliothek", exact=True).click()
    card = page.locator(".game-card").filter(has=page.get_by_role("heading", name=GAME, exact=True))
    expect(card).not_to_contain_text("Ein Abenteuer in eurer gemeinsamen Runde.")
    expect(card.locator(".catalog-tags")).to_have_count(0)
    expect(page.get_by_role("combobox", name="Tag", exact=True)).to_have_count(0)
    page.get_by_label("Spiel suchen", exact=True).fill("Abenteuer")
    page.get_by_role("combobox", name="Genre", exact=True).select_option("Puzzle")
    expect(page.locator("#library-count")).to_have_text("1 von 1 Spielen")
    page.reload()
    expect(card).to_be_visible()
    expect(card.get_by_role("link", name="Spiel bearbeiten", exact=True)).to_have_count(0)
    card.get_by_role("link", name="Spiel öffnen", exact=True).click()
    expect(page.get_by_role("heading", name=GAME, exact=True)).to_be_visible()
    expect(page.locator("#game-description")).to_contain_text("Ein Abenteuer in eurer gemeinsamen Runde.")
    assert page.locator("#game-overview").bounding_box()["y"] < page.locator("#game-description").bounding_box()["y"]
    expect(page.locator("#game-tags")).to_have_count(0)
    expect(page.locator("#game-genres")).to_contain_text("Puzzle")
    page.get_by_label("Beschreibung bearbeiten", exact=True).click()
    page.get_by_label("Kurzbeschreibung", exact=True).fill("Unsere gespeicherte Spielbeschreibung.")
    for width in (1440, 768, 390):
        page.set_viewport_size({"width": width, "height": 1000})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.screenshot(path=str(artifact_dir / f"game-metadata-{width}.png"), full_page=True)
    page.locator("#game-description").get_by_role("button", name="Speichern", exact=True).click()
    expect(page.locator("#game-description")).to_contain_text("Unsere gespeicherte Spielbeschreibung.")
    page.get_by_label("Genres bearbeiten", exact=True).click()
    page.get_by_label("Genres", exact=True).fill("Metroidvania")
    page.locator("#game-genres").get_by_role("link", name="Abbrechen", exact=True).click()
    expect(page.locator("#game-genres")).to_contain_text("Puzzle")
    page.goto("/games?q=gespeicherte&tag=Dungeons")
    expect(card).to_be_visible()
    expect(page.locator("#library-count")).to_have_text("1 von 1 Spielen")
    page.set_viewport_size({"width": 2560, "height": 1440})
    page.screenshot(path=str(artifact_dir / "library-full-width-2560.png"), full_page=True)
    # A different member can see metadata but cannot change someone else's upload.
    register(actors.bob, "CatalogReader")
    actors.bob.goto("/games/browser_test_world")
    expect(actors.bob.get_by_label("Beschreibung bearbeiten", exact=True)).to_have_count(0)
    expect(actors.bob.locator('#game-overview').get_by_role("link", name="Installationsanleitung bearbeiten", exact=True)).to_be_visible()
    actors.bob.get_by_role("link", name="Installation", exact=True).click()
    expect(actors.bob.locator('#game-guide').get_by_role("link", name="Installationsanleitung bearbeiten", exact=True)).to_be_visible()
    response = actors.bob.goto("/games/browser_test_world/metadata/edit")
    assert response.status == 403


def test_unloaded_game_overview_contextual_edits_and_english_light_theme(actors, live_server, artifact_dir):
    page = actors.alice
    register(page, "PendingOwner")
    upload_world(page)
    # The test-only catalog retains the archive but has no loaded options.
    index_path = live_server.root / "schemas" / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["games"].pop("browser_test_world")
    index_path.write_text(json.dumps(index), encoding="utf-8")
    page.goto("/games")
    card = page.locator(".game-card")
    expect(card.get_by_role("link", name="Spiel öffnen", exact=True)).to_be_visible()
    card.get_by_role("link", name="Spiel öffnen", exact=True).click()
    expect(page.get_by_role("heading", name=GAME, exact=True)).to_be_visible()
    expect(page.get_by_text("Checks und Vorlagen sind verfügbar", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Standard-Checks ermitteln", exact=True)).to_have_count(0)
    page.get_by_label("Genres bearbeiten", exact=True).click()
    page.get_by_label("Genres", exact=True).fill("Adventure, Puzzle")
    page.locator("#game-genres").get_by_role("button", name="Speichern", exact=True).click()
    expect(page.locator("#game-genres")).to_contain_text("Puzzle")
    page.locator('#game-overview').get_by_role("link", name="Installationsanleitung bearbeiten", exact=True).click()
    page.get_by_label("Setup-Schritte (Text)", exact=True).fill("Mod installieren.")
    page.get_by_role("button", name="Guide speichern", exact=True).click()
    assert page.url.endswith("/games/browser_test_world?tab=installation#game-guide")
    expect(page.locator(".guide-author")).to_contain_text("PendingOwner")
    page.set_viewport_size(dict(width=1440, height=1000))
    set_preference(page, "language", "en")
    set_preference(page, "theme", "light")
    expect(page.get_by_label("Edit description", exact=True)).to_be_visible()
    expect(page.locator('#game-overview').get_by_role("link", name="Edit installation guide", exact=True)).to_be_visible()
    for width in (390, 768, 1440):
        page.set_viewport_size(dict(width=width, height=1000))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        guide_heading = page.locator("#game-guide .guide-heading h2").bounding_box()
        pencil = page.locator('#game-guide').get_by_role("link", name="Edit installation guide", exact=True).bounding_box()
        assert pencil["x"] > guide_heading["x"] + guide_heading["width"]
        page.screenshot(path=str(artifact_dir / f"unloaded-overview-light-en-{width}.png"), full_page=True)
    page.goto("/games/browser_test_world/setup")
    expect(page.get_by_role("heading", name=GAME, exact=True)).to_be_visible()
    expect(page.locator("#game-genres")).to_contain_text("Puzzle")
