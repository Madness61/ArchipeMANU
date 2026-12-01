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
    alice.get_by_role('button', name='Speichern', exact=True).click()
    for name, shared in (('Shared import', True), ('Private import', False)):
        alice.goto('/import')
        alice.get_by_label('… oder Inhalt einfügen', exact=True).fill(
            f'name: Alice\ndescription: {name}\ngame: {GAME}\n{GAME}:\n  goal: collect\n')
        alice.get_by_role('checkbox', name='Für die Gruppe freigeben', exact=True).set_checked(shared)
        alice.get_by_role('button', name='Importieren', exact=True).click()
        expect(alice.get_by_role('link', name=f'{GAME} – {name}', exact=True)).to_be_visible()

    bob.goto('/games/browser_test_world')
    expect(bob.get_by_role('button', name='Vorlage löschen', exact=True)).to_have_count(0)
    expect(bob.get_by_role('heading', name='Private import', exact=False)).to_have_count(0)
    bob.goto('/profile')
    expect(bob.locator('.saved-template')).to_have_count(0)

    alice.goto('/profile')
    set_preference(alice, 'language', language)
    set_preference(alice, 'theme', theme)
    delete_label = 'Vorlage löschen' if language == 'de' else 'Delete template'
    for width in (1365, 390):
        alice.set_viewport_size(dict(width=width, height=950))
        for path, name in (('/profile', 'profile'), ('/games/browser_test_world', 'game')):
            alice.goto(path)
            expect(alice.get_by_role('button', name=delete_label, exact=True)).to_have_count(3)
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

    alice.goto('/games/browser_test_world')
    card = alice.locator('.preset-grid > .card').filter(has_text='Shared import')
    source_url = card.locator('a[href$="/source"]').get_attribute('href')
    card.get_by_role('button', name=delete_label, exact=True).click()
    expect(alice.locator('.preset-grid > .card').filter(has_text='Shared import')).to_have_count(0)
    assert alice.context.request.get(source_url).status == 404
    bob.goto('/games/browser_test_world')
    expect(bob.get_by_role('heading', name='Shared import', exact=False)).to_have_count(0)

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
