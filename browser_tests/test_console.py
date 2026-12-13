"""Two real browsers and the real bridge against an inert localhost AP protocol server."""
import json
import re
import sqlite3
import time
from contextlib import closing

from playwright.sync_api import expect

from .fake_ap import FakeAP
from .fixtures import GAME
from .test_players import area, generated, register, upload_world, create_lobby, join_lobby, select_game, mark_ready


def configure_room(page, password=''):
    settings=page.locator('#console-room-settings')
    if settings.get_attribute('open') is None:
        settings.locator('summary').click()
    page.get_by_label('Raumpasswort (optional)',exact=True).fill(password)
    page.get_by_label('Verbindungsart',exact=True).select_option('ws')
    with page.expect_response(lambda response: response.url.endswith('/console/recording/start')
                              and response.request.method == 'POST') as submitted:
        page.get_by_role('button',name='Raumverbindung aktualisieren',exact=True).click()
    assert submitted.value.status == 202, submitted.value.text()
    expect(page.locator('#console-state')).to_have_text('Mit Archipelago verbunden · WS',timeout=20000)


def set_hints(page, mode):
    settings = page.locator('#console-settings')
    if settings.get_attribute('open') is None:
        settings.locator('summary').first.click()
    settings.locator('#console-hints').select_option(mode)
    expect(settings.locator('#console-hints')).to_be_enabled()
    settings.locator('summary').first.click()


def test_long_merged_history_quick_filters_and_unavailable_notifications(actors, artifact_dir):
    from urllib.parse import parse_qs, urlsplit
    a = actors.alice
    register(a, 'Alice'); upload_world(a); create_lobby(a, 'Long history')
    select_game(a); mark_ready(a, 'Alice'); a.reload()
    a.get_by_role('button', name='Seed generieren', exact=True).click()
    generated(a)
    url = a.locator('#ap-console').get_attribute('data-base')
    baseline = a.context.request.get(url + '/data?notices=1').json()

    def history(route):
        query = parse_qs(urlsplit(route.request.url).query)
        result = dict(baseline)
        for field, cursor, before, after in [('events', 'cursor', 'before', 'after'),
                                             ('deathlinks', 'deathlink_cursor', 'death_before', 'death_after')]:
            end = int(query.get(before, [251])[0])
            rows = [] if after in query else [dict(id=i, kind='chat' if field == 'events' else 'deathlinks',
                at=1000 + i, text=f'{field} {i}', visibility='team') for i in range(max(1, end - 100), end)]
            result[field] = rows
            result[cursor] = rows[-1]['id'] if rows else int(query.get(after, [0])[0])
        route.fulfill(json=result)

    a.route('**/console/data?*', history)
    a.add_init_script('window.Notification = undefined')
    a.goto(url + '?popout=1')
    expect(a.locator('.console-line')).to_have_count(200)
    a.locator('#console-more > summary').click()
    for count in (400, 500):
        a.locator('#console-older').click()
        expect(a.locator('.console-line')).to_have_count(count)
    expect(a.locator('#console-older')).to_be_disabled()
    rows = a.locator('.console-line').evaluate_all('rows => rows.map(row => [Number(row.dataset.at), row.dataset.eventId])')
    assert len({row[1] for row in rows}) == 500
    assert [row[0] for row in rows] == sorted(row[0] for row in rows)
    a.locator('#console-more > summary').click()
    a.locator('[data-console-filter="chat"]').click()
    expect(a.locator('[data-console-filter="chat"]')).to_have_attribute('aria-pressed', 'true')
    expect(a.locator('#console-kind')).to_have_value('chat')
    a.locator('#console-settings > summary').click()
    a.locator('#console-notification-settings > summary').click()
    expect(a.get_by_role('checkbox', name='Eigene Progression-Items · Browser')).to_be_disabled()
    expect(a.locator('[data-notification-message]')).to_contain_text('nicht verfügbar')
    a.locator('#console-settings > summary').click()
    for width in (360, 1365):
        a.set_viewport_size(dict(width=width, height=780))
        assert a.evaluate('document.documentElement.scrollWidth <= innerWidth')
        a.screenshot(path=str(artifact_dir / f'long-history-{width}.png'))


