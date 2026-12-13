"""Lobby-authorized dashboard and cached JSON views."""
import math

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from . import connection_diagnostics, db, i18n, live_api, live_store, mvp

bp = Blueprint("live", __name__)


def can_view(room):
    if mvp._manager(room):
        return True
    sid, uid = room['id'], g.user['id']
    return bool(db.query("""SELECT 1 FROM lobby_members WHERE session_id=? AND user_id=?
        UNION SELECT 1 FROM entries WHERE session_id=? AND user_id=?""", (sid, uid, sid, uid), one=True))


def access(sid, build_id):
    room = mvp._session(sid)
    mvp._user()
    if not can_view(room):
        abort(403)
    build = db.query("SELECT * FROM seed_builds WHERE session_id=? AND id=?", (sid, build_id), one=True)
    if not build:
        abort(404)
    if build["status"] != "succeeded":
        abort(409, "Live-Statistiken benötigen einen erfolgreich generierten Seed.")
    return room, build


def collector():
    if not current_app.testing:
        live_store.start_collector()


def open_room(build):
    if not build["completed_at"] and live_store.request_wake(build["id"]):
        collector()


def start_status(build):
    status = None if build["completed_at"] else live_store.wake_status(build["id"])
    if status:
        status['error'] = i18n.t(status['error'])
    return status


@bp.route("/sessions/<int:sid>/builds/<int:build_id>/live")
def dashboard(sid, build_id):
    room, build = access(sid, build_id)
    from . import rounds
    metadata = db.loads(build['snapshot'])
    navigation = rounds.navigation(room, build, 'stats', metadata, mvp._build_distribution(build, metadata),
                                   live_access=True)
    if request.args.get('compare') == '1':
        from .services import round_comparison
        comparison = round_comparison.compare(g.user, build, request.args.getlist('seed'))
        return render_template('round_comparison.html', room=room, build=build, **navigation, comparison=comparison)
    open_room(build)
    linked = live_store.current(build_id)
    if linked:
        collector()
    from .services import round_recap
    return render_template("live_dashboard.html", room=room, build=build, linked=linked, **navigation,
                           recap=round_recap.presentation(build), manager=navigation['manage'])


@bp.route("/sessions/<int:sid>/builds/<int:build_id>/live/data")
def data(sid, build_id):
    room, build = access(sid, build_id)
    if request.args.get('detail') == 'items':
        return item_details(build)
    linked = live_store.current(build_id)
    if request.args.get("summary") == "1":
        if linked and not build['completed_at']:
            collector()
        overview = live_store.round_summary(linked, build, viewer_id=g.user["id"])
        from .services.console_journal import identities
        endpoint = db.query('SELECT id,host,port,room_url FROM hosted_rooms WHERE build_id=? ORDER BY id DESC LIMIT 1',
                            (build_id,), one=True)
        room_start = start_status(build)
        diagnosis = (connection_diagnostics.assessment(build, endpoint, g.user['id'], room_start)
                     if request.args.get('diagnosis') == '1' else None)
        response = jsonify(**overview, room_start=room_start, player_colors=identities(build_id), diagnosis=diagnosis,
                           slot_status=connection_diagnostics.slot_status(build, endpoint, g.user['id']),
                           server={key: endpoint[key] for key in ('host', 'port', 'room_url')} if endpoint else None)
        response.headers["Cache-Control"] = "no-store"
        return response
    if not linked:
        if request.args.get('recap') == '1':
            with db.get() as conn:
                conn.execute('BEGIN')
                response = jsonify(state='not_linked', completed=bool(build['completed_at']), **recap_payload(room, build))
            response.headers['Cache-Control'] = 'no-store'
            return response
        return jsonify({"state": "not_linked", "error": "Noch kein Archipelago-Raum verbunden."}), 404
    collector()
    from .services.console_journal import identities
    with db.get() as conn:
        conn.execute('BEGIN')
        linked = live_store.current(build_id)
        extra = recap_payload(room, build) if request.args.get('recap') == '1' else dict(player_colors=identities(build_id))
        response = jsonify(tracker_payload(linked, build) | extra)
    response.headers["Cache-Control"] = "no-store"
    return response


