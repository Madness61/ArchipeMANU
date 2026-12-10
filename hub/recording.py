"""One managed read-only room connection; SQLite leases survive Hub restarts.

Legacy explicit recordings retain their API. Room credentials stay in memory.
"""
import threading
import time

from . import ap_console, config, db, i18n
from .integrations.console import administrative_message, hint_key
from .services.console_journal import record_goal
from .services import deathlinks, player_presence

LEASE_SECONDS = 20
_thread = None
_lock = threading.Lock()
_stop = threading.Event()
_room_lock = threading.RLock()
HANDSHAKE_EVENT_LIMIT = 256 * 1024


def migrate():
    deathlinks.migrate()
    with db.transaction() as conn:
        conn.executescript('''CREATE TABLE IF NOT EXISTS console_recordings(
            build_id INTEGER PRIMARY KEY REFERENCES seed_builds(id) ON DELETE CASCADE,
            hosted_id INTEGER NOT NULL REFERENCES hosted_rooms(id) ON DELETE CASCADE,
            actor_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            slot TEXT NOT NULL, uuid TEXT NOT NULL, transport TEXT NOT NULL DEFAULT 'auto',
            enabled INTEGER NOT NULL DEFAULT 1, generation INTEGER NOT NULL DEFAULT 1,
            password_required INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'connecting', error TEXT NOT NULL DEFAULT '',
            lease_owner TEXT NOT NULL DEFAULT '', lease_until REAL NOT NULL DEFAULT 0,
            last_contact REAL, next_retry_at REAL, updated_at REAL NOT NULL
        );''')
        if 'automatic' not in {r['name'] for r in conn.execute('PRAGMA table_info(console_recordings)')}:
            conn.execute('ALTER TABLE console_recordings ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0')


def identity(build_id):
    return ap_console.key(build_id, 'recording')


def worker(build_id):
    with ap_console._lock:
        return ap_console._clients.get(identity(build_id))


def permitted(conn, row):
    build = conn.execute('''SELECT b.*,s.created_by,u.is_admin FROM seed_builds b
        JOIN sessions s ON s.id=b.session_id JOIN users u ON u.id=? WHERE b.id=?''',
        (row['actor_id'],row['build_id'])).fetchone()
    endpoint = conn.execute('SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1',
                            (row['build_id'],)).fetchone()
    if not build or build['status']!='succeeded' or build['completed_at'] or not endpoint or endpoint['id']!=row['hosted_id']:
        return False
    snapshot = db.loads(build['snapshot'])
    automatic = bool(dict(row).get('automatic'))
    return bool(not snapshot.get('race') and (build['created_by']==row['actor_id'] or build['is_admin'])
                and any((automatic or s['player_id']==row['actor_id']) and s['slot']==row['slot']
                        for s in snapshot.get('slots',[])))


