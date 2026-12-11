"""Spoiler-gated finder and automatic progression through the dialog."""
import json
import sqlite3
import time
from contextlib import closing
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import expect
from .fixtures import GAME
from .test_players import area,register,upload_world,create_lobby,join_lobby,select_game,mark_ready,generated
from .test_preferences import set_preference


def test_global_finder_and_progression_fallback_languages_themes(actors,artifact_dir):
    a,b=actors.alice,actors.bob
    register(a,'Alice');register(b,'Bob');upload_world(a)
    lobby=create_lobby(a,'Progressionsrunde');join_lobby(b,'Progressionsrunde')
    select_game(a);select_game(b);mark_ready(a,'Alice');mark_ready(b,'Bob')
    a.reload();a.get_by_role('button',name='Seed generieren',exact=True).click()
    host=generated(a)
    host.get_by_label('Serveradresse',exact=True).fill('127.0.0.1')
    host.get_by_label('Port',exact=True).fill('38281')
    host.get_by_role('button',name='Verbindung speichern',exact=True).click()
    a.locator('#console-message').fill('Konsole bleibt bedienbar')
    a.get_by_role('button',name='Item-Finder',exact=True).click()
    panel=a.locator('#progression-panel')
    expect(panel).to_be_visible()
    expect(panel.get_by_role('heading',name='Item-Finder',exact=True)).to_be_visible()
    expect(panel.locator('#progression-results')).not_to_contain_text('Chest')
    panel.get_by_role('button',name='Fundort-Spoiler bewusst freigeben',exact=True).click()
    rows = panel.locator('.progression-placement')
    expect(panel.get_by_role('button',name='Meine Items',exact=True)).to_have_attribute('aria-pressed','true')
    expect(rows).to_have_count(2)
    panel.get_by_role('button',name='Alle Spieler',exact=True).click()
    expect(rows).to_have_count(4)
    panel.get_by_label('Im gesamten Seed suchen',exact=True).fill('Key')
    expect(rows).to_have_count(2)
    expect(panel.locator('#progression-results')).to_contain_text('Bob')
    expect(panel.locator('#progression-results')).not_to_contain_text('Chest')
    panel.get_by_role('button',name='Meine Items',exact=True).click()
    expect(rows).to_have_count(1)
    panel.get_by_role('button',name='Key',exact=True).press('Enter')
    expect(panel.locator('.progression-placement-details:visible')).to_contain_text('Empfang unbekannt')
    expect(panel.locator('.progression-placement-details:visible')).to_contain_text('Chest')
    panel.get_by_role('button',name='Progression-Hilfe',exact=True).click()
    expect(panel.get_by_role('heading',name='Was bringt mich weiter?',exact=True)).to_be_visible()
    expect(panel.locator('#progression-analyze select[name="slot"]')).to_have_count(0)
    expect(panel.locator('#progression-analyze')).to_contain_text('Alice')
    expect(panel.locator('#progression-analysis-state')).to_contain_text('älteren Seed')
    panel.get_by_role('button',name='Aktualisieren',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_contain_text('älteren Seed')
    panel.get_by_role('button',name='Item-Finder',exact=True).click()
    expect(panel.locator('[name="q"]')).to_have_value('Key')
    expect(panel.locator('.progression-placement-details:visible')).to_have_count(1)
    # No item name was required to request the personal helper.
    panel.get_by_role('button',name='Schließen',exact=True).click()
    expect(a.locator('#console-message')).to_have_value('Konsole bleibt bedienbar')
    b.goto(a.url)
    b.get_by_role('button',name='Item-Finder',exact=True).click()
    expect(b.locator('#progression-panel').get_by_role('button',name='Fundort-Spoiler bewusst freigeben',exact=True)).to_be_visible()
    b.get_by_role('button',name='Schließen',exact=True).click()

    # Rendering fixture only: CI does not run APWorld code. Actual reconstruction,
    # item gains and necessity are verified by integration_tests/ and core tests.
    response=a.request.get(panel.get_attribute('data-base')+'/items?q=Key&owner=mine').json()
    placed=response['rows'][0]
    found=dict(placed,location='Already found',check_status='checked',receipt_status='not_received',check_at=1794820000,state='found')
    uncertain=dict(found,location='Unknown receipt',location_id=918,receipt_status='unknown')
    received=dict(found,location='Confirmed copy',location_id=919,receipt_status='received',state='received')
    open_copy=dict(placed,location='Open Chest',location_id=920,check_status='unchecked',receipt_status='not_received',check_at=1794820000,state='unchecked')
    recommendation=dict(items=[dict(name='Key',count=1,placements=[found,open_copy,uncertain,received])],new_checks=[10],new_regions=['Fortress'],goal_reachable=True,target_reached=None)
    def trial(names,checks=(),regions=(),goal=False):
        return dict(items=[dict(name=name,count=1,placements=[dict(placed,item=name,check_status='unchecked',state='unchecked')]) for name in names],
                    new_checks=list(checks),new_regions=list(regions),goal_reachable=goal,target_reached=False)
    singles=[recommendation,trial(['Alternative Key'],[10],['Fortress'],True),trial(['Decoration']),
             trial(['Gate A'],[11]),trial(['Gate B'],[12]),trial(['Region key'],regions=['Fortress']),trial(['Goal B'])]
    combinations=[trial(['Key','Decoration'],[10],['Fortress'],True),
                  trial(['Gate A','Gate B'],[11,12,13]),trial(['Goal A','Goal B'],goal=True)]
    rendered=dict(state='ready',observed_at=1794820000,reachable=[dict(id=11,name='Open Check',region='Village')],
        targets=[dict(id=i,name=name,region='Fortress') for i,name in ((10,'New Check'),(11,'Gate A Check'),(12,'Gate B Check'),(13,'Combination Check'))],singles=singles,combinations=combinations,
        singles_tested=7,candidates_total=7,combinations_tested=6,combinations_total=21,
        goal_reachable=False,singles_complete=True,combinations_complete=False,necessity_complete=True,
        necessity=[dict(item='Key',verdict='necessary',placement=placed)],static=dict(complete=True, spheres=[
            dict(number=4,unreachable=False,locations=[dict(name='Earlier check',check_status='checked'),
                                                        dict(name='Unobserved check',check_status='unknown')])]))
    # Goal work must require its own POST; selecting the tab only reads cache.
    goal_posts=[]; item_posts=[]
    def respond(route):
        is_goal='mode=goal' in route.request.url or 'mode=goal' in (route.request.post_data or '')
        if is_goal and route.request.method=='POST':goal_posts.append(route.request.post_data)
        if not is_goal and route.request.method=='POST':item_posts.append(route.request.post_data)
        route.fulfill(json=rendered if not is_goal or goal_posts else dict(state='idle'))
    a.route('**/progression/analysis*',respond)
    for language in ('de','en'):
        set_preference(a,'language',language)
        for theme in ('light','dark','system'):
            set_preference(a,'theme',theme)
            previous_posts = len(item_posts)
            a.get_by_role('button',name='Was bringt mich weiter?' if language=='de' else 'What helps me progress?',exact=True).click()
            pending=panel.locator('#progression-pending')
            expect(pending).to_contain_text('Empfang noch offen' if language=='de' else 'Receipt pending')
            expect(pending).to_contain_text('Key')
            expect(pending).to_contain_text('+1')
            assert pending.evaluate("node => !!(node.compareDocumentPosition(document.getElementById('progression-reachable-details')) & Node.DOCUMENT_POSITION_FOLLOWING)")
            expect(panel.locator('#progression-observed')).not_to_be_empty()
            expect(panel.locator('#progression-reachable-count')).to_have_text('1 erreichbarer Check' if language=='de' else '1 reachable check')
            assert previous_posts == len(item_posts)
            panel.locator('#progression-reachable-count').click()
            expect(panel.locator('#progression-reachable')).to_contain_text('Open Check')
            reachable = panel.locator('#progression-reachable')
            reachable.locator('select').select_option('area')
            area_summary = reachable.get_by_text('Village · 1', exact=True)
            expect(area_summary).to_be_visible()
            expect(reachable.get_by_text('Open Check', exact=False)).to_have_count(0)
            area_summary.click()
            expect(reachable.get_by_role('button', name='Check merken' if language == 'de' else 'Bookmark check')).to_be_visible()
            area_summary.click()
            expect(reachable.get_by_text('Open Check', exact=False)).to_have_count(0)
            reachable.locator('select').select_option('list')
            panel.locator('#progression-reachable-count').click()
            with a.expect_response(lambda response:'/progression/analysis' in response.url and response.request.method=='POST'):
                panel.locator('#progression-refresh').click()
            expect(panel.locator('#progression-refresh')).to_be_enabled()
            assert len(item_posts) == previous_posts + 1
            single_section=panel.locator('[data-recommendation-kind="singles"]')
            expect(panel.locator('[data-recommendation-kind="combinations"]')).to_have_count(0)
            expect(single_section.locator(':scope > .progression-recommendation')).to_have_count(4)
            expect(single_section.locator('.progression-alternatives')).to_have_count(0)
            expect(single_section.locator('.progression-recommendation-title strong').first).to_have_text('Alternative Key')
            expect(single_section.locator('[data-item="Region key"] .progression-gain')).to_have_text('+1 Bereich' if language=='de' else '+1 area')
            expect(panel.locator('#progression-target, #progression-analysis-details, .progression-zero')).to_have_count(0)
            expect(single_section).not_to_contain_text('Bob')
            expect(single_section).not_to_contain_text('Chest')
            expect(single_section.locator('[data-item="Key"]')).to_have_count(0)
            key=pending.locator('[data-item="Key"]')
            expect(key.locator('summary')).not_to_contain_text('Already found')
            expect(key.locator('summary')).to_contain_text('Empfang unbestätigt' if language=='de' else 'receipt unconfirmed')
            expect(key.locator('.progression-recommendation-body')).to_be_hidden()
            key.locator('summary').click()
            details = key.locator('.progression-recommendation-body')
            expect(details).not_to_contain_text('Already found')
            expect(details).not_to_contain_text('Open Chest')
            expect(details).not_to_contain_text('New Check')
            details.locator(':scope > details > summary').click()
            expect(details).to_contain_text('New Check')
            details.locator('.check-view-control select').select_option('area')
            details.get_by_text('Fortress · 1', exact=True).click()
            expect(details.locator('.check-view-area')).to_contain_text('New Check')
            expect(details).not_to_contain_text('Already found')
            copies = details.locator('.progression-copy-list > li')
            expect(copies).to_have_count(4)
            copies.first.locator(':scope > .progression-hint-stage > summary').click()
            expect(details.locator('.progression-hint-world')).to_have_count(1)
            for copy in copies.all()[1:]:
                copy.locator(':scope > .progression-hint-stage > summary').click()
            expect(details).not_to_contain_text('Already found')
            for copy in copies.all():
                copy.locator('.progression-hint-world summary').click()
            for location in ('Already found', 'Open Chest', 'Unknown receipt', 'Confirmed copy'):
                expect(details).to_contain_text(location)
            details.get_by_role('button', name='Hinweise wieder verbergen' if language == 'de' else 'Hide revealed hints').click()
            expect(details).not_to_contain_text('Already found')
            expect(details).not_to_contain_text('New Check')
            key.locator(':scope > summary').click()
            sphere = panel.locator('#progression-sphere-details')
            expect(sphere).not_to_have_attribute('open','')
            sphere.locator(':scope > summary').click()
            sphere.locator('.progression-sphere summary').click()
            expect(sphere).to_contain_text('Earlier check')
            expect(sphere).to_contain_text('Status unbekannt' if language=='de' else 'Status unknown')
            sphere.locator(':scope > summary').click()
            for width in (390,1440):
                a.set_viewport_size(dict(width=width,height=920))
                assert panel.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
                assert a.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
                a.screenshot(path=str(artifact_dir/f'progression-{language}-{theme}-{width}.png'),full_page=True)
                partial=single_section.locator('.progression-recommendation').last
                partial.scroll_into_view_if_needed()
                partial.screenshot(path=str(artifact_dir/f'single-item-{language}-{theme}-{width}.png'))
                panel.evaluate('node=>node.scrollTop=0')
            panel.get_by_role('button',name='Spielziel' if language=='de' else 'Game goal',exact=True).click()
            expect(panel.get_by_role('heading',name='Spielziel' if language=='de' else 'Game goal',exact=True)).to_be_visible()
            if not goal_posts:
                expect(panel.locator('#progression-goals .progression-item')).to_have_count(0)
                assert goal_posts==[]
            panel.get_by_role('button',name='Spielziel ausdrücklich prüfen' if language=='de' else 'Analyze game goal explicitly',exact=True).click()
            expect(panel.locator('#progression-goals')).to_contain_text('Theoretisch' if language=='de' else 'Theoretically')
            expect(panel.locator('#progression-goals')).not_to_contain_text('Key')
            expect(panel.locator('#progression-goal-status')).to_have_text('Zielstatus unbekannt' if language=='de' else 'Goal status unknown')
            panel.locator('#progression-close').click()
    rendered['singles']+= [trial(['Other '+str(i)],[100+i]) for i in range(10)]
    rendered['singles_tested']=rendered['candidates_total']=len(rendered['singles'])
    rendered['combinations_total']=len(rendered['singles'])*(len(rendered['singles'])-1)//2
    a.get_by_role('button',name='What helps me progress?',exact=True).click()
    more=panel.locator('[data-recommendation-kind="singles"] > .progression-more')
    expect(more).to_have_count(1)
    expect(more).not_to_have_attribute('open','')
    expect(panel.locator('[data-recommendation-kind="singles"] > .progression-recommendation')).to_have_count(5)
    more.locator('summary').first.click()
    expect(more).to_have_attribute('open','')
    panel.locator('#progression-close').click()
    rendered['singles_complete']=False
    a.get_by_role('button',name='What helps me progress?',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_have_text('Analysis is incomplete.')
    panel.locator('#progression-close').click()
    rendered.update(state='unsupported',reason='inventory_missing',inventory_stale=True)
    a.get_by_role('button',name='What helps me progress?',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_have_text('The inventory snapshot is out of date.')
    expect(panel.get_by_role('link', name='Check connection', exact=True)).to_be_visible()
    expect(panel.locator('#progression-observed')).to_contain_text('Inventory as of')
    expect(panel.locator('#progression-observed')).to_contain_text('Earlier snapshot')
    expect(panel.locator('#progression-reachable-details')).to_be_visible()
    panel.locator('#progression-close').click()
    rendered.update(reason='runtime_changed', inventory_stale=False)
    a.get_by_role('button',name='What helps me progress?',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_have_text(
        'The installed Archipelago or APWorld version does not match the seed. Item search remains available.')
    expect(panel.get_by_role('link', name='Check game version', exact=True)).to_be_visible()
    panel.locator('#progression-close').click()
    a.unroute('**/progression/analysis*', respond)

    version = 1
    phase = 'idle'
    attempts, reads = [], []

    def automatic(route):
        nonlocal phase
        signature = f'input-{version}'
        if route.request.method == 'POST':
            assert parse_qs(route.request.post_data)['automatic'] == ['1']
            attempts.append(version)
            if len(attempts) == 1:
                route.fulfill(json=dict(state='busy', signature=signature, slot='Alice'))
                return
            phase = 'loading'
            route.fulfill(json=dict(state='loading', signature=signature, slot='Alice'))
            return
        reads.append(version)
        if phase == 'loading':
            phase = 'ready'
        if phase == 'ready':
            route.fulfill(json=dict(rendered, state='ready', inventory_stale=False, singles_complete=True,
                                    signature=signature, slot='Alice', reachable=[
                                        dict(id=11,name=f'Reachable check {version}',region='Village')]))
        else:
            route.fulfill(json=dict(state=phase, signature=signature, slot='Alice'))

    a.route('**/progression/analysis*', automatic)
    a.get_by_role('button',name='What helps me progress?',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_have_text('The analysis queue is full. Please wait.')
    expect(panel.locator('#progression-reachable-count')).to_have_text('1 reachable check',timeout=15000)
    expect(panel.locator('#progression-reachable')).not_to_contain_text('Reachable check 1')
    assert attempts == [1,1]
    panel.locator('#progression-reachable-count').click()
    expect(panel.locator('#progression-reachable')).to_contain_text('Reachable check 1')
    key = panel.locator('#progression-pending [data-item="Key"]')
    key.locator('summary').click()
    first_world = key.locator('.progression-copy-list > li').first.locator(':scope > .progression-hint-stage')
    first_world.locator(':scope > summary').click()
    expect(first_world.locator('.progression-hint-world')).to_be_visible()
    expect(first_world.locator('.progression-location')).to_have_count(0)
    previous_requests = len(reads)
    with a.expect_response(lambda response:'/progression/analysis' in response.url and response.request.method=='GET'):
        a.evaluate("""() => document.dispatchEvent(new CustomEvent('hub:round-data', {detail:['fixture', 1]}))""")
    assert len(reads) == previous_requests + 1
    expect(key).to_have_attribute('open','')
    version, phase = 2, 'idle'
    a.evaluate("""() => {
        for (const index of [2,3,4]) document.dispatchEvent(new CustomEvent('hub:round-data', {detail:['fixture', index]}));
    }""")
    expect(panel.locator('#progression-observed')).to_contain_text('Earlier snapshot')
    expect(panel.locator('#progression-reachable')).to_contain_text('Reachable check 1')
    expect(panel.locator('#progression-reachable')).to_contain_text('Reachable check 2',timeout=15000)
    expect(key).to_have_attribute('open','')
    expect(first_world.locator('.progression-hint-world')).to_be_visible()
    expect(first_world.locator('.progression-location')).to_have_count(0)
    assert attempts == [1,1,2]
    panel.locator('#progression-close').click()
    previous_requests = len(reads)
    a.evaluate("""() => document.dispatchEvent(new CustomEvent('hub:round-data', {detail:['fixture', 5]}))""")
    a.wait_for_timeout(800)
    assert len(reads) == previous_requests
    # Consent revocation also blocks direct requests, independent of hidden UI.
    a.get_by_role('button',name='Item finder',exact=True).click()
    panel.get_by_role('button',name='Hide spoilers again',exact=True).click()
    expect(panel.locator('#progression-content')).to_be_hidden()
    assert a.request.get(panel.get_attribute('data-base')+'/items').status==403


def test_bookmarks_and_tasks_from_finder_remain_personal_or_explicitly_shared(actors, artifact_dir):
    alice, bob = actors.alice, actors.bob
    register(alice, 'Alice'); register(bob, 'Bob'); upload_world(alice)
    create_lobby(alice, 'Gemeinsam weiter'); join_lobby(bob, 'Gemeinsam weiter')
    select_game(alice); select_game(bob); mark_ready(alice, 'Alice'); mark_ready(bob, 'Bob')
    alice.reload(); alice.get_by_role('button', name='Seed generieren', exact=True).click()
    host = generated(alice)
    host.get_by_label('Serveradresse', exact=True).fill('127.0.0.1')
    host.get_by_label('Port', exact=True).fill('38281')
    host.get_by_role('button', name='Verbindung speichern', exact=True).click()
    alice.get_by_role('button', name='Item-Finder', exact=True).click()
    dialog = alice.locator('#progression-panel')
    dialog.get_by_role('button', name='Fundort-Spoiler bewusst freigeben', exact=True).click()
    dialog.get_by_role('button', name='Alle Spieler', exact=True).click()
    candidates = alice.request.get(dialog.get_attribute('data-base') + '/items').json()['rows']
    rows = dialog.locator('.progression-placement')
    expect(rows).to_have_count(len(candidates))
    finder_index, location = next((index, row['location']) for index, row in enumerate(candidates)
                                  if row['finder_player']['name'] == 'Alice')
    rows.nth(finder_index).locator('button').click()
    bookmark = dialog.locator('.progression-placement-details:visible').get_by_role('button', name='Check merken')
    bookmark.click()
    expect(bookmark).to_have_attribute('aria-pressed', 'true')
    request_index, name = next((index, row['item']) for index, row in enumerate(candidates)
                               if row['recipient_player']['name'] == 'Alice')
    if request_index != finder_index:
        rows.nth(finder_index).locator('button').click()
        rows.nth(request_index).locator('button').click()
    request = dialog.locator('.progression-placement-details:visible .round-task-request')
    request.locator('summary').click()
    request.get_by_role('button', name='Aufgabe erstellen').click()
    expect(request).to_contain_text('Aufgabe erstellt.')
    dialog.get_by_role('button', name='Schließen', exact=True).click()
    area(alice, 'Spieler & Items')
    bookmarks = alice.locator('#round-check-bookmarks')
    bookmarks.locator(':scope > summary').click()
    expect(bookmarks.locator('[data-bookmark-list]')).to_contain_text(location)
    bookmarks.get_by_text('Markierung und Notiz', exact=True).click()
    bookmarks.get_by_label('Persönliche Markierung').select_option('tried')
    bookmarks.get_by_label('Private Notiz').fill('Meine private Route')
    bookmarks.get_by_role('button', name='Speichern', exact=True).click()
    expect(bookmarks.locator('[data-bookmark-list]')).to_contain_text('Meine private Route')
    bookmarks.locator('[data-bookmark-list] > label select').select_option('area')
    bookmarks.get_by_text('Spielgebiet unbekannt · 1', exact=True).click()
    expect(bookmarks.locator('.check-view-area')).to_contain_text('Meine private Route')
    bookmarks.locator('[data-bookmark-query]').fill('No such check')
    expect(bookmarks.locator('[data-bookmark-list]')).to_contain_text('Keine passenden gemerkten Checks.')
    bookmarks.locator('[data-bookmark-query]').fill(location)
    expect(bookmarks.locator('.check-view-area[open]')).to_contain_text(location)
    bookmarks.locator('[data-bookmark-list] > label select').select_option('list')
    bookmarks.locator('[data-bookmark-query]').clear()
    tasks = alice.locator('#round-tasks')
    tasks.locator(':scope > summary').click()
    expect(tasks.locator('[data-task-list]')).to_contain_text(name)
    expect(tasks.locator('[data-task-list]')).not_to_contain_text('Meine private Route')

    group = alice.locator('#round-group-progression')
    group_posts = []
    def group_data(route):
        if route.request.method == 'POST':
            group_posts.append(route.request.url)
        rows = [dict(item='Team key', item_id=51, finder=1, finder_slot='Alice', recipient_slot='Bob',
                     location='Tower chest', location_id=10, reachability='reachable', gain=dict(checks=2, regions=1))]
        if 'reachability=unknown' in route.request.url:
            rows = [dict(rows[0], reachability='unknown', gain=None)]
        route.fulfill(json=dict(rows=rows if group_posts else [], slots=[], available=True, page=1, pages=1,
                                counts=dict(reachable=int(bool(group_posts)), unreachable=0, unknown=1)))
    alice.route('**/progression/group?*', group_data)
    group.locator(':scope > summary').click()
    expect(group.locator('[data-group-message]')).to_contain_text('die Erreichbarkeit unbekannt')
    assert group_posts == []
    group.get_by_role('button', name='Gruppe analysieren').click()
    expect(group.locator('[data-group-list]')).to_contain_text('Für Bob · +2 Checks · +1 Bereich')
    expect(group.locator('[data-group-list]')).not_to_contain_text('Tower chest')
    group.get_by_text('Fundwelt aufdecken', exact=True).click()
    expect(group.get_by_text('Findet: Alice', exact=True)).to_be_visible()
    expect(group.locator('[data-group-list]')).not_to_contain_text('Tower chest')
    group.get_by_text('Konkreten Fundort aufdecken', exact=True).click()
    expect(group.get_by_text('Tower chest', exact=True)).to_be_visible()
    group.locator('[data-group-filter]').select_option('unknown')
    expect(group.get_by_text('Progressionsgewinn unbekannt', exact=False)).to_be_visible()
    expect(group.get_by_text('In gemeinsame Aufgaben übernehmen', exact=True)).to_have_count(0)
    group.locator('[data-group-filter]').select_option('reachable')
    expect(group.get_by_text('In gemeinsame Aufgaben übernehmen', exact=True)).to_be_visible()
    for language, theme in [('de', 'dark'), ('en', 'light')]:
        alice.set_viewport_size(dict(width=1365, height=920))
        set_preference(alice, 'language', language)
        set_preference(alice, 'theme', theme)
        alice.locator('[data-round-view=players]').click()
        for section in (group, bookmarks, tasks):
            if section.get_attribute('open') is None:
                section.locator(':scope > summary').click()
        for width in (1365, 390):
            alice.set_viewport_size(dict(width=width, height=920))
            assert alice.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            alice.locator('#round-cooperation').screenshot(path=str(artifact_dir/f'cooperation-{language}-{width}.png'))
    bob.goto(alice.url)
    area(bob, 'Spielen')
    bob.get_by_role('button', name='Item-Finder', exact=True).click()
    bob.locator('#progression-panel').get_by_role('button', name='Fundort-Spoiler bewusst freigeben', exact=True).click()
    bob.locator('#progression-panel').get_by_role('button', name='Schließen', exact=True).click()
    area(bob, 'Spieler & Items')
    bob_tasks = bob.locator('#round-tasks')
    bob_tasks.locator(':scope > summary').click()
    expect(bob_tasks.locator('[data-task-list]')).not_to_contain_text('Meine private Route')
    bob_tasks.get_by_role('button', name='Bearbeitung übernehmen').click()
    expect(bob_tasks.locator('[data-task-list]')).to_contain_text('In Bearbeitung · Bob')


def test_large_finder_filters_pagination_and_mobile_details(actors,live_server,artifact_dir):
    a,b = actors.alice,actors.bob
    (live_server.root/'generation-stage.json').write_text(json.dumps(dict(large_finder_seed=True)),encoding='utf-8')
    register(a,'Alice');register(b,'Bob');upload_world(a)
    create_lobby(a,'Item-Finder');join_lobby(b,'Item-Finder')
    select_game(a);select_game(b);mark_ready(a,'Alice');mark_ready(b,'Bob')
    a.reload();a.get_by_role('button',name='Seed generieren',exact=True).click()
    host = generated(a)
    host.get_by_label('Serveradresse',exact=True).fill('127.0.0.1')
    host.get_by_label('Port',exact=True).fill('38281')
    host.get_by_role('button',name='Verbindung speichern',exact=True).click()
    with closing(sqlite3.connect(live_server.root/'hub.db')) as conn, conn:
        build, hosted = conn.execute('SELECT build_id,id FROM hosted_rooms').fetchone()
        for slot, pid in [('Alice',1),('Bob',2)]:
            live = dict(checked=list(range(1000,1060)), missing=list(range(1060,1160)),
                        received=[dict(item=100,location=1000,player=pid,flags=1)], received_complete=True)
            conn.execute('INSERT INTO progression_live VALUES (?,?,?,?,?,?)',
                         (build,slot,hosted,conn.execute('SELECT id FROM users WHERE username=?',(slot,)).fetchone()[0],
                          json.dumps(live),time.time()))
    a.get_by_role('button',name='Item-Finder',exact=True).click()
    panel = a.locator('#progression-panel')
    panel.get_by_role('button',name='Fundort-Spoiler bewusst freigeben',exact=True).click()
    expect(panel.locator('#progression-count')).to_have_text('242 passende Items')
    panel.get_by_role('button',name='Alle Spieler',exact=True).click()
    expect(panel.locator('#progression-count')).to_have_text('484 passende Items')
    rows = panel.locator('.progression-placement')
    expect(rows).to_have_count(50)
    expect(panel.locator('#progression-page')).to_have_text('Seite 1 von 10')
    results = panel.locator('#progression-results')
    results.evaluate('node => node.scrollTop = 300')
    assert panel.locator('thead th').first.evaluate('node => Math.abs(node.getBoundingClientRect().top - node.closest("#progression-results").getBoundingClientRect().top) < 3')
    panel.locator('#progression-next').click()
    expect(panel.locator('#progression-page')).to_have_text('Seite 2 von 10')
    panel.get_by_role('button',name='Progression-Hilfe',exact=True).click()
    panel.get_by_role('button',name='Item-Finder',exact=True).click()
    expect(panel.locator('#progression-page')).to_have_text('Seite 2 von 10')
    panel.locator('[name="q"]').fill('Progressive Glove')
    expect(panel.locator('#progression-count')).to_have_text('120 passende Items')
    panel.get_by_role('button',name='Offene Items',exact=True).click()
    expect(panel.locator('#progression-count')).to_have_text('50 passende Items')
    panel.get_by_role('button',name='Progression',exact=True).click()
    panel.get_by_text('Weitere Filter',exact=True).click()
    panel.get_by_label('Fundwelt (Spoiler)',exact=True).select_option('Bob')
    panel.get_by_label('Empfänger',exact=True).select_option('slot:Alice')
    panel.get_by_label('Empfangsstatus',exact=True).select_option('not_received')
    expect(panel.locator('#progression-count')).to_have_text('13 passende Items')
    expect(rows).to_have_count(13)
    expect(rows.first).to_contain_text('Offen')
    panel.locator('[name="q"]').fill('keine Treffer xyz')
    expect(panel.locator('#progression-count')).to_have_text('Keine passenden Items.')
    expect(results).to_be_hidden()
    panel.locator('[name="q"]').fill('Progressive Glove')
    expect(rows).to_have_count(13)
    expect(results).not_to_contain_text('Ancient Foundry (Monitoring): Upper Platform Chest')
    rows.first.get_by_role('button').press('Enter')
    expanded = panel.locator('.progression-placement-details:visible')
    expect(expanded).to_have_count(1)
    expect(expanded).to_contain_text('Ancient Foundry (Monitoring): Upper Platform Chest')
    expect(expanded).to_contain_text(f'Bob · {GAME}')
    expect(expanded).to_contain_text('Noch nicht eingesammelt')
    expect(expanded).to_contain_text('Zu diesem Stand noch nicht empfangen')
    location = panel.get_by_label('Fundortsuche (Spoiler)', exact=True)
    location.fill('Upper Platform Chest')
    expect(rows).to_have_count(13)
    expect(expanded).to_have_count(1)
    rows.nth(1).get_by_role('button').press('Enter')
    expect(expanded).to_have_count(2)
    assert expanded.nth(0).inner_text() != expanded.nth(1).inner_text()
    panel.locator('#progression-hide').click()
    expect(results).not_to_contain_text('Upper Platform Chest')
    expect(expanded).to_have_count(0)
    panel.get_by_role('button',name='Fundort-Spoiler bewusst freigeben',exact=True).click()
    for language, theme, width in [('de','dark',1440),('en','light',390)]:
        panel.locator('#progression-close').click()
        set_preference(a,'language',language)
        set_preference(a,'theme',theme)
        a.set_viewport_size(dict(width=width,height=920))
        a.reload()
        a.get_by_role('button',name='Item-Finder' if language=='de' else 'Item finder',exact=True).click()
        expect(rows).to_have_count(50)
        expect(panel.locator('#progression-count')).to_have_text('242 passende Items' if language=='de' else '242 matching items')
        rows.nth(1).get_by_role('button').click()
        expect(panel.locator('.progression-placement-details:visible')).to_have_count(1)
        assert panel.evaluate('node => node.scrollWidth <= node.clientWidth + 1')
        assert results.evaluate('node => node.scrollWidth <= node.clientWidth + 1')
        panel.screenshot(path=str(artifact_dir/f'finder-{language}-{theme}-{width}.png'))
    a.goto(panel.get_attribute('data-base')+'?q=Greater%20Tao%20Fruit&finder_player=Bob')
    expect(panel.locator('[name="q"]')).to_have_value('Greater Tao Fruit')
    expect(panel.get_by_role('button',name='All players',exact=True)).to_have_attribute('aria-pressed','true')
    expect(panel.locator('#progression-count')).to_have_text('60 matching items')
