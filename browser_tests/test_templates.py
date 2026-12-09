"""Saved/imported YAML deletion through real forms, ownership and confirmation."""
import json

import pytest
from playwright.sync_api import expect

from .fixtures import GAME
from .test_players import register, upload_world
from .test_preferences import set_preference


@pytest.mark.parametrize(('language', 'theme'), [('de', 'dark'), ('en', 'light')])
def test_saved_yamls_can_be_deleted_from_game_and_profile(actors, live_server, artifact_dir, language, theme):
    alice, bob = actors.alice, actors.bob
    register(alice, 'Alice')
    upload_world(alice)
    register(bob, 'Bob')
    alice.goto('/games/browser_test_world/templates/new')
    alice.get_by_label('Name der Vorlage', exact=True).fill('My saved settings')
    alice.get_by_role('button', name='Vorlage speichern', exact=True).click()
    for name, shared in (('Shared import', True), ('Private import', False)):
        alice.goto('/import')
        alice.get_by_label('… oder Inhalt einfügen', exact=True).fill(
            f'name: Alice\ndescription: {name}\ngame: {GAME}\n{GAME}:\n  goal: collect\n')
        alice.get_by_role('checkbox', name='Für die Gruppe freigeben', exact=True).set_checked(shared)
        alice.get_by_role('button', name='Importieren', exact=True).click()
        expect(alice.get_by_role('link', name=f'{GAME} – {name}', exact=True)).to_be_visible()

    bob.goto('/games/browser_test_world?tab=templates')
    expect(bob.get_by_role('button', name='Vorlage löschen', exact=True)).to_have_count(0)
    expect(bob.locator('[data-template-row]').filter(has_text='Private import')).to_have_count(0)
    bob.goto('/profile')
    expect(bob.locator('.saved-template')).to_have_count(0)

    alice.goto('/profile')
    set_preference(alice, 'language', language)
    set_preference(alice, 'theme', theme)
    delete_label = 'Vorlage löschen' if language == 'de' else 'Delete template'
    for width in (1365, 390):
        alice.set_viewport_size(dict(width=width, height=950))
        for path, name in (('/profile', 'profile'), ('/games/browser_test_world?tab=templates', 'game')):
            alice.goto(path)
            expect(alice.get_by_role('button', name=delete_label, exact=True, include_hidden=True)).to_have_count(3)
            assert alice.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            alice.screenshot(path=str(artifact_dir/f'yaml-delete-{name}-{language}-{theme}-{width}.png'), full_page=True)

    # A second tab shares the login and lets this test dismiss the native dialog;
    # the standard actor tab automatically accepts confirmation prompts.
    alice = alice.context.new_page()
    alice.set_viewport_size(dict(width=390, height=950))
    alice.goto(live_server.url+'/profile')
    row = alice.locator('.saved-template').filter(has_text='My saved settings')
    alice.once('dialog', lambda dialog: dialog.dismiss())
    row.get_by_role('button', name=delete_label, exact=True).click()
    expect(row).to_have_count(1)
    alice.reload()
    expect(alice.locator('.saved-template')).to_have_count(3)
    alice.on('dialog', lambda dialog: dialog.accept())
    row.get_by_role('button', name=delete_label, exact=True).click()
    expect(alice).to_have_url(live_server.url+'/profile#my-templates')
    expect(alice.locator('.saved-template')).to_have_count(2)

    alice.goto('/games/browser_test_world?tab=templates')
    card = alice.locator('[data-template-row]').filter(has_text='Shared import')
    source_url = card.locator('a[href$="/source"]').get_attribute('href')
    card.locator('.template-menu > summary').click()
    card.get_by_role('button', name=delete_label, exact=True).click()
    expect(alice.locator('[data-template-row]').filter(has_text='Shared import')).to_have_count(0)
    assert alice.context.request.get(source_url).status == 404
    bob.goto('/games/browser_test_world?tab=templates')
    expect(bob.locator('[data-template-row]').filter(has_text='Shared import')).to_have_count(0)

    # Removing loaded options must not prevent cleaning up a private saved YAML.
    index_path = live_server.root/'schemas'/'index.json'
    index = json.loads(index_path.read_text(encoding='utf-8'))
    index['games'].pop('browser_test_world')
    index_path.write_text(json.dumps(index), encoding='utf-8')
    alice.goto('/profile')
    alice.locator('.saved-template').filter(has_text='Private import').get_by_role('button', name=delete_label, exact=True).click()
    expect(alice).to_have_url(live_server.url+'/profile#my-templates')
    expect(alice.locator('.saved-template')).to_have_count(0)
    assert alice.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    alice.screenshot(path=str(artifact_dir/f'yaml-delete-empty-{language}-{width}.png'), full_page=True)


