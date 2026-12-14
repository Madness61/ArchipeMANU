"""Complete central UX against inert generator and local AP protocol fixtures."""
import json
import sqlite3
import time
from contextlib import closing
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import expect

from .fake_ap import FakeAP
from .fixtures import GAME


def test_preparation_ready_summary_and_automatic_refresh_keep_draft(actors, artifact_dir):
    a, b = actors.alice, actors.bob
    register(a, 'Alice'); register(b, 'Bob'); upload_world(a)
    a.goto('/rounds')
    expect(a.locator('#new-lobby form')).not_to_be_visible()
    a.locator('#new-lobby > summary').click()
    expect(a.locator('#new-lobby form')).to_be_visible()
    a.get_by_label('Neue Lobby', exact=True).fill('Ready together')
    a.get_by_role('button', name='+ Lobby erstellen', exact=True).click()
    a.locator('#session-overview').get_by_role('button', name='Einladungslink erstellen', exact=True).click()
    invite = a.locator('#lobby-invite-link').input_value()
    assert '/invite/' in invite
    a.evaluate("""() => {
        Object.defineProperty(navigator, 'clipboard', {value:undefined, configurable:true});
        document.execCommand = command => { window.copiedInvite = document.activeElement.value; return command === 'copy'; };
    }""")
    a.get_by_role('button', name='Einladung kopieren', exact=True).click()
    assert a.evaluate('window.copiedInvite') == invite
    join_lobby(b, 'Ready together')
    a.locator('#add-game').select_option('browser_test_world')
    a.get_by_role('button', name='Übernehmen & bereit melden', exact=True).click()
    expect(a.locator('#own-readiness')).to_contain_text('Bereit')
    expect(a.locator('#selection-settings')).not_to_have_attribute('open', '')
    a.locator('#selection-settings > summary').click()
    a.locator('#add-game').select_option('browser_test_world')
    b.locator('#add-game').select_option('browser_test_world')
    b.get_by_role('button', name='Übernehmen & bereit melden', exact=True).click()
    expect(a.locator('#round-participants')).to_contain_text('Bob', timeout=15000)
    expect(a.locator('#round-participants .chip.ok')).to_have_count(2, timeout=15000)
    expect(a.locator('#round-readiness')).to_contain_text('2 / 2')
    expect(a.locator('#select-game')).to_have_attribute('data-dirty', '1')
    expect(a.locator('#add-game')).to_have_value('browser_test_world')
    for width in (390, 1440):
        a.set_viewport_size(dict(width=width, height=950))
        assert a.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        a.screenshot(path=str(artifact_dir / f'preparation-{width}.png'), full_page=True)
from .test_players import area,generated,register,upload_world,create_lobby,join_lobby,mark_ready
from .test_preferences import set_preference
from .test_players import select_game


