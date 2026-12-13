"""Authenticated, CSRF-protected API for the Archipelago TextOnly console."""
import queue

from flask import Blueprint, abort, current_app, g, jsonify, make_response, render_template, request, session
from werkzeug.exceptions import HTTPException

from . import ap_console, auth, config, db, live_routes, live_store, i18n, recording, connection_diagnostics, mvp, rounds
from .services.console_journal import identities, deathlink_messages, supplied_causes, technical_events
from .services import round_cooperation, round_recap, round_visits

bp = Blueprint("console", __name__)
PREFIX = "/sessions/<int:sid>/builds/<int:build_id>/console"


@bp.errorhandler(HTTPException)
def api_error(error):
    if error.code == 401:
        return auth.login_required_response()
    if request.path.endswith("/console"):
        return error
    return jsonify(error=i18n.http_error(error)), error.code


def access(sid, build_id, mutate=False):
    room, build = live_routes.access(sid, build_id)
    metadata = db.loads(build["snapshot"])
    if metadata.get("race"):
        abort(403, "Im Race-Modus sind Itemprotokoll und Konsolen-Hinweise gesperrt.")
    if mutate and build["completed_at"]:
        abort(409, "Diese Runde ist abgeschlossen. Das gespeicherte Protokoll bleibt lesbar.")
    own = [s for s in metadata.get("slots", []) if s.get("player_id") == g.user["id"]]
    return room, build, own


def client(build_id):
    return ap_console.current(build_id, g.user["id"], auth.digest(session["auth_token"]))


def start(build, own, form, managed=False, endpoint=None):
    if not own:
        abort(403, "Nur Spieler mit eigenem Slot können die Textkonsole verbinden.")
    slot = form.get("slot") or (own[0]["slot"] if managed or len(own) == 1 else "")
    if slot not in {s["slot"] for s in own}:
        abort(403, "Du kannst dich nur mit deinem eigenen Spielslot verbinden.")
    endpoint = endpoint or db.query("SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1", (build["id"],), one=True)
    if not endpoint:
        abort(409, "Der Host muss zuerst Serveradresse und Port für diesen Seed speichern.")
    transport = form.get("transport", "auto")
    if transport not in ("auto", "ws", "wss"):
        abort(400, "Bitte Automatisch, WS oder WSS auswählen.")
    password = form.get("password", "")
    if len(password) > 1024:
        abort(400, "Das Raumpasswort ist zu lang.")
    current = client(build["id"])
    if not managed and current and current.state in ("connecting", "authenticating", "connected", "reconnecting", "temporarily_unavailable"):
        if current.slot_name == slot and current.endpoint["id"] == endpoint["id"]:
            return current
        abort(409, "Bitte zuerst die bestehende Textverbindung trennen.")
    try:
        return ap_console.start(build, g.user["id"], auth.digest(session["auth_token"]), endpoint,
                                slot, password, {"auto": None, "ws": False, "wss": True}[transport],managed=managed)
    except ValueError as exc:
        abort(409, str(exc))


def automatic_client(build, own, slot=''):
    """Resolve identity and credentials server-side, scoped to one frozen endpoint."""
    if not own or (slot and slot not in {value['slot'] for value in own}):
        abort(403,'Du kannst dich nur mit deinem eigenen Spielslot verbinden.')
    endpoint=db.query('SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1',(build['id'],),one=True)
    if not endpoint:
        abort(409,'Der Host muss zuerst Serveradresse und Port für diesen Seed speichern.')
    reader=recording.worker(build['id'])
    if reader and reader.endpoint['id']!=endpoint['id']:
        reader=None
    row=db.query('SELECT password_required,transport FROM console_recordings WHERE build_id=? AND hosted_id=?',
                 (build['id'],endpoint['id']),one=True)
    if row and row['password_required'] and (not reader or not reader.password):
        abort(409,'Der Host muss das Raumpasswort für die gemeinsame Liveansicht hinterlegen.')
    form=dict(slot=slot,transport=row['transport'] if row else 'auto',password=reader.password if reader and reader.password else '')
    return start(build,own,form,managed=True,endpoint=endpoint)


def state(value):
    return dict(state=value.state if value else "disconnected", error=i18n.t(value.error) if value else "",
                slot=value.slot_name if value else None, transport=value.transport if value else None,
                last_contact=value.last_contact if value else None,
                connected_at=value.connected_at if value else None,
                next_retry_at=value.next_retry_at if value else None,
                retry_attempt=value.retry_attempt if value else 0,
                reason=value.reason if value else "not_started")


