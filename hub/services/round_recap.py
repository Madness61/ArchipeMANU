"""Shared retrospective from existing, attributed observations. No new event store."""
from collections import Counter, defaultdict, OrderedDict
from copy import deepcopy
import hashlib
import time
from flask import current_app

from hub import config, db, live_store
from hub.services import deathlinks, item_finder


def revision(build):
    """Cheap invalidation from existing observation cursors, scoped to this seed."""
    bid = build['id']
    values = [build['snapshot'], build['stats_json'], build['completed_at'], 0 if build['completed_at'] else int(time.time() // 60)]
    for table in ('console_events', 'deathlink_events', 'hosted_rooms', 'console_slot_colors'):
        rows = db.query(f'SELECT * FROM {table} WHERE build_id=?', (bid,)) if table == 'console_slot_colors' else db.query(
            f'SELECT COUNT(*),MAX(id) FROM {table} WHERE build_id=?', (bid,))
        values.append([tuple(row) for row in rows])
    values.append([tuple(row) for row in db.query('SELECT id,active,last_success,tracker_id FROM live_rooms WHERE build_id=?', (bid,))])
    values.append(tuple(db.query('''SELECT COUNT(*),MAX(s.id) FROM live_snapshots s
        JOIN live_rooms l ON l.id=s.live_id WHERE l.build_id=?''', (bid,), one=True)))
    values.append([tuple(row) for row in db.query('SELECT hosted_id,slot_name,observed_at FROM progression_live WHERE build_id=?', (bid,))])
    values.append([tuple(row) for row in db.query('''SELECT c.endpoint,c.fetched_at FROM live_api_cache c
        JOIN live_rooms l ON l.tracker_id=c.identifier WHERE l.build_id=?''', (bid,))])
    path = config.SESSIONS / '_seeds' / str(bid) / 'output' / 'item_placements.json'
    values.append((path.stat().st_mtime_ns, path.stat().st_size) if path.is_file() else None)
    return hashlib.sha256(repr(values).encode()).hexdigest()


def presentation(build, death_data=None):
    if not build['completed_at']:
        return _presentation(build, death_data)
    cache = current_app.extensions.setdefault('round_recap_cache', OrderedDict())
    key = (str(config.DB_PATH), build['id'])
    version = revision(build)
    cached = cache.get(key)
    if cached and cached[0] == version:
        cache.move_to_end(key)
        return deepcopy(cached[1])
    result = _presentation(build, death_data)
    cache[key] = (version, deepcopy(result))
    cache.move_to_end(key)
    while len(cache) > 256:
        cache.popitem(last=False)
    return result


def _presentation(build, death_data=None):
    metadata = db.loads(build['snapshot'])
    slots = metadata.get('slots', [])
    names = {slot['slot'] for slot in slots}
    summary = live_store.round_summary(live_store.current(build['id']), build)
    if metadata.get('race'):
        return dict(players=summary['players'], summary=summary, records=[], sends=None, deaths=None,
                    highlights=[], race=True)
    distribution, placements = item_finder.placements(build)
    category = {}
    if placements is not None:
        players = {p['id']: p['name'] for p in distribution['players']}
        category = {(players[p['finder']], players[p['recipient']], p['location_id'], p['item_id']): p['category']
                    for p in placements}
    def item_category(key, flags):
        if key in category:
            return category[key]
        if type(flags) is int:
            return 'progression' if flags & 1 else 'useful' if flags & 2 else 'trap' if flags & 4 else 'filler'
        return None

    deliveries, goals, hints, highlights = {}, {}, defaultdict(set), []
    observed_reset = False
    events = db.query("""SELECT * FROM console_events WHERE build_id=? AND user_id IS NULL
                        ORDER BY observed_at,id""", (build['id'],))
    for row in events:
        payload = db.loads(row['payload'])
        if payload.get('public_type') == 'ObservationReset' and payload.get('player_slot') in names:
            observed_reset = True
        if payload.get('type') == 'item':
            key = (payload.get('sender'), payload.get('recipient'), payload.get('location_id'), payload.get('item_id'))
            if (key[0] not in names or key[1] not in names or type(key[2]) is not int or key[2] < 0
                    or type(key[3]) is not int):
                continue
            flags = payload.get('flags')
            kind = item_category(key, flags)
            deliveries[key] = kind or deliveries.get(key)
        if payload.get('public_type') == 'Goal' and payload.get('player_slot') in names:
            name = payload['player_slot']
            if name not in goals:
                goals[name] = row['observed_at']
                highlights.append(dict(kind='goal', player=name, at=live_store.iso(row['observed_at'])))
        if payload.get('public_type') == 'Hint' and payload.get('hint_key'):
            recipient = next((part.get('player_slot') for part in payload.get('parts', [])
                              if part.get('player_slot') in names), None)
            if recipient:
                hints[recipient].add(payload['hint_key'])
    # Complete server inventories can confirm deliveries missed by the journal.
    if distribution:
        players = {p['id']: p['name'] for p in distribution['players']}
        observed = item_finder.observations(build, distribution['players'], placements)
        for recipient, (state, _, _) in observed.items():
            if recipient not in players:
                continue
            for item in state.get('received', []):
                sender = players.get(item.get('player'))
                if sender not in names or players[recipient] not in names or item.get('location', -1) < 0:
                    continue
                key = sender, players[recipient], item['location'], item['item']
                flags = item.get('flags')
                kind = item_category(key, flags)
                deliveries[key] = kind or deliveries.get(key)
    helpers, progression, traps, magnets, trap_magnets, duos = (Counter() for _ in range(6))
    for (sender, recipient, _, _), kind in deliveries.items():
        magnets[recipient] += 1
        if kind == 'trap':
            trap_magnets[recipient] += 1
        if sender != recipient:
            helpers[sender] += 1
            duos[tuple(sorted((sender, recipient)))] += 1
            if kind == 'progression':
                progression[sender] += 1
            if kind == 'trap':
                traps[sender] += 1
    deaths = death_data if death_data is not None else deathlinks.presentation(build)
    death_counts = Counter({row['slot']: row['count'] for row in deaths['ranking'] if row['slot'] in names})
    gains = Counter()
    previous = {}
    for row in db.query("""SELECT ls.*,lr.room_json FROM live_snapshots ls JOIN live_rooms lr ON lr.id=ls.live_id
                           WHERE lr.build_id=? ORDER BY ls.live_id,ls.observed_at,ls.id""", (build['id'],)):
        if not live_store.seed_matches(db.loads(row['room_json']), slots):
            continue
        point = db.loads(row['payload'])
        context = row['live_id'], row['segment']
        old = previous.get(context, {})
        current = {}
        for player in point.get('players', []):
            name, count = player.get('name'), player.get('checks')
            if name not in names or type(count) is not int:
                continue
            current[name] = count
            if name in old and count >= old[name]:
                gains[name] = max(gains[name], count - old[name])
        previous[context] = current

    # A counter reset or a different room can be a new playthrough of the same
    # seed. Preserve journals, but don't award combined records across runs.
    endpoints = {row['room_url'] if live_store.official_address(row['room_url'], row['host']) else (row['host'], row['port'], row['room_url'])
                 for row in db.query('SELECT room_url,host,port FROM hosted_rooms WHERE build_id=?', (build['id'],))}
    history_notice = observed_reset or len(previous) > 1 or len(endpoints) > 1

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
        record('duo', 'Bestes Duo', duos, 'Beobachtete Sendungen zwischen diesen beiden Slots, in beide Richtungen.'),
        record('hints', 'Meiste erhaltene Hinweise', Counter({name: len(values) for name, values in hints.items()}),
               'Eindeutige, öffentlich aufgezeichnete Hinweise für diesen Slot.'),
        record('check_gain', 'Größter beobachteter Check-Zuwachs', gains,
               'Größter Zuwachs zwischen zwei gespeicherten Tracker-Ständen desselben Verlaufabschnitts. Unterschiedlich lange Messintervalle erlauben keinen Geschwindigkeitsvergleich.'),
    ]
    first = min(goals.values(), default=None)
    records.append(dict(key='first_goal', title='Erster Zieleinlauf', value=first, at=live_store.iso(first) if first else None,
                        winners=[[name] for name in sorted(goals) if goals[name] == first],
                        explanation='Zuerst vom Hub aufgezeichnetes Serverziel; der tatsächliche Zieleinlauf kann früher gewesen sein.'))
    return dict(players=summary['players'], summary=summary, records=[] if history_notice else records,
                sends=None if history_notice else len(deliveries), deaths=None if history_notice else deaths['total'],
                highlights=[] if history_notice else highlights[-8:], race=False, history_notice=history_notice)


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
