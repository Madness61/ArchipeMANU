"""Personal check bookmarks and voluntary collaboration scoped to a generated seed."""
import time

from hub import db, live_store, progression
from hub.services import item_finder


MARKS = ('later', 'blocked', 'tried', 'help')
TASK_KINDS = ('item', 'hint', 'check', 'free')
TASK_STATES = ('open', 'working', 'done')


def migrate():
    with db.transaction() as conn:
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS check_bookmarks(
          build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          slot TEXT NOT NULL, location_id INTEGER NOT NULL,
          mark TEXT NOT NULL DEFAULT 'later', note TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
          PRIMARY KEY(build_id,user_id,slot,location_id));
        CREATE TABLE IF NOT EXISTS round_tasks(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
          created_by INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          assigned_to INTEGER REFERENCES users(id) ON DELETE SET NULL,
          slot TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL,
          finder INTEGER, location_id INTEGER, item_id INTEGER, quantity INTEGER NOT NULL DEFAULT 1,
          show_world INTEGER NOT NULL DEFAULT 0, show_location INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS round_tasks_build ON round_tasks(build_id,id DESC);
        CREATE TABLE IF NOT EXISTS round_task_comments(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id INTEGER NOT NULL REFERENCES round_tasks(id) ON DELETE CASCADE,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          note TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS round_task_comments_task ON round_task_comments(task_id,id DESC);
        ''')
        if 'stream_safe' not in {row['name'] for row in conn.execute('PRAGMA table_info(round_tasks)')}:
            conn.execute('ALTER TABLE round_tasks ADD COLUMN stream_safe INTEGER NOT NULL DEFAULT 0')


def own_check(build, slot, location_id):
    summary, rows = item_finder.placements(build)
    if not summary or rows is None:
        return None
    player = next((p for p in summary['players'] if p['name'] == slot['slot'] and p['game'] == slot['game_name']), None)
    if not player:
        return None
    return next((row for row in rows if row['finder'] == player['id'] and row['location_id'] == location_id), None)


def bookmark(build, user_id, slot, location_id, action, mark='later', note=''):
    key = (build['id'], user_id, slot['slot'], location_id)
    if action == 'forget':
        db.execute('DELETE FROM check_bookmarks WHERE build_id=? AND user_id=? AND slot=? AND location_id=?', key)
        return False
    if action == 'edit_check':
        db.execute('UPDATE check_bookmarks SET mark=?,note=? WHERE build_id=? AND user_id=? AND slot=? AND location_id=?',
                   (mark, note, *key))
    elif own_check(build, slot, location_id):
        db.execute('''INSERT OR IGNORE INTO check_bookmarks(build_id,user_id,slot,location_id,created_at)
                      VALUES (?,?,?,?,?)''', (*key, time.time()))
    else:
        return False
    return True


def _prior_analysis(build, user_id, slot, signature):
    hosted = db.query('SELECT id FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1', (build['id'],), one=True)
    reset = db.query('''SELECT MAX(observed_at) AS time FROM console_events WHERE build_id=? AND hosted_id=?
        AND kind='system' AND json_extract(payload,'$.public_type')='ObservationReset'
        AND json_extract(payload,'$.player_slot')=?''', (build['id'], hosted['id'] if hosted else None, slot), one=True)
    linked = live_store.current(build['id'])
    tracker_reset = db.query("SELECT MAX(observed_at) AS time FROM live_events WHERE live_id=? AND kind='reset'",
                             (linked['id'],), one=True) if linked else None
    cutoff = max(reset['time'] or 0, (tracker_reset['time'] or 0) if tracker_reset else 0)
    current = db.query('SELECT created_at,result FROM progression_jobs WHERE build_id=? AND user_id=? AND slot_name=? AND signature=?',
                       (build['id'], user_id, slot, signature), one=True)
    if current is None:
        return None
    scope = db.loads(current['result']).get('bookmark_scope')
    if not scope or scope != bookmark_scope(db.get(), build['id']):
        return None
    row = db.query('''SELECT result,created_at FROM progression_jobs WHERE build_id=? AND user_id=? AND slot_name=?
        AND state='ready' AND json_extract(result,'$.bookmark_scope')=? AND created_at>=? AND created_at<?
        ORDER BY created_at DESC LIMIT 1''', (build['id'], user_id, slot, scope, cutoff, current['created_at']), one=True)
    return (db.loads(row['result']), current['created_at']) if row else None


def bookmark_scope(conn, build_id):
    hosted = conn.execute('SELECT MAX(id) AS id FROM hosted_rooms WHERE build_id=?', (build_id,)).fetchone()
    tracker = conn.execute('SELECT id,tracker_id FROM live_rooms WHERE build_id=? AND active=1', (build_id,)).fetchone()
    return db.dumps([hosted['id'], list(tracker) if tracker else None])


def bookmarks(build, user_id, slot):
    saved = db.query('''SELECT location_id,mark,note,created_at FROM check_bookmarks
                        WHERE build_id=? AND user_id=? AND slot=? ORDER BY created_at DESC,location_id''',
                     (build['id'], user_id, slot['slot']))
    summary, rows = item_finder.placements(build)
    saved_ids = [row['location_id'] for row in saved]
    if not saved:
        return dict(checks=[], ids=saved_ids, newly_reachable=0)
    if not summary or rows is None:
        return dict(checks=[dict(id=row['location_id'], name=None, region=None, mark=row['mark'], note=row['note'],
                                status='unknown', reachable=None, newly_reachable=False) for row in saved],
                    ids=saved_ids, newly_reachable=0)
    player = next((p for p in summary['players'] if p['name'] == slot['slot'] and p['game'] == slot['game_name']), None)
    if not player:
        return dict(checks=[], ids=saved_ids, newly_reachable=0)
    locations = {row['location_id']: row['location'] for row in rows if row['finder'] == player['id']}
    evidence = item_finder.manifest(build)
    regions = {loc['id']: loc['region'] for loc in evidence['model']['locations']
               if loc['player'] == player['id'] and type(loc['id']) is int
               and locations.get(loc['id']) == loc.get('name') and loc['id'] in locations
               and isinstance(loc.get('region'), str) and loc['region']} if evidence else {}
    observation = item_finder.observations(build, summary['players'], rows, require_current_room=True).get(player['id'])
    checked, missing = set(), set()
    analysis = {}
    stale = False
    if observation:
        state, at, _ = observation
        checked = set(state['checked'])
        stale = not state.get('synchronized', True) or time.time() - at > 300
        if not stale:
            missing = set(state.get('missing', []))
            if not build['completed_at']:
                analysis = progression.job(build, slot, user_id)
    verified = analysis.get('state') == 'ready' and not analysis.get('inventory_stale')
    targets = {check['id']: check for check in analysis.get('targets', [])} if verified else {}
    accessible = {check['id'] for check in analysis.get('reachable', [])} if verified else set()
    prior = _prior_analysis(build, user_id, slot['slot'], analysis['signature']) if verified and analysis.get('signature') else None
    new = set()
    if prior:
        preceding, current_at = prior
        new = (accessible & {check['id'] for check in preceding.get('targets', [])}) - {
            check['id'] for check in preceding.get('reachable', [])}
    checks = []
    for row in saved:
        location = row['location_id']
        checks.append(dict(id=location, name=locations.get(location),
                           region=regions.get(location) or targets.get(location, {}).get('region'),
                           mark=row['mark'], note=row['note'],
                           status='checked' if location in checked else 'open' if location in missing or location in targets else 'unknown',
                           stale=stale and location in checked,
                           reachable=(location in accessible) if location in targets else None,
                           newly_reachable=bool(location in new and row['created_at'] <= current_at)))
    return dict(checks=checks, ids=saved_ids, newly_reachable=sum(check['newly_reachable'] for check in checks))


def create_task(build, user_id, own, form, *, group_copy=None):
    slots = {slot['slot']: slot for slot in db.loads(build['snapshot']).get('slots', [])}
    personal = {slot['slot']: slot for slot in own}
    slot = form.get('slot', '')
    kind, title, note = form.get('kind', ''), form.get('title', '').strip(), form.get('note', '').strip()
    if kind not in TASK_KINDS or slot and slot not in slots or len(title) > 100 or len(note) > 280:
        return False
    finder = location = item = None
    quantity = 1
    show_world = show_location = False
    if group_copy:
        if kind != 'item' or slot != group_copy['recipient_slot']:
            return False
        title, item, finder, location = (group_copy[key] for key in ('item', 'item_id', 'finder', 'location_id'))
        show_world = form.get('show_world') == '1'
        show_location = show_world and form.get('show_location') == '1'
    elif kind == 'item':
        if slot not in personal:
            return False
        placed = item_finder.find(build, own, recipient_slot=slot, limit=0)['rows']
        search_finder, search_location, item = (form.get(key, type=int) for key in ('finder', 'location', 'item'))
        matches = [row for row in placed if (row['item_id'] == item if item is not None else row['item'].casefold() == title.casefold()) and
                   (search_finder is None or (row['finder'], row['location_id']) == (search_finder, search_location))]
        if not matches:
            return False
        title = matches[0]['item']
        item = matches[0]['item_id']
        if search_finder is not None:
            finder, location = search_finder, search_location
            show_world = form.get('show_world') == '1'
            show_location = show_world and form.get('show_location') == '1'
        else:
            quantity = form.get('quantity', 1, type=int)
            if not 1 <= quantity <= min(99, len(matches)):
                return False
    elif kind == 'check' and form.get('location'):
        location = form.get('location', type=int)
        if slot not in personal:
            return False
        known = db.query('SELECT 1 FROM check_bookmarks WHERE build_id=? AND user_id=? AND slot=? AND location_id=?',
                         (build['id'], user_id, slot, location), one=True)
        row = own_check(build, personal[slot], location) if known else None
        if not row:
            return False
        show_location = form.get('show_location') == '1'
        title = row['location'] if show_location else title
    if not title:
        return False
    args = (build['id'], user_id, slot, kind, title, note, time.time(), finder, location,
            item, quantity, int(show_world), int(show_location),
            int(form.get('stream_safe') == '1' and not show_world and not show_location))
    insert = '''INSERT INTO round_tasks(build_id,created_by,slot,kind,title,note,created_at,finder,location_id,
                item_id,quantity,show_world,show_location,stream_safe)'''
    if group_copy:
        db.execute(insert + ''' SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (
            SELECT 1 FROM round_tasks WHERE build_id=? AND slot=? AND kind='item' AND status!='done'
            AND finder=? AND location_id=? AND item_id=?)''', (*args, build['id'], slot, finder, location, item))
    else:
        db.execute(insert + ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', args)
    return True


def tasks(build, own, user_id, page):
    rows = db.query('''SELECT t.*,u.username AS creator,a.username AS assignee FROM round_tasks t
                       JOIN users u ON u.id=t.created_by LEFT JOIN users a ON a.id=t.assigned_to
                       WHERE t.build_id=? ORDER BY t.status='done',t.id DESC LIMIT 21 OFFSET ?''',
                    (build['id'], 20 * (page - 1)))
    placements = item_finder.find(build, own, limit=0)['rows'] if any(row['kind'] == 'item' for row in rows) else []
    by_item = {}
    for placement in placements:
        key = (placement['recipient_player']['name'], placement['item_id'])
        by_item.setdefault(key, []).append(placement)
    answer = []
    for row in rows[:20]:
        task = {key: row[key] for key in ('id', 'slot', 'kind', 'title', 'note', 'status', 'created_at',
                'creator', 'assignee', 'quantity', 'stream_safe')}
        task['mine'] = row['created_by'] == user_id
        task['assigned_to_me'] = row['assigned_to'] == user_id
        task['stream_allowed'] = not (row['show_world'] or row['show_location'])
        if row['kind'] == 'item':
            copies = by_item.get((row['slot'], row['item_id']), [])
            if row['finder'] is not None:
                copies = [copy for copy in copies if (copy['finder'], copy['location_id']) == (row['finder'], row['location_id'])]
            task.update(found=sum(copy['check_status'] == 'checked' for copy in copies),
                        sent=sum(copy.get('sent_at') is not None for copy in copies),
                        received=sum(copy['receipt_status'] == 'received' for copy in copies))
            task['fulfilled'] = task['received'] >= task['quantity']
            if copies and row['show_world']:
                task['world'] = copies[0]['finder_player']['name']
                if row['show_location']:
                    task['location'] = copies[0]['location']
        answer.append(task)
    count = db.query("SELECT COUNT(*) AS n FROM round_tasks WHERE build_id=? AND status!='done'", (build['id'],), one=True)['n']
    return dict(tasks=answer, open_count=count, more=len(rows) > 20)


def change_task(build, user_id, task_id, action, form):
    key = (build['id'], task_id)
    with db.transaction() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM round_tasks WHERE build_id=? AND id=?', key).fetchone()
        if not row:
            return False
        where = ' WHERE build_id=? AND id=?'
        mine, assigned = row['created_by'] == user_id, row['assigned_to'] == user_id
        if action == 'take' and row['assigned_to'] is None and row['status'] != 'done':
            conn.execute("UPDATE round_tasks SET assigned_to=?,status='working'" + where, (user_id, *key))
        elif action == 'release' and assigned and row['status'] != 'done':
            conn.execute("UPDATE round_tasks SET assigned_to=NULL,status='open'" + where, key)
        elif action == 'withdraw' and mine:
            conn.execute('DELETE FROM round_tasks' + where, key)
        elif action == 'status' and (mine or assigned) and form.get('status') in TASK_STATES:
            conn.execute('UPDATE round_tasks SET status=?' + where, (form['status'], *key))
        elif action == 'edit_task' and mine and len(form.get('note', '').strip()) <= 280:
            stream = form.get('stream_safe') == '1' and not (row['show_world'] or row['show_location'])
            conn.execute('UPDATE round_tasks SET note=?,stream_safe=?' + where, (form.get('note', '').strip(), int(stream), *key))
        elif action == 'comment' and 0 < len(form.get('note', '').strip()) <= 280:
            conn.execute('INSERT INTO round_task_comments(task_id,user_id,note,created_at) VALUES (?,?,?,?)',
                         (task_id, user_id, form['note'].strip(), time.time()))
        else:
            return False
    return True


def comments(build_id, task_id):
    return [dict(row) for row in db.query('''SELECT c.note,c.created_at,u.username FROM round_task_comments c
        JOIN users u ON u.id=c.user_id JOIN round_tasks t ON t.id=c.task_id
        WHERE t.build_id=? AND t.id=? ORDER BY c.id DESC LIMIT 20''', (build_id, task_id))]


def stream_tasks(build_id):
    return [dict(row) for row in db.query('''SELECT title,note,slot FROM round_tasks
        WHERE build_id=? AND stream_safe=1 AND show_world=0 AND show_location=0 AND status!='done'
        ORDER BY id DESC LIMIT 5''', (build_id,))]