@bp.route(PREFIX)
def page(sid, build_id):
    room, build, own = access(sid, build_id)
    popout = request.args.get("popout") == "1"
    stream = popout and request.args.get('stream') == '1'
    if not popout:
        live_routes.open_room(build)
    endpoint = db.query("SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1", (build_id,), one=True)
    snapshot = db.loads(build['snapshot'])
    navigation = ({} if popout else rounds.navigation(
        room, build, 'play', snapshot, mvp._build_distribution(build, snapshot), live_access=True))
    html = render_template("console_popout.html" if popout else "console.html",
                           room=room, build=build, own=[] if stream else own, endpoint=None if stream else endpoint,
                           console_popout=popout, stream=stream,
                           commands=ap_console.COMMANDS, archived=bool(build["completed_at"]), **navigation)
    if not popout:
        return html
    response = make_response(html)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    return response


def _notices(build, own):
    build_id = build['id']
    high = round_visits.heads(build_id, g.user['id'])
    prefs = round_visits.preferences(g.user)
    categories = set(round_visits.CATEGORIES)
    if build_id not in session.get('progression_spoilers', []):
        categories -= {'checks', 'requests'}
    notices = dict(notice_cursor=high, notice_events=[], notice_preferences=prefs,
                   notice_allowed=sorted(categories))
    if prefs and request.args.get('notice_events') is not None:
        try:
            low = {key: int(request.args.get('notice_' + key, 0)) for key in ('events', 'deaths')}
            low['analysis'] = float(request.args.get('notice_analysis', 0))
            if any(not 0 <= low[key] < 2**63 for key in low):
                raise ValueError()
            low = {key: min(low[key], high[key]) for key in low}
        except ValueError:
            abort(400, 'Ungültiger Protokoll-Cursor.')
        categories &= {key for key, channels in prefs.items() if any(channels.values())}
        if categories:
            recent = round_visits.journal(build, own, g.user['id'], low, high, categories)
            notices.update(notice_events=recent['events'], notice_cursor=recent['cursor'])
    return notices