class Recorder(ap_console.Client):
    connect_tags = (*ap_console.READER_TAGS, ap_console.READER_NAME, 'DeathLink')
    report_connection_events = False  # Coverage transitions are journaled separately.
    coverage_recovery_seconds = 8

    def __init__(self, row, build, endpoint, password):
        super().__init__(config.DB_PATH.resolve(),build,row['actor_id'],None,dict(endpoint),row['slot'],password,
                         {'auto':None,'ws':False,'wss':True}[row['transport']])
        self.generation = row['generation']
        self.uuid = row['uuid']
        self.request_slot_data = False
        self.automatic = bool(row['automatic'])
        self.pending_public = None
        self.pending_size = 0
        self.hint_keys = set()
        self.goal_keys = {}
        self.open_goals = set()
        self.hint_seen = None
        self.deathlink_aliases = {}
        self.presence = player_presence.Presence()
        if self.automatic:
            self.user_id = next(s['player_id'] for s in self.expected if s['slot']==self.slot_name)
        self.thread.name = f"ap-recording-{self.build_id}"

    def authorized(self, conn):
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(self.build_id,)).fetchone()
        if not row or not row['enabled'] or row['generation']!=self.generation or row['lease_owner']!=ap_console.PROCESS_ID or not permitted(conn,row):
            return False
        conn.execute('UPDATE console_recordings SET lease_until=? WHERE build_id=? AND generation=?',
                     (time.time()+LEASE_SECONDS,self.build_id,self.generation))
        return True

    def persist(self):
        with ap_console.connection(self.path) as conn:
            conn.execute('''UPDATE console_recordings SET state=?,error=?,last_contact=?,next_retry_at=?,
                updated_at=? WHERE build_id=? AND generation=? AND lease_owner=? AND enabled=1''',
                (self.state,self.error,self.last_contact,self.next_retry_at,time.time(),self.build_id,self.generation,ap_console.PROCESS_ID))

    def stream_state(self):
        super().stream_state()
        deathlinks.coverage(self)
        self.persist()

    def note(self, text, kind='system', origin='hub', values=None):
        # Recording has no chat/command surface and never publishes private replies.
        if origin=='hub' and kind=='system':
            ap_console.record(self.path,self.build_id,None,kind,dict(text=text,origin='hub'),hosted_id=self.endpoint['id'])

    def serve(self):
        try:
            super().serve()
        finally:
            self.presence.gap()
            self.pending_public = None
            self.hint_keys.clear()
            self.goal_keys.clear()
            self.open_goals.clear()
            self.hint_seen = None

    def packet(self, packet, *, observed_at=None):
        cmd = packet.get('cmd')
        if cmd == 'Bounced':
            deathlinks.observe(self, packet)
            return
        if (cmd == 'PrintJSON' and self.state == 'connected'
                and packet.get('type') in ('Join', 'Part', 'TagsChanged', 'CommandResult')):
            self.presence.observe(packet, self.players, self.team, self.slot_name,
                                  time.time() if observed_at is None else observed_at, self.deathlink_aliases)
        kind = self.public_type(packet) if self.automatic and cmd == 'PrintJSON' else None
        if kind:
            if administrative_message(packet) or ap_console.reader_presence(packet):
                return  # The coverage journal and connection state represent the service.
            if self.state == 'connected':
                if kind == 'ItemSend':
                    super().packet(packet, observed_at=observed_at)
                else:
                    self.public_event(packet, kind)
            elif self.pending_public is not None and self.pending_size <= HANDSHAKE_EVENT_LIMIT:
                self.pending_size += len(db.dumps(packet).encode('utf-8'))
                if self.pending_size <= HANDSHAKE_EVENT_LIMIT:
                    self.pending_public.append((packet, observed_at))
            return
        if self.automatic and self.state == 'connected' and cmd in ('Retrieved', 'SetReply'):
            self.goal_snapshot(packet)
            self.hint_snapshot(packet)
            return
        if cmd=='RoomInfo':
            seed=str(packet.get('seed_name',''))
            if not ap_console.matches_seed(self.expected_seed, seed):
                raise ValueError('Der Server gehört zu einem anderen Seed. Bitte die gespeicherte Verbindung prüfen.')
            with ap_console.connection(self.path) as conn:
                conn.execute('UPDATE console_recordings SET password_required=? WHERE build_id=? AND generation=?',
                             (int(bool(packet.get('password'))),self.build_id,self.generation))
            if packet.get('password') and not self.password:
                raise ValueError('Der Host muss das Raumpasswort für die gemeinsame Liveansicht hinterlegen.' if self.automatic else
                                 'Für die Rundenaufzeichnung das Raumpasswort erneut eingeben. Es wird nicht gespeichert.')
        if cmd in ('RoomInfo','Connected','ConnectionRefused','ReceivedItems','DataPackage','RoomUpdate') or (cmd=='PrintJSON' and packet.get('type')=='ItemSend'):
            super().packet(packet, observed_at=observed_at)
        if cmd == 'Connected':
            self.presence.begin((self.endpoint['id'], self.endpoint['host'], self.endpoint['port']))
            self.deathlink_aliases = {}
        if cmd in ('Connected', 'RoomUpdate') and self.state == 'connected':
            for player in packet.get('players', []):
                if isinstance(player, dict):
                    team, slot, alias = player.get('team'), player.get('slot'), player.get('alias')
                elif isinstance(player, (list, tuple)) and len(player) == 4:
                    team, slot, alias, _ = player
                else:
                    continue
                if type(team) is int and team == self.team and type(slot) is int and slot in self.players:
                    self.deathlink_aliases[slot] = alias if isinstance(alias, str) else None
        if self.automatic and cmd == 'RoomInfo':
            # MultiServer can broadcast Join before Connected. Publish only
            # after Connected has verified the seed slots and team.
            self.pending_public = []
            self.pending_size = 0
        elif cmd == 'Connected' and self.pending_public is not None:
            pending, self.pending_public = self.pending_public, None
            for event, at in pending:
                self.packet(event, observed_at=at)
            if self.pending_size > HANDSHAKE_EVENT_LIMIT:
                self.note('Beim Verbindungsaufbau konnten nicht alle öffentlichen Meldungen aufgezeichnet werden.')
            hints = [f'_read_hints_{self.team}_{slot}' for slot in sorted(self.players)]
            self.hint_keys = set(hints)
            self.goal_keys = {f'_read_client_status_{self.team}_{number}': player['name']
                              for number, player in self.players.items() if player['type'] == 1}
            # Baselines and changes come from the same seed-verified socket.
            keys = hints + list(self.goal_keys)
            self.wire.send(db.dumps([dict(cmd='SetNotify', keys=keys), dict(cmd='Get', keys=keys),
                                     dict(cmd='Say', text='!status')]))

    def public_event(self, packet, kind):
        number = packet.get('slot')
        speaker = self.players.get(number) if type(number) is int and packet.get('team') == self.team else None
        if kind == 'Goal':
            if speaker and speaker['type'] == 1:
                self.open_goals.discard(speaker['name'])
                record_goal(self.path, self.build_id, self.endpoint['id'], speaker['name'])
            return
        if kind == 'Chat' and speaker and isinstance(packet.get('message'), str):
            parts = [dict(text=speaker['name'], player_slot=speaker['name']),
                     dict(text=': ' + packet['message'][:12000])]
        else:
            parts = self.message_parts(packet)
        payload = dict(parts=parts, public_type=kind, player_slot=speaker['name'] if speaker else None)
        ap_console.record(self.path,self.build_id,None,
                          'chat' if kind in ('Chat','ServerChat') else 'system',
                          payload,
                          hosted_id=self.endpoint['id'])

    def goal_snapshot(self, packet):
        baseline = packet['cmd'] == 'Retrieved'
        if baseline:
            values = packet.get('keys')
            if not isinstance(values, dict):
                return
        else:
            key = packet.get('key')
            if not isinstance(key, str):
                return
            values = {key: packet.get('value')}
        reached = []
        for key, value in values.items():
            name = self.goal_keys.get(key)
            if name is None or type(value) is not int:
                continue
            if value == 30:  # Archipelago ClientStatus.CLIENT_GOAL
                self.open_goals.discard(name)
                reached.append(name)
            elif value in (0, 5, 10, 20):
                self.open_goals.add(name)
        if reached:
            with ap_console.connection(self.path) as conn:
                for name in reached:
                    record_goal(self.path, self.build_id, self.endpoint['id'], name,
                                transaction=conn, synchronized=baseline)

    def hint_snapshot(self, packet):
        if packet['cmd'] == 'Retrieved':
            snapshots = packet.get('keys')
            if self.hint_seen is None and isinstance(snapshots, dict) and self.hint_keys <= snapshots.keys():
                self.hint_seen = {identity for key in self.hint_keys for identity, _ in self.hint_entries(snapshots[key])}
            return
        if self.hint_seen is None or packet.get('key') not in self.hint_keys:
            return
        entries = dict(self.hint_entries(packet.get('value')))
        new = entries.keys() - self.hint_seen
        if not new:
            return
        with ap_console.connection(self.path) as conn:
            for identity in sorted(new):
                receiving, finding, location, item = identity
                key = hint_key(self.endpoint['id'], self.team, *identity)
                recipient, finder = self.players[receiving], self.players[finding]
                parts = [dict(text='[Hint]: '), dict(text=recipient['name'], player_slot=recipient['name']),
                         dict(text="'s "), dict(game=recipient['game'], kind='items', id=item), dict(text=' is at '),
                         dict(game=finder['game'], kind='locations', id=location), dict(text=' in '),
                         dict(text=finder['name'], player_slot=finder['name']), dict(text="'s World")]
                if entries[identity]:
                    parts.append(dict(text=' at ' + entries[identity]))
                ap_console.record(self.path, self.build_id, None, 'system',
                                  dict(parts=parts, public_type='Hint', hint_key=key, hint_recipient=recipient['name']), key,
                                  self.endpoint['id'], transaction=conn)
        self.hint_seen.update(new)

    def hint_entries(self, values):
        if not isinstance(values, list):
            return
        for hint in values:
            if not isinstance(hint, dict) or hint.get('class') != 'Hint':
                continue
            identity = tuple(hint.get(field) for field in ('receiving_player', 'finding_player', 'location', 'item'))
            if any(type(value) is not int for value in identity) or not all(slot in self.players for slot in identity[:2]):
                continue
            entrance = hint.get('entrance')
            yield identity, entrance[:2000] if isinstance(entrance, str) else ''

    def handle_command(self, text):
        raise ValueError('Die Rundenaufzeichnung kann keine Chatnachrichten oder Befehle senden.')


