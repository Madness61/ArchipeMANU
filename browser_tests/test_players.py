"""Real browser interactions; only AP execution is mocked in the test server."""
import io
import json
from contextlib import closing
import re
import sqlite3
from urllib.parse import urlsplit
import zipfile

from playwright.sync_api import expect
import yaml

from .fixtures import GAME, PASSWORD, world_bytes


def register(page,name,password=PASSWORD):
    page.goto("/register")
    page.get_by_label("Benutzername",exact=True).fill(name)
    expect(page.locator('input[name="invite_code"]')).to_have_count(0)
    expect(page.locator('input[name="password_confirm"]')).to_have_count(0)
    page.get_by_label("Passwort",exact=True).fill(password)
    page.get_by_role("button",name="Registrieren",exact=True).click()
    expect(page.get_by_role("heading",name=f"Hallo {name}")).to_be_visible()


def nav(page,name):
    name = {"Dashboard":"Übersicht", "Spielebibliothek":"Spiele entdecken", "Lobbys":"Meine Runden", "Aktive Lobby":"Meine Runden", "Seed-Analyse":"Meine Runden"}.get(name,name)
    toggle = page.locator("#menu-toggle")
    if toggle.is_visible() and toggle.get_attribute("aria-expanded") != "true":
        toggle.click()
    return page.get_by_role("navigation",name="Hauptnavigation").get_by_role("link",name=name,exact=True)


def login(page,name,password=PASSWORD):
    page.goto("/login")
    page.get_by_label("Benutzername",exact=True).fill(name)
    page.get_by_label("Persönliches Passwort",exact=True).fill(password)
    page.get_by_role("button",name="Anmelden",exact=True).click()


def trust_uploader(page):
    # This fixture explicitly grants trust via the real admin controls.
    from .test_preferences import set_preference
    if page.locator('html').get_attribute('lang') != 'de':
        set_preference(page, 'language', 'de')
    if page.context.request.get('/admin').ok:
        return
    url = urlsplit(page.url)
    base_url = f'{url.scheme}://{url.netloc}'
    account = page.locator('.profile-link > span').last.evaluate('name => name.firstChild.textContent')
    with page.context.browser.new_context(base_url=base_url) as administrator:
        administrator.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base_url + '/') else route.abort())
        admin = administrator.new_page()
        login(admin, 'TestAdmin')
        admin.goto('/admin')
        users = admin.locator('section').filter(has=admin.locator('#accounts'))
        row = users.get_by_role('row').filter(has=admin.get_by_role('cell', name=account, exact=True))
        expect(row).to_have_count(1)
        grant = row.get_by_role('button', name='Als vertrauenswürdig markieren', exact=True)
        if grant.count():
            grant.click()
        expect(row.get_by_role('button', name='Vertrauen entziehen', exact=True)).to_be_visible()


def start_world_upload(page, lobby=None):
    trust_uploader(page)
    if lobby:
        page.goto(f"/games/community/add?session={lobby}")
    else:
        page.goto("/games")
        page.locator(".library-head-actions").get_by_role("link",name="+ Spiel hinzufügen",exact=True).click()
    page.get_by_label("APWorld-Datei auswählen oder hier ablegen",exact=True).set_input_files({
        "name":"browser_test_world.apworld","mimeType":"application/octet-stream","buffer":world_bytes()})
    page.get_by_text("Optionale Angaben", exact=True).click()
    page.get_by_label("Passende YAML-Vorlage (optional)",exact=True).set_input_files({
        "name":"browser-preset.yaml","mimeType":"text/yaml",
        "buffer":f"name: Fixture\ngame: {GAME}\n{GAME}:\n  goal: collect\n".encode()})
    page.get_by_role("button",name="Datei hochladen und prüfen",exact=True).click()
    expect(page.get_by_role("heading",name=GAME,exact=True)).to_be_visible()


def upload_world(page):
    start_world_upload(page)
    # The actual JS must refresh queued/running extraction.
    expect(page.get_by_text("Das Spiel kann ausgewählt werden.", exact=True)).to_be_visible(timeout=15000)
    page.locator("[data-upload-status]").get_by_role("link", name="Spielebibliothek", exact=True).click()
    expect(page.locator(".game-card").get_by_text("Für Lobby auswählbar",exact=True)).to_be_visible()


def create_lobby(page,name):
    nav(page,"Lobbys").click()
    page.locator('#new-lobby > summary').click()
    page.get_by_label("Neue Lobby",exact=True).fill(name)
    page.get_by_role("button",name="+ Lobby erstellen",exact=True).click()
    expect(page.get_by_role("heading",name=name,exact=True)).to_be_visible()
    expect(page.get_by_role("heading",name="Deine Spielauswahl",exact=True)).to_be_visible()
    area(page,"Mitspieler")
    guest = page.locator('#participants article').filter(has=page.get_by_text('Alice', exact=True))
    expect(guest.get_by_text('Noch kein Spiel ausgewählt', exact=True)).to_be_visible()
    area(page,"Spielen")
    return page.url.split('#')[0]


def join_lobby(page,name):
    nav(page,"Lobbys").click()
    card = page.locator(".card").filter(has=page.get_by_role("heading",name=name,exact=True))
    expect(card.get_by_text("Vorbereitung",exact=True)).to_be_visible()
    card.get_by_role("button",name="Mitmachen →",exact=True).click()
    expect(page.get_by_role("heading",name=name,exact=True)).to_be_visible()
    area(page,"Mitspieler")
    guest = page.locator('#participants article').filter(has=page.get_by_text('Bob', exact=True))
    expect(guest.get_by_text('Noch kein Spiel ausgewählt', exact=True)).to_be_visible()
    area(page,"Spielen")


