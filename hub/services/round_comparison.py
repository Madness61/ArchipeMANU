"""Compare completed seeds using the same snapshots and counts as the round statistics."""
from collections import defaultdict
from datetime import datetime, timezone
import re

from hub import db, live_store
from hub.services import deathlinks, round_recap, rounds


def _column(build, uid):
    metadata = db.loads(build['snapshot'])
    slots = metadata.get('slots', [])
    recap = round_recap.presentation(build)
    stats = recap['summary']
    unavailable = recap['race'] or recap['history_notice']
    deaths = deathlinks.unavailable('restricted') if unavailable else deathlinks.presentation(build, compact=True)
    assigned = {row['slot']: row['count'] for row in deaths['ranking']}
    players = round_recap.personal_slots(metadata, recap, uid)
    for player in players:
        # A recorded trigger is attributable. Coverage alone cannot establish that a slot used DeathLink.
        player['deaths'] = assigned.get(player['name'])
        if player['yaml']:
            _, _, issue = rounds.original_yaml(build['id'], metadata, slots[player['index']])
            player['yaml'] = issue is None

    window = recap.get('activity_window')
    span = None
    if window and window[1] > window[0]:
        try:
            end = datetime.fromisoformat(build['completed_at'])
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            if window[1] <= end.timestamp():
                span = dict(seconds=int(window[1] - window[0]),
                            start=live_store.iso(window[0]), end=live_store.iso(window[1]))
        except ValueError:
            pass

    ids = {slot.get('player_id') for slot in slots}
    start = deaths.get('coverage_start')
    deaths_partial = deaths.get('incomplete', False) or bool(window and start is not None and start > window[0])
    return dict(id=build['id'], session_id=build['session_id'], session_name=build['session_name'],
                seed_name=build['seed_name'], completed_at=build['completed_at'],
                players=players, accounts=len(ids) if ids and all(ids) else None,
                slots=len(slots) or None, games=sorted({slot['game_name'] for slot in slots}),
                goals=stats['goals'] if stats['known_goals'] else None, known_goals=stats['known_goals'],
                goals_reached=stats['goals_reached'],
                checks=stats['checks'], total=stats['total'], progress=stats['progress'],
                span=span, mixed=recap['history_notice'], race=recap['race'], sends=recap['sends'],
                sends_partial=bool(recap['exchange'] and recap['exchange']['partial']),
                gap=recap.get('recording_gap', False), deaths=deaths['total'],
                deaths_partial=deaths_partial, unassigned=deaths.get('unassigned', 0))


def compare(user, current, values):
    choices = round_recap.accessible_builds(user, completed=True, choices=True)
    available = {row['id'] for row in choices}
    current_id = current['id'] if current['id'] in available else None
    result = dict(choices=choices, selected=[current_id], columns=[], games=[], error=False)
    if not values:
        return result
    if len(values) > 3 or any(value and not re.fullmatch(r'[1-9]\d{0,17}', value) for value in values):
        return dict(result, error=True)
    ids = [int(value) for value in values if value]
    if len(ids) < 2 or len(set(ids)) != len(ids) or not set(ids) <= available:
        return dict(result, selected=[value for value in ids if value in available], error=True)

    rows = {row['id']: row for row in round_recap.accessible_builds(user, completed=True, seed_ids=ids)}
    if len(rows) != len(ids):
        return dict(result, error=True)
    columns = [_column(rows[bid], user['id']) for bid in ids]
    games = defaultdict(dict)
    for column in columns:
        for player in column['players']:
            if player['slug'] and player['activity']:
                games[player['slug']].setdefault(column['id'], []).append(player)
    common = []
    for slug, seeds in games.items():
        if len(seeds) < 2:
            continue
        matching = [dict(id=column['id'], name=column['session_name'], players=seeds[column['id']],
                         deaths_partial=column['deaths_partial'] or bool(column['unassigned']))
                    for column in columns if column['id'] in seeds]
        yaml_sources = [(seed['id'], player['index'], player['name'])
                        for seed in matching for player in seed['players'] if player['yaml']]
        common.append(dict(slug=slug, name=matching[0]['players'][0]['game'],
                           seeds=matching, yaml_sources=yaml_sources))
    return dict(result, selected=ids, columns=columns, games=sorted(common, key=lambda row: row['name'].casefold()))