def test_recovered_delivery_batch_in_console_and_popout(actors, artifact_dir):
    from .test_preferences import set_preference
    a = actors.alice
    a.context.add_init_script("""window.itemNotifications = [];
      window.Notification = class {
        static permission = 'granted';
        static requestPermission() { return Promise.resolve('granted'); }
        constructor(title, options) { itemNotifications.push(options.body); }
      };""")
    with FakeAP(game=GAME, names=('Alice',), seed='BROWSER_TEST') as server:
        server.emit_live = False
        server.history[1] = [[501, location, 1, 1] for location in range(3000, 3128)]
        register(a, 'Alice'); upload_world(a); create_lobby(a, 'Recovered deliveries')
        select_game(a); mark_ready(a, 'Alice'); a.reload()
        a.get_by_role('button', name='Seed generieren', exact=True).click()
        host = generated(a)
        host.get_by_label('Serveradresse', exact=True).fill('127.0.0.1')
        host.get_by_label('Port', exact=True).fill(str(server.port))
        host.get_by_role('button', name='Verbindung speichern', exact=True).click()
        expect(a.locator('#console-state')).to_contain_text('Mit Archipelago verbunden', timeout=20000)
        batch = a.locator('.console-sync')
        expect(batch.locator('summary')).to_have_text('128 frühere Items synchronisiert')
        expect(batch).not_to_have_attribute('open', '')
        batch.locator('summary').click()
        expect(batch.locator('.console-stamp').first).to_have_text('—')
        expect(batch.locator('.console-stamp').first).to_have_attribute('title', re.compile('Fundzeit unbekannt'))
        batch.get_by_role('button', name='Frühere Nachrichten').click()
        expect(batch.locator('.console-items')).to_have_count(128)
        expect(batch.get_by_role('button', name='Frühere Nachrichten')).to_be_hidden()
        expect(batch.locator('.console-item-place')).to_have_count(128)
        a.locator('#console-search').fill('Check #3000')
        expect(a.locator('#console-log .console-items')).to_have_count(1)
        expect(a.locator('#console-log .console-item-place')).to_contain_text('Check #3000')
        expect(batch).to_have_count(0)
        a.locator('#console-search').fill('')
        expect(batch.locator('summary')).to_have_text('128 frühere Items synchronisiert')
        a.locator('#console-settings > summary').click()
        a.locator('#console-notification-settings > summary').click()
        with a.expect_response(lambda response: response.url.endswith('/personal') and response.request.method == 'POST'):
            a.get_by_role('checkbox', name='Eigene Progression-Items · Browser').check()
        a.locator('#console-settings > summary').click()
        a.evaluate("Object.defineProperty(document, 'hidden', {configurable: true, get: () => true})")
        server.send(server.clients[0], [
            dict(cmd='ReceivedItems', index=128, items=[[502, location, 1, 0] for location in range(4100, 4105)]),
            dict(cmd='PrintJSON', type='ItemSend', receiving=1, item=[502, 1002, 1, 1]),
        ])
        a.wait_for_function('itemNotifications.length === 1', timeout=20000)
        a.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
        expect(a.locator('.console-sync > summary').last).to_have_text('5 frühere Items synchronisiert')
        live = a.locator('#console-log > .console-items')
        expect(live.locator('time')).to_have_text(re.compile(r'^\d\d:\d\d:\d\d$'))
        expect(live.locator('.console-item-name')).to_have_text('Potion')
        assert len(a.evaluate('itemNotifications')) == 1
        a.screenshot(path=str(artifact_dir / 'compact-console-desktop.png'))
        popup = a.context.new_page()
        popup.set_viewport_size(dict(width=360, height=670))
        popup.goto(a.locator('#ap-console').get_attribute('data-base') + '?popout=1')
        expect(popup.locator('.console-sync > summary').first).to_have_text('128 frühere Items synchronisiert')
        expect(popup.locator('#console-log > .console-items .console-item-name')).to_have_text('Potion')
        assert popup.evaluate('document.documentElement.scrollWidth <= innerWidth')
        popup.screenshot(path=str(artifact_dir / 'compact-console-popout-mobile.png'))
        popup.locator('#console-settings > summary').click()
        popup.locator('#console-source').select_option('live')
        expect(a.locator('#console-source')).to_have_value('live')
        expect(batch).to_have_count(0)
        expect(popup.locator('.console-sync')).to_have_count(0)
        expect(live.locator('.console-item-name')).to_have_text('Potion')
        a.locator('#console-search').fill('Check #3000')
        expect(a.locator('#console-search-scope')).to_be_visible()
        expect(a.locator('#console-log .console-items')).to_have_count(0)
        popup.reload()
        expect(popup.locator('#console-source')).to_have_value('live')
        popup.locator('#console-settings > summary').click()
        popup.locator('#console-source').select_option('all')
        expect(a.locator('#console-search-scope')).to_be_hidden()
        expect(a.locator('#console-log .console-item-place')).to_contain_text('Check #3000')
        a.locator('#console-search').fill('')
        popup.locator('#console-search').fill('')
        expect(popup.locator('#console-log > .console-items .console-item-name')).to_have_text('Potion')
        assert len(a.evaluate('itemNotifications')) == 1
        popup.wait_for_function('window.itemNotifications.length === 0')
        server.send(server.clients[0], [dict(cmd='PrintJSON', type='ItemSend', receiving=1, item=[501, 2888, 1, 1])])
        expect(popup.locator('#console-log .console-item-place').filter(has_text='Check #2888')).to_be_visible()
        expect(a.locator('#console-log .console-item-place').filter(has_text='Check #2888')).to_be_visible()
        assert len(a.evaluate('itemNotifications')) + len(popup.evaluate('itemNotifications')) == 2
        popup.close()
        set_preference(a, 'language', 'en')
        set_preference(a, 'theme', 'light')
        a.set_viewport_size(dict(width=390, height=920))
        expect(batch.locator('summary').first).to_have_text('128 earlier items synced')
        assert a.evaluate('document.documentElement.scrollWidth <= innerWidth')
        a.locator('#console-log').screenshot(path=str(artifact_dir / 'compact-console-mobile-light.png'))


