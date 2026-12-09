"""Templates HTTP handlers. Stable public endpoints."""
import hashlib
import io
from flask import abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from hub import ap_bridge, db, i18n, yamlgen, community
from hub.web import app
from hub.services import template_compare
from hub.services.selection import get_schema, resolve_template, capture_template, can_edit_template, option_groups, templates_for
from hub.routes.security import login_required

def render_form(schema, values, *, base=None, base_label="Spiel-Standard", template=None,
                errors=None, name="", description="", shared=True, readonly=False, compare_draft=None):
    return render_template(
        "template_form.html", schema=schema, groups=option_groups(schema), values=values,
        baseline=yamlgen.effective_values(schema, base), baseline_label=base_label,
        template_label=template["name"] if template else base_label,
        errors=errors or {}, template=template, name=name, description=description,
        shared=shared, expert=request.args.get("expert") == "1", yg=yamlgen,
        readonly=readonly, lobby_id=community.lobby_context(), compare_draft=compare_draft,
    )


def template_action(schema, values, errors, name, requirements):
    action = request.form.get("_action")
    if action not in ("preview", "download"):
        return None
    errors.update(yamlgen.validate_requirements(schema, requirements, ap_bridge.index().get("ap_version", "0.0.0")))
    slot = yamlgen.clean_slot_name(g.user["slot_name"])
    preview = yamlgen.player_yaml(
        slot, schema, yamlgen.effective_values(schema, values), name or schema["game"],
        ap_bridge.index().get("ap_version", "0.0.0"), requirements,
    ) if not errors else ""
    if action == "download" and not errors:
        return send_file(io.BytesIO(preview.encode("utf-8")), as_attachment=True,
                         download_name=f"{slot}-{schema['slug']}.yaml", mimetype="application/yaml")
    return jsonify(yaml=preview, errors=i18n.error_messages(errors)), 400 if errors else 200


def template_values(schema, baseline):
    action = request.form.get("_action")
    if action == "reset":
        return dict(baseline), yamlgen.validate_values(schema, baseline)
    submitted = request.form.copy()
    reset = request.form.get("_reset_option")
    if reset:
        submitted.setlist("_r", [key for key in submitted.getlist("_r") if key != reset])
    values, errors = yamlgen.parse_form(schema, submitted, baseline, keep_defaults=True)
    if reset:
        if reset in baseline:
            values[reset] = baseline[reset]
        else:
            values.pop(reset, None)
        errors = yamlgen.validate_values(schema, values) | {k: v for k, v in errors.items() if k != reset}
    return values, errors


@app.route("/games/<slug>/templates/new", methods=["GET", "POST"])
@login_required
def template_new(slug):
    schema = get_schema(slug)
    action = request.form.get("_action")
    draft = request.form.get('_compare_draft')
    base_ref = request.values.get("from", "default")
    readonly = request.args.get("view") == "1"
    if action == 'compare':
        if readonly:
            abort(405)
        result = template_compare.comparison(schema, templates_for(schema), community.lobby_context(),
            request.form.get('left', ''), request.form.get('right', ''))
        values = template_compare.selected_values(result, request.form.getlist('pick'), request.form.get('revision'))
        draft = template_compare.sign_draft(schema, values)
        return render_form(schema, values, base=values, base_label='Vergleichsentwurf', shared=False,
                           compare_draft=draft)
    if draft:
        base_label = 'Vergleichsentwurf'
        base_values = template_compare.read_draft(schema, draft)
    else:
        base_label, base_values, found = resolve_template(schema, base_ref)
        if not found:
            abort(409,"Die Ausgangsvorlage fehlt oder ist nicht kompatibel. Es wurde keine Ersatzvorlage verwendet.")
        if base_ref == 'default':
            base_label = 'Spiel-Standard'
    if request.method == "POST":
        if readonly and action not in ("preview", "download"):
            abort(405)
        values, errors = (dict(base_values), yamlgen.validate_values(schema, base_values)) if readonly else template_values(schema, base_values)
        name = request.form.get("name", "").strip()
        shared = request.form.get("shared") == "1"
        requirements = {} if draft else db.loads(capture_template(schema,base_ref))["requires"]
        response = template_action(schema, values, errors, name, requirements)
        if response is not None:
            return response
        resetting = action == "reset" or request.form.get("_reset_option")
        if not name and not resetting:
            errors["_name"] = "Bitte einen Namen vergeben."
        if errors or resetting:
            return render_form(schema, values, base=base_values, base_label=base_label, errors=errors, name=name,
                               description=request.form.get("description", ""), shared=shared, compare_draft=draft)
        tid = db.execute("INSERT INTO templates (game, name, description, vals, created_by, shared,requirements) "
                         "VALUES (?, ?, ?, ?, ?, ?,?)",
                         (slug, name, request.form.get("description", ""), db.dumps(values), g.user["id"], int(shared),db.dumps(requirements)))
        flash(f"Vorlage „{name}“ gespeichert.", "info")
        return redirect(url_for("game", slug=slug, tab="templates", session=community.lobby_context(), _anchor=f"t-{tid}"))
    suggested = "" if base_ref == "default" else f"{base_label.split('„')[-1].rstrip('“')} (angepasst)"
    return render_form(schema, dict(base_values), base=base_values, base_label=base_label, name=suggested, readonly=readonly)


