"""Private cursors and notifications derived from the existing round journals."""
import time

from flask import abort, current_app
from itsdangerous import BadSignature, URLSafeTimedSerializer

from hub import db, i18n
from hub.services import item_finder, round_cooperation, round_recap
from hub.services.console_journal import ITEM_RECORDING_GAP as GAP, catalog, named


CATEGORIES = ('progression', 'other', 'checks', 'requests', 'goals', 'deathlinks', 'connection')
CHANNELS = ('site', 'browser', 'sound')


def migrate():
    with db.transaction() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS round_visits(
            build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            seen_at REAL NOT NULL, cursor TEXT NOT NULL, progress TEXT NOT NULL,
            PRIMARY KEY(build_id,user_id))''')


def preferences(user):
    saved = db.loads(user['overrides']).get('_notification_channels')
    if not isinstance(saved, dict):
        return None
    return {kind: {channel: isinstance(saved.get(kind), dict) and saved[kind].get(channel) is True
                   for channel in CHANNELS} for kind in CATEGORIES}


HINT_MODES = ('none', 'own', 'all')


def hint_preference(user):
    value = db.loads(user['overrides']).get('_console_hints')
    return value if value in HINT_MODES else 'none'


def save_hint_preference(uid, mode):
    if mode not in HINT_MODES:
        abort(400)
    with db.transaction() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT overrides FROM users WHERE id=?', (uid,)).fetchone()
        overrides = db.loads(row['overrides'])
        overrides['_console_hints'] = mode
        conn.execute('UPDATE users SET overrides=? WHERE id=?', (db.dumps(overrides), uid))
    return mode


def save_preferences(uid, form):
    chosen = {kind: {channel: form.get(f'{kind}.{channel}') == '1' for channel in CHANNELS} for kind in CATEGORIES}
    with db.transaction() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT overrides FROM users WHERE id=?', (uid,)).fetchone()
        overrides = db.loads(row['overrides'])
        if form.get('legacy') == '1' and isinstance(overrides.get('_notification_channels'), dict):
            return overrides['_notification_channels']
        overrides['_notification_channels'] = chosen
        conn.execute('UPDATE users SET overrides=? WHERE id=?', (db.dumps(overrides), uid))
    return chosen


def heads(build_id, uid):
    row = db.query('''SELECT COALESCE((SELECT MAX(id) FROM console_events WHERE build_id=? AND user_id IS NULL),0) AS events,
                    COALESCE((SELECT MAX(id) FROM deathlink_events WHERE build_id=?),0) AS deaths,
                    COALESCE((SELECT MAX(finished_at) FROM progression_jobs WHERE build_id=? AND user_id=? AND state='ready'),0) AS analysis''',
                   (build_id, build_id, build_id, uid), one=True)
    return dict(row)


def journal(build, own, uid, lower, upper, categories, limit=200):
    bid = build['id']
    own_names = {slot['slot'] for slot in own}
    rows = db.query('''SELECT id,kind,payload,observed_at FROM console_events WHERE build_id=? AND user_id IS NULL
        AND id>? AND id<=? AND kind IN ('items','system') ORDER BY id LIMIT ?''',
        (bid, lower['events'], upper['events'], limit + 1))
    packages = catalog(db.get(), bid) if rows else {}
    requests = db.query('''SELECT * FROM round_tasks WHERE build_id=? AND kind='item' AND status!='done'
        AND (created_by=? OR assigned_to=?) ORDER BY id DESC LIMIT 200''', (bid, uid, uid)) if 'requests' in categories else ()
    distribution, _ = item_finder.placements(build) if requests else (None, None)
    finder_slots = {player['id']: player['name'] for player in distribution['players']} if distribution else {}
    events = []
    synchronized = synchronized_goals = 0
    found = False
    goals = set()

    def add(kind, seq, text, slot=None):
        if kind in categories:
            events.append(dict(kind=kind, seq=seq, text=text, slot=slot))

    for row in rows[:limit]:
        payload = db.loads(row['payload'])
        if row['kind'] == 'items' and payload.get('type') == 'item':
            slot = payload['recipient']
            if payload.get('source') == 'received_items':
                synchronized += int(slot in own_names)
                continue
            if payload.get('source') != 'live':
                continue
            category = 'progression' if (payload.get('flags') or 0) & 1 else 'other'
            if slot in own_names and category in categories:
                item = named(packages, payload['recipient_game'], 'items', payload['item_id'])
                add(category, row['id'], i18n.t('{v0} hat {v1} an {v2} gesendet.', v0=payload['sender'], v1=item, v2=slot), slot)
            matching = next((task for task in requests if task['slot'] == slot and task['item_id'] == payload['item_id']
                             and task['created_at'] <= row['observed_at']
                             and (task['finder'] is None or (task['location_id'] == payload['location_id']
                                  and finder_slots.get(task['finder']) == payload['sender']))), None)
            if matching:
                add('requests', row['id'], i18n.t('Passende Sendung zur Item-Anfrage beobachtet · {v0}', v0=matching['title']), slot)
        elif payload.get('public_type') == 'Goal' and payload.get('player_slot') and payload['player_slot'] not in goals:
            slot = payload['player_slot']
            goals.add(slot)
            if payload.get('synchronized'):
                synchronized_goals += 1
            else:
                add('goals', row['id'], i18n.t('{v0} hat das Spielziel erreicht.', v0=slot), slot)
        elif payload.get('origin') == 'hub' and payload.get('text') == GAP:
            found = True
            add('connection', row['id'], i18n.t(GAP))
    deaths = []
    if 'deathlinks' in categories:
        deaths = db.query('''SELECT id,slot,cause FROM deathlink_events WHERE build_id=? AND id>? AND id<=? ORDER BY id LIMIT ?''',
                          (bid, lower['deaths'], upper['deaths'], limit + 1))
        for row in deaths[:limit]:
            add('deathlinks', row['id'], 'DeathLink' + (' · ' + row['slot'] if row['slot'] else '')
                + (' · ' + row['cause'] if row['cause'] else ''), row['slot'])
    if 'checks' in categories and upper['analysis'] > lower['analysis']:
        for slot in own:
            ready = db.query('''SELECT MAX(finished_at) AS time FROM progression_jobs WHERE build_id=? AND user_id=?
                AND slot_name=? AND state='ready' AND json_extract(result,'$.bookmark_scope') IS NOT NULL''',
                (bid, uid, slot['slot']), one=True)['time']
            if ready and lower['analysis'] < ready <= upper['analysis']:
                count = round_cooperation.bookmarks(build, uid, slot)['newly_reachable']
                if count:
                    add('checks', ready, i18n.t('Neu logisch erreichbar: {v0}', v0=count), slot['slot'])
    more = len(rows) > limit or len(deaths) > limit
    cursor = dict(upper)
    if len(rows) > limit:
        cursor['events'] = rows[limit - 1]['id']
    if len(deaths) > limit:
        cursor['deaths'] = deaths[limit - 1]['id']
    return dict(events=events, cursor=cursor, gap=found, more=more, synchronized=synchronized,
                synchronized_goals=synchronized_goals)


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='round-visit-v1')


def summary(build, own, uid, endpoint, *, spoilers=False):
    previous = db.query('SELECT * FROM round_visits WHERE build_id=? AND user_id=?', (build['id'], uid), one=True)
    cursor = heads(build['id'], uid)
    _, stats = round_recap.companion(build, endpoint, fresh=True)
    now = time.time()
    checks = {player['name']: player['checks'] for player in stats['players']}
    scope = round_cooperation.bookmark_scope(db.get(), build['id'])
    progress = dict(checks=checks, scope=scope, stale=stats['stale'])
    snapshot = dict(uid=uid, build=build['id'], cursor=cursor, progress=progress, seen_at=now,
                    previous=[previous['seen_at'], previous['cursor']] if previous else None)
    result = dict(first=previous is None, since=previous['seen_at'] if previous else None, until=now,
                  counts={}, events=[], checks=None, more=False, synchronized=0, synchronized_goals=0,
                  gap=bool(stats['mixed']))
    if not previous:
        return dict(result, acknowledgement=_signer().dumps(snapshot))
    categories = set(CATEGORIES) if spoilers else set(CATEGORIES) - {'checks', 'requests'}
    observed = journal(build, own, uid, db.loads(previous['cursor']), cursor, categories, limit=5000)
    counts = {}
    for event in observed['events']:
        counts[event['kind']] = counts.get(event['kind'], 0) + 1
    earlier = db.loads(previous['progress'])
    before = earlier.get('checks', {})
    delta = None
    if (not stats['mixed'] and not stats['stale'] and not earlier.get('stale')
            and earlier.get('scope') == scope and before and checks.keys() == before.keys()
            and all(type(checks[slot]) is int and type(before[slot]) is int and checks[slot] >= before[slot] for slot in checks)):
        delta = sum(checks.values()) - sum(before.values())
    if observed['more']:
        # A partial receipt cannot advance any observation beyond this page.
        snapshot.update(cursor=observed['cursor'], progress=earlier, seen_at=previous['seen_at'])
        delta = None
    return dict(result, counts=counts, events=observed['events'][-5:], checks=delta, more=observed['more'],
                acknowledgement=_signer().dumps(snapshot), synchronized=observed['synchronized'],
                synchronized_goals=observed['synchronized_goals'], gap=result['gap'] or observed['gap'])


def mark_seen(build_id, uid, token):
    try:
        state = _signer().loads(token, max_age=24 * 60 * 60)
    except BadSignature:
        abort(409, 'Bitte öffne die Sitzungszusammenfassung erneut.')
    if state['build'] != build_id or state['uid'] != uid:
        abort(403)
    values = (build_id, uid, state['seen_at'], db.dumps(state['cursor']), db.dumps(state['progress']))
    previous = state.get('previous')
    if previous is None:
        db.execute('INSERT OR IGNORE INTO round_visits(build_id,user_id,seen_at,cursor,progress) VALUES (?,?,?,?,?)', values)
    else:
        db.execute('''UPDATE round_visits SET seen_at=?,cursor=?,progress=?
            WHERE build_id=? AND user_id=? AND seen_at=? AND cursor=?''', (*values[2:], *values[:2], *previous))
