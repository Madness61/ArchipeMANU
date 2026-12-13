"""Shared retrospective from existing, attributed observations. No new event store."""
from collections import Counter, defaultdict, OrderedDict
from copy import deepcopy
import hashlib
import time
from flask import current_app

from hub import config, db, live_store, rounds
from hub.services import deathlinks, round_exchange
from hub.services.console_journal import ITEM_RECORDING_GAP


def revision(build):
    """Cheap invalidation from existing observation cursors, scoped to this seed."""
    bid = build['id']
    values = [build['snapshot'], build['completed_at'], 0 if build['completed_at'] else int(time.time() // 60)]
    for table in ('console_events', 'deathlink_events'):
        rows = db.query(
            f'SELECT COUNT(*),MAX(id) FROM {table} WHERE build_id=?', (bid,))
        values.append([tuple(row) for row in rows])
    values.append([tuple(row) for row in db.query('SELECT id,host,port,room_url FROM hosted_rooms WHERE build_id=?', (bid,))])
    values.append([tuple(row) for row in db.query('''SELECT id,ended_at,
        heartbeat>=? FROM deathlink_coverage WHERE build_id=?''', (time.time() - deathlinks.STALE_SECONDS, bid))])
    values.append([tuple(row) for row in db.query('SELECT id,active,last_success,tracker_id,room_json FROM live_rooms WHERE build_id=?', (bid,))])
    values.append(tuple(db.query('''SELECT COUNT(*),MAX(s.id) FROM live_snapshots s
        JOIN live_rooms l ON l.id=s.live_id WHERE l.build_id=?''', (bid,), one=True)))
    values.append([tuple(row) for row in db.query('SELECT hosted_id,slot_name,observed_at FROM progression_live WHERE build_id=?', (bid,))])
    values.append([tuple(row) for row in db.query('''SELECT c.endpoint,c.fetched_at FROM live_api_cache c
        JOIN live_rooms l ON l.tracker_id=c.identifier WHERE l.build_id=?''', (bid,))])
    return hashlib.sha256(repr(values).encode()).hexdigest()


def presentation(build, death_data=None, version=None):
    cache = current_app.extensions.setdefault('round_recap_cache', OrderedDict())
    key = (str(config.DB_PATH), build['id'])
    version = version or revision(build)
    cached = cache.get(key)
    if cached and cached[0] == version:
        cache.move_to_end(key)
        return deepcopy(cached[1])
    result = _presentation(build, death_data)
    cache[key] = (version, deepcopy(result))
    cache.move_to_end(key)
    while len(cache) > 32:
        cache.popitem(last=False)
    return result


def observation_context(build):
    linked = live_store.current(build['id'])
    endpoints = db.query('SELECT id,room_url,host,port FROM hosted_rooms WHERE build_id=? ORDER BY id', (build['id'],))
    endpoint = endpoints[-1] if endpoints else None
    same_room = not linked or not endpoint or live_store.official_address(
        endpoint['room_url'], endpoint['host'], linked['room_id'])
    manual = live_store.manual_endpoint_for_link(linked, endpoint)
    tracker = None if manual else linked
    return tracker, same_room or manual, manual, endpoints


def mixed_runs(build, slots, use_console, manual, endpoints):
    contexts = {(row['id'], row['segment']) for row in db.query("""
        SELECT lr.id,lr.room_json,ls.segment FROM live_snapshots ls
        JOIN live_rooms lr ON lr.id=ls.live_id WHERE lr.build_id=? GROUP BY lr.id,ls.segment""", (build['id'],))
        if live_store.seed_matches(db.loads(row['room_json']), slots)} if not manual else set()
    endpoint_keys = {row['room_url'] if live_store.official_address(row['room_url'], row['host'])
                     else (row['host'], row['port'], row['room_url']) for row in endpoints}
    names = {slot['slot'] for slot in slots}
    observed_reset = any(row['slot'] in names for row in db.query("""
        SELECT json_extract(payload,'$.player_slot') AS slot FROM console_events WHERE build_id=? AND user_id IS NULL
        AND kind='system' AND json_extract(payload,'$.public_type')='ObservationReset'""", (build['id'],)))
    return observed_reset or len(contexts) > 1 or len(endpoint_keys) > 1 or not use_console


def companion(build, endpoint, *, fresh=False):
    """The statistics overview and recorded DeathLinks without journal or chart data."""
    cache = current_app.extensions.setdefault('companion_round_cache', OrderedDict())
    address = (endpoint['id'], endpoint['port']) if endpoint else None
    key = (str(config.DB_PATH), build['id'], address, build['completed_at'])
    now = time.monotonic()
    cached = cache.get(key)
    if not fresh and cached and now - cached[0] < 6:
        return cached[1], cached[2]
    slots = db.loads(build['snapshot'])['slots']
    tracker, use_console, manual, endpoints = observation_context(build)
    summary = live_store.round_summary(tracker, build, use_console=use_console)
    mixed = mixed_runs(build, slots, use_console, manual, endpoints)
    deaths = deathlinks.presentation(build, compact=True) if not mixed else deathlinks.unavailable('mixed_runs')
    overview = dict(progress=summary['progress'], goals=summary['goals'], known_goals=summary['known_goals'],
                    stale=summary['stale'], updated_at=summary['updated_at'], mixed=mixed,
                    completed=bool(build['completed_at']), goals_reached=summary['goals_reached'], deathlinks=deaths['total'],
                    incomplete=deaths.get('incomplete', False), unassigned=deaths.get('unassigned', 0))
    counts = {row['slot']: row['count'] for row in deaths['ranking']}
    overview['players'] = [dict(name=p['name'], game=p['game'], progress=p['progress'], checks=p['checks'],
                               total=p['total'], goal=p['goal'], stale=p['stale'],
                               deaths=counts.get(p['name'], 0) if deaths['total'] is not None else None)
                           for p in summary['players']]
    version = hashlib.sha256(db.dumps(overview).encode()).hexdigest()
    cache[key] = (now, version, overview)
    if len(cache) > 32:
        cache.popitem(last=False)
    return version, overview


def _presentation(build, death_data=None):
    metadata = db.loads(build['snapshot'])
    slots = metadata.get('slots', [])
    names = {slot['slot'] for slot in slots}
    colors = rounds.player_colors(slots)
    tracker, use_console, manual, endpoints = observation_context(build)
    summary = live_store.round_summary(tracker, build, use_console=use_console)
    if metadata.get('race'):
        return dict(players=summary['players'], summary=summary, records=[], sends=None, deaths=None,
                    highlights=[], race=True, history_notice=False, exchange=None, deliveries={}, hints={}, colors=colors)

    history_notice = mixed_runs(build, slots, use_console, manual, endpoints)
    if history_notice:
        return dict(players=summary['players'], summary=summary, records=[], sends=None, deaths=None,
                    highlights=[], race=False, history_notice=True, exchange=None, deliveries={}, hints={}, colors=colors)

    events = [(row, db.loads(row['payload'])) for row in db.query("""
        SELECT kind,payload,observed_at FROM console_events WHERE build_id=? AND user_id IS NULL
        AND (kind='items' OR json_extract(payload,'$.public_type') IN ('Goal','Hint')
             OR (kind='system' AND json_extract(payload,'$.text')=?))
        ORDER BY observed_at,id""", (build['id'], ITEM_RECORDING_GAP))]
    exchange, deliveries = round_exchange.observe(build, tracker, slots, events)
    goals, hints, highlights = {}, defaultdict(set), []
    games = {slot['slot']: slot['game_name'] for slot in slots}
    activity_times = []
    recording_gap = False
    for row, payload in events:
        if (row['kind'] == 'items' and payload.get('source') == 'live'
                and payload.get('type') == 'item' and payload.get('sender') in games
                and payload.get('sender_game') == games[payload['sender']]):
            activity_times.append(row['observed_at'])
        if payload.get('origin') == 'hub' and payload.get('text') == ITEM_RECORDING_GAP:
            recording_gap = True
        if payload.get('public_type') == 'Goal' and payload.get('player_slot') in names:
            name = payload['player_slot']
            if payload.get('origin') == 'server':
                activity_times.append(row['observed_at'])
            if name not in goals and not payload.get('synchronized'):
                goals[name] = row['observed_at']
                highlights.append(dict(kind='goal', player=name, at=live_store.iso(row['observed_at'])))
        if payload.get('public_type') == 'Hint' and payload.get('hint_key'):
            recipient = next((part.get('player_slot') for part in payload.get('parts', [])
                              if part.get('player_slot')), None)
            if recipient in names:
                hints[recipient].add(payload['hint_key'])
    helpers, progression, traps, magnets, trap_magnets, duos = (Counter() for _ in range(6))
    for (sender, recipient), rows in deliveries.items():
        counts = Counter(row['kind'] for row in rows)
        magnets[recipient] += len(rows)
        trap_magnets[recipient] += counts['trap']
        if sender != recipient:
            helpers[sender] += len(rows)
            progression[sender] += counts['progression']
            traps[sender] += counts['trap']
            if (recipient, sender) in deliveries:
                duos[tuple(sorted((sender, recipient)))] += len(rows)
    deaths = death_data if death_data is not None else deathlinks.presentation(build, summary_only=True)
    death_counts = Counter({row['slot']: row['count'] for row in deaths['ranking'] if row['slot'] in names})

    def record(key, title, counts, explanation):
        best = max(counts.values(), default=0)
        winners = sorted(name for name, count in counts.items() if best > 0 and count == best)
        return dict(key=key, title=title, value=best if winners else None,
                    winners=[list(name) if isinstance(name, tuple) else [name] for name in winners],
                    explanation=explanation)

    records = [
        record('deathlinks', 'DeathLink-König', death_counts, 'Eindeutig zugeordnete, aufgezeichnete DeathLink-Auslöser.'),
        record('helper', 'Größter Helfer', helpers, 'Beobachtete Item-Sendungen an andere Slots.'),
        record('progression', 'Progression-Lieferant', progression, 'Beobachtete Progression-Sendungen an andere Slots.'),
        record('traps', 'Trap-Lieferant', traps, 'Beobachtete Trap-Sendungen an andere Slots.'),
        record('trap_magnet', 'Trap-Magnet', trap_magnets, 'Beobachtete Trap-Sendungen an diesen Slot.'),
        record('magnet', 'Item-Magnet', magnets, 'Beobachtete Item-Sendungen an diesen Slot.'),
        record('duo', 'Bestes Duo', duos, 'Beobachtete Sendungen zwischen Slots, die sich gegenseitig Items geschickt haben.'),
        record('hints', 'Meiste erhaltene Hinweise', Counter({name: len(values) for name, values in hints.items()}),
               'Eindeutige, öffentlich aufgezeichnete Hinweise für diesen Slot.'),
    ]
    first = min(goals.values(), default=None)
    records.append(dict(key='first_goal', title='Erstes aufgezeichnetes Spielziel', value=first, at=live_store.iso(first) if first else None,
                        winners=[[name] for name in sorted(goals) if goals[name] == first],
                        explanation='Zuerst vom Hub aufgezeichnetes Serverziel; der tatsächliche Zieleinlauf kann früher gewesen sein.'))
    return dict(players=summary['players'], summary=summary, records=records,
                sends=exchange['foreign'] if exchange else None,
                deaths=deaths['total'], highlights=highlights, race=False, history_notice=False,
                exchange=exchange, deliveries=deliveries, colors=colors,
                hints={name: len(keys) for name, keys in hints.items()}, goal_observations=goals,
                death_counts=death_counts, recording_gap=recording_gap,
                activity_window=(activity_times[0], activity_times[-1]) if len(activity_times) > 1 else None)


def accessible_builds(user, *, completed=False, seed_ids=(), choices=False):
    """Use the same participant/host boundaries as live statistics."""
    uid = user['id']
    columns = 'b.id,b.session_id,b.seed_name,b.created_at,b.completed_at,s.name AS session_name'
    if choices and completed:
        columns += ',b.status,b.snapshot'
    elif not choices:
        columns += """,b.status,b.snapshot,b.stats_json,
        EXISTS(SELECT 1 FROM hosted_rooms h WHERE h.build_id=b.id) AS hosted,
        EXISTS(SELECT 1 FROM console_events e WHERE e.build_id=b.id AND e.user_id IS NULL
                AND e.kind='items' AND json_extract(e.payload,'$.type')='item') AS observed_play"""
    filters, args = [], [user['is_admin'], uid, uid, uid]
    if seed_ids:
        placeholders = ','.join('?' for _ in seed_ids)
        filters.append(f'b.id IN ({placeholders})')
        args.extend(seed_ids)
    extra = ''.join(f' AND {condition}' for condition in filters)
    rows = db.query(f"""SELECT {columns} FROM seed_builds b
        JOIN sessions s ON s.id=b.session_id WHERE b.status='succeeded'
        AND (? OR s.created_by=? OR EXISTS(
            SELECT 1 FROM lobby_members lm WHERE lm.session_id=s.id AND lm.user_id=?)
            OR EXISTS(SELECT 1 FROM entries e WHERE e.session_id=s.id AND e.user_id=?))
        {extra} ORDER BY b.created_at DESC,b.id DESC""", args)
    if completed:
        return [row for row in rows if row['completed_at'] or live_store.goals_reached(row)]
    return rows


def personal_slots(metadata, recap, uid=None):
    players = {player['name']: player for player in recap['players']}
    found_at = {}
    for (sender, _), deliveries in recap['deliveries'].items():
        if deliveries:
            found_at[sender] = max(found_at.get(sender, 0), max(row['at'] for row in deliveries))
    result = []
    for index, slot in enumerate(metadata.get('slots', [])):
        if uid is not None and slot.get('player_id') != uid:
            continue
        name = slot['slot']
        player = players[name]
        activity = bool(player['checks'] or player['goal'] or found_at.get(name)
                        or recap.get('death_counts', {}).get(name))
        # A tracker measurement or synchronized find can establish activity without dating the play itself.
        dates = [player['observed_at']] if activity and player['observed_at'] else []
        for at in (found_at.get(name), recap.get('goal_observations', {}).get(name)):
            if at:
                dates.append(live_store.iso(at))
        result.append(dict(player, player_id=slot.get('player_id'), slug=slot.get('game') or player['game'],
                           version=slot.get('game_version'), index=index,
                           activity=activity, last_observed=max(dates, default=None),
                           yaml=not recap['race'] and name + '.yaml' in metadata.get('yamls', {})))
    return result


def _archive_slots(build, metadata, uid):
    if not build['completed_at']:
        recap = presentation(build)
        return personal_slots(metadata, recap, uid), recap['records']
    # Keep one small projection per archived seed so traversing the archive can never evict its
    # own cache entries. Delivery details and chart data stay in their bounded dashboard cache.
    cache = current_app.extensions.setdefault('round_archive_cache', {})
    key = (str(config.DB_PATH), build['id'])
    version = revision(build)
    entry = cache.get(key)
    if not entry or entry[0] != version:
        recap = presentation(build, version=version)
        entry = (version, personal_slots(metadata, recap), recap['records'])
        cache[key] = entry
    return [dict(player) for player in entry[1] if player['player_id'] == uid], deepcopy(entry[2])


def personal_history(user, state='', game='', page=1):
    history, awards, provisional = [], {}, {}
    library = {}
    for build in accessible_builds(user):
        metadata = db.loads(build['snapshot'])
        if not any(slot.get('player_id') == user['id'] for slot in metadata.get('slots', [])):
            continue
        players, records = _archive_slots(build, metadata, user['id'])
        own = {player['name'] for player in players}
        wins = [record for record in records
                if any(own.intersection(winners) for winners in record['winners'])]
        for record in wins:
            target = awards if build['completed_at'] else provisional
            award = target.setdefault(record['key'], dict(title=record['title'], count=0))
            award['count'] += 1
        confirmation = db.query('SELECT finished_at FROM seed_completions WHERE build_id=? AND user_id=?',
                                (build['id'], user['id']), one=True)
        played_games = set()
        for player in players:
            info = library.setdefault(player['slug'], dict(slug=player['slug'], name=player['game'],
                                      seeds=0, goals=0, latest=None, versions=set()))
            if not player['activity']:
                continue
            played_games.add(player['slug'])
            info['goals'] += player['goal'] is True
            if player['version'] and player['version'] != '?':
                info['versions'].add(player['version'])
            if player['last_observed'] and (not info['latest'] or player['last_observed'] > info['latest']):
                info['latest'] = player['last_observed']
        for slug in played_games:
            library[slug]['seeds'] += 1
        archived = bool(build['completed_at'])
        completed = live_store.goals_reached(build)
        activity = bool(played_games)
        history.append(dict(id=build['id'], session_id=build['session_id'], name=build['session_name'],
                            seed=build['seed_name'], created_at=build['created_at'], completed=completed, archived=archived,
                            state='archived' if archived else 'running' if build['hosted'] or activity else 'generated',
                            activity=activity, players=players,
                            games=sorted({p['game'] for p in players}), records=wins,
                            finished=bool(confirmation), goals=sum(p['goal'] is True for p in players),
                            unknown_goals=sum(p['goal'] is None for p in players), slots=len(players)))
    games = sorted(library.values(), key=lambda row: row['name'].casefold())
    matching = [row for row in history if (not state or state == row['state'] or state == 'completed' and row['completed'])
                and (not game or any(p['slug'] == game for p in row['players']))]
    pages = max(1, (len(matching) + 19) // 20)
    page = max(1, min(page, pages))
    start = (page - 1) * 20
    lobbies = db.query("""SELECT s.id,s.name,s.created_at,
        (SELECT b.status FROM seed_builds b WHERE b.session_id=s.id ORDER BY b.id DESC LIMIT 1) AS generation
        FROM sessions s WHERE (s.created_by=? OR EXISTS(
            SELECT 1 FROM lobby_members m WHERE m.session_id=s.id AND m.user_id=?) OR EXISTS(
            SELECT 1 FROM entries e WHERE e.session_id=s.id AND e.user_id=?))
        AND NOT EXISTS(SELECT 1 FROM seed_builds b WHERE b.session_id=s.id AND b.status='succeeded')
        ORDER BY s.created_at DESC,s.id DESC LIMIT 20""", (user['id'],) * 3)
    return dict(rounds=matching[start:start+20], total=len(history), matching=len(matching),
                page=page, pages=pages, state=state, game=game, games=games, lobbies=lobbies,
                played=sum(row['activity'] for row in history),
                played_games=sum(row['seeds'] > 0 for row in games),
                goals=sum(row['goals'] for row in history),
                awards=sorted(awards.values(), key=lambda row: (-row['count'], row['title'])),
                provisional_awards=sorted(provisional.values(), key=lambda row: (-row['count'], row['title'])))


def group_experience(user):
    counts = {}
    for build in accessible_builds(user):
        metadata = db.loads(build['snapshot'])
        slots = metadata.get('slots', [])
        completed = live_store.goals_reached(build)
        played = bool(build['completed_at'] or build['observed_play'] or completed)
        if not played:
            for room in db.query('SELECT id,room_json FROM live_rooms WHERE build_id=?', (build['id'],)):
                if live_store.seed_matches(db.loads(room['room_json']), slots) and db.query(
                        "SELECT 1 FROM live_snapshots WHERE live_id=? AND json_extract(payload,'$.checks')>0 LIMIT 1", (room['id'],), one=True):
                    played = True
                    break
        for game in {slot['game'] for slot in slots if slot.get('game')}:
            item = counts.setdefault(game, dict(rounds=0, completed=0, played=0, personal_last=0))
            item['rounds'] += 1
            item['completed'] += completed
            item['played'] += played
        own = {slot['game'] for slot in slots if slot.get('player_id') == user['id'] and slot.get('game')}
        if any(counts[game]['personal_last'] < build['id'] for game in own):
            players, _ = _archive_slots(build, metadata, user['id'])
            for player in players:
                if player['activity'] and player['slug'] in counts:
                    item = counts[player['slug']]
                    item['personal_last'] = max(item['personal_last'], build['id'])
    return counts