@bp.route(PREFIX + "/data")
def data(sid, build_id):
    _, build, own = access(sid, build_id)
    try:
        after = int(request.args.get("after", "0"))
        before = int(request.args.get("before", "0"))
        death_after = int(request.args.get('death_after', '0'))
        death_before = int(request.args.get('death_before', '0'))
        if death_after < 0 or death_before < 0 or (death_after and death_before):
            raise ValueError()
        if after < 0 or before < 0 or (after and before):
            raise ValueError()
    except ValueError:
        abort(400, "Ungültiger Protokoll-Cursor.")
    kind = request.args.get("kind", "all")
    if kind not in ("all", "items", "chat", "system", "sent", "for_me", "from_me", "others", "deathlinks"):
        abort(400)
    source = request.args.get('source', 'all')
    if source not in ('all', 'live'):
        abort(400)
    query = request.args.get('q', '').strip()
    if len(query) > 100:
        abort(400)
    stream = request.args.get('stream') == '1'
    if stream and kind not in ('all', 'items', 'chat', 'system', 'deathlinks'):
        abort(400)
    if not stream and request.args.get('notices_only') == '1':
        notices = _notices(build, own) if not build['completed_at'] else {}
        response = jsonify(viewer_id=g.user['id'], **notices)
        response.headers['Cache-Control'] = 'no-store'
        return response
    # Read invalidation metadata first: a package arriving during event rendering
    # must trigger a reload next time, rather than permanently caching raw IDs.
    catalog_version = db.query("SELECT COALESCE(MAX(updated_at),0) AS version FROM console_packages WHERE build_id=?", (build_id,), one=True)["version"]
    endpoint = db.query("SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1",(build_id,),one=True)
    if stream:
        rows = ap_console.events(build_id, None, after, kind, before, players=[], query=query,
                                live_only=source == 'live', stream=True, quiet=True, show_chat=request.args.get('chat') != '0')
        deaths = deathlink_messages(build_id, death_after, death_before, query, stream=True) if kind in ('all', 'deathlinks') else []
        shared = recording.status(build_id, endpoint)
        dashboard = {}
        if request.args.get('dashboard') == '1':
            version, overview = round_recap.companion(build, endpoint)
            dashboard['dashboard_version'] = version
            if request.args.get('dashboard_version') != version:
                dashboard['dashboard'] = overview
        return jsonify(viewer_id=g.user['id'], stream=True, events=rows, cursor=rows[-1]['id'] if rows else after,
                       deathlinks=deaths, deathlink_cursor=deaths[-1]['id'] if deaths else death_after,
                       catalog_version=f"{endpoint['id'] if endpoint else ''}:{catalog_version}",
                       room_connection={'state': shared['console_state'] if endpoint else 'disconnected'},
                       stream_tasks=round_cooperation.stream_tasks(build_id), limit=100, **dashboard)
    linked = live_store.current(build_id)
    if linked and not build['completed_at']:
        live_routes.collector()
    players = identities(build_id)
    hints = round_visits.hint_preference(g.user)
    rows = ap_console.events(build_id, g.user["id"], after, kind, before, players=players, query=query,
                             live_only=source == 'live', hints=hints, quiet=request.args.get('quiet') == '1')
    deaths = deathlink_messages(build_id, death_after, death_before, query) if kind in ('all', 'deathlinks') else []
    if not current_app.testing and not build['completed_at']:
        recording.start_supervisor()
    shared = recording.status(build_id,endpoint)
    reader = recording.worker(build_id)
    if not endpoint or (reader and reader.endpoint['id'] != endpoint['id']):
        reader = None
    room_state = state(reader)
    if not reader:
        room_state.update(state=shared['console_state'] if shared['enabled'] else 'disconnected',error=shared['error'])
    personal = state(client(build_id))
    room_start = live_routes.start_status(build)
    web = connection_diagnostics.webhost(build)
    slot_status = connection_diagnostics.slot_status(build, endpoint, g.user['id'])
    diagnosis = (connection_diagnostics.assessment(build, endpoint, g.user['id'], room_start,
                 personal=personal, web=web, reader=room_state, shared=shared)
                 if request.args.get('diagnosis') == '1' else None)
    dashboard = {}
    if request.args.get('dashboard') == '1':
        version, overview = round_recap.companion(build, endpoint)
        dashboard = dict(dashboard_version=version)
        if request.args.get('dashboard_version') != version:
            dashboard['dashboard'] = overview
    notices = _notices(build, own) if request.args.get('notices') == '1' and not build['completed_at'] else {}
    response = jsonify(**personal, viewer_id=g.user["id"], hints=hints,
                   room_connection=room_state, room_start=room_start, slot_status=slot_status, diagnosis=diagnosis,
                   game_client_connection=slot_status.get(personal['slot'], {}).get('state', 'unknown'),
                   players=players, events=rows, cursor=rows[-1]["id"] if rows else after,
                   deathlinks=deaths, deathlink_cursor=deaths[-1]['id'] if deaths else death_after,
                   supplied_causes=supplied_causes(build_id, request.args.getlist('pending_death')),
                   catalog_version=catalog_version, endpoint_id=endpoint["id"] if endpoint else None,
                   server=dict(host=endpoint["host"], port=endpoint["port"], room_url=endpoint["room_url"],
                               auto_port=bool(linked and linked["auto_host"] and not build['completed_at'])) if endpoint else None,
                   recording=shared,webhost=web,
                   technical_events=technical_events(build_id, g.user['id']) if request.args.get('technical') != '0' else [],
                   limit=100, journal_limit=None, **dashboard, **notices)
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.route(PREFIX + '/personal', methods=['GET', 'POST'])
def personal(sid, build_id):
    action = request.form.get('action') if request.method == 'POST' else None
    _, build, own = access(sid, build_id, mutate=request.method == 'POST' and action not in ('hints', 'preferences'))
    uid = g.user['id']
    if request.method == 'POST':
        if action == 'preferences':
            return jsonify(preferences=round_visits.save_preferences(uid, request.form))
        if action == 'hints':
            return jsonify(hints=round_visits.save_hint_preference(uid, request.form.get('mode')))
    if not own:
        abort(403)
    if request.method == 'POST':
        if request.form.get('action') != 'seen':
            abort(400)
        round_visits.mark_seen(build_id, uid, request.form.get('acknowledgement', ''))
        return jsonify(ok=True)
    endpoint = db.query('SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1', (build_id,), one=True)
    return jsonify(round_visits.summary(build, own, uid, endpoint, spoilers=build_id in session.get('progression_spoilers', [])))


@bp.route(PREFIX + '/recording/start', methods=['POST'])
def recording_start(sid, build_id):
    room, build, own = access(sid,build_id,mutate=True)
    if not live_routes.mvp._manager(room):
        abort(403)
    if request.form.get('automatic')=='1':
        endpoint = db.query('SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1',(build_id,),one=True)
        if not endpoint:
            abort(409,'Der Host muss zuerst Serveradresse und Port für diesen Seed speichern.')
        transport,password = request.form.get('transport','auto'),request.form.get('password','')
        if transport not in ('auto','ws','wss') or len(password)>1024:
            abort(400,'Ungültige Verbindungseinstellungen für die Rundenaufzeichnung.')
        limited=auth.consume_attempt('console-connect',str(g.user['id']),30)
        if limited:
            return limited
        try:
            recording.ensure(build,endpoint,password,transport,force=True)
        except ValueError as exc:
            abort(409,str(exc))
        if not current_app.testing:
            recording.start_supervisor()
        return jsonify(recording=recording.status(build_id,endpoint)),202
    if request.form.get('consent')!='1':
        abort(400,'Bitte die Aufzeichnung über deinen eigenen Slot ausdrücklich bestätigen.')
    slot = request.form.get('slot','')
    if slot not in {s['slot'] for s in own}:
        abort(403,'Die Rundenaufzeichnung benötigt einen eigenen Slot des Hosts in dieser laufenden Runde.')
    endpoint = db.query('SELECT * FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1',(build_id,),one=True)
    if not endpoint:
        abort(409,'Der Host muss zuerst Serveradresse und Port für diesen Seed speichern.')
    transport,password = request.form.get('transport','auto'),request.form.get('password','')
    if transport not in ('auto','ws','wss') or len(password)>1024:
        abort(400,'Ungültige Verbindungseinstellungen für die Rundenaufzeichnung.')
    limited=auth.consume_attempt('console-connect',str(g.user['id']),30)
    if limited:
        return limited
    try:
        recording.enable(build,endpoint,g.user['id'],slot,password,transport)
    except ValueError as exc:
        abort(409,str(exc))
    if not current_app.testing:
        recording.start_supervisor()
    return jsonify(recording=recording.status(build_id,endpoint)),202


