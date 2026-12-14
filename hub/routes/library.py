"""Library HTTP handlers. Stable public endpoints."""
import io
from flask import abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from hub import ap_bridge, db, yamlgen, community, auth
from hub import game_catalog
from hub.web import app
from hub.services.selection import get_schema, capture_template, template_info, templates_for, lobby_default, group_default_warning, open_sessions, user_values, game_standard_changes
from hub.routes.security import login_required, admin_required
from hub.services import guides, rom_library, template_compare

ITEM_LOC_GROUP = "Item & Location Options"

@app.route("/games")
@login_required
def games():
    from hub import game_catalog
    q = request.args.get("q", "").strip()
    library = game_catalog.enrich(community.all_games())
    from hub.services import round_recap
    experience = round_recap.group_experience(g.user)
    favorites = db.loads(g.user['overrides']).get('_favorites', [])
    if not isinstance(favorites, list):
        favorites = []
    recent = {game for game, row in sorted(experience.items(), key=lambda item: -item[1]['personal_last'])[:6] if row['personal_last']}
    collection = request.args.get('collection', 'all')
    if collection not in ('all', 'recent', 'played', 'favorites'):
        abort(400)
    for item in library:
        item['experience'] = experience.get(item['slug'], dict(rounds=0, completed=0, played=0))
        item['favorite'] = item['slug'] in favorites
        item['recent'] = item['slug'] in recent
    kind = request.args.get("kind", "all")
    state = request.args.get("state", "all")
    # Preserve old bookmarks without continuing to call installed options 'ready'.
    state = {"ready": "loaded", "pending": "unloaded"}.get(state, state)
    genre = request.args.get("genre", "all")
    setup = request.args.get("setup", "all")
    genres = sorted({g for row in library for g in row["catalog"]["genres"]})
    setup_types = {key: label for key, label in game_catalog.SETUP_TYPES.items()
                   if any(row["catalog"]["setup_type"] == key for row in library)}
    if (kind not in ("all", "builtin", "custom")
            or state not in ("all", "unloaded", *game_catalog.SUPPORT_STATES)
            or genre not in ("all", *genres) or setup not in ("all", *setup_types)):
        abort(400, "Unbekannter Spielefilter.")
    rows = [row for row in library if game_catalog.matches(
        row, q, kind, "all" if state == "unloaded" else state, genre, setup)
        and (state != "unloaded" or not row["installed"])
        and (collection == 'all' or collection == 'recent' and row['recent']
             or collection == 'played' and row['experience']['played'] or collection == 'favorites' and row['favorite'])]
    lobbies = db.query("""SELECT s.id,s.name FROM sessions s JOIN lobby_members m ON m.session_id=s.id
                          WHERE m.user_id=? AND s.locked=0 AND s.completed_at IS NULL
                          ORDER BY s.id DESC""", (g.user['id'],))
    lobby = next((s for s in lobbies if s['id'] == request.args.get('session', type=int)), None)
    own_entry = db.query("SELECT game,template_ref FROM entries WHERE session_id=? AND user_id=? ORDER BY id LIMIT 1",
                         (lobby['id'], g.user['id']), one=True) if lobby else None
    return render_template("games.html", rows=rows, library=library, q=q, kind=kind,
                           state=state, genre=genre, setup=setup, genres=genres,
                           setup_types=setup_types, support_states=game_catalog.SUPPORT_STATES,
                           total=len(library), collection=collection, lobby=lobby['id'] if lobby else None,
                           lobbies=lobbies, s=lobby, own_entry=own_entry,
                           games=[(item['slug'], dict(title=item['name'])) for item in library if item['installed']])


@app.route("/games/<slug>/setup")
@login_required
def game_setup(slug):
    return game(slug, default_tab="installation")