def test_generation_failure_retry_setup_and_global_progress(actors, live_server, artifact_dir):
    a, b = actors.alice, actors.bob
    with FakeAP(game=GAME, names=('Alice', 'Bob'), seed='BROWSER_TEST') as server:
        register(a, 'Alice'); register(b, 'Bob'); upload_world(a)
        lobby = create_lobby(a, 'Gemeinsam startklar'); join_lobby(b, 'Gemeinsam startklar')
        select_game(a); select_game(b); mark_ready(a, 'Alice'); mark_ready(b, 'Bob')
        a.reload()
        expect(a.locator('#round-participants')).to_contain_text('Alice')
        expect(a.locator('#round-participants')).to_contain_text('Bob')
        expect(a.locator('#round-participants .chip.ok')).to_have_count(2)
        a.goto('/rounds')
        card = a.locator('[data-round-id="1"]')
        expect(card.locator('.round-participants')).to_contain_text('Alice')
        expect(card.locator('.round-participants')).to_contain_text(GAME)
        expect(card.locator('.round-participants .chip.ok')).to_have_count(2)
        a.goto(lobby.split('#')[0])
        a.get_by_role('button', name='Seed generieren', exact=True).click()
        expect(a.locator('#round-setup')).to_be_visible(timeout=15000)
        generated(a)
        b.goto('/rounds')
        expect(b.locator('[data-round-id="1"] .round-participants')).to_contain_text('Alice')
        expect(b.locator('[data-round-id="1"] .round-participants')).to_contain_text('Bob')
        expect(b.locator('[data-round-id="1"] .round-participants .chip')).to_have_count(0)
        expect(a.locator('[data-round-view="setup"]')).to_have_attribute('aria-current', 'page')
        with a.expect_download() as downloaded:
            a.locator('#round-host-connection').get_by_role('link', name='Multiworld-ZIP herunterladen', exact=True).click()
        assert downloaded.value.suggested_filename == 'AP_BROWSER_TEST.zip'
        area(a, 'Verwaltung')
        a.get_by_role('button', name='Entsperren', exact=True).click()
        mark_ready(a, 'Alice'); b.goto(lobby.split('#')[0]); mark_ready(b, 'Bob'); a.reload()
        form = a.locator('#generate-round')
        form.locator('summary').click()
        form.locator('[name="spoiler"]').select_option('3')
        form.locator('[name="race"]').check()
        control = live_server.root / 'generation-stage.json'
        control.write_text(json.dumps(dict(fail=True, delay=3.5)), encoding='utf-8')
        form.get_by_role('button', name='Seed generieren', exact=True).click()
        expect(a.locator('#gen')).to_have_attribute('aria-busy', 'true')
        expect(a.locator('#gen progress')).to_be_visible()
        expect(a.locator('#generate-round')).to_have_count(0)
        expect(a.get_by_role('button', name='Generierung abbrechen')).to_be_visible()
        a.screenshot(path=str(artifact_dir / 'generation-loading-desktop.png'), full_page=True)
        a.set_viewport_size(dict(width=390, height=844))
        a.screenshot(path=str(artifact_dir / 'generation-loading-mobile.png'), full_page=True)
        expect(a.locator('#round-center')).to_have_attribute('data-build-status', 'failed', timeout=15000)
        expect(a.locator('#gen[role="alert"]')).to_contain_text('Eine kompatible Basis-ROM fehlt.')
        diagnostics = a.locator('#generation-diagnostics')
        diagnostics.locator('summary').click()
        expect(diagnostics.locator('li.err')).to_have_text('Eine kompatible Basis-ROM fehlt.')
        expect(diagnostics).not_to_contain_text('Synthetic private diagnostic output')
        b.goto('/rounds')
        expect(b.locator('[data-round-id="1"]')).to_contain_text('Generierung fehlgeschlagen')
        expect(b.locator('[data-round-id="1"] .round-participants .chip.ok')).to_have_count(2)
        expect(a.locator('#round-setup')).to_have_count(0)
        expect(a.get_by_role('button', name='Einstellungen bearbeiten')).to_be_visible()
        a.screenshot(path=str(artifact_dir / 'generation-error-mobile.png'), full_page=True)
        # Retry the exact saved game settings; the earlier seed is retained.
        control.write_text(json.dumps(dict(delay=1)), encoding='utf-8')
        a.get_by_role('button', name='Erneut generieren', exact=True).click()
        expect(a.locator('#round-setup')).to_be_visible(timeout=15000)
        calls = [json.loads(line) for line in (live_server.root / 'generation_calls.jsonl').read_text(encoding='utf-8').splitlines()]
        assert calls[-1] == calls[-2] and calls[-1]['race'] and calls[-1]['spoiler'] == 3
        host = generated(a)
        expect(host.get_by_label('Serveradresse', exact=True)).to_have_value('archipelago.gg')
        expect(host.locator('a[href="https://archipelago.gg/uploads"]')).to_be_visible()
        expect(a.locator('[data-round-view="setup"]')).to_have_attribute('aria-current', 'page')
        assert a.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        a.screenshot(path=str(artifact_dir / 'server-setup-mobile.png'), full_page=True)
        # The race retry stays private. Configure the original non-race seed for live coverage.
        a.goto(lobby.split('#')[0] + '?build=1#setup')
        host = generated(a)
        host.get_by_label('Serveradresse', exact=True).fill('127.0.0.1')
        host.get_by_label('Port', exact=True).fill(str(server.port))
        host.get_by_role('button', name='Verbindung speichern', exact=True).click()
        expect(a.locator('[data-round-view="play"]')).to_have_attribute('aria-current', 'page')
        expect(a.locator('#console-state')).to_contain_text('Mit Archipelago verbunden', timeout=20000)
        area(a, 'Dateien & Setup')
        host.locator('summary').click()
        expect(host.get_by_label('Serveradresse', exact=True)).to_have_value('127.0.0.1')
        summary_url = a.locator('#round-center').get_attribute('data-live')
        summary = a.request.get(summary_url).json()
        summary.update(checks=2, total=10, progress=20, goals=0, known_goals=2)
        a.route('**/live/data?summary=1', lambda route: route.fulfill(json=summary))
        for label in ('Dateien & Setup', 'Verwaltung'):
            area(a, label)
            expect(a.locator('.round-team-summary')).to_be_hidden()
        for label in ('Live', 'Spieler & Items'):
            area(a, label)
            expect(a.locator('.round-team-summary')).to_be_visible()
            expect(a.locator('#round-percent')).to_have_text('20 %')
        summary.update(checks=5, progress=50, goals=1)
        expect(a.locator('#round-checks')).to_have_text('5 / 10', timeout=12000)
        expect(a.locator('#round-percent')).to_have_text('50 %')
        expect(a.locator('#round-goals')).to_have_text('1 / 2')
        a.screenshot(path=str(artifact_dir / 'global-progress-mobile.png'), full_page=True)
        a.set_viewport_size(dict(width=1440, height=1000))
        a.screenshot(path=str(artifact_dir / 'global-progress-desktop.png'), full_page=True)
        assert len(live_server.calls()) == 3