def enable(build, endpoint, actor, slot, password='', transport='auto'):
    now = time.time()
    with db.transaction() as conn:
        conn.execute('BEGIN IMMEDIATE')
        candidate = dict(build_id=build['id'],hosted_id=endpoint['id'],actor_id=actor,slot=slot)
        if not permitted(conn,candidate):
            raise ValueError('Die Rundenaufzeichnung benötigt einen eigenen Slot des Hosts in dieser laufenden Runde.')
        existing = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(build['id'],)).fetchone()
        if existing and existing['enabled'] and existing['lease_until']>now:
            active = worker(build['id'])
            if active and active.thread.is_alive() and active.state not in ('action_required','disconnected'):
                if active.user_id!=actor or active.slot_name!=slot:
                    raise ValueError('Bitte zuerst die bestehende Rundenaufzeichnung beenden.')
                return active
            if existing['lease_owner']!=ap_console.PROCESS_ID:
                raise ValueError('Die Rundenaufzeichnung läuft bereits in einem anderen Hub-Prozess.')
        conn.execute('''INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,transport,lease_owner,lease_until,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(build_id) DO UPDATE SET hosted_id=excluded.hosted_id,
            actor_id=excluded.actor_id,slot=excluded.slot,transport=excluded.transport,enabled=1,
            automatic=0,
            generation=console_recordings.generation+1,state='connecting',error='',password_required=0,
            lease_owner=excluded.lease_owner,lease_until=excluded.lease_until,updated_at=excluded.updated_at''',
            (build['id'],endpoint['id'],actor,slot,ap_console.secrets.token_hex(16),transport,ap_console.PROCESS_ID,now+LEASE_SECONDS,now))
        row = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(build['id'],)).fetchone()
    return ap_console.launch(Recorder(row,build,endpoint,password),identity(build['id']))