def select_game(page,goal="finish",difficulty=3,death_link=False):
    area(page,"Spielen")
    page.get_by_role("combobox",name="Ich spiele:",exact=True).select_option("browser_test_world")
    page.get_by_role("button",name="Einstellungen anpassen",exact=True).click()
    editor = page.locator("#selection-editor")
    expect(editor.get_by_role("combobox", name="Editoransicht", exact=True)).to_have_value("quick")
    editor.get_by_role("combobox",name="Goal",exact=True).select_option(goal)
    editor.get_by_role("spinbutton",name="Difficulty",exact=True).fill(str(difficulty))
    editor.get_by_role("checkbox",name=re.compile("Death Link")).set_checked(death_link)
    editor.locator("#selection-preview > summary").click()
    expect(page.locator("#selection-preview pre")).to_contain_text(f"difficulty: {difficulty}")
    preview = page.locator("#selection-preview pre").text_content()
    page.locator("#selection-editor").get_by_role("button",name="Nur übernehmen",exact=True).click()
    return preview


def slot_row(page,name):
    area(page,"Mitspieler")
    return page.locator("#participants .preparation-player").filter(has=page.get_by_text(name,exact=True))


def area(page,name):
    if name == 'Spielen':
        name = page.locator('[data-round-view="play"]').inner_text().strip()
    link=page.get_by_role("navigation",name="Rundenbereiche").get_by_role("link",name=name,exact=True)
    link.click()
    expect(link).to_have_attribute('aria-current','page')


def generated(page):
    expect(page.locator('#round-center[data-build-status="succeeded"]')).to_be_visible(timeout=15000)
    area(page,"Dateien & Setup")
    return page.locator('#round-host-connection')


def test_library_favorites_and_optional_filters(actors, artifact_dir):
    from .test_preferences import set_preference
    page = actors.alice
    register(page, 'Alice'); upload_world(page)
    page.goto('/games')
    expect(page.locator('#library-more')).not_to_have_attribute('open', '')
    page.get_by_role('button', name='Als Favorit merken', exact=True).first.click()
    expect(page.locator('[data-library-collection="favorites"]')).to_have_attribute('aria-current', 'true')
    expect(page.locator('[data-library-game]:visible')).to_have_count(1)
    page.reload()
    expect(page.get_by_role('button', name='Favorit entfernen', exact=True)).to_be_visible()
    page.locator('[data-library-collection="recent"]').click()
    expect(page.locator('#library-empty')).to_be_visible()
    page.locator('[data-library-collection="favorites"]').click()
    for language in ('de', 'en'):
        page.set_viewport_size(dict(width=1440, height=950))
        set_preference(page, 'language', language)
        for theme in ('light', 'dark'):
            page.set_viewport_size(dict(width=1440, height=950))
            set_preference(page, 'theme', theme)
            page.set_viewport_size(dict(width=390, height=950))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(artifact_dir / f'favorites-{language}-{theme}.png'), full_page=True)


def edit_options(page,name,goal,difficulty,death_link=False):
    return select_game(page,goal,difficulty,death_link)


def mark_ready(page,name):
    area(page,"Spielen")
    page.locator('#own-readiness').get_by_role("button",name="Bereit melden",exact=True).click()
    expect(page.locator('#own-readiness .chip')).to_have_text('Bereit')


def build_count(server):
    with sqlite3.connect((server.root/"hub.db").as_uri()+"?mode=ro",uri=True) as conn:
        count = conn.execute("SELECT COUNT(*) FROM seed_builds").fetchone()[0]
    conn.close()
    return count


def test_registration_login_logout_and_independent_identities(actors):
    alice,bob = actors.alice,actors.bob
    register(alice,"Alice",password="x")
    expect(alice.get_by_role("link",name="Admin",exact=True)).to_have_count(0)
    bob.goto("/profile")
    expect(bob.get_by_role("heading",name="Anmelden",exact=True)).to_be_visible()
    register(bob,"Bob")
    expect(alice.locator("header .me")).to_contain_text("Alice")
    expect(alice.locator("header .me")).not_to_contain_text("Bob")
    expect(bob.locator("header .me")).to_contain_text("Bob")
    alice.get_by_role("button",name="Abmelden",exact=True).click()
    login(alice,"Alice","incorrect password")
    expect(alice.locator(".flash.error")).to_contain_text("Benutzername oder Passwort ist falsch")
    login(alice,"Alice",password="x")
    expect(alice.get_by_role("heading",name="Hallo Alice")).to_be_visible()
    response = bob.goto("/admin")
    assert response.status == 403
    bob.goto("/profile")
    expect(bob.locator("header .me")).to_contain_text("Bob")