def test_popout_stream_removes_private_content_and_filters_public_chat(actors, live_server, artifact_dir):
    from .test_preferences import set_preference
    alice = actors.alice
    register(alice, 'Alice'); upload_world(alice); create_lobby(alice, 'Stream test')
    select_game(alice); mark_ready(alice, 'Alice'); alice.reload()
    alice.get_by_role('button', name='Seed generieren', exact=True).click()
    generated(alice)
    area(alice, 'Spielen')
    visit = alice.locator('#round-visit')
    if visit.get_attribute('open') is None:
        visit.locator('summary').click()
    expect(visit.locator('[data-visit-status]')).to_contain_text('Erster Besuch')
    visit.get_by_role('button', name='Als gesehen markieren').click()
    expect(visit).not_to_have_attribute('open', '')
    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn:
        build = conn.execute('SELECT id FROM seed_builds').fetchone()[0]
        uid = conn.execute("SELECT id FROM users WHERE username='Alice'").fetchone()[0]
        for owner, kind, payload in [(uid, 'system', {'text': 'Private response'}),
                                     (None, 'chat', {'text': 'Public stream chat'}),
                                     (None, 'items', dict(type='item', item_id=42, location_id=8, source='live',
                                               sender='Alice', recipient='Alice', sender_game=GAME, recipient_game=GAME))]:
            conn.execute('INSERT INTO console_events(build_id,user_id,kind,payload,observed_at) VALUES (?,?,?,?,?)',
                         (build, owner, kind, json.dumps(payload), time.time()))
        conn.commit()
    popup = alice.context.new_page()
    popup.set_viewport_size(dict(width=390, height=800))
    base = f'{live_server.url}/sessions/1/builds/{build}/console'
    popup.goto(base + '?popout=1')
    expect(popup.locator('#console-log')).to_contain_text('Private response')
    expect(popup.locator('#console-log')).to_contain_text('Check #8')
    delayed = []

    def handle(route):
        if 'stream=1' not in route.request.url and not delayed:
            delayed.append(route)
        else:
            route.continue_()

    popup.route('**/console/data?*', handle)
    with popup.expect_request(lambda request: '/console/data?' in request.url):
        pass
    popup.get_by_role('link', name='Stream-Modus aktivieren', exact=True).click()
    expect(popup.locator('.stream-status')).to_contain_text('Stream-Modus aktiv')
    expect(popup.locator('#console-command,#console-player-connection,#console-notifications')).to_have_count(0)
    expect(popup.locator('#console-log')).to_contain_text('Public stream chat')
    expect(popup.locator('#console-log')).not_to_contain_text('Private response')
    expect(popup.locator('#console-log')).not_to_contain_text('Check #8')
    popup.locator('#console-settings > summary').click()
    popup.get_by_role('checkbox', name='Öffentlichen Chat anzeigen').uncheck()
    expect(popup.locator('#console-log')).not_to_contain_text('Public stream chat')
    popup.get_by_role('button', name='Dashboard', exact=True).click()
    expect(popup.locator('#popout-overview .popout-players')).to_contain_text('Alice')
    fullscreen = popup.locator('#popout-fullscreen')
    if fullscreen.is_visible():
        fullscreen.click()
        expect(fullscreen).to_have_text('Vollbild verlassen')
        fullscreen.click()
    for width in (390, 1280):
        popup.set_viewport_size(dict(width=width, height=800))
        assert popup.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        popup.screenshot(path=str(artifact_dir / f'stream-mode-{width}.png'))
    set_preference(alice, 'language', 'en')
    set_preference(alice, 'theme', 'light')
    popup.set_viewport_size(dict(width=390, height=800))
    popup.reload()
    expect(popup.locator('.stream-status')).to_contain_text('Stream mode active')
    expect(popup.locator('#popout-overview .popout-players')).to_contain_text('Alice')
    popup.screenshot(path=str(artifact_dir / 'stream-mode-en-light.png'))
    popup.get_by_role('link', name='Exit stream mode', exact=True).click()
    expect(popup.locator('#console-log')).to_contain_text('Private response')


def test_shared_reader_inline_finder_and_spectator(actors,artifact_dir):
    from .test_players import login
    from .test_redesign import capture
    a,b,viewer=actors.alice,actors.bob,actors.admin
    with FakeAP(game=GAME,names=('Alice','Bob'),seed='BROWSER_TEST') as server:
        server.announce_joins = True
        register(a,'Alice');register(b,'Bob');upload_world(a)
        create_lobby(a,'Ein gemeinsamer Verlauf');join_lobby(b,'Ein gemeinsamer Verlauf')
        select_game(a);select_game(b);mark_ready(a,'Alice');mark_ready(b,'Bob')
        a.reload();a.get_by_role('button',name='Seed generieren',exact=True).click()
        host=generated(a)
        host.get_by_label('Serveradresse',exact=True).fill('127.0.0.1')
        host.get_by_label('Port',exact=True).fill(str(server.port))
        host.get_by_role('button',name='Verbindung speichern',exact=True).click()
        expect(a.locator('#console-state')).to_contain_text('Mit Archipelago verbunden',timeout=20000)
        expect(a.locator('#console-room-link-row')).to_be_hidden()
        url=a.url;base=a.locator('#ap-console').get_attribute('data-base')
        b.goto(url);login(viewer,'TestAdmin');viewer.goto(url)
        for page in (a,b,viewer):
            expect(page.locator('#console-log')).to_contain_text('Progression Key')
            expect(page.locator('#console-log').get_by_text('Itemaufzeichnung gestartet', exact=False)).to_have_count(0)
            expect(page.locator('#console-diagnostics')).to_contain_text('Itemaufzeichnung gestartet')
            expect(page.locator('#console-log')).not_to_contain_text('Alice tracking has joined.')
            expect(page.locator('#console-connect')).to_have_count(0)
        assert len(server.clients)==1
        server.send(server.clients[0], [dict(cmd='PrintJSON', type='Join', team=0, slot=1, tags=['AP'],
                                             data=[dict(text='Alice playing has joined.')])])
        for page in (a,b,viewer):
            expect(page.locator('#console-log')).to_contain_text('Alice playing has joined.')
        expect(viewer.locator('#console-command')).to_have_count(0)
        blocked=viewer.evaluate("""async base=>{const response=await fetch(base+'/command',{method:'POST',headers:{'X-CSRF-Token':document.getElementById('ap-console').dataset.csrf},body:new URLSearchParams({text:'/hint Key',slot:'Alice',automatic:'1'})});return response.status;}""",base)
        assert blocked==403
        for page in (a,b):
            set_hints(page, 'all')
            page.get_by_label('Nachricht oder Befehl',exact=True).fill('/hint Key')
            page.get_by_role('button',name='Senden',exact=True).click()
        expect(a.locator('#console-log')).to_contain_text('Privater Hinweis für Alice')
        expect(b.locator('#console-log')).to_contain_text('Privater Hinweis für Bob')
        expect(b.locator('#console-log')).not_to_contain_text('Privater Hinweis für Alice')
        expect(viewer.locator('#console-log')).not_to_contain_text('Privater Hinweis')
        assert sorted(server.commands)==[('Alice','!hint Key'),('Bob','!hint Key')]
        assert len(server.clients)==3
        a.get_by_label('Nachricht oder Befehl',exact=True).fill('Hallo Bob, gemeinsam lesen!')
        a.get_by_role('button',name='Senden',exact=True).click()
        for page in (a,b,viewer):
            expect(page.locator('#console-log')).to_contain_text('Hallo Bob, gemeinsam lesen!')
            expect(page.locator('.console-chat')).to_have_count(1)
        b.locator('#console-log .console-player-name').first.click()
        expect(b.locator('#round-player-name')).to_have_text('Bob')
        expect(b.locator('[data-round-view="players"]')).to_have_attribute('aria-current','page')
        finder=a.locator('#live-item-finder')
        a.locator('#console-log .console-item-name').first.click()
        expect(finder.locator('#live-item-query')).to_have_value('Progression Key')
        expect(finder.locator('#live-item-consent')).to_be_visible()
        finder.get_by_label('Item, Empfänger oder Spiel',exact=True).fill('Key')
        finder.get_by_role('button',name='Suchen',exact=True).click()
        expect(finder.locator('#live-item-results')).not_to_contain_text('Chest')
        finder.get_by_role('button',name='Fundort-Spoiler bewusst freigeben',exact=True).click()
        expect(finder.locator('.live-item-result')).to_have_count(2)
        expect(finder.locator('#live-item-count')).to_have_text('2 Treffer')
        expect(finder.locator('#live-item-next')).to_be_hidden()
        expect(finder.locator('#live-item-results')).to_contain_text('Bob')
        expect(finder.locator('#live-item-results')).not_to_contain_text('Chest')
        finder.locator('.live-item-result summary').first.click()
        expect(finder.locator('.live-item-result details[open]')).to_contain_text('Chest')
        server.send(server.clients[0], [dict(cmd='PrintJSON', type='ItemSend', receiving=1, item=[1, 20, 2, 1])])
        expect(finder.locator('.live-item-result').filter(has=a.get_by_text('Alice', exact=True))).to_contain_text('Gefunden')
        expect(a.locator('#progression-panel')).not_to_be_visible()
        expect(a.locator('#console-log')).to_contain_text('Hallo Bob, gemeinsam lesen!')
        capture(a,artifact_dir,'shared-console-inline-search')
        finder.get_by_role('button',name='Spoiler wieder sperren',exact=True).click()
        expect(finder.locator('.live-item-result')).to_have_count(0)
        assert all(packet['cmd'] not in ('LocationChecks','LocationScouts','StatusUpdate') for packet in server.packets)


