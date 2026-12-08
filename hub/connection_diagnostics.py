"""Independent connection facts, using existing caches without upstream requests."""
import time

from . import db, i18n, live_store


def webhost(build, linked=None):
    if linked is None:
        linked = live_store.current(build['id'])
    if not linked:
        return dict(state='not_linked',last_success=None,next_update=None,stale=False,error='',endpoints=[])
    identifiers = [('room_status',linked['room_id'])]
    if linked['tracker_id']:
        identifiers += [('tracker',linked['tracker_id']),('static_tracker',linked['tracker_id'])]
    now = time.time()
    endpoints = []
    for name,identifier in identifiers:
        row = db.query('SELECT * FROM live_api_cache WHERE endpoint=? AND identifier=?',(name,identifier),one=True)
        if row:
            endpoints.append(dict(endpoint=name,last_success=row['fetched_at'],next_attempt=row['next_attempt'],
                                  state='error' if row['error'] else 'updating' if row['lease_until']>now else
                                  'fresh' if row['next_attempt']>now else 'due',error=i18n.t(row['error'])))
    successes = [row['last_success'] for row in endpoints if row['last_success'] is not None]
    return dict(state=linked['state'],last_success=max(successes) if successes else None,
                next_update=None if build['completed_at'] else max(now,linked['next_poll']),
                stale=linked['state']!='ready' or not linked['last_success'] or
                (not build['completed_at'] and now-linked['last_success']>120),
                error=i18n.t(linked['error']),endpoints=endpoints)


def slot_status(build, endpoint, user_id):
    from . import recording

    snapshot = db.loads(build['snapshot'])
    if build['completed_at'] or not endpoint or snapshot.get('race'):
        return {}
    reader = recording.worker(build['id'])
    if not reader or reader.endpoint['id'] != endpoint['id']:
        return {}
    stream = db.query("""SELECT 1 FROM console_streams
        WHERE id=? AND state='connected' AND heartbeat>?""", (reader.stream_id, time.time() - 15), one=True)
    own = {slot['slot'] for slot in snapshot['slots'] if slot['player_id'] == user_id}
    covered = bool(stream and reader.state == 'connected' and not reader.stop.is_set())
    return reader.presence.snapshot((endpoint['id'], endpoint['host'], endpoint['port']), covered, own)


def assessment(build, endpoint, user_id, room_start, *, personal=None, web=None, reader=None, shared=None):
    """Assess the last observed connection attempt without a new probe."""
    from . import recording

    linked = live_store.current(build['id'])
    web = web or webhost(build, linked)
    if reader is None:
        worker = recording.worker(build['id'])
        if worker and endpoint and worker.endpoint['id'] == endpoint['id'] and not worker.stop.is_set():
            reader = dict(state=worker.state, reason=worker.reason, slot=worker.slot_name)
        else:
            reader = dict(state='not_started', reason=None, slot=None)
    if shared is None:
        shared = recording.status(build['id'], endpoint)
    snapshot = db.loads(build['snapshot'])
    race = snapshot.get('race')
    own = {slot['slot'] for slot in snapshot['slots'] if slot['player_id'] == user_id}
    inventory = {}
    if own and endpoint and not race:
        rows = db.query("""SELECT slot_name,observed_at,json_extract(payload,'$.synchronized') AS synced
            FROM progression_live WHERE build_id=? AND hosted_id=?""", (build['id'], endpoint['id']))
        inventory = {row['slot_name']: dict(observed_at=row['observed_at'],
                     current=bool(row['synced'] and (build['completed_at'] or time.time()-row['observed_at'] <= 300)))
                     for row in rows if row['slot_name'] in own}
    activity = {}
    if own and not race and linked and (not endpoint or live_store.official_address(
            endpoint['room_url'], endpoint['host'], linked['room_id'])):
        _, observed = live_store.tracker_players(linked, snapshot['slots'])
        activity = {slot: observed[slot]['activity'] for slot in own
                    if slot in observed and observed[slot].get('activity')}
    invalid_slot = next((source['slot'] for source in (personal, reader)
                         if source and source['reason'] == 'invalid_slot' and source['slot'] in own), None)
    server_state = 'unknown'
    if (reader['state'] == 'connected' or (personal and personal['state'] == 'connected')
            or (room_start and room_start['state'] == 'reachable')):
        server_state = 'reachable'
    elif reader['reason'] in ('invalid_slot', 'invalid_password', 'login_refused'):
        server_state = 'reachable'
    elif reader['reason'] in ('ConnectionRefusedError', 'TimeoutError', 'gaierror', 'PortChanged'):
        server_state = 'unreachable' if reader['reason'] != 'PortChanged' else 'port_changed'
    elif room_start and room_start['state'] in ('checking', 'starting'):
        server_state = 'checking'
    elif room_start and room_start['state'] == 'error':
        server_state = 'unconfirmed'
    if not endpoint:
        action = 'address_missing'
    elif server_state in ('unreachable', 'port_changed', 'unconfirmed'):
        action = 'server_address'
    elif shared['console_state'] not in ('connected', 'not_started'):
        action = 'reader'
    elif web['state'] != 'not_linked' and web['stale']:
        action = 'tracker'
    else:
        action = None
    tracker = next((cache for cache in web['endpoints'] if cache['endpoint'] == 'tracker'), {})
    return dict(server=server_state, action=action, invalid_slot=invalid_slot,
                reader=shared['console_state'], personal=personal['state'] if personal else None,
                personal_slot=personal['slot'] if personal else None, inventory=inventory, activity=activity,
                tracker=tracker.get('last_success'), tracker_stale=web['stale'],
                tracker_linked=web['state'] != 'not_linked')
