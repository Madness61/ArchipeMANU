"""Observed deliveries for the round dashboard and retrospective."""
from collections import Counter, defaultdict

from hub import db, live_metrics, live_store
from hub.services import console_journal

CLASSES = ('progression', 'useful', 'filler', 'trap', 'unknown')


def item_class(flags):
    if type(flags) is not int or flags < 0:
        return 'unknown'
    return next((kind for bit, kind in ((1, 'progression'), (2, 'useful'), (4, 'trap'))
                 if flags & bit), 'unknown' if flags else 'filler')


def observe(build, linked, slots, events):
    """Unify by finder check and individual recipient; retain source provenance."""
    deliveries = {}
    games = {slot['slot']: slot['game_name'] for slot in slots}
    room = db.loads(linked['room_json']) if linked else {}
    tracker = None
    if linked and live_store.seed_matches(room, slots) and linked['tracker_id']:
        tracker = db.query("""SELECT r.payload,r.fetched_at,s.payload AS static FROM live_api_cache r
            JOIN live_api_cache s ON s.identifier=r.identifier AND s.endpoint='static_tracker'
            WHERE r.endpoint='tracker' AND r.identifier=? AND r.fetched_at=?""",
                           (linked['tracker_id'], linked['last_success']), one=True)
    if tracker:
        mapped = live_metrics.indexed(db.loads(tracker['static']), 'player_game')
        expected = {(0, index): game for index, (_, game) in enumerate(room['players'], 1)}
        if {pair: entry.get('game') for pair, entry in mapped.items() if pair[0] == 0} != expected:
            tracker = None

    def add(finder, recipient, location, item, flags, source, at):
        if finder not in games or recipient not in games or live_metrics.number(location) is None or type(item) is not int:
            return
        edge = deliveries.setdefault((finder, recipient, location), {})
        observation = edge.setdefault(item, {'classes': set(), 'sources': set(), 'at': at})
        kind = item_class(flags)
        if kind != 'unknown':
            observation['classes'].add(kind)
        observation['sources'].add(source)
        observation['at'] = min(observation['at'], at)

    complete = False
    if tracker:
        dynamic = db.loads(tracker['payload'])
        checks = live_metrics.indexed(dynamic, 'player_checks_done')
        receipts = live_metrics.indexed(dynamic, 'player_items_received')
        names = {index: name for index, (name, _) in enumerate(room['players'], 1)}
        checked = {}
        for index in names:
            locations = checks.get((0, index), {}).get('locations')
            if isinstance(locations, list) and all(type(value) is int for value in locations):
                checked[index] = set(locations)
        complete = len(checked) == len(names)
        for recipient, name in names.items():
            items = receipts.get((0, recipient), {}).get('items')
            if not isinstance(items, list):
                complete = False
                continue
            for entry in items:
                if (not isinstance(entry, (list, tuple)) or len(entry) < 3
                        or any(type(value) is not int for value in entry[:3])):
                    complete = False
                    continue
                item, location, sender = entry[:3]
                if sender in names and location in checked.get(sender, ()):
                    add(names[sender], name, location, item, entry[3] if len(entry) > 3 else None,
                        'tracker', tracker['fetched_at'])

    for row, payload in events:
        if row['kind'] != 'items' or payload.get('type') != 'item':
            continue
        finder, recipient = payload.get('sender'), payload.get('recipient')
        if (payload.get('sender_game', games.get(finder)) != games.get(finder)
                or payload.get('recipient_game', games.get(recipient)) != games.get(recipient)):
            continue
        add(finder, recipient, payload.get('location_id'), payload.get('item_id'),
            payload.get('flags'), 'console', row['observed_at'])

    resolved = defaultdict(list)
    for (finder, recipient, _), items in deliveries.items():
        if len(items) != 1:
            continue
        item, observation = next(iter(items.items()))
        classes = observation['classes']
        resolved[finder, recipient].append(dict(item=item, kind=next(iter(classes)) if len(classes) == 1 else 'unknown',
                                               at=observation['at'], sources=sorted(observation['sources'])))
    if not resolved and not complete:
        return None, {}
    edges = [dict(finder=finder, recipient=recipient, counts=dict(Counter(row['kind'] for row in rows)))
             for (finder, recipient), rows in sorted(resolved.items())]
    cross = [edge for edge in edges if edge['finder'] != edge['recipient']]
    attributed = sum(len(rows) for rows in resolved.values())
    foreign = sum(sum(edge['counts'].values()) for edge in cross)
    return dict(edges=edges, attributed=attributed, foreign=foreign, partial=not complete,
                progression=sum(edge['counts'].get('progression', 0) for edge in cross)), dict(resolved)


def details(build, deliveries, finder, recipient, kind, offset):
    rows = deliveries.get((finder, recipient), ())
    rows = sorted((row for row in rows if kind in ('all', row['kind'])), key=lambda row: -row['at'])
    packages = console_journal.catalog(db.get(), build['id'])
    game = next((slot['game_name'] for slot in db.loads(build['snapshot']).get('slots', [])
                 if slot['slot'] == recipient), '')
    return dict(total=len(rows), rows=[
        dict(name=console_journal.named(packages, game, 'items', row['item']),
             kind=row['kind'], at=live_store.iso(row['at']), sources=row['sources'])
        for row in rows[offset:offset + 25]])
