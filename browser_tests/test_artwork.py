"""Bundled game images, source attribution and safe visual fallbacks."""
import json

from playwright.sync_api import expect

from .fixtures import GAME, schema
from .test_players import register, create_lobby
from .test_preferences import set_preference


def test_local_game_artwork_library_detail_and_live_selection(actors, live_server, artifact_dir):
    from hub.game_catalog import _SOURCES
    index={'games':{},'failed':{},'ap_version':'0.6.8'}
    for slug in [*_SOURCES,'browser_test_world']:
        name={'smw':'Super Mario World','hk':'Hollow Knight','browser_test_world':GAME}.get(slug,slug)
        item={**schema('1.0.0'),'slug':slug,'game':name,'custom':False}
        (live_server.root/'schemas'/(slug+'.json')).write_text(json.dumps(item),encoding='utf-8')
        index['games'][slug]={'game':name,'version':'1.0.0','custom':False}
    (live_server.root/'schemas'/'index.json').write_text(json.dumps(index),encoding='utf-8')
    page=actors.alice
    register(page,'Alice')
    page.goto('/games')
    covers=page.locator('#library-results .game-art-image')
    expect(covers).to_have_count(sum(bool(source.get('artwork')) for source in _SOURCES.values()))
    # Decode every bundled file, including images outside the initial viewport.
    assert covers.evaluate_all('''async images => {
      await Promise.all(images.map(image => {image.loading='eager';return image.decode();}));
      return images.every(image => new URL(image.src).origin===location.origin && image.naturalWidth>0);
    }''')
    unknown=page.locator('[data-library-game]').filter(has=page.get_by_role('heading',name=GAME,exact=True))
    expect(unknown.locator('.game-art-image')).to_have_count(0)
    expect(unknown.locator('.art-caption')).to_contain_text(GAME)
    for language,theme in (('de','dark'),('en','light')):
        page.set_viewport_size(dict(width=1365,height=950))
        set_preference(page,'language',language)
        set_preference(page,'theme',theme)
        for width in (1365,390):
            page.set_viewport_size(dict(width=width,height=950))
            page.goto('/games')
            page.screenshot(path=str(artifact_dir/f'art-library-{language}-{width}.png'))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            for slug in ('smw','hk','enderlilies'):
                page.goto('/games/'+slug)
                image=page.locator('#game-overview .game-art-image')
                expect(image).to_be_visible()
                assert image.evaluate('image => image.decode().then(() => image.naturalWidth>0)')
                expect(image).to_have_css('object-fit','contain')
                source=page.get_by_text('Bildquelle' if language=='de' else 'Image source',exact=True)
                source.click()
                expect(page.locator('#game-overview a[href="'+_SOURCES[slug]['artwork']['source_url']+'"]')).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                page.screenshot(path=str(artifact_dir/f'art-{slug}-{language}-{width}.png'),full_page=True)

    page.set_viewport_size(dict(width=1365,height=950))
    set_preference(page,'language','de')
    create_lobby(page,'Artwork preview')
    for slug in ('smw','hk','browser_test_world','smw',''):
        page.locator('#add-game').select_option(slug)
        image=page.locator('.selection-art .game-art-image')
        if slug in ('smw','hk'):
            expect(image).to_have_attribute('src','/static/'+_SOURCES[slug]['artwork']['file'])
            assert image.evaluate('image => image.decode().then(() => image.naturalWidth>0)')
        else:
            expect(image).to_have_count(0)

    # A missing image must reveal the native game title, rather than a blank box.
    page.route('**/static/game-art/hk.jpg',lambda route:route.abort())
    page.goto('/games/hk')
    expect(page.locator('#game-overview .has-artwork')).to_have_count(0)
    expect(page.locator('#game-overview .art-caption')).to_be_visible()
    expect(page.locator('#game-overview .art-caption')).to_contain_text('Hollow Knight')
    page.screenshot(path=str(artifact_dir/'art-load-fallback.png'))
