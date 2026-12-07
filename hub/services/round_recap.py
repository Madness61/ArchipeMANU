"""Shared retrospective from existing, attributed observations. No new event store."""
from collections import Counter, defaultdict, OrderedDict
from copy import deepcopy
import hashlib
import time
from flask import current_app

from hub import config, db, live_store, rounds
from hub.services import deathlinks, round_exchange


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


def companion(build, endpoint):
    """The statistics overview and recorded DeathLinks without journal or chart data."""
    cache = current_app.extensions.setdefault('companion_round_cache', OrderedDict())
    address = (endpoint['id'], endpoint['port']) if endpoint else None
    key = (str(config.DB_PATH), build['id'], address, build['completed_at'])
    now = time.monotonic()
    cached = cache.get(key)
    if cached and now - cached[0] < 6:
        return cached[1], cached[2]
    slots = db.loads(build['snapshot'])['slots']
    tracker, use_console, manual, endpoints = observation_context(build)
    summary = live_store.round_summary(tracker, build, use_console=use_console)
    mixed = mixed_runs(build, slots, use_console, manual, endpoints)
    deaths = deathlinks.presentation(build, compact=True) if not mixed else deathlinks.unavailable('mixed_runs')
    overview = dict(progress=summary['progress'], goals=summary['goals'], known_goals=summary['known_goals'],
                    stale=summary['stale'], updated_at=summary['updated_at'], mixed=mixed,
                    completed=bool(build['completed_at']), deathlinks=deaths['total'],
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
        AND (kind='items' OR json_extract(payload,'$.public_type') IN ('Goal','Hint'))
        ORDER BY observed_at,id""", (build['id'],))]
    exchange, deliveries = round_exchange.observe(build, tracker, slots, events)
    goals, hints, highlights = {}, defaultdict(set), []
    for row, payload in events:
        if payload.get('public_type') == 'Goal' and payload.get('player_slot') in names:
            name = payload['player_slot']
            if name not in goals:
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
                hints={name: len(keys) for name, keys in hints.items()})


def accessible_builds(user):
    """Use the same participant/host boundaries as live statistics."""
    uid = user['id']
    return db.query("""SELECT b.id,b.session_id,b.status,b.snapshot,b.created_at,b.completed_at,b.stats_json,
        s.name AS session_name,
        EXISTS(SELECT 1 FROM console_events e WHERE e.build_id=b.id AND e.user_id IS NULL
                AND e.kind='items' AND json_extract(e.payload,'$.type')='item') AS observed_play
        FROM seed_builds b
        JOIN sessions s ON s.id=b.session_id WHERE b.status='succeeded'
        AND (? OR s.created_by=? OR EXISTS(
            SELECT 1 FROM lobby_members lm WHERE lm.session_id=s.id AND lm.user_id=?)
            OR EXISTS(SELECT 1 FROM entries e WHERE e.session_id=s.id AND e.user_id=?))
        ORDER BY b.id DESC""", (user['is_admin'], uid, uid, uid))


def personal_history(user):
    history, awards, provisional = [], {}, {}
    for build in accessible_builds(user):
        slots = [slot for slot in db.loads(build['snapshot']).get('slots', [])
                 if slot.get('player_id') == user['id']]
        if not slots:
            continue
        own = {slot['slot'] for slot in slots}
        recap = presentation(build)
        wins = [record for record in recap['records']
                if any(own.intersection(winners) for winners in record['winners'])]
        for record in wins:
            target = awards if build['completed_at'] else provisional
            award = target.setdefault(record['key'], dict(title=record['title'], count=0))
            award['count'] += 1
        players = [p for p in recap['players'] if p['name'] in own]
        confirmation = db.query('SELECT finished_at FROM seed_completions WHERE build_id=? AND user_id=?',
                                (build['id'], user['id']), one=True)
        history.append(dict(id=build['id'], session_id=build['session_id'], name=build['session_name'],
                            created_at=build['created_at'], completed=bool(build['completed_at']),
                            games=sorted({slot['game_name'] for slot in slots}), records=wins,
                            finished=bool(confirmation), goals=sum(p['goal'] is True for p in players),
                            unknown_goals=sum(p['goal'] is None for p in players), slots=len(slots)))
    return dict(rounds=history[:20], total=len(history),
                awards=sorted(awards.values(), key=lambda row: (-row['count'], row['title'])),
                provisional_awards=sorted(provisional.values(), key=lambda row: (-row['count'], row['title'])))


def group_experience(user):
    counts = {}
    for build in accessible_builds(user):
        slots = db.loads(build['snapshot']).get('slots', [])
        played = bool(build['completed_at'] or build['observed_play'])
        if not played:
            for room in db.query('SELECT id,room_json FROM live_rooms WHERE build_id=?', (build['id'],)):
                if live_store.seed_matches(db.loads(room['room_json']), slots) and db.query(
                        "SELECT 1 FROM live_snapshots WHERE live_id=? AND json_extract(payload,'$.checks')>0 LIMIT 1", (room['id'],), one=True):
                    played = True
                    break
        for game in {slot['game'] for slot in slots if slot.get('game')}:
            item = counts.setdefault(game, dict(rounds=0, completed=0, played=0, personal_last=0))
            item['rounds'] += 1
            item['completed'] += bool(build['completed_at'])
            item['played'] += played
            if played and any(slot.get('player_id') == user['id'] and slot.get('game') == game for slot in slots):
                item['personal_last'] = max(item['personal_last'], build['id'])
    return counts