def disable(build_id):
    with _room_lock:
        with db.transaction() as conn:
            conn.execute("UPDATE console_recordings SET enabled=0,generation=generation+1,state='disconnected',error='',lease_until=0 WHERE build_id=?",(build_id,))
        current = worker(build_id)
        if current:
            current.close()


def ensure(build, endpoint, password=None, transport='auto', force=False):
    """Register/claim one room reader, without tying it to a browser login.

    The AP protocol requires a real slot even for Tracker clients. The service
    uses a seed-verified slot solely to read; user commands never reach it.
    """
    with _room_lock:
        active = worker(build['id'])
        if force and active and active.thread.is_alive():
            # Finish the old TCP/WebSocket handshake before claiming a new lease.
            # The worker must be able to publish its final state during this wait.
            active.close()
            active.thread.join(ap_console.CONNECT_TIMEOUT * 2 + ap_console.CLOSE_TIMEOUT)
            if active.thread.is_alive():
                raise ValueError("Die vorherige Textverbindung wird noch beendet. Bitte kurz warten.")
        now = time.time()
        with db.transaction() as conn:
            conn.execute('BEGIN IMMEDIATE')
            parent = conn.execute('SELECT created_by FROM sessions WHERE id=?',(build['session_id'],)).fetchone()
            snapshot = db.loads(build['snapshot'])
            slots = snapshot.get('slots', [])
            if not parent or not slots or build['completed_at'] or build['status']!='succeeded' or snapshot.get('race'):
                return None
            row = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(build['id'],)).fetchone()
            if row and row['lease_owner']!=ap_console.PROCESS_ID and row['lease_until']>now:
                return None
            same_room = row is not None and row['hosted_id'] == endpoint['id']
            saved_slot = row['slot'] if same_room and any(s['slot'] == row['slot'] for s in slots) else None
            host_slot = next((s['slot'] for s in slots if s['player_id'] == parent['created_by']), None)
            # Correct older readers that selected another player's slot. Keep a
            # valid fallback stable only when the host has no slot in this seed.
            selected_slot = host_slot or saved_slot or slots[0]['slot']
            changed = not same_room or not row['automatic'] or row['slot'] != selected_slot
            if same_room and not row['enabled'] and not force:
                return None
            if not changed and not force:
                if active and active.thread.is_alive():
                    return active
                if row['state']=='action_required':
                    return None
                if not active and row['lease_until']>now:
                    return None
            if changed or force:
                # Credentials for a previous room are never carried across endpoints.
                if same_room and not force:
                    transport = row['transport']
                    if password is None and active and active.endpoint['id'] == endpoint['id']:
                        password = active.password
                password_required = int(same_room and row['password_required'] and password is None)
                conn.execute('''INSERT INTO console_recordings(build_id,hosted_id,actor_id,slot,uuid,transport,automatic,password_required,updated_at)
                    VALUES (?,?,?,?,?,?,1,?,?) ON CONFLICT(build_id) DO UPDATE SET hosted_id=excluded.hosted_id,
                    actor_id=excluded.actor_id,slot=excluded.slot,transport=excluded.transport,automatic=1,
                    enabled=1,generation=console_recordings.generation+1,password_required=excluded.password_required,
                    state='connecting',error='',lease_owner='',lease_until=0,updated_at=excluded.updated_at''',
                    (build['id'],endpoint['id'],parent['created_by'],selected_slot,
                     ap_console.secrets.token_hex(16),transport,password_required,now))
                row = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(build['id'],)).fetchone()
            if not permitted(conn,row):
                return None
            if row['password_required'] and password is None:
                conn.execute("UPDATE console_recordings SET state='action_required',error=?,lease_until=0 WHERE build_id=?",
                             ('Der Host muss das Raumpasswort für die gemeinsame Liveansicht hinterlegen.',build['id']))
                return None
            conn.execute("UPDATE console_recordings SET state='connecting',lease_owner=?,lease_until=?,updated_at=? WHERE build_id=?",
                         (ap_console.PROCESS_ID,now+LEASE_SECONDS,now,build['id']))
            row = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(build['id'],)).fetchone()
        return ap_console.launch(Recorder(row,build,endpoint,password or ''),identity(build['id']))