def tracker_payload(linked, build):
    statistics = request.args.get('statistics') == '1'
    default = 'all' if statistics else '6h'
    window = request.args.get('window', default)
    return live_store.presentation(linked, build, window if window in ('all', '1h', '6h', '24h') else default,
                                   statistics=statistics,
                                   history_cursor=request.args.get('history_version'))


def recap_payload(room, build):
    from .services import deathlinks, round_recap
    from .services.console_journal import identities
    version = round_recap.revision(build)
    if request.args.get('statistics') == '1':
        result = dict(recap_version=version)
        if request.args.get('recap_version') == version and request.method != 'POST':
            return result
        recap = round_recap.presentation(build, version=version)
        result.update(
            stat_colors=recap['colors'], overview=recap['summary'],
            exchange=recap['exchange'], race=recap['race'], mixed_runs=bool(recap.get('history_notice')),
            duo=next((record for record in recap['records'] if record['key'] == 'duo'), None),
            deathlinks=deathlinks.presentation(build, visual=True) if not recap.get('history_notice') else None,
            recap_html=render_template('round_recap.html', room=room, build=build, recap=recap, in_statistics=True),
        )
        return result
    recap = round_recap.presentation(build, version=version)
    deaths = deathlinks.unavailable('mixed_runs') if recap['history_notice'] else deathlinks.presentation(build)
    result = dict(deathlinks=deaths, recap_version=version, player_colors=identities(build['id']))
    if request.args.get('recap_version') != version or request.method == 'POST':
        result['recap_html'] = render_template('round_recap.html', room=room, build=build, recap=recap)
    return result


def item_details(build):
    from .services import round_exchange, round_recap
    recap = round_recap.presentation(build)
    if recap['race'] or recap.get('history_notice'):
        abort(403)
    response = jsonify(round_exchange.details(
        build, recap['deliveries'], request.args.get('finder'), request.args.get('recipient'),
        request.args.get('class', 'all'), max(0, request.args.get('offset', 0, type=int))))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/sessions/<int:sid>/builds/<int:build_id>/live/deathlinks')
def deathlink_data(sid, build_id):
    from .services import deathlinks, round_recap
    _, build = access(sid, build_id)
    recap = round_recap.presentation(build)
    if request.args.get('activity') == '1':
        if recap['race'] or recap.get('history_notice'):
            abort(403)
        start, end = (request.args.get(field, type=float) for field in ('start', 'end'))
        if any(stamp is not None and not math.isfinite(stamp) for stamp in (start, end)):
            abort(400)
        response = jsonify(deathlinks.event_page(build, slot=request.args.get('slot'), start=start, end=end,
                                                before=request.args.get('before', type=int)))
    elif recap.get('history_notice'):
        response = jsonify(deathlinks.unavailable('mixed_runs'))
    else:
        response = jsonify(deathlinks.presentation(build))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.route("/sessions/<int:sid>/builds/<int:build_id>/live/connect", methods=["POST"])
def connect(sid, build_id):
    room, build = access(sid, build_id)
    if not mvp._manager(room):
        abort(403)
    if build["completed_at"]:
        abort(409, "Diese Runde ist abgeschlossen. Für eine neue Runde einen neuen Seed erstellen.")
    try:
        link = request.form.get("room_url", "")
        live_api.room_id(link)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("session_view", sid=sid, build=build_id, _anchor="round-host-connection"))
    live_store.attach(build_id, link, g.user["id"], auto_host=True)
    collector()
    return redirect(url_for("session_view", sid=sid, build=build_id, _anchor="play"))


@bp.route("/sessions/<int:sid>/builds/<int:build_id>/live/refresh", methods=["POST"])
def refresh(sid, build_id):
    room, build = access(sid, build_id)
    linked = live_store.current(build_id)
    if not linked and request.args.get('recap') != '1':
        abort(404)
    # Manual refresh re-reads the shared cache. It never bypasses upstream TTLs.
    if linked:
        collector()
    with db.get() as conn:
        conn.execute('BEGIN')
        linked = live_store.current(build_id)
        payload = tracker_payload(linked, build) if linked else {'state': 'not_linked', 'completed': bool(build['completed_at'])}
        response = jsonify(payload | recap_payload(room, build))
    response.headers['Cache-Control'] = 'no-store'
    return response