def test_console_items_commands_private_hints_and_mobile(actors, artifact_dir):
    alice,bob = actors.alice,actors.bob
    with FakeAP(game=GAME,names=("Alice","Bob"),seed="BROWSER_TEST",password="Test room") as server:
        register(alice,"Alice"); register(bob,"Bob")
        upload_world(alice)
        lobby = create_lobby(alice,"Unsere Konsolenrunde")
        join_lobby(bob,"Unsere Konsolenrunde")
        select_game(alice); select_game(bob)
        mark_ready(alice,"Alice"); mark_ready(bob,"Bob")
        alice.reload()
        alice.get_by_role("button",name="Seed generieren",exact=True).click()
        build = generated(alice)
        build.get_by_label("Serveradresse",exact=True).fill("127.0.0.1")
        build.get_by_label("Port",exact=True).fill(str(server.port))
        build.get_by_role("button",name="Verbindung speichern",exact=True).click()
        expect(alice.get_by_role("heading",level=1)).to_have_text("Unsere Konsolenrunde")
        expect(alice.locator('#ap-console')).to_be_visible()
        expect(alice.locator('[data-round-view="play"]')).to_have_text('Live')
        expect(alice.locator("#console-error")).to_contain_text("Raumpasswort",timeout=15000)
        configure_room(alice,'Test room')
        expect(alice.locator("#console-state")).to_have_text("Mit Archipelago verbunden · WS",timeout=15000)
        expect(alice.locator("#console-error")).to_be_hidden()
        expect(alice.locator("#console-log")).to_contain_text("Bob → Alice: Progression Key",timeout=15000)
        expect(alice.locator("#console-log")).to_contain_text("Old Fortress - Chest")
        console_url = alice.url
        bob.goto(console_url)
        expect(bob.locator('#console-connect')).to_have_count(0)
        expect(bob.locator("#console-log")).to_contain_text("Bob → Alice: Progression Key")
        alice.get_by_role('button',name='Befehl einfügen',exact=True).click()
        alice.locator('[data-insert-command="/hint "]').click()
        expect(alice.get_by_label('Nachricht oder Befehl',exact=True)).to_have_value('/hint ')
        assert not any(p['cmd']=='Say' and p['text'] != '!status' for p in server.packets)
        set_hints(alice, 'all')
        alice.get_by_label("Nachricht oder Befehl",exact=True).fill("/hint Progression Key")
        alice.get_by_role("button",name="Senden",exact=True).click()
        expect(alice.locator("#console-log")).to_contain_text("Privater Hinweis für Alice")
        expect(alice.locator("#console-log")).to_contain_text("<script>never_execute()</script>")
        assert not alice.evaluate("typeof never_execute !== 'undefined'")
        expect(bob.locator("#console-log")).not_to_contain_text("Privater Hinweis für Alice")
        alice.get_by_label("Nachricht oder Befehl",exact=True).fill("/rec")
        expect(alice.locator('#console-command-menu')).to_be_visible()
        alice.keyboard.press('ArrowDown');alice.keyboard.press('Enter')
        expect(alice.get_by_label('Nachricht oder Befehl',exact=True)).to_have_value('/received')
        assert [p['text'] for p in server.packets if p['cmd'] == 'Say' and p['text'] != '!status'] == ['!hint Progression Key']
        alice.get_by_role("button",name="Senden",exact=True).click()
        alice.locator('#console-more > summary').click()
        alice.locator('#console-technical').check()
        expect(alice.locator("#console-log")).to_contain_text("Progression Key ← Bob")
        alice.locator('#console-technical').uncheck()
        expect(alice.locator("#console-log")).not_to_contain_text("Progression Key ← Bob")
        alice.locator('#console-more > summary').click()
        composer = alice.get_by_label('Nachricht oder Befehl', exact=True)
        expect(composer).to_have_value('')
        composer.press('ArrowUp')
        expect(composer).to_have_value('/received')
        composer.press('ArrowUp')
        expect(composer).to_have_value('/hint Progression Key')
        composer.press('ArrowDown'); composer.press('ArrowDown')
        expect(composer).to_have_value('')
        alice.get_by_label("Nachricht oder Befehl",exact=True).fill("Hallo zusammen!")
        alice.get_by_role("button",name="Senden",exact=True).click()
        expect(alice.locator("#console-log")).to_contain_text("Alice: Hallo zusammen!")
        alice.get_by_label('Nachricht oder Befehl',exact=True).fill('Entwurf bleibt erhalten')
        server.accept_connections = False
        server.interrupt()
        expect(alice.locator('#console-state')).to_have_text('Verbindung wird wiederhergestellt')
        expect(alice.locator('#console-error')).to_be_hidden()
        expect(alice.locator('#console-log')).not_to_contain_text('Itemaufzeichnung unterbrochen')
        expect(alice.locator('#console-diagnostics')).to_contain_text('Itemaufzeichnung unterbrochen')
        expect(alice.locator('#console-log')).not_to_contain_text('Textverbindung unterbrochen. Automatische Wiederverbindung')
        alice.locator('#console-settings > summary').click()
        alice.get_by_text('Verbindungsdiagnose', exact=True).click()
        expect(alice.locator('#console-diagnostics')).to_contain_text('Letzter Verbindungsfehler')
        expect(alice.locator('#console-diagnostics')).to_contain_text('AP-Slot des Hintergrundlesers')
        expect(alice.locator('#console-diagnostics')).to_contain_text('ArchipeMANU-Hintergrundleser')
        alice.locator('#console-diagnostics').screenshot(path=str(artifact_dir/'reader-name-diagnostics.png'))
        for width, height, mode in ((390, 844, 'mobile'), (1365, 950, 'desktop')):
            alice.set_viewport_size(dict(width=width, height=height))
            alice.locator('#main-content').evaluate('n=>{n.focus({preventScroll:true});n.blur()}')
            alice.evaluate('window.scrollTo(0,0)')
            assert alice.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            alice.screenshot(path=str(artifact_dir/f'console-reconnecting-{mode}.png'), full_page=True)
        server.accept_connections = True
        expect(alice.locator('#console-log')).not_to_contain_text('Itemaufzeichnung fortgesetzt')
        expect(alice.locator('#console-diagnostics')).to_contain_text('Itemaufzeichnung fortgesetzt', timeout=20000)
        expect(alice.get_by_label('Nachricht oder Befehl',exact=True)).to_have_value('Entwurf bleibt erhalten')
        assert sum(p.get('text')=='Hallo zusammen!' for p in server.packets)==1
        alice.locator('#main-content').evaluate('n=>{n.focus({preventScroll:true});n.blur()}');alice.evaluate('window.scrollTo(0,0)')
        alice.screenshot(path=str(artifact_dir/"console-desktop.png"),full_page=True)
        if not alice.locator('#console-more').get_attribute('open') == '':
            alice.locator('#console-more > summary').click()
        alice.get_by_label("Nachrichtenart",exact=True).select_option("items")
        expect(alice.locator(".console-items")).to_have_count(1)
        expect(alice.locator("#console-log")).not_to_contain_text("Privater Hinweis")
        alice.set_viewport_size({"width":390,"height":844})
        assert alice.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        alice.locator('#main-content').evaluate('n=>{n.focus({preventScroll:true});n.blur()}');alice.evaluate('window.scrollTo(0,0)')
        alice.screenshot(path=str(artifact_dir/"console-mobile.png"),full_page=True)
        # Legacy detail route reuses the exact same console, history and commands.
        alice.goto(console_url.replace('/play','/console'))
        expect(alice.get_by_role('heading',level=1)).to_have_text('Unsere Konsolenrunde')
        expect(alice.locator('[data-round-view="play"]')).to_have_attribute('aria-current', 'page')
        expect(alice.locator('#ap-console')).to_have_count(1)
        expect(alice.locator('#console-log')).to_contain_text('Progression Key')
        expect(bob.locator('#console-state')).to_have_text('Mit Archipelago verbunden · WS')
        expect(bob.locator('#console-log')).to_contain_text('Alice: Hallo zusammen!')
        assert any(p.get("cmd")=="Say" and p.get("text")=="!hint Progression Key" for p in server.packets)
        assert all(p["cmd"] not in ("LocationChecks","StatusUpdate","LocationScouts") for p in server.packets)


