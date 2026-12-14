"""Overview HTTP handlers. Stable public endpoints."""
import hashlib
from flask import g, jsonify, render_template, request
from hub import ap_bridge, config, db, mvp, live_store
from hub.web import app
from hub.routes.security import login_required

ITEM_LOC_GROUP = "Item & Location Options"

@app.context_processor
def inject_globals():
    return {"app_name": config.APP_NAME, "ap_ready": ap_bridge.ap_ready(), "extract": ap_bridge.extract_status(),
            "active_connections": mvp.active_connections(),
            "games_index": ap_bridge.index()["games"],
            "status_labels": {**mvp.GENERATION_LABELS, "done": "Generiert", "error": "Fehlgeschlagen"}}


@app.template_filter("game_hue")
def game_hue(value):
    return int(hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:8], 16) % 360


@app.post("/api/presence")
@login_required
def website_presence():
    from hub.services import presence
    requested = set(request.form.getlist('round', type=int))
    return jsonify(rounds=presence.heartbeat(g.user['id'], requested))


@app.route("/")
@login_required
def index():
    from hub import rounds
    rooms = rounds.catalog()
    managed = [r for r in rooms if not r['is_member'] and r['locked']]
    show_managed = g.user['is_admin'] and request.args.get('manage') == '1'
    if not show_managed:
        rooms = [r for r in rooms if r['is_member'] or not r['locked']]
    focus = next((r for r in rooms if r['is_member'] and r['phase'] != 'completed'), None)
    for room in rooms:
        if room['phase'] == 'running' and room['is_member']:
            build = room['latest_build']
            room['live'] = live_store.round_summary(live_store.current(build['id']), build)
    return render_template("round_directory.html", rooms=rooms, focus=focus,
                           managed=bool(managed), show_managed=show_managed)
