"""Persistent console events, pagination and translated display."""
from contextlib import contextmanager
import re
import sqlite3
import time
from hub import db, i18n, rounds
from hub.integrations.console_commands import COMMANDS

_TEXT_CLIENT_PRESENCE = re.compile(
    r"(?: has joined\.| has stopped viewing the game\.) Client\(\d+\.\d+\.\d+\), \['TextOnly'\]\.$"
)
ITEM_RECORDING_GAP = 'Itemaufzeichnung unterbrochen. Während der Lücke können Sendungen fehlen.'
_TECHNICAL_NOTICES = (
    'Itemaufzeichnung gestartet. Frühere Sendungen sind möglicherweise unvollständig.',
    ITEM_RECORDING_GAP,
    'Itemaufzeichnung fortgesetzt. Eine mögliche Lücke ist nicht vollständig rekonstruierbar.',
    'Itemaufzeichnung fortgesetzt. Die vorherige Lücke ist nicht vollständig rekonstruierbar.',
    'Textverbindung wiederhergestellt. Empfangsliste und Checks werden synchronisiert. Belegte Empfänge werden ergänzt; ein vollständiger Verlauf lässt sich daraus nicht rekonstruieren.',
    'Beim Verbindungsaufbau konnten nicht alle öffentlichen Meldungen aufgezeichnet werden.',
    'Archipelago hat einen neuen Port gemeldet. Die Textkonsole verbindet sich automatisch neu.',
    'Textverbindung unterbrochen. Automatische Wiederverbindung; während der Lücke können Itemmeldungen fehlen.',
    'Textserver vorübergehend nicht erreichbar. Weitere Versuche folgen automatisch.',
    'Textverbindung beendet. Spielclient und WebHost-API werden separat betrieben.',
)
_TECHNICAL_SCOPE = f"""kind='system' AND (
    json_extract(payload,'$.connection_role') IS 'reader'
    OR (json_extract(payload,'$.origin') IS 'hub'
        AND COALESCE(json_extract(payload,'$.text'), '') IN ({','.join('?' for _ in _TECHNICAL_NOTICES)}))
)"""