def test_official_room_port_rotation_updates_console_and_copy_address_without_reload(actors,live_server,artifact_dir):
    alice,bob=actors.alice,actors.bob
    with FakeAP(game=GAME,names=('Alice','Bob'),seed='BROWSER_TEST',password='Test room') as first, FakeAP(game=GAME,names=('Alice','Bob'),seed='BROWSER_TEST',password='Test room') as second:
        stage=live_server.root/'live-stage.json'
        def publish(port,offset=0):
            pending=live_server.root/'live-stage-pending.json'
            pending.write_text(json.dumps(dict(port=port,offset=offset,local_ports=[first.port,second.port])),encoding='utf-8')
            pending.replace(stage)
        publish(first.port)
        register(alice,'Alice');register(bob,'Bob');upload_world(alice)
        create_lobby(alice,'Portwechsel');join_lobby(bob,'Portwechsel')
        select_game(alice);select_game(bob);mark_ready(alice,'Alice');mark_ready(bob,'Bob')
        alice.reload();alice.get_by_role('button',name='Seed generieren',exact=True).click()
        build=generated(alice)
        build.get_by_label('Archipelago-Raum-Link (optional)',exact=True).fill('https://archipelago.gg/room/AAECAwQFBgcICQoLDA0ODw')
        build.get_by_label('Serveradresse',exact=True).fill('archipelago.gg')
        build.get_by_label('Port',exact=True).fill(str(first.port))
        expect(build.get_by_label('Port manuell festlegen (keine automatische Aktualisierung)',exact=True)).not_to_be_checked()
        build.get_by_role('button',name='Verbindung speichern',exact=True).click()
        configure_room(alice,'Test room')
        expect(alice.locator('#console-state')).to_have_text('Mit Archipelago verbunden · WS')
        expect(alice.locator('.console-items')).to_have_count(1)
        alice.get_by_label('Nachricht oder Befehl',exact=True).fill('Entwurf bleibt beim Portwechsel')
        publish(second.port,61)
        expect(alice.locator('#console-log')).not_to_contain_text('neuen Port')
        expect(alice.locator('#console-server-address')).to_have_text(f'archipelago.gg:{second.port}', timeout=20000)
        expect(alice.locator('#console-log')).not_to_contain_text('Itemaufzeichnung unterbrochen')
        expect(alice.locator('#console-diagnostics')).to_contain_text('Itemaufzeichnung unterbrochen')
        expect(alice.locator('#console-log')).not_to_contain_text('Itemaufzeichnung fortgesetzt')
        expect(alice.locator('#console-diagnostics')).to_contain_text('Itemaufzeichnung fortgesetzt', timeout=20000)
        expect(alice.locator('#console-state')).to_have_text('Mit Archipelago verbunden · WS')
        expect(alice.locator('#console-server-address')).to_have_text(f'archipelago.gg:{second.port}')
        expect(alice.locator('#console-auto-port')).to_be_visible()
        expect(alice.locator('#console-room-link-row a')).to_have_attribute('href', 'https://archipelago.gg/room/AAECAwQFBgcICQoLDA0ODw')
        expect(alice.locator('#console-room-link-row a')).to_have_attribute('target', '_blank')
        expect(alice.locator('#host-address')).to_have_text(f'archipelago.gg:{second.port}')
        expect(alice.locator('.console-items')).to_have_count(1)
        expect(alice.get_by_label('Nachricht oder Befehl',exact=True)).to_have_value('Entwurf bleibt beim Portwechsel')
        login, = [p for p in second.packets if p['cmd']=='Connect']
        assert set(login['tags']) == {'Tracker', 'ArchipeMANU-Reader', 'ArchipeMANU-Hintergrundleser', 'DeathLink'}
        assert not any(p['cmd']=='Say' and p['text'] != '!status' for p in second.packets)
        alice.screenshot(path=str(artifact_dir/'automatic-port-desktop.png'),full_page=True)
        alice.set_viewport_size(dict(width=390,height=844))
        assert alice.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        alice.screenshot(path=str(artifact_dir/'automatic-port-mobile.png'),full_page=True)


