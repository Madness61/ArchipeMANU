"""Live dashboard against the isolated API-shaped WebHost stub."""
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from playwright.sync_api import expect

from .test_players import generated, register, upload_world, create_lobby, join_lobby, select_game, mark_ready, nav
from .test_preferences import set_preference


def test_dashboard_room_link_polling_two_players_charts_and_mobile(actors, live_server, artifact_dir):
    alice, bob = actors.alice, actors.bob
    register(alice, "Alice"); register(bob, "Bob")
    upload_world(alice)
    create_lobby(alice, "Unser Live-Abend")
    join_lobby(bob, "Unser Live-Abend")
    select_game(alice); select_game(bob)
    mark_ready(alice, "Alice"); mark_ready(bob, "Bob")
    alice.reload()
    alice.get_by_role("button", name="Seed generieren", exact=True).click()
    build = generated(alice)
    build.get_by_label("Archipelago-Raum-Link (optional)", exact=True).fill(
        "https://archipelago.gg/room/AAECAwQFBgcICQoLDA0ODw")
    build.get_by_role("button", name="Verbindung speichern", exact=True).click()
    alice.get_by_role("link",name="Statistiken",exact=True).click()
    expect(alice.get_by_role("heading", level=1)).to_have_text("Unser Live-Abend")
    expect(alice.locator("#kpi-checks")).to_have_text("20 %", timeout=15000)
    expect(alice.locator("#kpi-checks-detail")).to_have_text("2 / 10 Checks")
    expect(alice.locator("#session-overview")).to_contain_text("2 Teilnehmer · 1 Spiel")
    expect(alice.locator("#kpi-sends")).to_have_text("2")
    expect(alice.locator("#live-port")).to_have_text("38281")
    expect(nav(alice, "Aktive Lobby")).to_have_attribute("aria-current", "page")
    assert "SECRET FUTURE LOCATION" not in alice.content()
    alice.screenshot(path=str(artifact_dir / "live-overview-desktop.png"), full_page=True)
    # All browser reads share one backend cache.
    dashboard_url = alice.url
    bob.goto(dashboard_url)
    expect(bob.locator("#kpi-checks")).to_have_text("20 %")
    bob.get_by_role('tab',name='DeathLink',exact=True).click()
    expect(bob.locator('#live-deathlinks')).to_be_visible()
    expect(bob.locator('#deathlink-total')).to_have_text('0')
    expect(bob.locator('#deathlink-history')).to_contain_text('Noch keine DeathLinks beobachtet')
    bob.get_by_role("button", name="Jetzt aktualisieren", exact=True).click()
    expect(bob.locator("#live-refresh")).to_have_text("Jetzt aktualisieren")
    calls = (live_server.root / "live-api-calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 3
    expect(alice.locator(".stat-player-row")).to_have_count(2)
    alice_row = alice.locator(".stat-player-row").filter(has=alice.get_by_role("button", name="Alice", exact=True))
    player_button = alice_row.get_by_role("button", name="Alice", exact=True)
    player_button.click()
    expect(alice_row.locator(".stat-player-detail")).to_be_visible()
    expect(alice_row.locator(".stat-player-percent")).to_have_text("20 %")
    player_button.click()
    expect(alice_row.locator(".stat-player-detail")).not_to_be_visible()
    alice.get_by_role("tab", name="Zusammenspiel", exact=True).click()
    cell = alice.get_by_role("button", name="Alice → Bob: 1 zugeordnete Empfangsmeldungen", exact=True)
    cell.click()
    expect(alice.locator("#live-item-list")).to_contain_text("Tracker-Empfang")
    alice.get_by_role("button", name="Details schließen", exact=True).click()
    expect(cell).to_be_focused()
    expect(alice.locator("#live-cross-share")).to_have_text("100 %")
    alice.get_by_role("tab", name="Übersicht", exact=True).click()
    expect(alice.locator("#history-chart svg")).to_be_visible()
    # Advance only the fake API clock; the collector still uses production TTLs.
    (live_server.root / "live-stage.json").write_text(json.dumps({"offset": 61, "advance": True}), encoding="utf-8")
    alice.get_by_role("button", name="Jetzt aktualisieren", exact=True).click()
    expect(alice.locator("#history-chart .chart-goal")).to_have_count(1, timeout=15000)
    expect(alice.locator("#kpi-checks")).to_have_text("30 %")
    expect(alice.locator("#kpi-goals")).to_have_text("1 / 2")
    bob.get_by_role("button", name="Jetzt aktualisieren", exact=True).click()
    expect(bob.locator("#kpi-checks")).to_have_text("30 %")
    expect(alice.locator("#history-chart .chart-line")).to_have_count(2)
    alice.locator("#history-chart").get_by_label("Zeitpunkt im Diagramm", exact=True).fill("1")
    expect(alice.locator("#history-chart .chart-tooltip")).to_contain_text("Alice · 40 % · 2 / 5 Checks")
    alice.screenshot(path=str(artifact_dir / "live-progress-desktop.png"), full_page=True)
    alice.get_by_role("button", name="Präsentationsmodus", exact=True).click()
    expect(alice.locator("body")).to_have_class(re.compile("live-presenting"))
    expect(alice.locator("#live-overview")).to_be_visible()
    alice.get_by_role("button", name="Präsentation beenden", exact=True).click()
    alice.set_viewport_size({"width": 390, "height": 844})
    expect(alice.get_by_role("tablist", name="Live-Statistiken")).to_be_visible()
    assert alice.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    alice.screenshot(path=str(artifact_dir / "live-overview-mobile.png"), full_page=True)
    alice.get_by_role("tab", name="Zusammenspiel", exact=True).click()
    assert alice.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    alice.screenshot(path=str(artifact_dir / "live-interactions-mobile.png"), full_page=True)
    # A temporary upstream outage keeps the last successful values and history.
    (live_server.root / "live-stage.json").write_text(json.dumps({"offset": 122, "advance": True, "fail": True}), encoding="utf-8")
    alice.get_by_role("button", name="Jetzt aktualisieren", exact=True).click()
    expect(alice.locator("#live-warning")).to_contain_text("letzte erfolgreiche Datenstand", timeout=15000)
    alice.get_by_role("tab", name="Übersicht", exact=True).click()
    expect(alice.locator("#kpi-checks")).to_have_text("30 %")
    assert "SECRET FUTURE LOCATION" not in alice.content()
    alice.screenshot(path=str(artifact_dir / "live-stale-mobile.png"), full_page=True)
    # A host changes rooms while another player keeps the old dashboard open.
    # Pending/error data for the new identity must never carry old-room KPIs.
    alice.get_by_text("Datenquellen, Grenzen & Raumlink verwalten", exact=True).click()
    alice.get_by_label("Archipelago-Raum für Live-Statistiken", exact=True).fill(
        "https://archipelago.gg/room/EBESExQVFhcYGRobHB0eHw")
    alice.get_by_role("button", name="Raumlink ändern", exact=True).click()
    alice.get_by_role("link",name="Statistiken",exact=True).click()
    expect(alice.locator("#kpi-checks")).to_have_text("—")
    bob.get_by_role("button", name="Jetzt aktualisieren", exact=True).click()
    expect(bob.locator("#live-room-code")).to_have_text("EBESExQVFhcYGRobHB0eHw")
    expect(bob.locator("#kpi-checks")).to_have_text("—")
    expect(bob.locator("#live-tracker-link")).not_to_be_visible()
    expect(bob.locator("#history-chart .chart-goal")).to_have_count(0)


def test_statistics_many_players_dense_observations_and_historical_export(actors, live_server, artifact_dir):
    page = actors.alice
    register(page, "Alice")
    create_lobby(page, "Orbit über drei Tage")
    now = int(time.time())
    first = now - 60 * 60 * 50
    ids = ("AAECAwQFBgcICQoLDA0ODw", "EBESExQVFhcYGRobHB0eHw")
    games = [("alttp", "A Link to the Past"), ("oot", "Ocarina of Time"), ("sm", "Super Metroid"), ("celeste64", "Celeste 64")]
    names = ["Alice", "Bernard", "Coralie", "Darian", "Emilia", "Florian", "Gabrielle", "Hugo"]
    slots = [dict(slot=name, game=games[index % 4][0], game_name=games[index % 4][1], player_id=1 if index == 0 else None)
             for index, name in enumerate(names)]

    def point(cycle):
        players = []
        for index, slot in enumerate(slots, 1):
            total = index * index * 17 + 10
            done = round(total * (0.32 + index / 25) * cycle / 450)
            players.append(dict(key=f'0:{index}', name=slot['slot'], team=0, slot=index, game=slot['game_name'],
                                checks=done, total=total, progress=round(100 * done / total, 1),
                                goal=cycle >= 211 if index == 1 else None if index == 8 else False,
                                received=None))
        done, available = (sum(player[field] for player in players) for field in ('checks', 'total'))
        return dict(players=players, checks=done, total=available, progress=round(100 * done / available, 1),
                    goals=int(cycle >= 211), known_goals=7, received=None)

    # All writes target the disposable database created by the browser fixture.
    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
        bid = conn.execute("""INSERT INTO seed_builds(session_id,status,snapshot,created_at)
            VALUES (1,'succeeded',?,CURRENT_TIMESTAMP)""", (json.dumps(dict(slots=slots)),)).lastrowid
        url = f"/sessions/1/builds/{bid}/live"
        lid = conn.execute("""INSERT INTO live_rooms(build_id,room_id,tracker_id,state,created_at,last_success,next_poll,room_json,latest_json)
            VALUES (?,?,?,'ready',?,?,?,?,?)""", (bid, *ids, first, now - 60, now + 3600,
            json.dumps(dict(players=[[slot['slot'], slot['game_name']] for slot in slots], last_port=38281)),
            json.dumps(point(450)))).lastrowid
        hid = conn.execute("""INSERT INTO hosted_rooms(build_id,room_url,host,port,entered_by,created_at)
            VALUES (?,?,'archipelago.gg',38281,1,CURRENT_TIMESTAMP)""",
            (bid, "https://archipelago.gg/room/" + ids[0])).lastrowid
        for cycle in range(451):
            stamp = first + cycle * 60 if cycle < 340 else now - (451 - cycle) * 60
            snapshot = conn.execute("INSERT INTO live_snapshots(live_id,observed_at,source_at,payload) VALUES (?,?,?,?)",
                                    (lid, stamp, stamp, json.dumps(point(cycle)))).lastrowid
            if cycle == 211:
                conn.execute("""INSERT INTO live_events(live_id,snapshot_id,observed_at,kind,player_key,message)
                    VALUES (?,?,?,'goal','0:1','Alice: Goal')""", (lid, snapshot, stamp))
                conn.execute("""INSERT INTO console_events(build_id,hosted_id,observed_at,kind,payload)
                    VALUES (?,?,?,'system',?)""", (bid, hid, stamp, json.dumps(dict(public_type='Goal', player_slot='Alice'))))
        send_rows = []
        for index, finder in enumerate(names):
            for other, recipient in enumerate(names):
                for location in range(3 + (index * 17 + other * 3) % 42):
                    payload = dict(type='item', sender=finder, recipient=recipient, location_id=other * 100 + location,
                                   item_id=1000 + location, flags=(0, 1, 2, 4, None)[location % 5])
                    send_rows.append((bid, hid, first + location * 61, json.dumps(payload)))
        conn.executemany("""INSERT INTO console_events(build_id,hosted_id,observed_at,kind,payload)
            VALUES (?,?,?,'items',?)""", send_rows)
        conn.executemany("""INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,observed_at)
            VALUES (?,?,?,?,?,?)""", [(bid, str(index), names[index % 2], names[index % 2],
            first + 20, first + index * 10) for index in range(440)])
        conn.executemany("""INSERT INTO deathlink_coverage(build_id,hosted_id,stream_id,started_at,heartbeat,ended_at)
            VALUES (?,?,?,?,?,?)""", [(bid, hid, 'one', first, first + 5000, first + 5000),
                                     (bid, hid, 'two', now - 100, now - 2, now - 2)])

    page.goto(url)
    expect(page.locator(".stat-player-row")).to_have_count(8)
    expect(page.locator(".stat-player-row").last).to_contain_text("Hugo")
    assert len(set(page.locator(".stat-player-row").evaluate_all(
        "rows => rows.map(row => getComputedStyle(row.querySelector('.stat-player-track span')).backgroundColor)"))) == 8
    expect(page.locator(".stat-player-row img").first).to_be_visible()
    expect(page.locator("#kpi-goals")).to_have_text("1 / 7")
    expect(page.locator("#kpi-goals-detail")).to_contain_text("1 Zielstatus unbekannt")
    expect(page.locator("#history-chart .chart-goal")).to_have_count(1)
    gap = page.locator("#history-chart .chart-gap")
    expect(gap).to_have_count(1)
    compressed = float(gap.get_attribute("width"))
    chart = page.locator("#history-chart .chart-line").first
    path = chart.get_attribute("d")
    page.locator("#live-time-scale").select_option("calendar")
    assert float(gap.get_attribute("width")) > compressed > 0
    assert path.count("M") == chart.get_attribute("d").count("M") >= 2
    page.locator("#live-time-scale").select_option("compact")
    assert chart.get_attribute("d") == path
    expect(page.locator("#history-chart .chart-legend button")).to_have_count(8)
    page.locator("#history-chart .chart-legend button").first.click()
    expect(page.locator("#history-chart .chart-line")).to_have_count(7)
    page.locator("#live-window").select_option("1h")
    expect(page.locator("#history-chart .chart-goal")).to_have_count(0)
    page.locator("#live-window").select_option("all")
    page.locator("#history-chart .chart-legend button").first.click()
    expect(page.locator("#history-chart .chart-goal")).to_have_count(1)

    page.get_by_role("tab", name="Zusammenspiel").click()
    expect(page.locator("#live-matrix tbody tr")).to_have_count(8)
    expect(page.locator("#live-item-bars .stat-bar-row")).to_have_count(8)
    for width in (1440, 390):
        page.set_viewport_size(dict(width=width, height=900))
        matrix = page.locator('#live-item-matrix').bounding_box()
        bars = page.locator('#live-item-classes').bounding_box()
        assert (matrix['y'] == bars['y']) == (width == 1440)
        if width == 1440:
            assert page.locator('#live-matrix').evaluate('n=>n.scrollWidth<=n.clientWidth+1')
    page.set_viewport_size(dict(width=1440, height=900))
    page.locator("#live-item-direction").select_option("received")
    expect(page.locator("#live-item-bars [data-class=unknown]").first).to_be_visible()
    cell = page.locator("#live-matrix tbody tr").first.get_by_role("button").nth(7)
    cell.click()
    expect(page.locator("#live-item-list li")).to_have_count(24)
    page.locator("#live-item-class").select_option("trap")
    expect(page.locator("#live-item-detail")).not_to_be_visible()
    expect(cell).to_have_text("5")
    page.locator("#live-item-class").select_option("all")

    page.get_by_role("tab", name="DeathLink", exact=True).click()
    expect(page.locator("#deathlink-total")).to_have_text("440")
    expect(page.locator("#deathlink-king")).to_have_text("Alice · Bernard")
    expect(page.locator("#deathlink-ranking li")).to_have_count(8)
    expect(page.locator("#deathlink-chart .chart-gap").first).to_be_attached()
    expect(page.locator(".deathlink-marker[data-group=true]").first).to_be_visible()
    page.get_by_role("button", name="Weitere Ereignisse laden").click()
    expect(page.locator("#deathlink-history li")).to_have_count(30)
    page.locator("#deathlink-window").select_option("1h")
    expect(page.locator("#deathlink-chart .chart-line")).to_have_count(8)
    page.locator("#deathlink-window").select_option("all")

    for language, labels in (("de", ("Übersicht", "Zusammenspiel", "DeathLink", "Rundenrekorde")),
                             ("en", ("Overview", "Teamwork", "DeathLink", "Round records"))):
        page.set_viewport_size(dict(width=1440, height=950))
        set_preference(page, "language", language)
        for theme, width in (("dark", 1440), ("light", 390)):
            page.set_viewport_size(dict(width=1440, height=950))
            set_preference(page, "theme", theme)
            page.set_viewport_size(dict(width=width, height=950))
            for index, label in enumerate(labels):
                page.get_by_role("tab", name=label, exact=True).click()
                expect(page.locator(".stat-player-row")).to_have_count(8)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(artifact_dir / f"statistics-{index}-{language}-{theme}-{width}.png"), full_page=True)

    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
        conn.execute("UPDATE seed_builds SET completed_at=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), bid))
    page.goto(url + "#live-records")
    expect(page.locator("#live-status-chip")).to_have_text("Historical statistics")
    expect(page.locator("[data-record=deathlinks]")).to_contain_text("220")
    with page.expect_download() as exported:
        page.locator("[data-recap-export]").click()
    png = exported.value.path().read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    (artifact_dir / "statistics-historical-recap.png").write_bytes(png)

    with closing(sqlite3.connect(live_server.root / 'hub.db')) as conn, conn:
        conn.execute("INSERT INTO live_snapshots(live_id,observed_at,source_at,segment,payload) VALUES (?,?,?,2,?)",
                     (lid, now - 30, now - 30, json.dumps(point(13))))
    page.goto(url + "#live-overview")
    page.reload()
    expect(page.locator("#history-chart .chart-gap")).to_have_count(2)
    expect(page.locator("#kpi-sends")).to_have_text("—")
    expect(page.locator("#kpi-deaths")).to_have_text("—")
    expect(page.locator("[data-record]")).to_have_count(0)


def test_eight_player_live_navigation_visits_and_checks(actors, live_server, artifact_dir):
    page = actors.alice
    register(page, "Alice")
    upload_world(page)
    create_lobby(page, "Acht Welten")
    names = ["Alice", "Bernard", "Coralie", "Darian", "Emilia", "Florian", "Gabrielle", "Hugo"]
    database = live_server.root / "hub.db"
    with closing(sqlite3.connect(database)) as conn, conn:
        for name in names[1:]:
            uid = conn.execute('INSERT INTO users(username,slot_name) VALUES (?,?)', (name, name)).lastrowid
            conn.execute('INSERT INTO lobby_members(session_id,user_id) VALUES (1,?)', (uid,))
        slots = [dict(slot=name, game='browser_test_world', game_name='Browser Test World', player_id=uid)
                 for name, uid in conn.execute('SELECT username,id FROM users WHERE id IN (SELECT user_id FROM lobby_members WHERE session_id=1) ORDER BY id')]
    page.reload()
    expect(page.locator('#round-participants li')).to_have_count(8)

    def capture(name):
        for width in (1440, 390):
            page.set_viewport_size(dict(width=width, height=920))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            page.evaluate("window.scrollTo(0,0)")
            if name == 'players':
                assert page.locator('.round-player-list').evaluate(
                    'n => n.scrollWidth <= n.clientWidth + 1 && n.scrollHeight <= n.clientHeight + 1')
            page.screenshot(path=str(artifact_dir / f'eight-{name}-{width}.png'), full_page=True)

    page.locator('#add-game').select_option('browser_test_world')
    capture('lobby')
    games = [('alttp', 'A Link to the Past'), ('oot', 'Ocarina of Time'), ('sm', 'Super Metroid')]
    for slot, (slug, game) in zip(slots[1:4], games):
        slot.update(game=slug, game_name=game)
    with closing(sqlite3.connect(database)) as conn, conn:
        bid = conn.execute("""INSERT INTO seed_builds(session_id,status,snapshot,created_at)
            VALUES (1,'succeeded',?,CURRENT_TIMESTAMP)""", (json.dumps(dict(slots=slots)),)).lastrowid
        conn.execute('UPDATE sessions SET locked=1 WHERE id=1')
        hid = conn.execute("""INSERT INTO hosted_rooms(build_id,host,port,entered_by,created_at)
            VALUES (?,'localhost',38281,1,CURRENT_TIMESTAMP)""", (bid,)).lastrowid
        # Keep the two historical days deterministic. A live connection attempt
        # to an unused port can add a system event dated today.
        conn.execute("""INSERT INTO console_recordings
            (build_id,hosted_id,actor_id,slot,uuid,automatic,enabled,state,updated_at)
            VALUES (?,?,?,'Alice','fixture',1,0,'disconnected',?)""", (bid, hid, slots[0]['player_id'], time.time()))
        conn.executemany("""INSERT INTO console_events(build_id,hosted_id,observed_at,kind,payload)
            VALUES (?,?,?,'chat',?)""", [(bid, hid, 1700000000 + i + 86400 * (i // 35),
            json.dumps(dict(text=f'Line {i}'))) for i in range(70)])
    page.goto('/')
    expect(page.locator('.round-covers .game-art')).to_have_count(4)
    expect(page.locator('.round-covers img')).to_have_count(3)
    expect(page.locator('.avatar-stack .avatar')).to_have_count(8)
    expect(page.locator('.avatar-stack .hub-present')).to_have_count(1)
    capture('directory')
    reads = []
    def analysis(route):
        reads.append(route.request.method)
        route.fulfill(json=dict(state='ready', slot='Alice', singles_complete=True,
                                reachable=[dict(id=11, name='Clock tower', region='Village')]))
    page.route('**/progression/analysis*', analysis)
    page.goto('/sessions/1#players')
    expect(page.locator('[data-round-player]')).to_have_count(8)
    group = page.locator('#round-group-progression')
    group.locator('summary').first.click()
    group.locator('[data-reveal-spoilers]').click()
    expect(group.locator('[data-group-refresh]')).to_be_visible()
    capture('players')
    page.locator('[data-round-view=play]').click()
    expect(page.locator('#live-reachable select')).to_have_value('area')
    expect(page.locator('#live-reachable summary')).to_contain_text('Village')
    page.locator('#live-reachable select').select_option('list')
    expect(page.locator('#live-reachable')).to_contain_text('Clock tower')
    page.locator('#live-reachable select').select_option('area')
    page.locator('#live-reachable summary').click()
    expect(page.locator('#live-reachable li')).to_have_text('Clock tower')
    log = page.locator('#console-log')
    expect(log.locator('.console-day')).to_have_count(2)
    expect(log.locator('.console-day + .console-chat')).to_have_count(2)
    expect(log.locator('.console-chat')).to_have_count(70)
    assert log.evaluate('n => n.scrollHeight - n.scrollTop - n.clientHeight < 3')
    capture('live')
    page.wait_for_timeout(900)
    assert reads == ['GET']
    log.evaluate('n => n.scrollTop=100')
    page.wait_for_timeout(100)
    page.locator('[data-round-view=players]').click()
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("""INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,cause,observed_at)
            VALUES (?,'unique','Hugo','Hugo',1,'Lost in fog',?)""", (bid, time.time()))
    page.locator('[data-round-view=play]').click()
    expect(page.locator('[data-visit-events]')).to_contain_text('Lost in fog')
    expect(log).to_contain_text('Lost in fog')
    assert log.evaluate('n => n.scrollTop') == 100
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("""INSERT INTO deathlink_events(build_id,event_key,source,slot,death_time,observed_at)
            VALUES (?,'late','Emilia','Emilia',2,?)""", (bid, time.time()))
    expect(log.locator('[data-pending-death]')).to_have_count(1, timeout=12000)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE deathlink_events SET cause='Late cause' WHERE event_key='late'")
    expect(log).to_contain_text('Late cause', timeout=12000)
    expect(log.locator('.console-deathlinks')).to_have_count(2)
    expect(log.locator('.console-day')).to_have_count(3)
    page.locator('[data-live-lock]').click()
    expect(page.locator('#live-reachable li')).to_have_count(0)
    page.reload()
    expect(page.locator('[data-visit-counts]')).to_contain_text('Keine neuen Ereignisse')