def test_shared_library_activation_two_player_lobby_and_seed_statistics(actors,live_server,artifact_dir):
    alice,bob,admin = actors.alice,actors.bob,actors.admin
    register(alice,"Alice")
    alice.screenshot(path=str(artifact_dir/"overview-desktop.png"),full_page=True)
    register(bob,"Bob")
    upload_world(alice)
    nav(bob,"Spielebibliothek").click()
    expect(bob.get_by_role("heading",name=GAME,exact=True)).to_be_visible()
    expect(bob.locator(".game-card").get_by_text("Für Lobby auswählbar",exact=True)).to_be_visible()

    # Uploads already activate automatically. Also exercise explicit host activation.
    login(admin,"TestAdmin")
    admin.locator("header").get_by_role("link",name="Admin",exact=True).click()
    admin.get_by_role("link",name="Spiele & APWorlds",exact=True).click()
    admin.get_by_role("button",name="Deaktivieren",exact=True).click()
    admin.get_by_role("link",name="Spiele & APWorlds",exact=True).click()
    admin.get_by_role("button",name="Aktivieren",exact=True).click()
    expect(admin.locator("#extract-status")).to_have_text("ok",timeout=15000)
    admin.get_by_role("link",name="Spiele & APWorlds",exact=True).click()
    expect(admin.get_by_text("geladen",exact=True)).to_be_visible()

    lobby_url = create_lobby(alice,"Browser-Runde")
    bob.get_by_role("button",name="Abmelden",exact=True).click()
    login(bob,"Bob")
    join_lobby(bob,"Browser-Runde")
    preview_a = select_game(alice,"collect",7,True)
    preview_b = select_game(bob,"finish",2,False)
    alice.screenshot(path=str(artifact_dir/"lobby-desktop.png"),full_page=True)
    assert yaml.safe_load(preview_a)[GAME]["difficulty"] == 7
    assert yaml.safe_load(preview_b)[GAME]["difficulty"] == 2
    alice.reload()
    panel = alice.locator("#round-preview")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("2 Spieler · 2 Spielslots")
    expect(panel).to_contain_text("YAML-Grundlage")
    expect(panel).to_contain_text("DeathLink")
    panel.get_by_role("button", name="Rundenvorschau berechnen").click()
    expect(panel).to_contain_text("4 Checks im Probelauf")
    assert build_count(live_server) == 0
    assert live_server.calls() == []
    quiz = json.loads((live_server.root / "round-preview-calls.json").read_text())
    assert {doc["name"]: doc[GAME]["difficulty"] for doc in quiz} == {"Alice": 7, "Bob": 2}
    alice.locator("#generate-round details > summary").click()
    race = alice.locator('#generate-round [name="race"]')
    race.check()
    expect(panel).to_contain_text("Race-Modus")
    expect(panel).not_to_contain_text("4 Checks im Probelauf")
    race.uncheck()
    expect(panel).to_contain_text("4 Checks im Probelauf")
    alice.screenshot(path=str(artifact_dir/"round-preview-desktop-de-dark.png"),full_page=True)
    mark_ready(alice,"Alice")
    mark_ready(bob,"Bob")
    alice.reload()
    alice.get_by_role("button",name="Seed generieren",exact=True).click()
    build = generated(alice)
    expect(alice.locator("#session-overview")).to_contain_text("Server einrichten")
    assert len(live_server.calls()) == 1
    assert build_count(live_server) == 1
    inputs = live_server.calls()[0]["yamls"]
    assert inputs == {"Alice.yaml":preview_a,"Bob.yaml":preview_b}
    with alice.expect_download() as download:
        build.get_by_role("link",name="Multiworld-ZIP herunterladen",exact=True).click()
    data = download.value.path().read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert yaml.safe_load(archive.read("configs/Alice.yaml"))[GAME] == yaml.safe_load(preview_a)[GAME]
    expect(build.get_by_role("heading", name="Raum-Link, Server & Port eintragen · Host", exact=True)).to_be_visible()
    build.get_by_label("Serveradresse",exact=True).fill("archipelago.gg")
    build.get_by_label("Port",exact=True).fill("38281")
    build.get_by_role("checkbox",name="Ich habe die Verbindung eingerichtet und geprüft.",exact=True).check()
    build.get_by_role("button",name="Verbindung speichern",exact=True).click()
    expect(alice.locator("#connection")).to_contain_text("archipelago.gg:38281")
    area(alice,"Dateien & Setup")
    hosting = alice.locator("#round-host-connection .hosting-setup")
    expect(hosting).not_to_have_attribute("open", "")
    expect(hosting.get_by_label("Serveradresse", exact=True)).not_to_be_visible()
    hosting.locator(":scope > summary").click()
    expect(alice.locator("#round-host-connection").get_by_label("Serveradresse", exact=True)).to_have_value("archipelago.gg")
    expect(alice.locator("#round-host-connection").get_by_label("Port", exact=True)).to_have_value("38281")
    expect(alice.locator("#round-host-connection").get_by_role("button", name="Verbindung speichern", exact=True)).to_be_visible()
    hosting.locator(":scope > summary").click()
    expect(hosting.get_by_label("Serveradresse", exact=True)).not_to_be_visible()

    alice.goto("/seeds")
    expect(alice.get_by_role("heading",name="Generierte Seeds",exact=True)).to_be_visible()
    alice.get_by_role("link",name="Seed-Übersicht",exact=True).click()
    summary = alice.locator("#seed-overview")
    expect(summary.get_by_role("heading", name="Seed-Übersicht")).to_be_visible()
    expect(summary).to_contain_text(GAME)
    expect(summary).to_contain_text("4 Checks im Seed")
    expect(summary).to_contain_text("4 im Probelauf")
    expect(alice.locator('[data-round-view="analysis"], .matrix')).to_have_count(0)
    expect(alice.locator('[data-round-view="setup"]')).to_have_attribute('aria-current', 'page')
    alice.screenshot(path=str(artifact_dir/"seed-overview-desktop.png"),full_page=True)
    summary.get_by_role("button", name="Item-Finder ?ffnen").click()
    expect(alice.locator("#progression-panel")).to_be_visible()
    alice.locator("#progression-close").click()

    legacy = alice.url.split("#")[0].replace("?build=", "/builds/") + "/stats/items/1?q=Key"
    alice.goto(legacy)
    finder = alice.locator("#progression-panel")
    expect(finder).to_be_visible()
    expect(finder.get_by_role("button", name="Fundort-Spoiler bewusst freigeben")).to_be_visible()
    expect(finder.locator("#progression-results")).not_to_contain_text("Chest")
    finder.get_by_role("button", name="Fundort-Spoiler bewusst freigeben").click()
    expect(finder.locator('[name="q"]')).to_have_value("Key")
    expect(finder.locator(".progression-placement")).to_have_count(1)
    finder.get_by_role("button", name="Key", exact=True).click()
    expect(finder.locator(".progression-placement-details:visible")).to_contain_text("Chest")
    finder.get_by_role("button", name="Schließen").click()
    bob.goto(lobby_url)
    area(bob,"Verlauf")
    bob.locator("#generated-rounds").get_by_role("link",name="Seed-Übersicht",exact=True).click()
    expect(bob.locator('[data-round-view="setup"]')).to_have_attribute('aria-current', 'page')
    expect(bob.locator('#seed-overview')).to_contain_text('Seed #')