def test_opening_round_wakes_official_room_once_and_connects_to_new_port(actors, live_server, artifact_dir):
    alice, bob = actors.alice, actors.bob
    with FakeAP(game=GAME, names=('Alice', 'Bob'), seed='BROWSER_TEST') as server:
        server.announce_joins = True
        def publish(**stage):
            pending = live_server.root / 'live-stage-pending.json'
            pending.write_text(json.dumps(stage), encoding='utf-8')
            pending.replace(live_server.root / 'live-stage.json')

        publish(port=1, paused=True)
        register(alice, 'Alice'); register(bob, 'Bob'); upload_world(alice)
        create_lobby(alice, 'Automatischer Start'); join_lobby(bob, 'Automatischer Start')
        select_game(alice); select_game(bob); mark_ready(alice, 'Alice'); mark_ready(bob, 'Bob')
        alice.reload()
        alice.get_by_role('button', name='Seed generieren', exact=True).click()
        host = generated(alice)
        host.get_by_label('Archipelago-Raum-Link (optional)', exact=True).fill(
            'https://archipelago.gg/room/AAECAwQFBgcICQoLDA0ODw')
        host.get_by_role('button', name='Verbindung speichern', exact=True).click()
        bob.goto(alice.url)
        for page in (alice, bob):
            expect(page.locator('#console-state')).to_have_text('Archipelago-Server wird gestartet …', timeout=15000)
        bob.screenshot(path=str(artifact_dir / 'room-starting.png'))
        publish(port=server.port, local_ports=[server.port], offset=6)
        for page in (alice, bob):
            expect(page.locator('#console-state')).to_contain_text('Mit Archipelago verbunden', timeout=20000)
            expect(page.locator('#console-log')).to_contain_text('Progression Key')
            expect(page.locator('#console-log')).not_to_contain_text('Alice tracking has joined.')
            expect(page.locator('#console-server-address')).to_have_text(f'archipelago.gg:{server.port}')
        calls = (live_server.root / 'live-api-calls.jsonl').read_text(encoding='utf-8').splitlines()
        assert [json.loads(line)['identifier'] for line in calls if json.loads(line)['endpoint'] == 'wake'] == [
            'AAECAwQFBgcICQoLDA0ODw']
        login, = [packet for packet in server.packets if packet['cmd'] == 'Connect']
        assert set(login['tags']) == {'Tracker', 'ArchipeMANU-Reader', 'ArchipeMANU-Hintergrundleser', 'DeathLink'}


def test_missing_login_shows_recovery_and_returns_to_round(actors,artifact_dir):
    from .fixtures import PASSWORD
    page=actors.alice
    register(page,'Alice');upload_world(page)
    create_lobby(page,'Zurück zur Konsole');select_game(page);mark_ready(page,'Alice')
    page.get_by_role('button',name='Seed generieren',exact=True).click()
    host=generated(page)
    host.get_by_label('Serveradresse',exact=True).fill('127.0.0.1')
    host.get_by_label('Port',exact=True).fill('9')
    host.get_by_role('button',name='Verbindung speichern',exact=True).click()
    page.get_by_label('Nachricht oder Befehl',exact=True).fill('Noch nicht senden')
    page.context.clear_cookies()
    expect(page.locator('#auth-required')).to_be_visible(timeout=15000)
    expect(page.get_by_label('Nachricht oder Befehl',exact=True)).to_have_value('Noch nicht senden')
    expect(page.locator('#console-error')).to_contain_text('Bitte melde dich erneut an')
    for width in (1440,390):
        page.set_viewport_size(dict(width=width,height=1000))
        page.locator('#main-content').evaluate('n=>{n.focus({preventScroll:true});n.blur()}')
        page.evaluate('window.scrollTo(0,0)')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        page.screenshot(path=str(artifact_dir/f'login-recovery-{width}.png'),full_page=True)
    page.get_by_role('link',name='Erneut anmelden',exact=True).click()
    expect(page.get_by_role('heading',name='Anmelden',exact=True)).to_be_visible()
    page.get_by_label('Benutzername',exact=True).fill('Alice')
    page.get_by_label('Persönliches Passwort',exact=True).fill(PASSWORD)
    page.get_by_role('button',name='Anmelden',exact=True).click()
    expect(page.get_by_role('heading',level=1)).to_have_text('Zurück zur Konsole')
    expect(page.locator('#ap-console')).to_be_visible()