def test_generation_cancel_is_observed_in_both_browsers(actors, live_server, artifact_dir):
    a, b = actors.alice, actors.bob
    register(a, 'Alice'); register(b, 'Bob'); upload_world(a)
    lobby = create_lobby(a, 'Generierung abbrechen').split('#')[0]
    join_lobby(b, 'Generierung abbrechen')
    select_game(a); select_game(b); mark_ready(a, 'Alice'); mark_ready(b, 'Bob')
    set_preference(b, 'language', 'en')
    set_preference(b, 'theme', 'light')
    b.set_viewport_size(dict(width=390, height=844))
    (live_server.root / 'generation-stage.json').write_text('{"delay": 8}', encoding='utf-8')
    a.goto(lobby)
    a.get_by_role('button', name='Seed generieren', exact=True).click()
    b.goto(lobby)
    expect(b.locator('#gen')).to_be_visible()
    expect(b.locator('#gen [data-generation-activity]')).to_contain_text('generating the multiworld')
    expect(b.get_by_role('button', name='Cancel generation')).to_have_count(0)
    assert b.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    b.screenshot(path=str(artifact_dir / 'generation-running-mobile-light-en.png'), full_page=True)
    a.screenshot(path=str(artifact_dir / 'generation-running-desktop-dark-de.png'), full_page=True)
    cancel = a.get_by_role('button', name='Generierung abbrechen', exact=True)
    a.evaluate("""() => {
        window.originalConfirm = window.confirm;
        window.confirm = message => { window.cancelPrompt = message; return false; };
    }""")
    cancel.click()
    expect(cancel).to_be_visible()
    assert 'bestätigten Spieleinstellungen bleiben erhalten' in a.evaluate('window.cancelPrompt')
    a.evaluate('window.confirm = window.originalConfirm')
    cancel.click()
    expect(a.locator('#gen')).to_have_attribute('data-status', 'cancelled')
    expect(b.locator('#gen')).to_contain_text('Generation cancelled')
    expect(b.get_by_role('button', name='Generate again')).to_have_count(0)
    a.screenshot(path=str(artifact_dir / 'generation-cancelled-desktop-dark-de.png'), full_page=True)
    b.screenshot(path=str(artifact_dir / 'generation-cancelled-mobile-light-en.png'), full_page=True)
    a.get_by_role('button', name='Einstellungen bearbeiten', exact=True).click()
    expect(a.locator('#own-readiness .chip')).to_have_text('Bereit')
    expect(a.locator('#game-selection')).to_be_visible()