def test_missing_readiness_and_invalid_yaml_do_not_start_generator(actors,live_server):
    alice,bob = actors.alice,actors.bob
    register(alice,"Alice")
    register(bob,"Bob")
    upload_world(alice)
    create_lobby(alice,"Blockierte Runde")
    join_lobby(bob,"Blockierte Runde")
    select_game(alice)
    select_game(bob)
    alice.reload()
    expect(alice.get_by_role("button",name="Seed generieren",exact=True)).to_be_disabled()
    expect(alice.locator("#host-controls")).to_contain_text("Noch nicht bereit")
    assert build_count(live_server) == 0
    assert live_server.calls() == []
    mark_ready(alice,"Alice")

    bob.get_by_role("button",name="Einstellungen anpassen",exact=True).click()
    bob.get_by_role("spinbutton",name="Difficulty",exact=True).fill("999")
    bob.get_by_role("button",name="Nur übernehmen",exact=True).click()
    expect(bob.get_by_text("Muss zwischen 1 und 10 liegen.",exact=False).first).to_be_visible()
    preview = bob.locator("#selection-preview")
    preview.locator("summary").click()
    expect(preview.get_by_text("Keine gültige YAML:", exact=False)).to_be_visible()
    preview.locator("summary").click()
    bob.get_by_role("spinbutton",name="Difficulty",exact=True).fill("3")
    bob.get_by_role("combobox", name="Editoransicht", exact=True).select_option("expert")
    goal = bob.locator(".opt").filter(has=bob.locator("#f-goal"))
    goal.get_by_text("Gewichte oder komplexen YAML-Wert eingeben",exact=True).click()
    goal.get_by_role("checkbox",name="Diesen YAML-Wert verwenden (ersetzt das Feld oben)",exact=True).check()
    goal.get_by_role("textbox",name="YAML für Goal",exact=True).fill("finish: 0\ncollect: 0")
    bob.get_by_role("button",name="Nur übernehmen",exact=True).click()
    expect(bob.get_by_text("Alle Gewichte sind 0.",exact=False).first).to_be_visible()
    bob.get_by_role("link",name="Abbrechen",exact=True).click()
    expect(slot_row(bob,"Bob").get_by_text("Nicht bereit",exact=True)).to_be_visible()
    alice.reload()
    expect(alice.get_by_role("button",name="Seed generieren",exact=True)).to_be_disabled()
    expect(alice.locator("#host-controls")).to_contain_text("Bob: Noch nicht bereit")
    assert live_server.calls() == []
    assert build_count(live_server) == 0

    # Recovery through the UI must work without restarting or repairing data.
    edit_options(bob,"Bob","collect",4)
    mark_ready(bob,"Bob")
    alice.reload()
    alice.get_by_role("button",name="Seed generieren",exact=True).click()
    expect(alice.locator('[data-build-status="succeeded"]')).to_be_visible(timeout=15000)
    assert len(live_server.calls()) == 1


