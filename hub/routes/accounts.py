"""Accounts HTTP handlers. Stable public endpoints."""
from flask import abort, flash, g, redirect, render_template, request, url_for
from hub import db, yamlgen
from hub.web import app
from hub.routes.security import login_required

ITEM_LOC_GROUP = "Item & Location Options"

@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    overrides = db.loads(g.user["overrides"])
    if request.method == "POST":
        if request.form.get('_action') == 'favorite':
            from hub import community
            slug = request.form.get('game', '')
            if slug not in {game['slug'] for game in community.all_games()}:
                abort(400)
            saved = overrides.get('_favorites', [])
            favorites = {value for value in saved if isinstance(value, str)} if isinstance(saved, list) else set()
            if request.form.get('favorite') == '1':
                favorites.add(slug)
            else:
                favorites.discard(slug)
            overrides['_favorites'] = sorted(favorites)
            db.execute('UPDATE users SET overrides=? WHERE id=?', (db.dumps(overrides), g.user['id']))
            return redirect(url_for('games', collection='favorites'))
        slot = yamlgen.clean_slot_name(request.form.get("slot_name", ""))
        overrides = dict(overrides)
        overrides.pop("death_link",None)
        overrides.pop("progression_balancing",None)
        if request.form.get("death_link") in ("on", "off"):
            overrides["death_link"] = request.form["death_link"] == "on"
        pb = request.form.get("progression_balancing", "").strip()
        if pb:
            try:
                value = int(pb)
                if not 0 <= value <= 99:
                    raise ValueError()
                overrides["progression_balancing"] = value
            except ValueError:
                flash("Progression Balancing muss eine Zahl zwischen 0 und 99 sein.", "error")
                return redirect(url_for("profile"))
        db.execute("UPDATE users SET slot_name = ?, overrides = ? WHERE id = ?",
                   (slot, db.dumps(overrides), g.user["id"]))
        db.execute("""UPDATE entries SET ready=0,ready_hash='' WHERE session_id IN
            (SELECT e.session_id FROM entries e JOIN sessions s ON s.id=e.session_id
             WHERE s.locked=0 AND e.user_id=?)""",(g.user["id"],))
        flash("Profil gespeichert.", "info")
        return redirect(url_for("profile"))
    mine = db.query("SELECT * FROM templates WHERE created_by = ? ORDER BY game, name", (g.user["id"],))
    from hub.services import round_recap
    state = request.args.get('state', '')
    archive = round_recap.personal_history(
        g.user, state=state if state in ('running', 'completed', 'archived', 'generated') else '',
        game=request.args.get('game', ''), page=request.args.get('page', 1, type=int))
    return render_template("profile.html", overrides=overrides, mine=mine, personal_history=archive)