def test_round_center_standards_files_progress_connection_and_completion(actors,artifact_dir):
    a,b=actors.alice,actors.bob
    with FakeAP(game=GAME,names=('Alice','Bob'),seed='BROWSER_TEST',password='Room secret') as server:
        register(a,'Alice');register(b,'Bob');upload_world(a)
        lobby=create_lobby(a,'Ein gemeinsamer Ort');join_lobby(b,'Ein gemeinsamer Ort')
        for page in (a,b):
            page.get_by_role('combobox',name='Ich spiele:',exact=True).select_option('browser_test_world')
            page.get_by_role('button',name='Standardwerte übernehmen',exact=True).click()
            expect(page.locator('#selection-editor')).to_have_count(0)
            mark_ready(page,'Alice' if page==a else 'Bob')
        a.reload();a.get_by_role('button',name='Seed generieren',exact=True).click()
        host=generated(a)
        host.get_by_label('Archipelago-Raum-Link (optional)',exact=True).fill('https://archipelago.gg/room/AAECAwQFBgcICQoLDA0ODw')
        host.get_by_label('Serveradresse',exact=True).fill('127.0.0.1')
        host.get_by_label('Port',exact=True).fill(str(server.port))
        host.get_by_role('button',name='Verbindung speichern',exact=True).click()
        area(a, 'Dateien & Setup')
        expect(a.locator('#slot-1')).to_have_text('Alice')
        expect(a.locator('#connection')).to_contain_text(f'127.0.0.1:{server.port}')
        # Real clipboard binding, no browser clipboard permission required.
        a.evaluate("window.testCopies=[];Object.defineProperty(navigator,'clipboard',{value:{writeText:async value=>window.testCopies.push(value)},configurable:true})")
        a.get_by_role('button',name='Adresse kopieren',exact=False).click()
        assert a.evaluate('window.testCopies')==[f'127.0.0.1:{server.port}']
        expect(a.locator('.personal-file')).to_contain_text('Alice.aptest')
        expect(a.locator('.personal-file')).not_to_contain_text('Bob.aptest')
        with a.expect_download() as download:
            a.get_by_role('link',name='Meine Patchdatei herunterladen',exact=True).click()
        assert download.value.suggested_filename=='Alice.aptest'
        a.get_by_role('link',name='Installationsanleitung öffnen',exact=True).click()
        expect(a.locator('#setup-1')).to_be_visible()
        # The three tabs switch content in place.
        navigations=[]
        a.on('request',lambda req:navigations.append(req.url) if req.is_navigation_request() else None)
        area(a,'Spieler & Items')
        expect(a.locator('.round-team-summary')).to_be_visible()
        expect(a.locator('#round-checks')).to_have_text('2 / 10',timeout=15000)
        expect(a.locator('#round-percent')).to_have_text('20 %')
        expect(a.locator('[data-round-view]')).to_have_text(['Live','Spieler & Items','Statistiken','Dateien & Setup','Verwaltung'])
        expect(a.locator('#round-chart, #round-events')).to_have_count(0)
        assert 'SECRET FUTURE LOCATION' not in a.content()
        assert not any(p['cmd'] in ('Say','LocationChecks','LocationScouts','StatusUpdate') for p in server.packets)
        area(a,'Spielen')
        from .test_console import configure_room
        configure_room(a,'Room secret')
        expect(a.locator('#console-state')).to_contain_text('Mit Archipelago verbunden',timeout=20000)
        expect(a.locator('#console-log')).to_contain_text('Progression Key',timeout=15000)
        assert all(p['cmd'] not in ('LocationChecks', 'LocationScouts', 'StatusUpdate') for p in server.packets)
        assert all(p['text'] == '!status' for p in server.packets if p['cmd'] == 'Say')
        for label in ('Spieler & Items','Dateien & Setup','Verwaltung','Live','Spieler & Items'):
            area(a,label)
        assert not navigations
        stats = a.locator('[data-round-view="stats"]')
        stats.click()
        expect(a.locator('[data-round-view="stats"]')).to_have_attribute('aria-current', 'page')
        expect(a.locator('#live-dashboard')).to_be_visible()
        a.goto(a.url.split("/live", 1)[0] + "/stats")
        expect(a.locator('[data-round-view="setup"]')).to_have_attribute('aria-current', 'page')
        expect(a.locator('#seed-overview')).to_be_visible()
        a.locator('[data-round-view="players"]').click()
        assert 'build=1#players' in a.url
        a.go_back()
        expect(a.locator('[data-round-view="setup"]')).to_have_attribute('aria-current', 'page')
        a.go_forward()
        expect(a.locator('[data-round-view="players"]')).to_have_attribute('aria-current', 'page')
        expect(a.locator('[data-round-player]')).to_have_count(2)
        expect(a.locator('#round-player-name')).to_have_text('Alice')
        expect(a.locator('#round-player-checks')).to_have_text('1 / 5')
        expect(a.locator('#round-player-percent')).to_have_text('(20 %)')
        expect(a.locator('#round-item-list')).to_contain_text('Key')
        expect(a.locator('#round-item-list')).not_to_contain_text('Chest')
        assert not a.locator('.round-item-source').count()
        a.locator('[data-round-player="Bob"]').click()
        expect(a.locator('#round-player-name')).to_have_text('Bob')
        with a.expect_download() as downloaded_yaml:
            a.locator('#round-player-detail').get_by_role('link', name='YAML herunterladen').click()
        assert downloaded_yaml.value.suggested_filename == 'Bob.yaml'
        expect(a.locator('#round-analysis-open')).to_be_hidden()
        help_tab = a.locator('[data-round-item-world="outgoing"]')
        expect(help_tab).to_be_hidden()
        expect(a.locator('#round-item-list')).to_contain_text('Noch nicht erhalten')
        a.locator('#round-item-spoilers').click()
        expect(a.locator('#round-item-list summary')).to_be_visible()
        expect(a.locator('#round-item-list')).not_to_contain_text('Chest')
        a.locator('#round-item-list summary').click()
        expect(a.locator('#round-item-list')).to_contain_text('Chest')
        expect(a.locator('#round-item-list details')).to_contain_text('Alice')
        expect(help_tab).to_be_visible()
        help_tab.click()
        expect(a.locator('#round-item-list').get_by_role('link', name='Für Alice')).to_be_visible()
        expect(a.locator('[data-round-item-view="open"]')).to_have_attribute('aria-pressed', 'true')

        analysis_requests = []
        a.on('request', lambda request: analysis_requests.append((request.method, request.url))
             if urlsplit(request.url).path.endswith('/progression/analysis') else None)

        def cached_analysis(route):
            route.fulfill(json=dict(state='ready', slot='Alice', observed_at=time.time(), singles_complete=True,
                                    reachable=[dict(id=10,name='Old Fortress',region='Test'),
                                               dict(id=11,name='New Fortress',region='Test')]))
        a.route('**/progression/analysis?*', cached_analysis)
        a.locator('[data-round-player="Alice"]').click()
        expect(a.locator('#round-players [data-progression-open]')).to_have_count(1)
        other_world = a.locator('[data-round-item-world="other"]')
        other_world.click()
        expect(other_world).to_have_attribute('aria-pressed', 'true')
        expect(a.locator('[data-round-item-view="open"]')).to_have_attribute('aria-pressed', 'true')
        other_world.click()
        assert analysis_requests == []
        a.locator('#round-analysis-open').click()
        expect(a.locator('#progression-panel')).to_be_visible()
        expect(a.locator('#progression-reachable-count')).to_have_text('2 erreichbare Checks')
        expect(a.locator('#progression-reachable-details')).not_to_have_attribute('open', '')
        a.locator('#progression-reachable-count').click()
        expect(a.locator('#progression-reachable')).to_contain_text('Old Fortress')
        a.locator('#progression-close').click()
        assert len(analysis_requests) == 1 and analysis_requests[0][0] == 'GET' and 'slot=Alice' in analysis_requests[0][1]
        a.locator('[data-round-item-view="received"]').click()
        expect(a.locator('#round-item-result-status')).to_have_text('Noch kein Empfang eines Progression-Items bestätigt.')
        a.locator('[data-round-item-view="open"]').click()
        expect(a.locator('#round-item-list')).to_contain_text('Key')
        expect(a.get_by_role('searchbox', name='Progression-Items suchen')).to_be_hidden()
        for width in (1440,768,390,2560):
            a.set_viewport_size(dict(width=width,height=1000))
            for label in ('Live','Spieler & Items','Dateien & Setup','Verwaltung'):
                area(a,label)
                a.locator('#main-content').evaluate('n=>{n.focus({preventScroll:true});n.blur()}')
                a.evaluate('window.scrollTo(0,0)')
                assert a.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),(width,label)
                a.screenshot(path=str(artifact_dir/f'round-{label}-{width}.png'),full_page=True)
        a.set_viewport_size(dict(width=1440,height=1000))
        area(a,'Spieler & Items')
        a.locator('#round-item-spoilers').click()
        expect(a.locator('#round-item-list details')).to_have_count(0)
        expect(a.locator('.round-item-source')).to_have_count(0)
        expect(a.locator('#round-item-worlds')).to_be_hidden()
        set_preference(a, 'language', 'en')
        expect(a.locator('[data-round-view="players"]')).to_have_text('Players & items')
        set_preference(a, 'theme', 'light')
        a.set_viewport_size(dict(width=390,height=900))
        expect(a.locator('#round-item-list')).to_contain_text('Key')
        a.locator('[data-round-player="Bob"]').click()
        expect(a.locator('#round-player-name')).to_have_text('Bob')
        with a.expect_download() as downloaded_yaml:
            a.locator('#round-player-detail').get_by_role('link', name='Download YAML').click()
        assert downloaded_yaml.value.suggested_filename == 'Bob.yaml'
        expect(a.locator('#round-analysis-open')).to_be_hidden()
        assert a.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        a.screenshot(path=str(artifact_dir/'players-and-items-light-en-390.png'),full_page=True)

        names = ['A long progression item from a far away region'] + [f'Key {index:02}' for index in range(1, 15)]
        def many_items(route):
            args = parse_qs(urlsplit(route.request.url).query)
            query = args.get('q', [''])[0]
            page = int(args['page'][0])
            matches = [name for name in names if query in name]
            rows = [dict(name=name, total=1, states={'found': 1} if name == names[0] else {'unchecked': 1})
                    for name in matches[(page - 1) * 10:page * 10]]
            route.fulfill(json=dict(revealed=False, available=True, counts=dict(open=len(names), received=7, unknown=3),
                                    rows=rows, page=page, pages=max(1, (len(matches) + 9) // 10), total=len(matches)))
        a.route('**/progression/items?*', many_items)
        a.locator('[data-round-player="Alice"]').click()
        search = a.get_by_role('searchbox', name='Search progression items')
        expect(search).to_have_css('background-color', 'rgb(248, 250, 255)')
        expect(a.locator('#round-item-list').get_by_role('listitem')).to_have_count(10)
        expect(a.locator('#round-item-list')).to_contain_text('Found · receipt unconfirmed')
        assert a.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        a.screenshot(path=str(artifact_dir/'players-and-items-many-light-en-390.png'),full_page=True)
        a.locator('#round-item-next').click()
        expect(a.locator('#round-item-page')).to_have_text('Page 2 of 2')
        search.fill('14')
        matches = a.locator('#round-item-list').get_by_role('listitem')
        expect(matches).to_have_count(1)
        expect(matches.first).to_contain_text('Key 14')
        a.unroute('**/progression/items?*', many_items)
        a.set_viewport_size(dict(width=1440,height=1000))
        set_preference(a, 'theme', 'system')
        set_preference(a, 'language', 'de')
        a.goto('/')
        expect(a.locator('[data-round-id="1"]')).to_have_count(1)
        expect(a.locator('#main-navigation>a')).to_have_count(2)
        # The manual server must record Alice's send for the helper award. A
        # co-configured WebHost tracker is not proof of a send on this server.
        server.send(server.clients[0], [dict(cmd='PrintJSON', type='ItemSend', receiving=2,
            item=[502, 1002, 1, 0], data=[])])
        a.goto(lobby.split('#')[0] + '#play')
        expect(a.locator('#console-log')).to_contain_text('Alice → Bob: Potion')
        b.goto(lobby.split('#')[0])
        area(b, 'Dateien & Setup')
        expect(b.locator('#round-host-connection')).to_have_count(0)
        expect(b.locator('#slot-1')).to_have_text('Bob')
        server.send(server.clients[0], [dict(cmd='PrintJSON', type='Goal', team=0, slot=slot, data=[])
                                        for slot in (1, 2)])
        expect(a.locator('#round-goals-reached')).to_be_visible(timeout=20000)
        expect(a.locator('#round-center')).to_have_attribute('data-phase','running')
        area(a, 'Verwaltung')
        a.once('dialog', lambda dialog: dialog.accept())
        a.locator('#generated-rounds').get_by_role('button', name='Seed archivieren', exact=True).click()
        expect(a.locator('#round-center')).to_have_attribute('data-phase','completed')
        expect(a.locator('#select-game')).to_have_count(0)
        expect(a.locator('#round-host-connection')).to_have_count(0)
        area(a, 'Spielen')
        expect(a.locator('#console-state')).to_have_text('Protokoll archiviert')
        expect(a.locator('#console-log')).to_contain_text('Progression Key')
        expect(a.locator('#console-command')).to_have_count(0)
        expect(a.locator('#round-recap')).to_contain_text('Rundenrückblick')
        expect(a.locator('#round-recap')).to_contain_text('Alice')
        expect(a.locator('#round-recap')).to_contain_text('Bob')
        with a.expect_download() as exported:
            a.get_by_role('button', name='Als PNG speichern', exact=True).click()
        png = exported.value.path().read_bytes()
        assert png[:8] == b'\x89PNG\r\n\x1a\n'
        assert int.from_bytes(png[16:20], 'big') == 1200
        (artifact_dir / 'round-recap.png').write_bytes(png)
        for language in ('de', 'en'):
            a.set_viewport_size(dict(width=1440, height=950))
            set_preference(a, 'language', language)
            for theme in ('light', 'dark'):
                a.set_viewport_size(dict(width=1440, height=950))
                set_preference(a, 'theme', theme)
                a.set_viewport_size(dict(width=390, height=950))
                expect(a.locator('#round-recap')).to_contain_text('Alice')
                expect(a.locator('#round-recap')).to_contain_text(GAME)
                a.locator('#round-recap').screenshot(path=str(artifact_dir / f'recap-{language}-{theme}.png'))
                with a.expect_download() as themed_export:
                    a.locator('[data-recap-export]').click()
                assert themed_export.value.path().read_bytes()[:8] == b'\x89PNG\r\n\x1a\n'
        a.set_viewport_size(dict(width=1440, height=950))
        set_preference(a, 'language', 'de')
        for width in (390, 1440):
            a.set_viewport_size(dict(width=width, height=950))
            a.evaluate('window.scrollTo(0,0)')
            assert a.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            a.screenshot(path=str(artifact_dir / f'completed-retrospective-{width}.png'), full_page=True)
        a.goto('/rounds')
        expect(a.locator('[data-round-id="1"]')).to_have_count(1)
        expect(a.locator('[data-round-id="1"]')).to_contain_text('Archiviert')
        expect(a.locator('[data-round-id="1"] .round-participants .chip')).to_have_count(0)
        a.goto('/profile')
        expect(a.locator('#profile-history')).to_contain_text('Ein gemeinsamer Ort')
        expect(a.locator('#profile-records')).to_contain_text('Größter Helfer')
        for width in (390, 1440):
            a.set_viewport_size(dict(width=width, height=950))
            assert a.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            a.screenshot(path=str(artifact_dir / f'personal-history-{width}.png'), full_page=True)


def test_lobby_slot_actions_fit_long_names_on_narrow_screens(actors, live_server, artifact_dir):
    a = actors.alice
    register(a, 'Alice')
    upload_world(a)
    lobby = create_lobby(a, 'Vorlagenabend')
    long_user = 'Spieler' + 'SehrLangerName' * 3
    long_template = 'Gruppenvorlage' + 'MitLangemNamen' * 4
    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
        uid, = conn.execute("SELECT id FROM users WHERE username='Alice'").fetchone()
        conn.execute('UPDATE users SET username=? WHERE id=?', (long_user, uid))
        tid = conn.execute("""INSERT INTO templates(game,name,vals,created_by,shared)
                            VALUES ('browser_test_world',?,'{}',?,1)""", (long_template, uid)).lastrowid
        conn.execute("""INSERT INTO entries(session_id,user_id,game,template_ref)
                        VALUES (1,?,'browser_test_world',?)""", (uid, f't:{tid}'))
    for lang, manage_label, switch_label in (
        ('de', 'Spielslot verwalten', 'Vorlage wechseln'),
        ('en', 'Manage game slot', 'Switch template'),
    ):
        a.set_viewport_size(dict(width=1200, height=800))
        a.goto(lobby + '#players')
        a.reload(wait_until='domcontentloaded')
        set_preference(a, 'language', lang)
        a.set_viewport_size(dict(width=320, height=800))
        card = a.locator('#participants article')
        expect(card).to_contain_text(long_user)
        expect(card).to_contain_text(long_template)
        expect(card.locator('.participant-game .muted')).to_contain_text('Template' if lang == 'en' else 'Vorlage')
        menu = card.locator('.slot-actions')
        menu.locator('summary').press('Enter')
        expect(menu.locator('summary')).to_have_attribute('aria-label', manage_label)
        expect(menu.get_by_role('button', name=switch_label)).to_be_visible()
        for width in (320, 390, 768):
            a.set_viewport_size(dict(width=width, height=800))
            assert card.evaluate('node => node.scrollWidth <= node.clientWidth + 1')
            overflowing = a.evaluate("""() => Array.from(document.querySelectorAll('body *'))
                .filter(node => node.getBoundingClientRect().right > innerWidth + 1)
                .slice(0, 8).map(node => [node.tagName, node.id, node.className])""")
            assert a.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), overflowing
        a.set_viewport_size(dict(width=320, height=800))
        card.screenshot(path=str(artifact_dir / f'slot-actions-{lang}-320.png'))


def test_many_participants_remain_compact_and_only_preparation_shows_readiness(actors, live_server, artifact_dir):
    a = actors.alice
    register(a, 'Alice'); upload_world(a); create_lobby(a, 'Viele Mitspieler')
    # Only the disposable fixture database is used to create a larger existing round.
    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
        for i in range(20):
            name = f'Player {i:02}'
            uid = conn.execute('INSERT INTO users(username,slot_name) VALUES (?,?)', (name, name)).lastrowid
            conn.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (1,?)', (uid,))
            conn.execute("INSERT INTO entries(session_id,user_id,game,ready,ready_hash) VALUES (1,?,'browser_test_world',0,'saved-value')", (uid,))
        before = conn.execute('SELECT * FROM entries ORDER BY id').fetchall()
        slots = [dict(slot=row[0], player_id=row[1], game='browser_test_world', game_name=GAME)
                 for row in conn.execute('SELECT username,id FROM users WHERE id IN (SELECT user_id FROM lobby_members WHERE session_id=1) ORDER BY id')]
        bid = conn.execute("INSERT INTO seed_builds(session_id,status,snapshot,created_at) VALUES (1,'succeeded',?,'today')", (json.dumps(dict(slots=slots)),)).lastrowid
    for phase in ('preparation', 'running', 'completed'):
        with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
            conn.execute('UPDATE sessions SET locked=? WHERE id=1', (int(phase != 'preparation'),))
            conn.execute('UPDATE seed_builds SET completed_at=? WHERE id=?', ('today' if phase == 'completed' else None, bid))
        for path, label in (('/rounds', 'rounds'), ('/', 'overview')):
            a.goto(path)
            people = a.locator('[data-round-id="1"] .round-participants')
            expect(people).to_be_hidden()
            a.locator('[data-round-id="1"] details > summary').click()
            expect(people.get_by_role('listitem')).to_have_count(21)
            expect(people).to_contain_text('Alice')
            expect(people).to_contain_text(GAME)
            expect(people.locator('.chip')).to_have_count(21 if phase == 'preparation' else 0)
            for width in (1440, 390):
                a.set_viewport_size(dict(width=width, height=900))
                assert people.evaluate('node=>node.clientHeight<=210 && node.scrollHeight>node.clientHeight')
                assert a.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
                people.scroll_into_view_if_needed()
                people.focus(); people.press('End')
                expect(people.get_by_text('Player 19', exact=True)).to_be_in_viewport()
                a.screenshot(path=str(artifact_dir / f'participants-{phase}-{label}-{width}.png'), full_page=True)
    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
        assert conn.execute('SELECT * FROM entries ORDER BY id').fetchall() == before


def test_archive_and_comparison_keep_seed_and_slot_identity(actors, live_server, artifact_dir):
    a = actors.alice
    register(a, 'Alice')
    create_lobby(a, 'Monatliche Multiworld')
    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
        uid, = conn.execute("SELECT id FROM users WHERE username='Alice'").fetchone()
        slots = [dict(slot='Alice', player_id=uid, game='fixture_world', game_name=GAME, game_version='1.0'),
                 dict(slot='Alice2', player_id=uid, game='meritous', game_name='Meritous', game_version='2.1')]
        bids = []
        for index in range(1, 5):
            bid = conn.execute("""INSERT INTO seed_builds(session_id,status,snapshot,created_at,seed_name,completed_at)
                VALUES (1,'succeeded',?,?,?,?)""",
                (json.dumps(dict(slots=slots)), f'2026-10-0{index}', f'Evening {index}',
                 '2026-11-01T22:00:00+00:00' if index < 4 else None)).lastrowid
            bids.append(bid)
            if index != 4:
                hosted = conn.execute("""INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at)
                    VALUES (?,'localhost',38281,?,'2026-10-01')""", (bid,uid)).lastrowid
                conn.execute("""INSERT INTO console_events(build_id,hosted_id,kind,payload,observed_at)
                    VALUES (?,?,'system',?,1791187200)""",
                    (bid,hosted,json.dumps(dict(public_type='Goal', player_slot='Alice'))))
    a.goto('/profile')
    expect(a.locator('[data-archive-played]')).to_have_text('3')
    expect(a.locator('.archive-round').first).to_contain_text('Keine eigene Spielaktivität beobachtet.')
    a.locator('.archive-filters [name=state]').select_option('archived')
    a.get_by_role('button', name='Filtern', exact=True).click()
    expect(a.locator('.archive-round')).to_have_count(3)
    a.get_by_role('link', name='Runden vergleichen', exact=True).first.click()
    seeds = a.locator('select[name=seed]')
    for dropdown, bid in zip(seeds.all(), bids[:3]):
        dropdown.select_option(str(bid))
    a.get_by_role('button', name='Vergleichen', exact=True).click()
    expect(a.locator('[data-seed-column]')).to_have_count(3)
    expect(a.locator('[aria-labelledby=personal-comparison-title] tbody tr')).to_have_count(3)
    comparison = a.url
    for language in ('de', 'en'):
        a.set_viewport_size(dict(width=1440, height=950))
        set_preference(a, 'language', language)
        for theme in ('light', 'dark'):
            a.set_viewport_size(dict(width=1440, height=950))
            set_preference(a, 'theme', theme)
            for path, key, heading in ((comparison, 'comparison', 'Runden vergleichen' if language == 'de' else 'Compare rounds'),
                                       ('/profile', 'archive', 'Mein Rundenarchiv' if language == 'de' else 'My round archive')):
                a.goto(path)
                expect(a.get_by_role('heading', name=heading, exact=True)).to_be_visible()
                for width in (1440, 390):
                    a.set_viewport_size(dict(width=width, height=950))
                    assert a.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                    a.screenshot(path=str(artifact_dir / f'{key}-{language}-{theme}-{width}.png'), full_page=True)


def test_library_assistant_uses_lobby_editor_and_direct_ready(actors, artifact_dir):
    page = actors.alice
    register(page, 'Alice')
    upload_world(page)
    create_lobby(page, 'Friday')
    page.goto('/games')
    panel = page.locator('#round-assistant')
    panel.get_by_role('link', name='Friday').click()
    for width in (1440, 390):
        page.set_viewport_size(dict(width=width, height=920))
        page.locator('[data-choose-game="browser_test_world"]').click()
        expect(panel.locator('#add-ref')).to_have_value('default')
        comparison = urlsplit(panel.locator('[data-lobby-template-compare]').get_attribute('href'))
        assert comparison.fragment == 'template-comparison'
        assert parse_qs(comparison.query)['right'] == ['default']
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        page.screenshot(path=str(artifact_dir / f'assistant-{width}.png'), full_page=True)
    panel.get_by_role('button', name='Einstellungen prüfen').click()
    expect(page.locator('#selection-editor')).to_be_visible()
    page.goto('/games?session=1')
    page.locator('[data-choose-game="browser_test_world"]').click()
    expect(panel.locator('#add-ref')).to_have_value('default')
    panel.get_by_role('button', name='Übernehmen & bereit melden').click()
    expect(page.locator('#own-readiness')).to_contain_text('Bereit')
    expect(page.locator('#round-preview')).to_be_visible()