def test_mobile_library_filters_navigation_and_player_host_separation(actors,artifact_dir):
    alice,bob = actors.alice,actors.bob
    for page in (alice,bob):
        page.set_viewport_size({"width":390,"height":844})
        page.emulate_media(color_scheme="dark")
    register(alice,"Alice")
    register(bob,"Bob")
    navigation = alice.get_by_role("navigation",name="Hauptnavigation")
    alice.get_by_role("button", name="Menü öffnen", exact=True).click()
    expect(navigation.get_by_role("link")).to_have_count(3)
    expect(navigation.locator('[aria-current="page"]')).to_have_text("\u00dcbersicht")
    alice.get_by_role("button", name="Menü schließen", exact=True).click()
    assert alice.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    alice.screenshot(path=str(artifact_dir/"overview-mobile.png"),full_page=True)
    upload_world(alice)
    nav(alice, "Spielebibliothek")
    expect(navigation.locator('[aria-current="page"]')).to_have_text("Spiele entdecken")
    alice.get_by_role("button", name="Menü schließen", exact=True).click()
    if alice.locator('#library-more').get_attribute('open') is None:
        alice.locator('#library-more > summary').click()
    alice.get_by_label("Spieltyp",exact=True).select_option("builtin")
    expect(alice.get_by_role("heading",name="Keine passenden Spiele gefunden")).to_be_visible()
    if alice.locator('#library-more').get_attribute('open') is None:
        alice.locator('#library-more > summary').click()
    alice.get_by_label("Spieltyp",exact=True).select_option("custom")
    if alice.locator('#library-more').get_attribute('open') is None:
        alice.locator('#library-more > summary').click()
    alice.get_by_label("Archipelago-Unterstützung",exact=True).select_option("loaded")
    alice.get_by_label("Spiel suchen",exact=True).fill("Browser")
    expect(alice.locator(".game-card:visible")).to_have_count(1)
    expect(alice.get_by_label("Spiel suchen",exact=True)).to_be_focused()
    alice.get_by_label("Genre",exact=True).select_option("Noch nicht zugeordnet")
    if alice.locator('#library-more').get_attribute('open') is None:
        alice.locator('#library-more > summary').click()
    alice.get_by_label("Benötigte Einrichtung",exact=True).select_option("unknown")
    expect(alice.locator("#library-count")).to_have_text("1 von 1 Spielen")
    alice.get_by_label("Spiel suchen",exact=True).fill("keine-treffer")
    expect(alice.locator(".game-card:visible")).to_have_count(0)
    expect(alice.locator("#library-empty")).to_be_visible()
    alice.get_by_role("link",name="Zurücksetzen",exact=True).click()
    expect(alice.locator(".game-card:visible")).to_have_count(1)
    expect(alice.get_by_label("Genre",exact=True)).to_have_value("all")
    expect(alice.get_by_label("Spiel suchen",exact=True)).to_have_value("")
    assert alice.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    alice.screenshot(path=str(artifact_dir/"library-mobile.png"),full_page=True)
    alice.get_by_role("link",name="Spiel öffnen",exact=True).click()
    alice.get_by_role("link", name="Installation", exact=True).click()
    expect(alice.get_by_role("heading",name="So spielst du mit")).to_be_visible()
    alice.get_by_role("link", name="YAMLs & Vorlagen", exact=True).click()
    expect(alice.get_by_role("heading",name="YAMLs & Vorlagen")).to_be_visible()
    assert alice.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    create_lobby(alice,"Mobile Runde")
    join_lobby(bob,"Mobile Runde")
    expect(bob.locator("#host-controls")).to_have_count(0)
    expect(bob.get_by_role("button",name="Seed generieren",exact=True)).to_have_count(0)
    expect(alice.locator("#host-controls")).to_be_visible()
    expect(alice.get_by_role("button",name="Seed generieren",exact=True)).to_be_disabled()
    select_game(alice,"collect",5)
    select_game(bob,"finish",4)
    for page in (alice,bob):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    bob.screenshot(path=str(artifact_dir/"lobby-mobile.png"),full_page=True)
    nav(alice,"Übersicht").click()
    expect(alice.locator("#featured-round")).to_contain_text("Mobile Runde")


def test_installation_guide_edit_from_overview_is_shared_and_responsive(actors, artifact_dir):
    from .test_preferences import set_preference
    alice,bob=actors.alice,actors.bob
    register(alice,'Alice')
    upload_world(alice)
    register(bob,'Bob')
    bob.goto('/games/browser_test_world')
    bob.locator('#game-overview').get_by_role('link',name='Installationsanleitung bearbeiten',exact=True).click()
    expect(bob.get_by_label('Setup-Schritte (Text)',exact=True)).not_to_be_empty()
    bob.get_by_label('Benötigte Einrichtung',exact=True).select_option('mod')
    bob.get_by_label('Voraussetzungen (eine pro Zeile)',exact=True).fill('Own game\nMatching mod')
    bob.get_by_label('Setup-Schritte (Text)',exact=True).fill('Install our mod\n\nConnect using your slot')
    bob.get_by_role('button',name='Guide speichern',exact=True).click()
    expect(bob.locator('#game-overview')).to_contain_text('PC-Spiel + Mod / Randomizer')
    expect(bob.locator('#game-guide')).to_contain_text('Own game')
    expect(bob.locator('#game-guide')).to_contain_text('Install our mod')
    expect(bob.locator('#game-guide')).not_to_contain_text('Einrichtung noch ergänzen')
    expect(bob.get_by_text('Install our mod',exact=True)).to_have_count(1)
    alice.goto('/games/browser_test_world?tab=installation')
    expect(alice.locator('#game-guide')).to_contain_text('Bob')
    expect(alice.locator('#game-guide')).to_contain_text('Connect using your slot')
    for language in ('de','en'):
        bob.set_viewport_size(dict(width=1365,height=950))
        set_preference(bob,'language',language)
        for theme in ('dark','light'):
            bob.set_viewport_size(dict(width=1365,height=950))
            set_preference(bob,'theme',theme)
            for width in (1365,390):
                bob.set_viewport_size(dict(width=width,height=950))
                bob.goto('/games/browser_test_world')
                assert bob.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                bob.screenshot(path=str(artifact_dir/f'guide-overview-{language}-{theme}-{width}.png'),full_page=True)
                bob.locator('#game-overview .game-setup-summary a').click()
                expect(bob.locator('#guide-setup-type')).to_have_value('mod')
                expect(bob.locator('#guide-requirements')).to_have_value('Own game\nMatching mod')
                expect(bob.locator('#guide-steps')).to_have_value('Install our mod\n\nConnect using your slot')
                assert bob.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                bob.screenshot(path=str(artifact_dir/f'guide-editor-{language}-{theme}-{width}.png'),full_page=True)
    bob.locator('#guide-steps').fill('Revised on mobile')
    bob.get_by_role('button',name='Save guide',exact=True).click()
    alice.reload()
    expect(alice.locator('#game-guide')).to_contain_text('Revised on mobile')