def resume_due(automatic=False):
    """Resume leased readers; the supervisor also registers configured rounds."""
    if automatic:
        with db.transaction() as conn:
            builds = conn.execute("SELECT * FROM seed_builds WHERE status='succeeded' AND completed_at IS NULL").fetchall()
            endpoints = {row['build_id']:row for row in conn.execute('''SELECT * FROM hosted_rooms h WHERE
                h.id=(SELECT MAX(latest.id) FROM hosted_rooms latest WHERE latest.build_id=h.build_id)''')}
        for build in builds:
            if build['id'] in endpoints:
                try:
                    ensure(build,endpoints[build['id']])
                except ValueError:
                    continue  # Bounded pool; lease prevents a busy retry loop.
    with db.transaction() as conn:
        rows = conn.execute("""SELECT * FROM console_recordings WHERE enabled=1 AND state!='action_required'
            AND (automatic=0 OR ?=0)""", (int(automatic),)).fetchall()
    for previous in rows:
        current = worker(previous['build_id'])
        if current and current.thread.is_alive():
            continue
        now = time.time()
        with db.transaction() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(previous['build_id'],)).fetchone()
            if not row or not row['enabled'] or row['state']=='action_required' or (row['lease_owner']!=ap_console.PROCESS_ID and row['lease_until']>now):
                continue
            error = ('Die Rundenaufzeichnung wurde angehalten. Eigenen Slot, Berechtigung und Raum prüfen.' if not permitted(conn,row) else
                     'Für die Rundenaufzeichnung das Raumpasswort erneut eingeben. Es wird nicht gespeichert.' if row['password_required'] else '')
            if error:
                conn.execute("UPDATE console_recordings SET state='action_required',error=?,lease_until=0 WHERE build_id=?",(error,row['build_id']))
                continue
            conn.execute("UPDATE console_recordings SET state='connecting',lease_owner=?,lease_until=?,updated_at=? WHERE build_id=?",
                         (ap_console.PROCESS_ID,now+LEASE_SECONDS,now,row['build_id']))
            build = conn.execute('SELECT * FROM seed_builds WHERE id=?',(row['build_id'],)).fetchone()
            endpoint = conn.execute('SELECT * FROM hosted_rooms WHERE id=?',(row['hosted_id'],)).fetchone()
        try:
            ap_console.launch(Recorder(row,build,endpoint,''),identity(row['build_id']))
        except ValueError:
            # Bounded worker pool: leave the lease to expire rather than busy-loop.
            continue