@app.route("/games/<slug>")
@login_required
def game(slug, default_tab="overview"):
    from hub import game_catalog
    schema = ap_bridge.schema(slug)
    item = next((row for row in game_catalog.enrich(community.all_games()) if row["slug"] == slug), None)
    lobby = community.lobby_context()
    if schema is None or (item and not item["installed"]):
        if item is None:
            abort(404)
        return render_template("game_setup.html", item=item, game_info=item["catalog"],
                               support_label=game_catalog.SUPPORT_STATES[item["support_state"]],
                               guide=guides.get(slug), lobby=lobby)
    from hub.services import round_recap
    experience = round_recap.group_experience(g.user).get(slug)
    templates = templates_for(schema)
    recommended = lobby_default(templates)
    for template in templates:
        template["changes"] = game_standard_changes(schema, template["values"])
    chosen = next((t for t in templates if t["ref"] == request.args.get("select") and not t["errors"]), None)
    tab = request.args.get("tab", "templates" if chosen or (lobby and default_tab == "overview") else default_tab)
    if tab not in ("overview", "templates", "installation"):
        abort(404)
    comparison = None
    if tab == 'templates' and request.args.get('compare') == '1':
        comparison = template_compare.comparison(schema, templates, lobby, request.args.get('left', 'default'),
            request.args.get('right', 'group'), choices=True)
    return render_template("game.html", schema=schema, item=item, templates=templates,
                           recommended=recommended, chosen=chosen, tab=tab, lobby=lobby,
                           comparison=comparison, experience=experience,
                           deathlink_setting=any(o['key'] == 'death_link' for o in schema['options']),
                           sessions=open_sessions() if chosen and not lobby else [],
                           rom=rom_library.statuses([slug]).get(slug),
                           game_info=item["catalog"] if item else game_catalog.details(slug, schema["game"], guide=guides.get(slug)),
                           guide=guides.get(slug))


@app.route("/games/<slug>/yaml")
@login_required
def game_yaml(slug):
    schema = get_schema(slug)
    try:
        preset = db.loads(capture_template(schema,request.args.get("ref","default")))
        issue = ap_bridge.world_error(slug)
        if issue:
            raise ValueError(issue)
        text = yamlgen.player_yaml(yamlgen.clean_slot_name(g.user["slot_name"]),schema,
                   user_values(schema,preset["values"],g.user),f"{schema['game']} – {preset['label']}",
                   ap_bridge.index().get("ap_version","0.0.0"),preset["requires"])
    except ValueError as exc:
        abort(409,str(exc))
    slot = yamlgen.clean_slot_name(g.user["slot_name"])
    return send_file(io.BytesIO(text.encode("utf-8")), mimetype="text/yaml", as_attachment=True,
                     download_name=f"{slot}-{slug}.yaml")


@app.route("/games/<slug>/default", methods=["POST"])
@admin_required
def set_game_default(slug):
    schema = get_schema(slug)
    ref = request.form.get("ref", "default")
    allowed = {t["ref"] for t in templates_for(schema) if t["scope"] != "private" and not t["errors"]}
    if ref not in allowed:
        flash("Nur Gruppen-Vorlagen oder APWorld-Presets können Standard werden.", "error")
    else:
        db.execute("INSERT INTO game_defaults (game, template_ref) VALUES (?, ?) "
                   "ON CONFLICT(game) DO UPDATE SET template_ref = excluded.template_ref", (slug, ref))
        flash("Gruppen-Standard gesetzt.", "info")
    return redirect(url_for("game", slug=slug, tab="templates", session=community.lobby_context()))


@app.route("/api/games/<slug>/templates")
@login_required
def api_templates(slug):
    schema = get_schema(slug)
    templates = templates_for(schema)
    default_ref = lobby_default(templates)['ref']
    warning = group_default_warning(slug, templates)
    return jsonify([{**template_info(t), 'preselected': t['ref'] == default_ref,
                     **({'group_warning': warning} if warning and t['ref'] == default_ref else {})}
                    for t in templates])


@app.route("/api/games/<slug>/names")
@login_required
def api_names(slug):
    schema = get_schema(slug)
    return jsonify({"items": schema["items"], "locations": schema["locations"]})


@app.route("/api/worlds/status")
@login_required
def world_status():
    # Group members need progress only; extraction logs remain admin-only.
    return jsonify(status=ap_bridge.extract_status().get("status","never"))


@app.route("/api/games/<slug>/checks", methods=["GET", "POST"])
@login_required
def game_check_preview(slug):
    from hub import check_preview
    get_schema(slug)
    if request.method == "POST":
        limited = auth.consume_attempt("standard-check-preview", str(g.user["id"]), 12)
        if limited:
            return limited
    response = jsonify(check_preview.status(slug, start=request.method == "POST"))
    response.headers["Cache-Control"] = "no-store"
    return response