def test_editor_modes_structured_items_and_preview_preserve_saved_values(actors, live_server, artifact_dir):
    import yaml
    from .fixtures import SLUG

    page = actors.alice
    register(page, "Alice")
    upload_world(page)
    path = live_server.root / "schemas" / f"{SLUG}.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["options"] += [
        {"key": "start_inventory", "name": "Start Inventory", "kind": "counter", "default": {},
         "min": 0, "max": 10, "items": True, "locations": False, "valid_keys": [],
         "group": "Items", "simple": True, "doc": "Begin with selected items."},
        {"key": "complex", "name": "Complex", "kind": "raw", "container": "dict", "default": {},
         "group": "Advanced", "simple": False, "doc": "Advanced configuration."},
    ]
    path.write_text(json.dumps(schema), encoding="utf-8")
    page.goto(f"/import?game={SLUG}")
    page.locator("textarea[name=text]").fill(
        f"name: Alice\ndescription: Weighted source\ngame: {GAME}\n{GAME}:\n"
        "  death_link: false\n  goal: {finish: 1, collect: 2}\n"
        "  start_inventory: {Potion: 2}\n  complex: {nested: [1, {key: value}]}\n"
    )
    page.get_by_role("button", name="Importieren", exact=True).click()
    page.get_by_role("link", name=f"{GAME} – Weighted source", exact=True).click()
    row = page.locator("[data-template-row]").filter(has_text="Weighted source")
    row.locator(".template-menu > summary").click()
    row.get_by_role("link", name="Anpassen (Kopie)", exact=True).click()
    option_search = page.locator("[data-option-search]")
    option_search.fill("Begin with")
    page.get_by_role("textbox", name="Anzahl für Potion", exact=True).fill("4")
    page.get_by_role("combobox", name="Name suchen …", exact=True).fill("Key")
    page.get_by_role("button", name="Hinzufügen", exact=True).click()
    option_search.fill("goal")
    mode = page.get_by_role("combobox", name="Editoransicht", exact=True)
    expect(page.locator("#f-goal")).to_be_hidden()
    mode.select_option("expert")
    expect(page.locator("#f-goal")).to_contain_text("collect: 2")
    mode.select_option("all")
    page.locator("[data-option-changed]").check()
    option_search.fill("")
    expect(page.locator(".opt:visible")).to_have_count(1)
    page.locator("[data-editor-preview] > summary").click()
    preview = page.locator("[data-editor-preview] pre")
    expect(preview).to_contain_text("Potion: 4")
    page.get_by_role("textbox", name="Anzahl für Potion", exact=True).fill("bad")
    expect(page.locator("[data-preview-errors]")).to_contain_text("Anzahl muss eine Zahl sein")
    expect(page.get_by_role("button", name="YAML herunterladen", exact=True)).to_be_disabled()
    page.get_by_role("textbox", name="Anzahl für Potion", exact=True).fill("4")
    expect(preview).to_contain_text("Potion: 4")
    values = yaml.safe_load(preview.inner_text())[GAME]
    assert values["death_link"] is False
    assert values["goal"] == {"finish": 1, "collect": 2}
    assert values["start_inventory"] == {"Potion": 4, "Key": 1}
    assert values["complex"] == {"nested": [1, {"key": "value"}]}
    page.reload()
    option_search.fill("start_inventory")
    expect(page.get_by_role("textbox", name="Anzahl für Potion", exact=True)).to_have_value("4")
    page.set_viewport_size({"width": 390, "height": 950})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    for control in (mode, page.get_by_role("checkbox", name="Nur geänderte Einstellungen", exact=True)):
        label = page.locator("label").filter(has=control)
        assert label.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    page.screenshot(path=str(artifact_dir / "structured-editor-mobile.png"), full_page=True)
    page.get_by_role("button", name="Vorlage speichern", exact=True).click()
    expect(page.locator("[data-template-row]").filter(has_text="Weighted source (angepasst)")).to_be_visible()