def start_supervisor():
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _stop.clear()
        def run():
            while not _stop.is_set():
                try:
                    resume_due(automatic=True)
                except Exception:
                    ap_console._state_logger.exception('Recording supervisor failed')
                _stop.wait(5)
        _thread = threading.Thread(target=run,daemon=True,name='ap-recording-supervisor')
        _thread.start()


def status(build_id, endpoint):
    conn = db.get()
    row = conn.execute('SELECT * FROM console_recordings WHERE build_id=?',(build_id,)).fetchone()
    hosted_id = endpoint['id'] if endpoint else -1
    last = conn.execute("SELECT MAX(observed_at) AS at FROM console_events WHERE build_id=? AND hosted_id=? AND kind='items' AND user_id IS NULL",(build_id,hosted_id)).fetchone()['at']
    started = conn.execute('SELECT 1 FROM console_streams WHERE build_id=? AND hosted_id=? AND connected_at IS NOT NULL',(build_id,hosted_id)).fetchone()
    active = conn.execute("SELECT 1 FROM console_streams WHERE build_id=? AND hosted_id=? AND state='connected' AND heartbeat>?",(build_id,hosted_id,max(ap_console.PROCESS_STARTED,time.time()-15))).fetchone()
    if row and row['hosted_id'] != hosted_id:
        row = None
    current = worker(build_id)
    local = current and current.endpoint['id'] == hosted_id and current.thread.is_alive()
    state = current.state if local else row['state'] if row else 'not_started'
    if row and row['enabled'] and not active and not local and state in ('connected','authenticating'):
        state='reconnecting'
    return dict(state='active' if active else 'interrupted' if started else 'not_started',last_event=last,
                enabled=bool(row and row['enabled']),console_state=state,
                reader_name=ap_console.READER_NAME,
                automatic=bool(row and row['automatic']),
                error=i18n.t(row['error']) if row else '',password_required=bool(row and row['password_required']))
