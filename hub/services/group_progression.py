"""Join verified cross-world placements to the two slots' current single-item analyses."""
from hub import db, progression
from hub.services import item_finder


PAGE_SIZE = 20
REACHABILITY = ('reachable', 'unreachable', 'unknown')


def candidates(build, start=False):
    summary, rows = item_finder.placements(build)
    if rows is None:
        return [], [], False
    cross_world = [row for row in rows if row['finder'] != row['recipient'] and row['category'] == 'progression']
    if not cross_world:
        return [], [], True
    involved = {row[key] for row in cross_world for key in ('finder', 'recipient')}
    names = {p['name'] for p in summary['players'] if p['id'] in involved}
    slots = [slot for slot in db.loads(build['snapshot'])['slots'] if slot['slot'] in names]
    observed = item_finder.observations(build, summary['players'], rows, require_current_room=True)
    projected = item_finder.find(build, [], category='progression', limit=0,
                                 placement_data=(summary, cross_world), observed=observed)['rows']
    open_items = [row for row in projected if row['check_status'] != 'checked' and row['receipt_status'] != 'received']
    if not open_items:
        return [], [], True
    active = {row[key]['name'] for row in open_items for key in ('finder_player', 'recipient_player')}
    results = (progression.group_jobs(build, [slot for slot in slots if slot['slot'] in active],
                                      summary, rows, observed, start) if not build['completed_at'] else {})
    states, reachability, effects = [], {}, {}
    for slot, result in results.items():
        states.append(dict(slot=slot, **{key: result[key] for key in (
            'state', 'reason', 'observed_at', 'inventory_stale', 'singles_complete') if key in result}))
        if result['state'] != 'ready' or result.get('inventory_stale'):
            continue
        reachable = {check['id'] for check in result.get('reachable', [])}
        reachability[slot] = {check['id']: 'reachable' if check['id'] in reachable else 'unreachable'
                              for check in result.get('targets', [])}
        for single in result.get('singles', []):
            items = single['items']
            if len(items) != 1 or items[0]['count'] != 1:
                continue
            gain = dict(checks=len(single['new_checks']), regions=len(single['new_regions']))
            for loc in items[0]['locations']:
                effects[(slot, loc['finder'], loc['location_id'])] = gain
    answer = []
    for row in open_items:
        finder, recipient, location = row['finder_player']['name'], row['recipient_player']['name'], row['location_id']
        answer.append(dict(item=row['item'], item_id=row['item_id'], finder=row['finder'], finder_slot=finder,
                           recipient_slot=recipient, location=row['location'], location_id=location,
                           reachability=reachability.get(finder, {}).get(location, 'unknown'),
                           gain=effects.get((recipient, row['finder'], location))))
    return answer, states, True


def overview(build, reachability, page, start):
    rows, slots, available = candidates(build, start)
    counts = dict.fromkeys(REACHABILITY, 0)
    for row in rows:
        counts[row['reachability']] += 1
    rows = [row for row in rows if row['reachability'] == reachability]
    rows.sort(key=lambda row: (row['gain'] is None, -(row['gain'] or {}).get('checks', 0),
                               -(row['gain'] or {}).get('regions', 0), row['item'].casefold(),
                               row['finder'], row['location_id']))
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    return dict(rows=rows[(page-1)*PAGE_SIZE:page*PAGE_SIZE], slots=slots, available=available,
                counts=counts, page=page, pages=pages)


def task_candidate(build, form):
    finder, location, item = (form.get(key, type=int) for key in ('finder', 'location', 'item'))
    slot = form.get('slot')
    if None in (finder, location, item) or not slot:
        return None
    rows, _, _ = candidates(build)
    return next((row for row in rows
                 if (row['finder'], row['location_id'], row['item_id'], row['recipient_slot']) == (finder, location, item, slot)
                 and row['reachability'] == 'reachable' and row['gain'] and any(row['gain'].values())), None)
