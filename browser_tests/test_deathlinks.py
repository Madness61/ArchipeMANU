"""Live bounces on the shared reader, translations, themes and narrow screens."""
from playwright.sync_api import expect

from .fake_ap import FakeAP
from .fixtures import GAME
from .test_players import register, upload_world, create_lobby, join_lobby, select_game, mark_ready, generated, area
from .test_preferences import set_preference


def test_deathlink_polling_safe_text_and_responsive_statistics(actors, artifact_dir):
    a, b = actors.alice, actors.bob
    with FakeAP(game=GAME,names=('Alice','Bob'),seed='BROWSER_TEST') as server:
        register(a,'Alice'); register(b,'Bob'); upload_world(a)
        create_lobby(a,'DeathLink evening'); join_lobby(b,'DeathLink evening')
        select_game(a); select_game(b); mark_ready(a,'Alice'); mark_ready(b,'Bob')
        a.reload(); a.get_by_role('button',name='Seed generieren',exact=True).click()
        host = generated(a)
        host.get_by_label('Serveradresse',exact=True).fill('127.0.0.1')
        host.get_by_label('Port',exact=True).fill(str(server.port))
        host.get_by_role('button',name='Verbindung speichern',exact=True).click()
        expect(a.locator('#console-log')).to_contain_text('Progression Key',timeout=20000)
        round_url = a.url
        expect(a.locator('#console-notifications')).not_to_be_checked()
        a.get_by_role('link',name='Erweiterte Statistiken öffnen',exact=True).click()
        a.get_by_role('tab', name='DeathLink', exact=True).click()
        expect(a.locator('#deathlink-total')).to_have_text('0')
        expect(a.locator('#deathlink-history')).to_contain_text('Noch keine DeathLinks beobachtet')
        dashboard = a.url
        # Only the one Tracker receives this packet; no per-viewer AP connection.
        reader = server.clients[0]
        packet = dict(cmd='Bounced',tags=['DeathLink'],data=dict(source='Bob',time=1800000000.125,
                      cause='<img src=x onerror=alert(1)> Bob fell'))
        server.send(reader,[packet,packet,dict(cmd='Bounced',tags=['DeathLink'],
                    data=dict(source='Unknown character',time=1800000001,cause='A long cause '*35))])
        expect(a.locator('#deathlink-total')).to_have_text('2',timeout=15000)
        expect(a.locator('#deathlink-ranking')).to_contain_text('Bob')
        expect(a.locator('#deathlink-unresolved')).to_contain_text('Unknown character')
        expect(a.locator('#deathlink-history')).to_contain_text('<img src=x onerror=alert(1)> Bob fell')
        expect(a.locator('#deathlink-history img')).to_have_count(0)
        a.locator('.deathlink-marker').first.click()
        expect(a.locator('#deathlink-event-filter')).to_contain_text('1 DeathLinks')
        expect(a.locator('#deathlink-history li')).to_have_count(1)
        a.get_by_role('button', name='Zeitfilter entfernen').click()
        a.get_by_role('tab', name='Rundenrekorde').click()
        expect(a.locator('[data-record="deathlinks"]')).to_contain_text('Bob', timeout=15000)
        a.locator('[data-record="deathlinks"] a').click()
        expect(a.locator('#live-deathlinks')).to_be_visible()
        a.get_by_role('button', name='Jetzt aktualisieren', exact=True).click()
        expect(a.locator('[data-record="deathlinks"]')).to_contain_text('Bob')
        expect(a.locator('#deathlink-chart .chart-legend button')).to_have_count(3)
        b.goto(dashboard)
        expect(b.locator('#deathlink-total')).to_have_text('2')
        for language in ('de','en'):
            set_preference(a,'language',language)
            for theme in ('light','dark'):
                set_preference(a,'theme',theme)
                expect(a.locator('#live-deathlink-ranking h2')).to_have_text('DeathLink-Auswertung' if language=='de' else 'DeathLink statistics')
                for width in (390,1440):
                    a.set_viewport_size(dict(width=width,height=950))
                    a.locator('#live-deathlinks').scroll_into_view_if_needed()
                    assert a.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                    a.screenshot(path=str(artifact_dir/f'deathlink-{language}-{theme}-{width}.png'),full_page=True)
        assert not any(p['cmd']=='Bounce' for p in server.packets)
        set_preference(a, 'language', 'de')
        a.goto(round_url.split('#')[0] + '#play')
        expect(a.locator('#console-log')).to_contain_text('DeathLink', timeout=15000)
        if not a.locator('#console-more').get_attribute('open') == '':
            a.locator('#console-more > summary').click()
        a.locator('#console-kind').select_option('deathlinks')
        expect(a.locator('.console-deathlinks')).to_have_count(2)
        expect(a.locator('#console-log img')).to_have_count(0)
        a.locator('#console-search').fill('Bob fell')
        expect(a.locator('.console-deathlinks')).to_have_count(1)
        a.reload()
        expect(a.locator('#console-kind')).to_have_value('deathlinks')
        expect(a.locator('#console-search')).to_have_value('Bob fell')
        expect(a.locator('.console-deathlinks')).to_have_count(1)
        popout = a.locator('#ap-console').get_attribute('data-base') + '?popout=1'
        b.goto(popout)
        if not b.locator('#console-more').get_attribute('open') == '':
            b.locator('#console-more > summary').click()
        b.locator('#console-kind').select_option('deathlinks')
        expect(b.locator('.console-deathlinks')).to_have_count(2)
        for page in (a, b):
            page.set_viewport_size(dict(width=390, height=950))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            page.screenshot(path=str(artifact_dir / ('console-deathlinks-' + ('main' if page == a else 'popout') + '.png')), full_page=True)