def migrate():
    with db.transaction() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS console_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL, payload TEXT NOT NULL, observed_at REAL NOT NULL,
            event_key TEXT, hosted_id INTEGER REFERENCES hosted_rooms(id) ON DELETE CASCADE,
            UNIQUE(build_id,event_key)
        );
        CREATE INDEX IF NOT EXISTS console_event_build ON console_events(build_id,id);
        CREATE TABLE IF NOT EXISTS console_packages(
            build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
            game TEXT NOT NULL, items TEXT NOT NULL, locations TEXT NOT NULL, updated_at REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(build_id,game)
        );
        CREATE TABLE IF NOT EXISTS console_streams(
            id TEXT PRIMARY KEY, build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
            hosted_id INTEGER NOT NULL REFERENCES hosted_rooms(id) ON DELETE CASCADE,
            state TEXT NOT NULL, heartbeat REAL NOT NULL, connected_at REAL, last_contact REAL
        );
        CREATE INDEX IF NOT EXISTS console_stream_scope ON console_streams(build_id,hosted_id,state);
        CREATE TABLE IF NOT EXISTS console_slot_colors(
            build_id INTEGER NOT NULL REFERENCES seed_builds(id) ON DELETE CASCADE,
            slot TEXT NOT NULL,
            color INTEGER NOT NULL CHECK(color BETWEEN 1 AND 8),
            PRIMARY KEY(build_id,slot)
        );
        """)
        if "hosted_id" not in {r["name"] for r in conn.execute("PRAGMA table_info(console_events)")}:
            conn.execute("ALTER TABLE console_events ADD COLUMN hosted_id INTEGER REFERENCES hosted_rooms(id) ON DELETE CASCADE")
        if "updated_at" not in {r["name"] for r in conn.execute("PRAGMA table_info(console_packages)")}:
            conn.execute("ALTER TABLE console_packages ADD COLUMN updated_at REAL NOT NULL DEFAULT 0")
        conn.execute('''CREATE INDEX IF NOT EXISTS console_delivery_identity ON console_events(
            build_id,hosted_id,kind,json_extract(payload,'$.sender'),json_extract(payload,'$.recipient'),
            json_extract(payload,'$.location_id'),json_extract(payload,'$.item_id'))''')
        conn.execute("""CREATE INDEX IF NOT EXISTS console_sync_batch ON console_events(
            build_id,json_extract(payload,'$.sync_batch')) WHERE kind='items'""")


@contextmanager
def connection(path):
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def record(path, build_id, user_id, kind, payload, key=None, hosted_id=None, *, transaction=None, observed_at=None):
    if transaction is None:
        with connection(path) as conn:
            return record(path,build_id,user_id,kind,payload,key,hosted_id,transaction=conn,observed_at=observed_at)
    # Pagination bounds HTTP responses, not the persistent event history.
    return transaction.execute("INSERT OR IGNORE INTO console_events(build_id,user_id,kind,payload,observed_at,event_key,hosted_id) VALUES (?,?,?,?,?,?,?)",
                               (build_id,user_id,kind,db.dumps(payload),time.time() if observed_at is None else observed_at,key,hosted_id)).rowcount


def record_goal(path, build_id, hosted_id, slot, *, transaction=None, synchronized=False):
    return record(path, build_id, None, 'system',
                  dict(origin='hub', text='{v0} hat das Spielziel erreicht.', values={'v0': slot},
                       public_type='Goal', player_slot=slot, synchronized=synchronized),
                  f'goal:{hosted_id}:{slot}', hosted_id, transaction=transaction)


def observed_goals(build_id):
    return {row['slot'] for row in db.query("""SELECT DISTINCT json_extract(payload,'$.player_slot') AS slot
        FROM console_events WHERE build_id=? AND hosted_id IS NOT NULL AND user_id IS NULL
        AND kind='system' AND json_extract(payload,'$.public_type')='Goal'""", (build_id,))}


def catalog(conn, build_id):
    return {row["game"]: {"items": db.loads(row["items"]), "locations": db.loads(row["locations"])}
            for row in conn.execute("SELECT * FROM console_packages WHERE build_id=?", (build_id,))}


def named(packages, game, kind, identifier):
    return packages.get(game, {}).get(kind, {}).get(str(identifier), f"{'Item' if kind == 'items' else 'Check'} #{identifier}")


def render_payload(payload, packages):
    if payload.get("type") == "item":
        item = named(packages, payload["recipient_game"], "items", payload["item_id"])
        check = named(packages, payload["sender_game"], "locations", payload["location_id"])
        return f"{payload['sender']} → {payload['recipient']}: {item} · {check} ({payload['sender_game']})"
    if "parts" in payload:
        return "".join(named(packages, part["game"], part["kind"], part["id"]) if "kind" in part
                       else i18n.t('Spieler #{v0}',v0=part['fallback_player']) if 'fallback_player' in part
                       else part["text"] for part in payload["parts"])[:12000]
    return payload.get("text", "")


def display_payload(payload, packages):
    text = render_payload(payload, packages)
    if payload.get('origin') != 'hub':
        return text
    if payload.get('type') == 'help':
        return '\n'.join(command + ' – ' + i18n.t(description) for command, description in COMMANDS)
    if 'values' in payload:
        values = dict(payload['values'])
        for name in payload.get('number_values', []):
            values[name] = i18n.format_number(values[name])
        text = i18n.t(payload['text'], **values)
        if payload.get('lines'):
            text += '\n' + '\n'.join(payload['lines'])
        if payload.get('truncated'):
            text += '\n' + i18n.t('Bitte mit einem Filter eingrenzen.')
        return text
    first, separator, rest = text.partition('\n')
    return i18n.t(first) + (separator + rest if separator else '')


def identities(build_id):
    conn = db.get()
    build = conn.execute('SELECT snapshot FROM seed_builds WHERE id=?',(build_id,)).fetchone()
    if not build:
        return []
    users = {row['id']:row['username'] for row in conn.execute("""SELECT id,username FROM users
        WHERE id IN (SELECT json_extract(value,'$.player_id') FROM json_each(NULLIF(?, ''), '$.slots'))""",
        (build['snapshot'],))}
    slots = db.loads(build['snapshot']).get('slots', [])
    colors = rounds.player_colors(slots)
    return [dict(slot=slot['slot'],game=slot['game_name'],user_id=slot.get('player_id'),
                 username=users.get(slot.get('player_id'),''),anchor=f'console-player-{index}',
                 color=colors.get(slot['slot']))
            for index,slot in enumerate(slots)]


def technical_events(build_id, user_id):
    rows = db.query(f"""SELECT payload,observed_at FROM console_events
        WHERE build_id=? AND (user_id IS NULL OR user_id=?) AND ({_TECHNICAL_SCOPE})
        ORDER BY id DESC LIMIT 12""", (build_id, user_id, *_TECHNICAL_NOTICES))
    result = []
    for row in rows:
        payload = db.loads(row['payload'])
        text = payload.get('text')
        if payload.get('connection_role') == 'reader':
            text = ('Gemeinsamer Hintergrundleser verbunden.' if payload.get('public_type') == 'Join'
                    else 'Gemeinsamer Hintergrundleser getrennt.')
        result.append(dict(text=i18n.t(text), at=row['observed_at']))
    return result


def stream_text(kind, payload, packages):
    if kind == 'items' and payload.get('type') == 'item':
        return (payload['sender'] + ' → ' + payload['recipient'] + ' · '
                + named(packages, payload['recipient_game'], 'items', payload['item_id']))
    if kind == 'system' and payload.get('public_type') == 'Goal':
        return i18n.t('{v0} hat das Spielziel erreicht.', v0=payload.get('player_slot', ''))
    if kind == 'chat':
        return (''.join(part.get('text', '') for part in payload['parts'])[:12000]
                if 'parts' in payload else payload.get('text', ''))
    return ''


def events(build_id, user_id, after=0, kind="all", before=0, *, players=None, query='', live_only=False,
           stream=False, show_chat=True, hints='none', quiet=False):
    conn = db.get()
    args = [build_id, user_id, *_TECHNICAL_NOTICES]
    scope = f"build_id=? AND (user_id IS NULL OR user_id=?) AND NOT ({_TECHNICAL_SCOPE})"
    if quiet and kind in ('all', 'chat') and not query:
        # Filter before pagination, including structured chat from older readers.
        scope += """ AND kind!='sent'
            AND COALESCE(json_extract(payload,'$.public_type'),'') != 'CommandResult'
            AND COALESCE(json_extract(payload,'$.message_type'),'') != 'CommandResult'
            AND NOT (kind='system' AND json_type(payload,'$.lines') IS NOT NULL)
            AND NOT (kind='chat' AND lower(trim(COALESCE(json_extract(payload,'$.parts[1].text'),
                json_extract(payload,'$.parts[0].text'),json_extract(payload,'$.text'),''), ': ')) IN ('!status','/status'))"""
    if stream:
        scope += """ AND user_id IS NULL AND (kind='items' AND json_extract(payload,'$.type')='item'
                    OR kind='system' AND json_extract(payload,'$.public_type')='Goal'"""
        scope += " OR kind='chat')" if show_chat else ')'
    endpoint = conn.execute("SELECT id FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1", (build_id,)).fetchone()
    if not query:
        scope += " AND (hosted_id IS NULL OR hosted_id=?)"
        args.append(endpoint["id"] if endpoint else -1)
    scope += """ AND (user_id IS NULL OR NOT EXISTS (
        SELECT 1 FROM console_events AS shared WHERE shared.build_id=console_events.build_id
        AND shared.event_key=json_extract(console_events.payload,'$.hint_key') AND shared.user_id IS NULL))"""
    players = identities(build_id) if players is None else players
    own=[player['slot'] for player in players if player['user_id']==user_id]
    if not stream and hints != 'all':
        is_hint = """(json_extract(payload,'$.public_type') IS 'Hint'
            OR json_extract(payload,'$.message_type') IS 'Hint'
            OR json_extract(payload,'$.hint_key') IS NOT NULL)"""
        scope += f" AND (NOT {is_hint}"
        if hints == 'own' and own:
            # Previously journaled structured AP hints use the recipient player-ID
            # part after the prefix. Require a structured key and placement parts.
            legacy = """CASE WHEN json_extract(payload,'$.hint_key') IS NOT NULL
                AND json_extract(payload,'$.parts[3].kind')='items'
                AND json_extract(payload,'$.parts[5].kind')='locations'
                THEN json_extract(payload,'$.parts[1].player_slot') END"""
            scope += f" OR COALESCE(json_extract(payload,'$.hint_recipient'),{legacy}) IN ({','.join('?' for _ in own)})"
            args.extend(own)
        scope += ")"
    if kind in ('for_me','from_me','others'):
        names=','.join('?' for _ in own) or 'NULL'
        scope += " AND kind='items' AND json_extract(payload,'$.type')='item'"
        if not own:
            scope += ' AND 0' if kind!='others' else ''
        elif kind=='others':
            scope += f" AND json_extract(payload,'$.recipient') NOT IN ({names}) AND json_extract(payload,'$.sender') NOT IN ({names})"
            args.extend(own+own)
        else:
            field='recipient' if kind=='for_me' else 'sender'
            scope += f" AND json_extract(payload,'$.{field}') IN ({names})"
            args.extend(own)
    elif kind != "all":
        scope += " AND kind=?"
        args.append(kind)
    if live_only:
        scope += " AND (kind<>'items' OR json_extract(payload,'$.source') IS NOT 'received_items')"
    if query:
        packages = catalog(conn, build_id)
        conn.create_function('console_search', 2, lambda kind, raw: (stream_text(kind, db.loads(raw), packages)
            if stream else display_payload(db.loads(raw), packages)).casefold())
        scope += ' AND instr(console_search(kind,payload),?)>0'
        args.append(query.casefold())
    if after:
        rows = conn.execute(f"SELECT * FROM console_events WHERE {scope} AND id>? ORDER BY id LIMIT 100", (*args, after)).fetchall()
    elif before:
        rows = list(reversed(conn.execute(f"SELECT * FROM console_events WHERE {scope} AND id<? ORDER BY id DESC LIMIT 100", (*args, before)).fetchall()))
    else:
        rows = list(reversed(conn.execute(f"SELECT * FROM console_events WHERE {scope} ORDER BY id DESC LIMIT 100", args).fetchall()))
    if not rows:
        return []
    packages = catalog(conn, build_id)
    payloads = [db.loads(row['payload']) for row in rows]
    if stream:
        return [dict(id=row['id'], kind=row['kind'], at=row['observed_at'], visibility='team',
                     text=stream_text(row['kind'], payload, packages),
                     source=payload.get('source') if row['kind'] == 'items' else None,
                     packet_type='Goal' if row['kind'] == 'system' else None)
                for row, payload in zip(rows, payloads)]
    batches = {payload['sync_batch'] for payload in payloads if payload.get('sync_batch')}
    batch_sizes = {}
    if batches and not query:
        batch_id = "json_extract(payload,'$.sync_batch')"
        placeholders = ','.join('?' for _ in batches)
        batch_sizes = {row['batch']: row for row in conn.execute(
            f"""SELECT {batch_id} AS batch, COUNT(*) AS count, MIN(id) AS first_id
                FROM console_events WHERE {scope} AND kind='items' AND {batch_id} IN ({placeholders})
                GROUP BY {batch_id}""", (*args, *batches))}
    result = []
    for row, payload in zip(rows, payloads):
        text=display_payload(payload,packages)
        entry = dict(id=row["id"], kind=row["kind"], at=row["observed_at"], text=text,
                     visibility="team" if row["user_id"] is None else "personal")
        if payload.get('public_type') in ('Join', 'Part') and _TEXT_CLIENT_PRESENCE.search(text):
            # Older Hub readers and external TextOnly clients have identical wire identities.
            entry['connection_role'] = 'text_client'
            entry['server_text'] = text
            entry['text'] = (i18n.t('Archipelago-Textclient verbunden.') if payload['public_type'] == 'Join'
                             else i18n.t('Archipelago-Textclient getrennt.'))
        if row['user_id'] is not None:
            actor = next((p for p in players if p['user_id']==row['user_id'] and p['slot']==payload.get('actor_slot')),None)
            entry['actor'] = actor
        packet_type = payload.get('message_type') or payload.get('public_type')
        if packet_type:
            entry['packet_type'] = packet_type
        if payload.get('hint_key'):
            entry['hint_key'] = payload['hint_key']
        if payload.get("type") == "item":
            entry['flags'] = payload.get('flags')
            entry['source'] = payload.get('source', 'live')
            entry['found_at'] = None  # AP ItemSend and ReceivedItems carry no check timestamp.
            if entry['source'] == 'received_items':
                entry['synchronized_at'] = row['observed_at']
                if batch := batch_sizes.get(payload.get('sync_batch')):
                    entry.update(sync_batch=batch['batch'], sync_count=batch['count'], sync_first=batch['first_id'])
            entry['receipt_index'] = payload.get('receipt_index')
            if payload.get('receipt_observed_at'):
                entry['receipt_observed_at'] = payload['receipt_observed_at']
            entry['for_me'],entry['from_me']=payload['recipient'] in own,payload['sender'] in own
            entry["delivery"] = dict(item_id=payload["item_id"], item=named(packages,payload["recipient_game"],"items",payload["item_id"]),
                sender=dict(name=payload["sender"],game=payload["sender_game"]),
                recipient=dict(name=payload["recipient"],game=payload["recipient_game"]),
                location=dict(id=payload["location_id"],name=named(packages,payload["sender_game"],"locations",payload["location_id"])))
        result.append(entry)
    return result


def supplied_causes(build_id, pending):
    # A duplicate bounce can supply a cause after the original row passed the cursor.
    ids = [key for key in pending[:100] if key.isascii() and key.isdigit() and len(key) <= 19]
    if not ids:
        return {}
    placeholders = ','.join('?' for _ in ids)
    rows = db.query(f'''SELECT id, cause FROM deathlink_events WHERE build_id=?
                        AND id IN ({placeholders}) AND cause IS NOT NULL''', (build_id, *ids))
    return {str(row['id']): row['cause'] for row in rows if row['cause']}


def deathlink_messages(build_id, after=0, before=0, query='', *, stream=False):
    """Read the existing DeathLink journal; never create a second event record."""
    scope, args = 'build_id=?', [build_id]
    conn = db.get()
    if query:
        conn.create_function('console_casefold', 1, lambda value: (value or '').casefold())
        text = "COALESCE(slot,'')" if stream else "source || ' ' || COALESCE(slot,'') || ' ' || COALESCE(cause,'')"
        scope += f" AND instr(console_casefold('DeathLink ' || {text}),?)>0"
        args.append(query.casefold())
    if after:
        scope += ' AND id>?'
        args.append(after)
    elif before:
        scope += ' AND id<?'
        args.append(before)
    rows = conn.execute(f"SELECT * FROM deathlink_events WHERE {scope} ORDER BY id {'ASC' if after else 'DESC'} LIMIT 100", args).fetchall()
    if not after:
        rows = list(reversed(rows))
    if stream:
        return [dict(id=row['id'], kind='deathlinks', at=row['observed_at'], visibility='team',
                     text='DeathLink' + (' · ' + row['slot'] if row['slot'] else '')) for row in rows]
    return [dict(id=row['id'], kind='deathlinks', at=row['observed_at'],
                 text='DeathLink · ' + (row['slot'] or row['source']) + (': ' + row['cause'] if row['cause'] else ''),
                 visibility='team', player=row['slot'], death_time=row['death_time'], has_cause=bool(row['cause'])) for row in rows]
