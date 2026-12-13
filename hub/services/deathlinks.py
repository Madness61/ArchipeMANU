"""Observed DeathLink bounces; source is client supplied, never a sender ID."""
import hashlib
import math
import time
from datetime import datetime, timezone

from hub import db
from hub.services.console_journal import connection

STALE_SECONDS = 15


def migrate():
    with db.transaction() as conn:
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS deathlink_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
            event_key TEXT NOT NULL, source TEXT NOT NULL, death_time REAL NOT NULL,
            cause TEXT, slot TEXT, observed_at REAL NOT NULL,
            UNIQUE(build_id,event_key)
        );
        CREATE INDEX IF NOT EXISTS deathlink_history ON deathlink_events(build_id,death_time,id);
        CREATE TABLE IF NOT EXISTS deathlink_coverage(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
            hosted_id INTEGER NOT NULL REFERENCES hosted_rooms(id) ON DELETE CASCADE,
            stream_id TEXT NOT NULL, started_at REAL NOT NULL, heartbeat REAL NOT NULL,
            ended_at REAL, invalid_events INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS deathlink_coverage_build ON deathlink_coverage(build_id,id);
        CREATE UNIQUE INDEX IF NOT EXISTS deathlink_active_stream
            ON deathlink_coverage(stream_id) WHERE ended_at IS NULL;
        ''')


def coverage(reader, now=None):
    now = time.time() if now is None else now
    with connection(reader.path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        # A crashed process cannot close its interval. Preserve the last heartbeat.
        conn.execute('''UPDATE deathlink_coverage SET ended_at=heartbeat
            WHERE build_id=? AND ended_at IS NULL AND heartbeat<?''',
                     (reader.build_id, now - STALE_SECONDS))
        if reader.state == 'connected':
            conn.execute('''INSERT INTO deathlink_coverage(build_id,hosted_id,stream_id,started_at,heartbeat)
                VALUES (?,?,?,?,?) ON CONFLICT(stream_id) WHERE ended_at IS NULL
                DO UPDATE SET heartbeat=excluded.heartbeat''',
                         (reader.build_id, reader.endpoint['id'], reader.stream_id, now, now))
        else:
            conn.execute('''UPDATE deathlink_coverage SET ended_at=heartbeat
                WHERE stream_id=? AND ended_at IS NULL''', (reader.stream_id,))


def observe(reader, packet):
    if reader.state != 'connected' or reader.team != 0:
        return
    tags = packet.get('tags')
    if not isinstance(tags, list) or 'DeathLink' not in tags:
        return
    data = packet.get('data')
    data = data if isinstance(data, dict) else {}
    source, stamp = data.get('source'), data.get('time')
    cause = data.get('cause')
    cause = cause[:12000] if isinstance(cause, str) and cause.strip() else None
    try:
        (source if isinstance(source, str) else '').encode('utf-8')
        (cause or '').encode('utf-8')
        valid_text = True
    except UnicodeError:
        valid_text = False
    if (not isinstance(source, str) or not source.strip() or len(source) > 1000
            or not valid_text or type(stamp) not in (int, float)
            or not 0 < stamp < 253402300800):
        with connection(reader.path) as conn:
            conn.execute('''UPDATE deathlink_coverage SET invalid_events=invalid_events+1
                WHERE stream_id=? AND ended_at IS NULL''', (reader.stream_id,))
        return
    # Keep the full, case-sensitive source. Cause and recipient aren't identity.
    key = hashlib.sha256(db.dumps([reader.team, source, float(stamp).hex()]).encode()).hexdigest()
    candidates = [p['name'] for slot, p in reader.players.items() if p['type'] == 1
                  and source in (p['name'], reader.deathlink_aliases.get(slot))]
    slot = candidates[0] if len(candidates) == 1 else None
    with connection(reader.path) as conn:
        conn.execute('''INSERT INTO deathlink_events
            (build_id,event_key,source,death_time,cause,slot,observed_at) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(build_id,event_key) DO UPDATE SET cause=excluded.cause
            WHERE NULLIF(TRIM(deathlink_events.cause),'') IS NULL AND excluded.cause IS NOT NULL''',
                     (reader.build_id, key, source, stamp, cause, slot, time.time()))


def unavailable(state):
    return dict(state=state, total=None, ranking=[], players=[], timeline=[], unresolved=[], recent=[], gaps=[])


def presentation(build, now=None, *, visual=False, summary_only=False, compact=False):
    now = time.time() if now is None else now
    completed_at = None
    if build['completed_at']:
        try:
            completed = datetime.fromisoformat(build['completed_at'].replace('Z', '+00:00'))
            completed_at = (completed if completed.tzinfo else completed.replace(tzinfo=timezone.utc)).timestamp()
            now = min(now, completed_at)
        except (ValueError, TypeError):
            pass
    if db.loads(build['snapshot']).get('race'):
        return unavailable('race')
    conn = db.get()
    args = (build['id'],)
    total, first_event, last_event = conn.execute(
        'SELECT COUNT(*),MIN(observed_at),MAX(observed_at) FROM deathlink_events WHERE build_id=?', args).fetchone()
    ranking = [dict(r) for r in conn.execute('''SELECT slot,COUNT(*) AS count FROM deathlink_events
        WHERE build_id=? AND slot IS NOT NULL GROUP BY slot ORDER BY count DESC,slot''', args)]
    if summary_only:
        return dict(total=total, ranking=ranking)
    periods = conn.execute('''SELECT * FROM deathlink_coverage
        WHERE build_id=? AND started_at<=? ORDER BY started_at,id''', (*args, now)).fetchall()
    gaps, until = [], None
    for period in periods:
        if until is not None and period['started_at'] > until:
            gaps.append(dict(start=until, end=period['started_at']))
        end = period['ended_at'] if period['ended_at'] is not None else (
            now if period['heartbeat'] >= now - STALE_SECONDS else period['heartbeat'])
        end = min(end, now)
        until = max(until or end, end)
    active = any(p['ended_at'] is None and p['heartbeat'] >= now - STALE_SECONDS for p in periods)
    if until is not None and not active and (completed_at is None or until < now):
        gaps.append(dict(start=until, end=completed_at))
    if compact:
        return dict(total=total if periods or total else None, ranking=ranking,
                    unassigned=total - sum(row['count'] for row in ranking),
                    incomplete=bool(gaps or not periods or sum(p['invalid_events'] for p in periods)),
                    coverage_start=periods[0]['started_at'] if periods else None)
    unresolved = [dict(r) for r in conn.execute('''SELECT source,COUNT(*) AS count FROM deathlink_events
        WHERE build_id=? AND slot IS NULL GROUP BY source ORDER BY count DESC,source''', args)]
    recent = [dict(r) for r in conn.execute('''SELECT source,death_time,cause,slot,observed_at
        FROM deathlink_events WHERE build_id=? ORDER BY death_time DESC,id DESC LIMIT 50''', args)]
    counts = {row['slot']: row['count'] for row in ranking}
    from hub.rounds import player_colors
    colors = player_colors(db.loads(build['snapshot']).get('slots', []))
    players = [dict(slot=slot, count=counts.get(slot, 0), color=color) for slot, color in colors.items()]
    players.sort(key=lambda row: (-row['count'], row['slot']))
    stamps = conn.execute('''SELECT slot,observed_at FROM deathlink_events
        WHERE build_id=? AND (slot IS NOT NULL OR ?) ORDER BY observed_at,id''', (*args, visual)).fetchall()
    stride = max(1, math.ceil(len(stamps) / 400))
    running = {row['slot']: 0 for row in players}
    since = periods[0]['started_at'] if periods else None
    times = {event['observed_at'] for index, event in enumerate(stamps)
             if index % stride == 0 or index == len(stamps) - 1}
    if since is not None:
        times.add(since)
    if not visual and (stamps or since is not None):
        times.add(max(now, stamps[-1]['observed_at'] if stamps else since))
    if visual and until is not None:
        times.add(until)
    for gap in gaps:
        times.add(gap['start'])
        if gap['end'] is not None:
            times.add(gap['end'])
    timeline, index, gap_index, unassigned = [], 0, 0, 0
    for stamp in sorted(times):
        while index < len(stamps) and stamps[index]['observed_at'] <= stamp:
            slot = stamps[index]['slot']
            if slot in running:
                running[slot] += 1
            elif slot is None:
                unassigned += 1
            index += 1
        while gap_index < len(gaps) and stamp > gaps[gap_index]['start']:
            gap_index += 1
        covered = not visual or (since is not None and since <= stamp <= (until or stamp)
            and (gap_index == 0 or (gaps[gap_index - 1]['end'] is not None and stamp >= gaps[gap_index - 1]['end'])))
        point = dict(at=datetime.fromtimestamp(stamp, timezone.utc).isoformat(), counts=dict(running), segment=gap_index)
        if visual:
            point.update(isolated=not covered, unassigned=unassigned)
        timeline.append(point)
    extra = {}
    if visual:
        activity = []
        if total:
            bucket = max(1, math.ceil((last_event - first_event) / 72))
            activity = [dict(row) for row in conn.execute('''SELECT slot,COUNT(*) AS count,
                MIN(observed_at) AS start,MAX(observed_at) AS end FROM deathlink_events WHERE build_id=?
                GROUP BY slot,CASE WHEN ? <= 300 THEN id ELSE CAST((observed_at-?)/? AS INTEGER) END
                ORDER BY start''', (*args, total, first_event, bucket))]
        extra = dict(activity=activity, observed_history=event_page(build),
                     activity_start=min(t for t in (first_event, since) if t is not None) if total or since else None,
                     activity_end=max(t for t in (last_event, until) if t is not None) if total or until else None,
                     visual_gaps=gaps)
    return dict(state='completed' if build['completed_at'] else 'recording' if active else 'waiting',
                total=total, ranking=ranking, unresolved=unresolved, recent=recent,
                players=players, timeline=timeline, timeline_sampled=stride > 1,
                since=periods[0]['started_at'] if periods else None,
                gaps=gaps[-10:], gap_count=len(gaps), invalid_events=sum(p['invalid_events'] for p in periods),
                **extra)


def event_page(build, *, slot=None, start=None, end=None, before=None):
    filters, params = ['build_id=?'], [build['id']]
    if slot is not None:
        filters.append('slot=?' if slot else 'slot IS NULL')
        if slot:
            params.append(slot)
    if start is not None:
        filters.append('observed_at>=?')
        params.append(start)
    if end is not None:
        filters.append('observed_at<=?')
        params.append(end)
    if before is not None:
        filters.append('''(observed_at,id)<(SELECT observed_at,id FROM deathlink_events
            WHERE build_id=? AND id=?)''')
        params.extend((build['id'], before))
    rows = db.query(f'''SELECT id,source,slot,observed_at,death_time,cause FROM deathlink_events
        WHERE {' AND '.join(filters)} ORDER BY observed_at DESC,id DESC LIMIT 16''', params)
    return dict(rows=[dict(row) for row in rows[:15]], more=len(rows) > 15)
