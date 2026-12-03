"""One-click finder and explicit spoilers through real APIs; rule UI fixture marked below."""
import json
from playwright.sync_api import expect
from .test_players import register,upload_world,create_lobby,join_lobby,select_game,mark_ready,generated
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
    expect(panel.locator('#progression-results .progression-item')).to_have_count(4)
    panel.get_by_label('Im gesamten Seed suchen',exact=True).fill('Key')
    panel.get_by_role('button',name='Suchen',exact=True).click()
    expect(panel.locator('#progression-results .progression-item')).to_have_count(2)
    expect(panel.locator('#progression-results')).to_contain_text('Bob')
    expect(panel.locator('#progression-results')).to_contain_text('Chest')
    panel.get_by_label('Empfänger',exact=True).select_option('mine')
    expect(panel.locator('#progression-results .progression-item')).to_have_count(1)
    panel.get_by_role('button',name='Was bringt mich weiter?',exact=True).click()
    expect(panel.get_by_role('heading',name='Was bringt mich weiter?',exact=True)).to_be_visible()
    expect(panel.locator('#progression-analyze select[name="slot"]')).to_have_count(0)
    expect(panel.locator('#progression-analyze')).to_contain_text('Alice')
    expect(panel.locator('#progression-analysis-state')).to_contain_text('älteren Seed')
    panel.get_by_role('button',name='Möglichkeiten berechnen',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_contain_text('älteren Seed')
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
    found=dict(placed,location='Already found',check_status='checked',receipt_status='not_received',check_at=1794820000)
    uncertain=dict(found,location='Unknown receipt',receipt_status='unknown')
    received=dict(found,location='Confirmed copy',receipt_status='received')
    open_copy=dict(placed,location='Open Chest',check_status='unchecked',receipt_status='not_received',check_at=1794820000)
    recommendation=dict(items=[dict(name='Key',count=1,placements=[found,open_copy,uncertain,received])],new_checks=[10],new_regions=['Fortress'],goal_reachable=True,target_reached=None)
    def trial(names,checks=(),regions=(),goal=False):
        return dict(items=[dict(name=name,count=1,placements=[dict(placed,item=name,check_status='unchecked')]) for name in names],
                    new_checks=list(checks),new_regions=list(regions),goal_reachable=goal,target_reached=False)
    singles=[recommendation,trial(['Alternative Key'],[10],['Fortress'],True),trial(['Decoration']),
             trial(['Gate A'],[11]),trial(['Gate B'],[12]),trial(['Region key'],regions=['Fortress']),trial(['Goal B'])]
    combinations=[trial(['Key','Decoration'],[10],['Fortress'],True),
                  trial(['Gate A','Gate B'],[11,12,13]),trial(['Goal A','Goal B'],goal=True)]
    rendered=dict(state='ready',observed_at=1794820000,reachable=[dict(id=11,name='Open Check',region='Village')],
        targets=[dict(id=i,name=name,region='Fortress') for i,name in ((10,'New Check'),(11,'Gate A Check'),(12,'Gate B Check'),(13,'Combination Check'))],singles=singles,combinations=combinations,
        singles_tested=7,candidates_total=7,combinations_tested=6,combinations_total=21,
        goal_reachable=False,singles_complete=True,combinations_complete=False,necessity_complete=True,
        necessity=[dict(item='Key',verdict='necessary',placement=placed)],static=dict(spheres=[]))
    # Goal work must require its own POST; selecting the tab only reads cache.
    goal_posts=[]; item_posts=[]
    def respond(route):
        is_goal='mode=goal' in route.request.url or 'mode=goal' in (route.request.post_data or '')
        if is_goal and route.request.method=='POST':goal_posts.append(route.request.post_data)
        if not is_goal and route.request.method=='POST':item_posts.append(route.request.post_data)
        if not is_goal and 'target_kind=' in (route.request.url + (route.request.post_data or '')):
            goal_only = dict(trial(['Goal B']), target_reached=True)
            route.fulfill(json=dict(rendered,target_reachable=False,singles=[
                goal_only if row['items'][0]['name']=='Goal B' else row for row in rendered['singles']]))
        else:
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
            expect(panel.locator('.progression-coverage')).to_be_hidden()
            panel.locator('#progression-analysis-details > summary').click()
            expect(panel.locator('.progression-coverage')).to_contain_text('7')
            panel.locator('#progression-analysis-details > summary').click()
            expect(single_section).to_contain_text('Bob')
            expect(single_section).to_contain_text('Chest')
            expect(single_section.locator('[data-item="Key"]')).to_have_count(0)
            key=pending.locator('[data-item="Key"]')
            expect(key.locator('summary')).to_contain_text('Already found')
            expect(key.locator('summary')).to_contain_text('Empfang unbestätigt' if language=='de' else 'receipt unconfirmed')
            expect(key.locator('.progression-recommendation-body')).to_be_hidden()
            key.locator('summary').click()
            expect(key.locator('.progression-recommendation-body')).to_contain_text('Open Chest')
            expect(key.locator('.progression-recommendation-body')).to_contain_text('Unknown receipt')
            expect(key.locator('.progression-recommendation-body')).to_contain_text('Confirmed copy')
            expect(key.locator('.progression-recommendation-body')).to_contain_text('New Check')
            key.locator('summary').click()
            expect(panel.locator('.progression-zero')).not_to_have_attribute('open','')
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
    panel.locator('details:has(#progression-target) > summary').click()
    with a.expect_response(lambda response: '/progression/analysis?' in response.url and 'target_id=10' in response.url) as selected:
        panel.locator('#progression-target').select_option('location:10')
    assert selected.value.request.method=='GET'
    with a.expect_response(lambda response: response.request.method=='POST' and response.url.endswith('/progression/analysis')) as calculated:
        panel.locator('#progression-refresh').click()
    assert 'target_kind=location' in calculated.value.request.post_data
    assert 'target_id=10' in calculated.value.request.post_data
    assert 'mode=items' in calculated.value.request.post_data
    first=panel.locator('[data-recommendation-kind="singles"] .progression-recommendation').first
    expect(first.locator('summary')).to_contain_text('Goal B')
    expect(first.locator('summary')).to_contain_text('Makes New Check reachable')
    panel.locator('#progression-target').select_option('region:Fortress')
    expect(first.locator('summary')).to_contain_text('Makes Fortress reachable')
    panel.locator('#progression-target').select_option('')
    expect(first.locator('summary')).to_contain_text('Alternative Key')
    panel.locator('#progression-close').click()
    rendered['singles_complete']=False
    a.get_by_role('button',name='What helps me progress?',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_have_text('Analysis is incomplete.')
    panel.locator('#progression-close').click()
    rendered.update(state='unsupported',reason='inventory_missing',inventory_stale=True)
    a.get_by_role('button',name='What helps me progress?',exact=True).click()
    expect(panel.locator('#progression-analysis-state')).to_have_text('The inventory snapshot is out of date.')
    expect(panel.locator('#progression-observed')).to_contain_text('Inventory as of')
    expect(panel.locator('#progression-reachable-details')).to_be_hidden()
    panel.locator('#progression-close').click()
    # Consent revocation also blocks direct requests, independent of hidden UI.
    a.get_by_role('button',name='Item finder',exact=True).click()
    panel.get_by_role('button',name='Hide spoilers again',exact=True).click()
    expect(panel.locator('#progression-content')).to_be_hidden()
    assert a.request.get(panel.get_attribute('data-base')+'/items').status==403