def test_catalog_live_filters_and_game_setup(actors, live_server, artifact_dir):
    # Only inert schemas in this test's marked temporary root; never use live data.
    from hub.game_catalog import CATALOG
    index = {"games": {}, "failed": {}, "ap_version": "0.6.8"}
    for slug in CATALOG:
        name = {"smw": "Super Mario World", "aquaria": "Aquaria", "paint": "Paint",
                "mm_2ship": "2 Ship 2 Harkinian (MM)", "nine_sols": "Nine Sols"}.get(slug, slug)
        schema = {"game": name, "slug": slug, "version": "1.0", "custom": False,
                  "presets": {}, "items": [], "locations": [], "options": []}
        (live_server.root / "schemas" / (slug + ".json")).write_text(json.dumps(schema), encoding="utf-8")
        index["games"][slug] = {"game": name, "version": "1.0", "custom": False}
    (live_server.root / "schemas" / "index.json").write_text(json.dumps(index), encoding="utf-8")
    page = actors.alice
    register(page, "Alice")
    page.goto("/games")
    expect(page.locator(".game-card:visible")).to_have_count(len(CATALOG))
    expect(page.get_by_text("Spielbereit", exact=True)).to_have_count(0)
    page.screenshot(path=str(artifact_dir / "catalog-desktop.png"))
    navigations = []
    page.on("request", lambda request: navigations.append(request.url) if request.is_navigation_request() else None)
    search = page.get_by_label("Spiel suchen", exact=True)
    search.fill("aquaria")
    expect(page.locator(".game-card:visible")).to_have_count(1)
    expect(search).to_be_focused()
    page.get_by_label("Genre", exact=True).select_option("Metroidvania")
    if page.locator('#library-more').get_attribute('open') is None:
        page.locator('#library-more > summary').click()
    page.get_by_label("Benötigte Einrichtung", exact=True).select_option("rom")
    expect(page.locator("#library-empty")).to_be_visible()
    expect(page.locator("#library-count")).to_have_text(f"0 von {len(CATALOG)} Spielen")
    if page.locator('#library-more').get_attribute('open') is None:
        page.locator('#library-more > summary').click()
    page.get_by_label("Benötigte Einrichtung", exact=True).select_option("mod")
    expect(page.locator(".game-card:visible h3")).to_have_text("Aquaria")
    assert not navigations, "Live filtering must not navigate or reload"
    filtered_url = page.url
    page.reload()
    expect(page.locator(".game-card:visible h3")).to_have_text("Aquaria")
    expect(page.get_by_label("Genre", exact=True)).to_have_value("Metroidvania")
    page.get_by_role("link", name="Zurücksetzen", exact=True).click()
    expect(page.locator(".game-card:visible")).to_have_count(len(CATALOG))
    search.fill("Super Mario World")
    expect(page.locator(".game-card:visible")).to_have_count(1)
    page.locator(".game-card:visible").get_by_role("link", name="Spiel öffnen", exact=True).click()
    page.get_by_role("link", name="Installation", exact=True).click()
    expect(page.locator("#game-guide")).to_contain_text("Super Mario World (USA).sfc")
    expect(page.locator("#game-guide")).to_contain_text("Generator-Rechner")
    expect(page.get_by_label("Voraussetzung für den Host", exact=True)).to_contain_text("vor der Generierung")
    expect(page.get_by_label("Voraussetzung für den Host", exact=True)).to_contain_text("separaten Server")
    expect(page.locator("#game-guide a[href*='tasvideos.org']")).to_have_count(1)
    page.screenshot(path=str(artifact_dir / "smw-setup-desktop.png"))
    page.set_viewport_size({"width": 390, "height": 1000})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.screenshot(path=str(artifact_dir / "smw-setup-mobile.png"))
    page.goto(filtered_url)
    expect(page.locator(".game-card:visible h3")).to_have_text("Aquaria")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.get_by_role("link", name="Spiel öffnen", exact=True).click()
    page.get_by_role("link", name="Installation", exact=True).click()
    expect(page.locator("#game-guide")).to_contain_text("Eine Kopie des Aquaria-Spielordners")
    expect(page.locator("#game-guide a[href*='Aquaria_Randomizer']")).to_have_count(1)
    for slug, requirement in (('mm_2ship', 'AP-Build'), ('nine_sols', 'r2modman')):
        for width in (1365, 390):
            page.set_viewport_size(dict(width=width, height=1000))
            page.goto('/games/'+slug)
            expect(page.locator('#game-description')).not_to_contain_text('zusätzliche Archipelago-Integration')
            page.get_by_role("link", name="Installation", exact=True).click()
            expect(page.locator('#game-guide')).to_contain_text(requirement)
            expect(page.locator('#game-guide')).not_to_contain_text('Einrichtung noch ergänzen')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            page.screenshot(path=str(artifact_dir/f'{slug}-setup-{width}.png'),full_page=True)
    from .test_preferences import set_preference
    page.set_viewport_size(dict(width=1365, height=1000))
    set_preference(page,'language','en')
    for slug, description in (('mm_2ship','Explore Termina'),('nine_sols','Explore New Kunlun')):
        page.goto('/games/'+slug)
        expect(page.locator('#game-description')).to_contain_text(description)
        page.get_by_role("link", name="Installation", exact=True).click()
        expect(page.locator('#game-guide')).not_to_contain_text('Setup still needs documenting')


