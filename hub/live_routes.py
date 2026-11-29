"""Lobby-authorized dashboard and cached JSON views."""
from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from . import db, i18n, live_api, live_store, mvp

bp = Blueprint("live", __name__)


def access(sid, build_id):
    room = mvp._session(sid)
    mvp._user()
    member = db.query("""SELECT 1 FROM lobby_members WHERE session_id=? AND user_id=?
        UNION SELECT 1 FROM entries WHERE session_id=? AND user_id=?""",
                      (sid, g.user["id"], sid, g.user["id"]), one=True)
    if not mvp._manager(room) and not member:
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
    open_room(build)
    linked = live_store.current(build_id)
    if linked:
        collector()
    from .services import round_recap
    return render_template("live_dashboard.html", room=room, build=build, linked=linked,
                           recap=round_recap.presentation(build),
                           race=bool(db.loads(build["snapshot"]).get("race")),
                           manager=mvp._manager(room))


@bp.route("/sessions/<int:sid>/builds/<int:build_id>/live/data")
def data(sid, build_id):
    room, build = access(sid, build_id)
    linked = live_store.current(build_id)
    if request.args.get("summary") == "1":
        if linked:
            collector()
        overview = live_store.round_summary(linked, build)
        from .services.console_journal import identities
        response = jsonify(**overview, room_start=start_status(build), player_colors=identities(build_id))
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
        response = jsonify(**live_store.presentation(linked, build, request.args.get("window", "6h")), **extra)
    response.headers["Cache-Control"] = "no-store"
    return response


def recap_payload(room, build):
    from .services import deathlinks, round_recap
    from .services.console_journal import identities
    deaths = deathlinks.presentation(build)
    version = round_recap.revision(build)
    result = dict(deathlinks=deaths, recap_version=version, player_colors=identities(build['id']))
    if request.args.get('recap_version') != version or request.method == 'POST':
        result['recap_html'] = render_template('round_recap.html', room=room, build=build,
            recap=round_recap.presentation(build, deaths))
    return result


@bp.get('/sessions/<int:sid>/builds/<int:build_id>/live/deathlinks')
def deathlink_data(sid, build_id):
    from .services import deathlinks
    _, build = access(sid, build_id)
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
        payload = live_store.presentation(linked, build, request.args.get("window", "6h")) if linked else {'state': 'not_linked', 'completed': bool(build['completed_at'])}
        response = jsonify(**payload, **recap_payload(room, build))
    response.headers['Cache-Control'] = 'no-store'
    return response