def test_console_popout_native_pip_and_browser_fallback(actors, artifact_dir):
    from .test_players import login
    from .test_preferences import set_preference

    alice, bob, spectator = actors.alice, actors.bob, actors.admin
    with FakeAP(game=GAME, names=('Alice', 'Bob'), seed='BROWSER_TEST') as server:
        register(alice, 'Alice'); register(bob, 'Bob'); upload_world(alice)
        create_lobby(alice, 'Kompakte Live-Konsole'); join_lobby(bob, 'Kompakte Live-Konsole')
        select_game(alice); select_game(bob); mark_ready(alice, 'Alice'); mark_ready(bob, 'Bob')
        alice.reload(); alice.get_by_role('button', name='Seed generieren', exact=True).click()
        host = generated(alice)
        host.get_by_label('Serveradresse', exact=True).fill('127.0.0.1')
        host.get_by_label('Port', exact=True).fill(str(server.port))
        host.get_by_role('button', name='Verbindung speichern', exact=True).click()
        expect(alice.locator('#console-state')).to_contain_text('Mit Archipelago verbunden', timeout=20000)
        expect(alice.locator('#console-log')).to_contain_text('Progression Key')
        opener = alice.get_by_role('link', name='Popout öffnen')
        popout_url = opener.get_attribute('href')
        assert alice.evaluate('!!window.documentPictureInPicture')
        opener.click()
        pip_log = """() => window.documentPictureInPicture.window?.document.querySelector('iframe')
            ?.contentDocument?.getElementById('console-log')"""
        alice.wait_for_function(f"() => ({pip_log})()?.textContent.includes('Progression Key')")
        assert alice.evaluate(f"() => !({pip_log})().querySelector('.console-own-live')")
        assert len(server.clients) == 1
        reader = server.clients[0]
        server.send(reader, [dict(cmd='PrintJSON', type='Chat', team=0, slot=2,
                                  message='PiP ist live', data=[dict(text='Bob: PiP ist live')])])
        alice.wait_for_function(f"() => ({pip_log})()?.textContent.includes('PiP ist live')")
        expect(alice.locator('#console-log')).to_contain_text('PiP ist live')
        alice.evaluate('window.documentPictureInPicture.window.close()')
        assert server.clients == [reader]

        alice.evaluate("Object.defineProperty(window, 'documentPictureInPicture', {value: undefined})")
        with alice.expect_popup() as opened:
            opener.click()
        popup = opened.value
        popup.set_viewport_size(dict(width=360, height=550))
        expect(popup.get_by_role('heading', name='Archipelago Live-Konsole')).to_be_visible()
        search = popup.locator('#console-search')
        search.fill('Progression Key')
        expect(popup.locator('#console-log')).to_contain_text('Progression Key')
        server.send(reader, [dict(cmd='PrintJSON', type='Join', team=0, slot=2, tags=[],
                                  data=[dict(text=f'Bob (Team #1) playing {GAME} has joined. Client(0.6.0), set().')])])
        dashboard = popup.get_by_role('button', name='Dashboard', exact=True)
        dashboard.click()
        overview = popup.locator('#popout-overview')
        expect(overview).to_be_visible()
        expect(overview.locator('li').filter(has_text='Bob').get_by_role('img', name='Spielclient verbunden')).to_be_visible()
        expect(overview.locator('li')).to_have_count(2)
        expect(search).to_have_value('Progression Key')
        for language, theme, width in [('de','dark',360), ('en','light',1150), ('de','light',420), ('en','dark',1280)]:
            set_preference(alice, 'language', language)
            set_preference(alice, 'theme', theme)
            popup.set_viewport_size(dict(width=width, height=640))
            popup.reload()
            expect(dashboard).to_have_attribute('aria-pressed', 'true')
            expect(overview.locator('li')).to_have_count(2)
            assert popup.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert popup.locator('#console-log').bounding_box()['height'] >= 80
            popup.screenshot(path=str(artifact_dir / f'popout-dashboard-{language}-{theme}-{width}.png'))
        set_preference(alice, 'language', 'de')
        set_preference(alice, 'theme', 'dark')
        popup.set_viewport_size(dict(width=360, height=550))
        popup.reload()
        expect(overview.locator('li')).to_have_count(2)
        overview.locator('summary').click()
        expect(overview.locator('li').first).not_to_be_visible()
        popup.get_by_role('button', name='Konsole', exact=True).click()
        expect(overview).to_be_hidden()
        expect(search).to_have_value('Progression Key')
        alice.locator('#console-search').clear()
        search.clear()
        fullscreen = popup.locator('#popout-fullscreen')
        expect(fullscreen).to_be_visible()
        fullscreen.click()
        expect(fullscreen).to_have_text('Vollbild verlassen')
        fullscreen.click()
        expect(fullscreen).to_have_text('Vollbild')
        assert server.clients == [reader]
        assert popup.evaluate('window.opener === null')
        log = popup.locator('#console-log')
        expect(log).to_contain_text('Progression Key')
        expect(log.locator('.console-own-live')).to_have_count(0)
        colors = log.locator('.console-items').first.locator('.console-player-name').evaluate_all(
            'names => names.map(name => getComputedStyle(name).color)')
        assert len(set(colors)) == 2
        expect(alice.locator('[data-console-slot-color]')).to_have_count(0)
        expected_color = log.locator('.console-items').first.get_by_text('Alice', exact=True).evaluate(
            'name => getComputedStyle(name).color')
        expect(alice.locator('#console-log .console-items').first.get_by_text('Alice', exact=True)).to_have_css(
            'color', expected_color)
        assert server.clients == [reader]
        alice.set_viewport_size(dict(width=390, height=844))
        assert alice.evaluate('document.documentElement.scrollWidth <= innerWidth')
        alice.locator('#console-log').screenshot(path=str(artifact_dir/'automatic-slot-colours-mobile.png'))
        alice.set_viewport_size(dict(width=1365, height=950))
        filters = popup.get_by_label('Nachrichtenart')
        expect(filters.locator('option')).to_have_text(
            ['Alle', 'Für mich', 'Von mir', 'Andere Spieler', 'Items', 'DeathLinks', 'Chat', 'System & Antworten', 'Gesendete Befehle'])

        hint = dict(receiving_player=2, finding_player=1, item=502, location=1002, **{'class':'Hint'})
        roster = '2 players of 2 connected :: Team #1: Alice Bob'
        server.send(reader, [dict(cmd='PrintJSON', type='Chat', team=0, slot=2, message='!hint Potion'),
                             dict(cmd='SetReply', key='_read_hints_0_1', value=[hint]),
                             dict(cmd='SetReply', key='_read_hints_0_2', value=[hint]),
                             dict(cmd='PrintJSON', type='CommandResult', data=[dict(text=roster)])])
        placement = "Bob's Potion is at Deep Cave - Boss in Alice's World"
        for console_log in (alice.locator('#console-log'), log):
            expect(console_log.get_by_text(roster, exact=True)).to_have_count(0)
            expect(console_log.get_by_text(placement, exact=False)).to_have_count(0)
        set_hints(popup, 'own')
        expect(log.get_by_text(placement, exact=False)).to_have_count(0)
        set_hints(popup, 'all')
        for console_log in (alice.locator('#console-log'), log):
            expect(console_log.get_by_text(placement, exact=False)).to_have_count(1)
        set_hints(popup, 'none')
        for console_log in (alice.locator('#console-log'), log):
            expect(console_log.get_by_text(placement, exact=False)).to_have_count(0)
        set_hints(popup, 'all')

        def chat_messages(prefix, count):
            return [dict(cmd='PrintJSON', type='Chat', team=0, slot=2, message=f'{prefix} {i}',
                         data=[dict(text=f'Bob: {prefix} {i}')]) for i in range(count)]

        server.send(reader, chat_messages('Live-Nachricht', 24))
        expect(log).to_contain_text('Live-Nachricht 23')
        assert log.evaluate('node => node.scrollHeight - node.scrollTop - node.clientHeight < 2')
        log.evaluate('node => node.scrollTop = 0')
        server.send(reader, [dict(cmd='PrintJSON', type='ItemSend', receiving=2, item=[502, 1002, 1, 1])])
        expect(log.locator('.console-own-live')).to_contain_text('Alice → Bob: Potion')
        assert log.evaluate('node => node.scrollTop') == 0
        expect(popup.locator('#console-new')).to_contain_text('1 neues Ereignis')
        if not popup.locator('#console-more').get_attribute('open') == '':
            popup.locator('#console-more > summary').click()
        filters.select_option('for_me')
        expect(log.locator('.console-items')).to_have_count(1)
        expect(log).to_contain_text('Bob → Alice: Progression Key')
        if not popup.locator('#console-more').get_attribute('open') == '':
            popup.locator('#console-more > summary').click()
        filters.select_option('items')
        expect(log.locator('.console-items')).to_have_count(2)
        expect(log.locator('.console-own-live')).to_have_count(0)
        if not popup.locator('#console-more').get_attribute('open') == '':
            popup.locator('#console-more > summary').click()
        filters.select_option('chat')
        expect(log).to_contain_text('Live-Nachricht 23')
        expect(log.locator('.console-items')).to_have_count(0)
        if not popup.locator('#console-more').get_attribute('open') == '':
            popup.locator('#console-more > summary').click()
        filters.select_option('all')
        expect(log).to_contain_text('Alice → Bob: Potion')

        composer = popup.get_by_label('Nachricht oder Befehl', exact=True)
        expect(composer).to_be_hidden()
        popup.get_by_text('Schreiben', exact=True).click()
        composer.fill('/hint Key')
        popup.get_by_role('button', name='Senden', exact=True).click()
        expect(log).to_contain_text('Privater Hinweis für Alice')
        expect(log.locator('script')).to_have_count(0)
        assert server.commands == [('Alice', '!hint Key')]
        assert len(server.clients) == 2
        set_preference(bob, 'language', 'en')
        set_preference(bob, 'theme', 'light')
        bob.goto(popout_url)
        expect(bob.locator('html')).to_have_attribute('data-theme', 'light')
        expect(bob.get_by_label('Message type').locator('option')).to_have_text(
            ['All', 'For me', 'From me', 'Other players', 'Items', 'DeathLinks', 'Chat', 'System & replies', 'Sent commands'])
        expect(bob.locator('#console-log .console-items').first.get_by_text('Alice', exact=True)).to_have_css(
            'color', 'rgb(100, 67, 188)')
        login(spectator, 'TestAdmin'); spectator.goto(popout_url)
        for page in (bob, spectator):
            expect(page.locator('#console-log')).to_contain_text('Potion')
            expect(page.locator('#console-log')).not_to_contain_text('Privater Hinweis für Alice')
        expect(spectator.locator('#console-compose')).to_have_count(0)

        popup.emulate_media(reduced_motion='reduce')
        for theme, width in (('light', 320), ('dark', 360)):
            popup.set_viewport_size(dict(width=width, height=550))
            popup.evaluate('theme => document.documentElement.dataset.theme = theme', theme)
            assert popup.evaluate('document.documentElement.scrollWidth === innerWidth')
            popup.screenshot(path=str(artifact_dir/f'console-popout-{theme}.png'))
        popup.close()
        assert len(server.clients) == 2
        alice.bring_to_front()
        expect(alice.locator('#console-log')).to_contain_text('Privater Hinweis für Alice')
        alice.reload()
        expect(alice.locator('#console-log .console-items').first.get_by_text('Alice', exact=True)).to_have_css(
            'color', expected_color)
        alice.evaluate("Object.defineProperty(window, 'documentPictureInPicture', {value: undefined})")
        with alice.expect_popup() as reopened:
            opener.click()
        popup = reopened.value
        expect(popup.locator('#console-log')).to_contain_text('Privater Hinweis für Alice')
        alice.context.clear_cookies()
        expect(popup.locator('#console-error')).to_contain_text('Bitte melde dich erneut an')
        expect(popup.locator('#console-log')).to_be_empty()
        expect(popup.locator('#console-compose')).to_be_hidden()