def test_admin_deletes_accounts_rounds_and_seeds(actors, live_server, artifact_dir):
    alice, admin = actors.alice, actors.admin
    register(alice, "Alice")
    upload_world(alice)
    lobby_url = create_lobby(alice, "Delete this round")
    select_game(alice)
    mark_ready(alice, "Alice")
    alice.get_by_role("button", name="Seed generieren", exact=True).click()
    expect(alice.locator('[data-build-status="succeeded"]')).to_be_visible()
    assert build_count(live_server) == 1
    login(admin, "TestAdmin")
    admin.goto("/admin")
    expect(admin.get_by_role("heading", name="Accounts verwalten", exact=True)).to_be_visible()
    from .test_preferences import set_preference
    for language in ('de', 'en'):
        set_preference(admin, 'language', language)
        for theme in ('light', 'dark'):
            set_preference(admin, 'theme', theme)
            for width in (390, 1440):
                admin.set_viewport_size(dict(width=width, height=950))
                expect(admin.locator('#admin-system')).to_be_visible()
                assert admin.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                admin.screenshot(path=str(artifact_dir / f'admin-groups-{language}-{theme}-{width}.png'), full_page=True)
    set_preference(admin, 'language', 'de')
    admin.set_viewport_size(dict(width=1440, height=950))
    # Dismiss confirmation: nothing is removed. Accept it on the next attempt.
    admin.evaluate("window.confirm = () => false")
    admin.get_by_role("button", name="Seed löschen", exact=True).click()
    assert build_count(live_server) == 1
    admin.evaluate("window.confirm = () => true")
    admin.get_by_role("button", name="Seed löschen", exact=True).click()
    expect(admin.locator(".flash")).to_contain_text("Seed #1")
    assert build_count(live_server) == 0
    assert not (live_server.root / "sessions/_seeds/1").exists()
    # The round survives the individual seed deletion and can generate again.
    alice.goto(lobby_url)
    expect(alice.get_by_role("heading", name="Delete this round", exact=True)).to_be_visible()
    alice.get_by_role("button", name="Seed generieren", exact=True).click()
    expect(alice.locator('[data-build-status="succeeded"]')).to_be_visible()
    admin.reload()
    admin.get_by_role("button", name="Runde löschen", exact=True).click()
    expect(admin.locator(".flash")).to_contain_text("Delete this round")
    assert build_count(live_server) == 0
    assert not (live_server.root / "sessions/_seeds/2").exists()
    response = alice.goto(lobby_url)
    assert response.status == 404
    admin.get_by_role("row").filter(has=admin.get_by_role("cell", name="Alice", exact=True)).get_by_role("button", name="Account löschen", exact=True).click()
    expect(admin.locator(".flash")).to_contain_text("Konto „Alice“ gelöscht")
    alice.goto("/profile")
    expect(alice.get_by_role("heading", name="Anmelden", exact=True)).to_be_visible()


def test_refresh_preserves_draft_and_active_lobby_navigation(actors, live_server, artifact_dir):
    alice,bob=actors.alice,actors.bob
    register(alice,"Alice");register(bob,"Bob");upload_world(alice)
    lobby=create_lobby(alice,"Live status round");join_lobby(bob,"Live status round")
    select_game(alice)
    alice.get_by_role("button",name="Einstellungen anpassen",exact=True).click()
    editor=alice.locator("#selection-editor")
    editor.get_by_role("spinbutton",name="Difficulty",exact=True).fill("9")
    draft=editor.locator('input[name="_draft"]').input_value()
    select_game(bob);mark_ready(bob,"Bob")
    area(alice,"Mitspieler")
    alice.get_by_role("link",name="Teilnehmer aktualisieren",exact=True).click()
    expect(alice.locator("#session-refresh-status")).to_have_text("Teilnehmer und generierte Runden wurden aktualisiert.")
    expect(alice.locator("#participants-section")).to_contain_text("1 von 2 bereit")
    area(alice,"Spielen")
    expect(editor.get_by_role("spinbutton",name="Difficulty",exact=True)).to_have_value("9")
    assert editor.locator('input[name="_draft"]').input_value()==draft
    editor.get_by_role("button",name="Nur übernehmen",exact=True).click()
    mark_ready(alice,"Alice")
    alice.get_by_role("button",name="Seed generieren",exact=True).click()
    host=generated(alice)
    host.get_by_label("Archipelago-Raum-Link (optional)",exact=True).fill("https://archipelago.gg/room/testroom")
    host.get_by_label("Serveradresse",exact=True).fill("archipelago.gg")
    host.get_by_label("Port",exact=True).fill("38281")
    host.get_by_role("checkbox",name="Ich habe die Verbindung eingerichtet und geprüft.",exact=True).check()
    area(alice,"Verwaltung")
    alice.get_by_role("link",name="Runden aktualisieren",exact=True).click()
    expect(alice.locator("#session-refresh-status")).to_have_text("Teilnehmer und generierte Runden wurden aktualisiert.")
    area(alice,"Dateien & Setup")
    expect(host.get_by_label("Port",exact=True)).to_have_value("38281")
    expect(host.get_by_role("checkbox",name="Ich habe die Verbindung eingerichtet und geprüft.",exact=True)).to_be_checked()
    host.get_by_role("button",name="Verbindung speichern",exact=True).click()
    expect(alice.locator("#connection")).to_contain_text("archipelago.gg:38281")
    # A participant still on the preparation page can refresh into the new state.
    area(bob,"Verlauf")
    bob.get_by_role("link",name="Runden aktualisieren",exact=True).click()
    expect(bob.locator("#connection")).to_contain_text("archipelago.gg:38281")
    expect(bob.get_by_role("button",name="Verbindung speichern",exact=True)).to_have_count(0)
    bob.set_viewport_size(dict(width=390,height=844))
    assert bob.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    bob.screenshot(path=str(artifact_dir/"active-lobby-mobile.png"),full_page=True)
    area(alice, 'Verwaltung')
    alice.once('dialog', lambda dialog: dialog.accept())
    alice.get_by_role('button', name='Seed archivieren', exact=True).click()
    expect(alice.locator('#round-center')).to_have_attribute('data-phase', 'completed')
    bob.goto(lobby)
    expect(bob.locator('#round-center')).to_have_attribute('data-phase', 'completed')
    expect(bob.locator('#round-recap')).to_contain_text('Historischer Zielstatus unvollständig')
    bob.screenshot(path=str(artifact_dir/"completed-lobby-mobile.png"),full_page=True)
    alice.goto(lobby)
    expect(alice.locator("#session-overview")).to_contain_text("Archiviert")
    expect(alice.get_by_role("button",name="Seed generieren",exact=True)).to_have_count(0)
    area(alice,"Dateien & Setup")
    expect(alice.locator("#seed-overview").get_by_role("link",name="Multiworld-ZIP herunterladen",exact=True)).to_be_visible()