@app.route("/templates/<int:tid>/edit", methods=["GET", "POST"])
@login_required
def template_edit(tid):
    row = db.query("SELECT * FROM templates WHERE id = ?", (tid,), one=True)
    if row is None:
        abort(404)
    if not can_edit_template(row) or row["immutable"]:
        return redirect(url_for("template_new", slug=row["game"], **{"from": f"t:{tid}"}))
    schema = get_schema(row["game"])
    current = db.loads(row["vals"])
    if request.method == "POST":
        values, errors = template_values(schema, current)
        name = request.form.get("name", "").strip()
        shared = request.form.get("shared") == "1"
        response = template_action(schema, values, errors, name, db.loads(row["requirements"]))
        if response is not None:
            return response
        resetting = request.form.get("_action") == "reset" or request.form.get("_reset_option")
        if not name and not resetting:
            errors["_name"] = "Bitte einen Namen vergeben."
        if errors or resetting:
            return render_form(schema, values, base=current, base_label="Gespeicherte Vorlage", template=row, errors=errors, name=name,
                               description=request.form.get("description", ""), shared=shared)
        db.execute("UPDATE templates SET name = ?, description = ?, vals = ?, shared = ?, "
                   "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                   (name, request.form.get("description", ""), db.dumps(values), int(shared), tid))
        flash("Vorlage gespeichert.", "info")
        return redirect(url_for("game", slug=row["game"], tab="templates", session=community.lobby_context(), _anchor=f"t-{tid}"))
    return render_form(schema, current, base=current, base_label="Gespeicherte Vorlage", template=row, name=row["name"], description=row["description"],
                       shared=bool(row["shared"]))


@app.post("/templates/<int:tid>/share")
@login_required
def template_share(tid):
    row = db.query("SELECT * FROM templates WHERE id=?", (tid,), one=True)
    if row is None or not can_edit_template(row):
        abort(403)
    db.execute("UPDATE templates SET shared=1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (tid,))
    return redirect(url_for("game", slug=row["game"], tab="templates",
                            session=community.lobby_context(), _anchor=f"t-{tid}"))


@app.route("/templates/<int:tid>/delete", methods=["POST"])
@login_required
def template_delete(tid):
    row = db.query("SELECT * FROM templates WHERE id = ?", (tid,), one=True)
    if row is None or not can_edit_template(row):
        abort(403)
    in_use = db.query("SELECT COUNT(*) AS n FROM entries e JOIN sessions s ON s.id = e.session_id "
                      "WHERE e.template_ref = ? AND s.locked = 0", (f"t:{tid}",), one=True)["n"]
    if in_use:
        flash("Die Vorlage wird noch in einer offenen Runde verwendet. Ersetze sie dort zuerst oder entferne die Spielauswahl.", "error")
    else:
        db.execute("DELETE FROM templates WHERE id = ?", (tid,))
        db.execute("DELETE FROM game_defaults WHERE template_ref = ?", (f"t:{tid}",))
        flash("Vorlage gelöscht.", "info")
    if request.form.get('return_to') == 'profile' or ap_bridge.schema(row['game']) is None:
        return redirect(url_for('profile', _anchor='my-templates'))
    return redirect(url_for("game", slug=row["game"], tab="templates", session=community.lobby_context()))


@app.route("/templates/<int:tid>/source")
@login_required
def template_source(tid):
    row = db.query("SELECT * FROM templates WHERE id=?",(tid,),one=True)
    if not row or not row["source_yaml"]:
        abort(404)
    if not row["shared"] and not can_edit_template(row):
        abort(403)
    return send_file(io.BytesIO(row["source_yaml"].encode("utf-8")),as_attachment=True,
                     download_name=f"template-{tid}.yaml",mimetype="text/yaml")


@app.route("/import", methods=["GET", "POST"])
@login_required
def import_view():
    results, errors = [], []
    game_slug = request.args.get("game", "")
    context_game = get_schema(game_slug) if game_slug else None
    lobby = community.lobby_context()
    if request.method == "POST":
        texts = []
        for upload in request.files.getlist("files"):
            if not upload.filename:
                continue
            try:
                data = upload.stream.read(community.YAML_LIMIT+1)
                if len(data) > community.YAML_LIMIT:
                    raise ValueError("YAML-Datei ist größer als 512 KiB.")
                texts.append(data.decode("utf-8"))
            except (ValueError,UnicodeError) as exc:
                errors.append(f"{upload.filename}: {exc}")
        if request.form.get("text", "").strip():
            texts.append(request.form["text"])
        shared = request.form.get("shared") == "1"
        index = ap_bridge.index()["games"]
        for text in texts:
            if len(text.encode("utf-8")) > community.YAML_LIMIT:
                errors.append("YAML-Vorlage ist größer als 512 KiB.")
                continue
            found, errs = yamlgen.import_yaml(text, index, ap_bridge.schema)
            errors += errs
            for r in found:
                if context_game and r["slug"] != game_slug:
                    r["other_game"] = True
                r["id"] = db.execute(
                    """INSERT INTO templates (game,name,description,vals,created_by,shared,source_yaml,source_sha256,requirements,immutable)
                       VALUES (?,?,?,?,?,?,?,?,?,1)""",
                    (r["slug"], r["name"][:80], "Unveränderter YAML-Import", db.dumps(r["values"]), g.user["id"], int(shared),
                     text,hashlib.sha256(text.encode("utf-8")).hexdigest(),db.dumps(r["requires"])))
                results.append(r)
        if not texts:
            errors.append("Keine Datei und kein Text angegeben.")
    return render_template("import.html", results=results, errors=errors, context_game=context_game, lobby=lobby)