@bp.route(PREFIX + '/recording/stop', methods=['POST'])
def recording_stop(sid, build_id):
    room,_,_ = access(sid,build_id)
    if not live_routes.mvp._manager(room):
        abort(403)
    recording.disable(build_id)
    return jsonify(accepted=True)


@bp.route(PREFIX + "/commands")
def commands(sid, build_id):
    access(sid, build_id)
    return jsonify(commands=[dict(command=cmd, description=i18n.t(description)) for cmd, description in ap_console.COMMANDS])


@bp.route(PREFIX + "/connect", methods=["POST"])
def connect(sid, build_id):
    _, build, own = access(sid, build_id, mutate=True)
    limited = auth.consume_attempt("console-connect", str(g.user["id"]), 30)
    if limited:
        return limited
    return jsonify(**state(start(build, own, request.form))), 202


@bp.route(PREFIX + "/disconnect", methods=["POST"])
def disconnect(sid, build_id):
    access(sid, build_id)
    current = client(build_id)
    if current:
        current.close()
    return jsonify(state="disconnected", error="")


@bp.route(PREFIX + "/command", methods=["POST"])
def command(sid, build_id):
    _, build, own = access(sid, build_id, mutate=True)
    if not own:
        abort(403, "Nur Spieler mit eigenem Slot können Befehle senden.")
    slot = request.form.get('slot', '')
    if slot and slot not in {value['slot'] for value in own}:
        abort(403, 'Du kannst dich nur mit deinem eigenen Spielslot verbinden.')
    text = request.form.get("text", "").strip()
    if not text or len(text) > 500 or any(ord(c) < 32 or ord(c) == 127 for c in text):
        abort(400, "Bitte eine einzelne Nachricht mit höchstens 500 Zeichen eingeben.")
    limited = auth.consume_attempt("console-command", str(g.user["id"]), 150)
    if limited:
        return limited
    verb = text.partition(" ")[0].lower()
    allowed = {c.split(" ", 1)[0] for c, _ in ap_console.COMMANDS} | {"/exit"}
    if verb.startswith("/") and verb not in allowed:
        abort(400, "Unbekannter Befehl. Mit /help siehst du die unterstützten Befehle.")
    if verb.startswith("!") and verb not in ap_console.SERVER_COMMANDS:
        abort(400, "Dieser Serverbefehl wird in der Webkonsole nicht unterstützt. Verwende /help oder !help.")
    if verb == "/help":
        ap_console.record(config.DB_PATH, build_id, g.user["id"], "system",
                          dict(type='help', origin='hub', actor_slot=slot or own[0]['slot']))
    elif verb == "/connect":
        if text != "/connect":
            abort(400, "Die Konsole verwendet die gespeicherte Serveradresse. Verbinde über das Formular oben.")
        limited = auth.consume_attempt("console-connect", str(g.user["id"]), 30)
        if limited:
            return limited
        return jsonify(**state(start(build, own, request.form))), 202
    elif verb in ("/disconnect", "/exit"):
        current = client(build_id)
        if current:
            current.close()
        return jsonify(state="disconnected")
    else:
        current = client(build_id)
        automatic = request.form.get('automatic') == '1' or not current or current.managed or bool(slot)
        if automatic:
            current = automatic_client(build, own, slot)
        elif current.state != 'connected':
            abort(409, "Verbinde zuerst deinen eigenen Slot mit Archipelago.")
        if text.startswith("/"):
            text = verb + text[len(verb):]
        try:
            if not current.submit(text):
                abort(409, 'Deine Befehlsverbindung ist noch nicht bereit. Bitte kurz warten und erneut senden.')
        except queue.Full:
            abort(429, "Zu viele ausstehende Befehle. Bitte kurz warten.")
    return jsonify(accepted=True), 202