def test_direct_defaults_template_explanation_and_single_value_reset(actors, live_server, artifact_dir):
    page = actors.alice
    register(page, "Alice")
    upload_world(page)
    create_lobby(page, "Simple selection")
    page.get_by_role("combobox", name="Ich spiele:", exact=True).select_option("browser_test_world")
    page.get_by_label("Grundeinstellungen", exact=True).select_option("default")
    expect(page.locator("#template-explanation")).to_contain_text("Spiel-Standard")
    page.get_by_role("button", name="Standardwerte übernehmen", exact=True).click()
    expect(page.locator("#selection-editor")).to_have_count(0)
    expect(slot_row(page, "Alice")).to_contain_text(GAME)
    expect(slot_row(page, "Alice")).to_contain_text("Nicht bereit")
    mark_ready(page, "Alice")
    page.locator('#selection-settings > summary').click()
    page.get_by_role("button", name="Einstellungen anpassen", exact=True).click()
    editor = page.locator("#selection-editor")
    mode = editor.get_by_role("combobox", name="Editoransicht", exact=True)
    expect(mode).to_have_value("quick")
    expect(editor.locator("#f-difficulty")).to_be_visible()
    mode.select_option("all")
    expect(editor.locator("details.group[open]")).to_have_count(0)
    editor.locator("details.group > summary").first.click()
    expect(editor.locator('input[name="_inherit"]')).to_have_count(0)
    editor.locator("#f-difficulty").fill("8")
    editor.locator("#f-goal").select_option("collect")
    mode.select_option("quick")
    expect(editor.locator("#f-difficulty")).to_have_value("8")
    editor.locator(".opt:has(#f-difficulty)").get_by_role("button", name="Diesen Wert zurücksetzen", exact=True).click()
    expect(editor.locator("#f-difficulty")).to_have_value("3")
    expect(editor.locator("#f-goal")).to_have_value("collect")
    # Reset changes only the draft; saved readiness survives until Apply.
    expect(slot_row(page, "Alice").get_by_text("Bereit", exact=True)).to_be_visible()
    area(page,"Spielen")
    page.screenshot(path=str(artifact_dir / "yaml-without-inheritance-checkboxes.png"))
    editor.get_by_role("button", name="Nur übernehmen", exact=True).click()
    expect(slot_row(page, "Alice")).to_contain_text("Nicht bereit")
    with closing(sqlite3.connect((live_server.root / "hub.db").as_uri() + "?mode=ro", uri=True)) as conn:
        overrides = json.loads(conn.execute("SELECT option_overrides FROM entries").fetchone()[0])
    assert overrides == {"goal": "collect"}
    area(page,"Spielen")
    ref = page.locator('#add-ref option[value^="c:"]').get_attribute("value")
    page.get_by_label("Grundeinstellungen", exact=True).select_option(ref)
    expect(page.locator("#template-explanation")).to_contain_text("Goal: Collect")
    expect(page.get_by_role("button", name="Vorlage übernehmen", exact=True)).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator("#select-game").scroll_into_view_if_needed()
    page.screenshot(path=str(artifact_dir / "simple-selection-mobile.png"))
    page.get_by_role("button", name="Vorlage übernehmen", exact=True).click()
    expect(page.locator("#selection-editor")).to_have_count(0)
    with closing(sqlite3.connect((live_server.root / "hub.db").as_uri() + "?mode=ro", uri=True)) as conn:
        saved_ref, overrides = conn.execute("SELECT template_ref,option_overrides FROM entries").fetchone()
    assert saved_ref == ref
    assert json.loads(overrides) == {}