def test_compare_applies_selected_values_as_a_personal_template(actors, artifact_dir):
    page = actors.alice
    register(page, 'Alice')
    upload_world(page)
    page.goto('/import?game=browser_test_world')
    page.locator('textarea[name=text]').fill(
        f'name: Alice\ndescription: Compare source\ngame: {GAME}\n{GAME}:\n'
        '  difficulty: 7\n  goal: {finish: 1, collect: 2}\n  death_link: false\n')
    page.get_by_role('button', name='Importieren', exact=True).click()
    page.get_by_role('link', name=f'{GAME} – Compare source', exact=True).click()
    row = page.locator('[data-template-row]').filter(has_text='Compare source')
    row.locator('.template-menu > summary').click()
    row.get_by_role('link', name='Mit Spiel-Standard vergleichen', exact=True).click()
    comparison = page.locator('#template-comparison')
    expect(comparison.locator('tbody tr:visible')).to_have_count(2)
    comparison.get_by_role('searchbox', name='Abweichungen suchen').fill('goal')
    goal = comparison.locator('tbody tr:visible')
    expect(goal).to_have_count(1)
    goal.get_by_text('YAML-Wert', exact=True).click()
    expect(goal).to_contain_text('collect: 2')
    comparison.get_by_role('checkbox', name='Wert übernehmen: Goal').check()
    comparison.get_by_role('searchbox', name='Abweichungen suchen').clear()
    comparison.get_by_role('checkbox', name='Auch explizit gespeicherte Standardwerte anzeigen').check()
    comparison.get_by_role('checkbox', name='Wert übernehmen: Death Link').check()
    for language, theme in [('de', 'dark'), ('en', 'light'), ('de', 'light'), ('en', 'dark')]:
        page.set_viewport_size({'width': 1365, 'height': 850})
        set_preference(page, 'language', language)
        set_preference(page, 'theme', theme)
        for width in (1365, 390):
            page.set_viewport_size({'width': width, 'height': 850})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            comparison.screenshot(path=str(artifact_dir / f'yaml-comparison-{language}-{theme}-{width}.png'))
    # Preferences reload the page, so make both selections in the final view.
    comparison.locator('[data-comparison-explicit]').check()
    comparison.locator('[name=pick][value=death_link]').check()
    comparison.locator('[name=pick][value=goal]').check()
    comparison.locator('button[value=compare]').click()
    expect(page.locator('[name=shared]')).not_to_be_checked()
    page.locator('[data-editor-preview] > summary').click()
    preview = page.locator('[data-editor-preview] pre')
    expect(preview).to_contain_text('collect: 2')
    expect(preview).to_contain_text('difficulty: 3')
    page.locator('[name=name]').fill('My compared settings')
    page.locator('.sticky-save button[value=save]').click()
    expect(page.locator('[data-template-row]').filter(has_text='My compared settings')).to_be_visible()
    expect(page.locator('[data-template-row]').filter(has_text='Compare source')).to_be_visible()
