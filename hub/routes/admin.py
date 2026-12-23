"""Admin HTTP handlers. Stable public endpoints."""
from datetime import datetime, timezone
import time
from flask import abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from hub.services import artifact_changes
from hub import ap_bridge, db, auth, i18n, runtime
from hub.web import app
from hub.routes.security import admin_required
from hub.services import backups, rom_library, system_status

ITEM_LOC_GROUP = "Item & Location Options"

BACKUP_PHASES = {
    "ready": "Bereit",
    "preparing": "Datensicherung wird vorbereitet",
    "copying": "Dateien werden gesichert",
    "verifying": "Integrität wird geprüft",
    "success": "Erfolgreich abgeschlossen",
    "failed": "Fehlgeschlagen",
}


def _backup_redirect():
    return redirect(url_for("admin", _anchor="admin-system"))


def _backup_error(exc):
    if isinstance(exc, backups.InvalidBackup):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "Dateizugriff verweigert. Prüfe Rechte und belegte Dateien."
    return "Das Backup-Verzeichnis ist nicht verfügbar."


def _job_status():
    state = backups.status()
    elapsed = None
    if state.get("started"):
        end = datetime.fromisoformat(state["finished"]) if state.get("finished") else datetime.now(timezone.utc)
        elapsed = max(0, int((end - datetime.fromisoformat(state["started"])).total_seconds()))
    return dict(**state, label=i18n.t(BACKUP_PHASES[state["phase"]]), elapsed=elapsed,
                message=i18n.t(state["error"]) if state.get("error") else "",
                active=state["phase"] in backups.ACTIVE)

@app.route("/admin")
@admin_required
def admin():
    users = db.query("SELECT * FROM users ORDER BY username")
    rounds = db.query("""SELECT s.*,u.username AS owner,
        (SELECT COUNT(*) FROM seed_builds b WHERE b.session_id=s.id) AS seed_count,
        (SELECT COUNT(*) FROM seed_builds b WHERE b.session_id=s.id AND b.status IN ('queued','running','cancelling')) AS busy
        FROM sessions s LEFT JOIN users u ON u.id=s.created_by ORDER BY s.id DESC""")
    seeds = db.query("""SELECT b.id,b.session_id,b.status,b.created_at,s.name AS session_name
        FROM seed_builds b JOIN sessions s ON s.id=b.session_id ORDER BY b.id DESC""")
    rom_games = rom_library.statuses(ap_bridge.index()["games"])
    rom_game = rom_games.get(request.args.get("rom_game"))
    system = system_status.overview()
    page = max(1, request.args.get("backups", 1, type=int))
    backup_list, latest_backup, backup_total = [], None, 0
    selected_backup, backup_issue = None, None
    job = dict(phase="ready", label=i18n.t(BACKUP_PHASES["ready"]), active=False)
    try:
        job = _job_status()
        backup_list, latest_backup, backup_total = backups.overview(page)
        if backup_id := request.args.get("backup"):
            try:
                selected_backup = backups.details(backup_id)
            except FileNotFoundError:
                abort(404)
    except (OSError, backups.InvalidBackup) as exc:
        backup_issue = _backup_error(exc)
    local_checkout = runtime.checkout() if request.args.get("checkout") == "1" else None
    return render_template("admin.html", apworlds=ap_bridge.list_apworlds(),
                           system=system, job=job, backup_list=backup_list, latest_backup=latest_backup,
                           backup_page=page, backup_total=backup_total, selected_backup=selected_backup,
                           backup_issue=backup_issue, local_checkout=local_checkout,
                           rom_games=rom_games, rom_game=rom_game, rom_uploads=rom_library.catalog(db.get()),
                           connection_issues=db.query("""SELECT cr.build_id,b.session_id,s.name,cr.state
                               FROM console_recordings cr JOIN seed_builds b ON b.id=cr.build_id
                               JOIN sessions s ON s.id=b.session_id WHERE cr.enabled=1 AND b.completed_at IS NULL
                               AND (cr.state IN ('error','action_required','reconnecting','temporarily_unavailable')
                                   OR cr.lease_until<? AND cr.updated_at<?)
                               ORDER BY cr.updated_at DESC""", (time.time()-30,time.time()-30)),
                           pending_worlds=db.query("""SELECT cg.*,u.username FROM community_games cg
                               JOIN users u ON u.id=cg.created_by WHERE approved=0 ORDER BY cg.created_at"""),
                           admin_rounds=rounds, admin_seeds=seeds,
                           apworld_versions=ap_bridge.list_apworld_versions(), users=users,
                           failed=ap_bridge.index().get("failed", {}), status=ap_bridge.extract_status(),
                           active_generation=sum(row["busy"] for row in rounds)
                               + sum(row["gen_status"] == "running" and not row["busy"] for row in rounds))


@app.get("/admin/backups/status")
@admin_required
def admin_backup_status():
    try:
        return jsonify(_job_status())
    except (OSError, backups.InvalidBackup) as exc:
        return jsonify(error=i18n.t(_backup_error(exc))), 503


@app.post("/admin/backups")
@admin_required
def admin_backup_create():
    try:
        if request.form.get("kind") == "transfer":
            backups.start("transfer", recipient=request.form.get("recipient", "").strip(),
                          include_roms=request.form.get("confirm_roms") == "yes")
        else:
            backups.start("create")
    except (OSError, backups.InvalidBackup) as exc:
        flash(_backup_error(exc), "error")
    except RuntimeError:
        flash("Der Hintergrundjob konnte nicht starten.", "error")
    return _backup_redirect()


@app.post("/admin/backups/<backup_id>/verify")
@admin_required
def admin_backup_verify(backup_id):
    try:
        backups.start("verify", backup_id)
    except FileNotFoundError:
        abort(404)
    except (OSError, backups.InvalidBackup) as exc:
        flash(_backup_error(exc), "error")
    return _backup_redirect()


@app.post("/admin/backups/<backup_id>/delete")
@admin_required
def admin_backup_delete(backup_id):
    if request.form.get("confirm") != "yes":
        abort(400, "Bestätige das Löschen der Datensicherung.")
    try:
        backups.delete(backup_id)
    except FileNotFoundError:
        abort(404)
    except (OSError, backups.InvalidBackup) as exc:
        flash(_backup_error(exc), "error")
    return _backup_redirect()


@app.route("/admin/users/<int:uid>/delete", methods=["POST"])
@admin_required
def admin_delete_account(uid):
    from hub import admin_deletion
    name = admin_deletion.delete_account(uid, g.user["id"])
    flash(f"Konto „{name}“ gelöscht und alle Anmeldungen widerrufen. Gemeinsame Inhalte wurden dir übertragen; betroffene Runden müssen ihre Einstellungen erneut bestätigen.", "info")
    return redirect(url_for("admin", _anchor="accounts"))


@app.route("/admin/sessions/<int:sid>/delete", methods=["POST"])
@admin_required
def admin_delete_round(sid):
    from hub import admin_deletion
    name = admin_deletion.delete_round(sid)
    flash(f"Runde „{name}“ samt Seeds, Verbindungsdaten und lokalen Dateien gelöscht.", "info")
    return redirect(url_for("admin", _anchor="rounds"))


@app.route("/admin/seeds/<int:bid>/delete", methods=["POST"])
@admin_required
def admin_delete_seed(bid):
    from hub import admin_deletion
    admin_deletion.delete_seed(bid)
    flash(f"Seed #{bid} samt Analyse, Verbindungsdaten und lokalen Dateien gelöscht. Die Lobby bleibt erhalten.", "info")
    return redirect(url_for("admin", _anchor="seeds"))


@app.route("/admin/apworlds", methods=["POST"])
@admin_required
def admin_upload():
    uploaded = 0
    source_url = request.form.get("source_url", "").strip()
    for f in request.files.getlist("files"):
        if not f.filename:
            continue
        if not f.filename.lower().endswith(".apworld"):
            flash(f"{f.filename}: nur .apworld-Dateien.", "error")
            continue
        try:
            payload = f.stream.read(ap_bridge.apworld_library.MAX_UPLOAD + 1)
            with ap_bridge.ap_lock:
                info = ap_bridge.store_apworld(payload, source_url=source_url)
            uploaded += 1
            flash(f"{f.filename} gespeichert ({info['game'] or info['module']}).", "info")
        except ValueError as e:
            flash(f"{f.filename}: {e}", "error")
    if uploaded:
        ap_bridge.start_extract()
    return redirect(url_for("admin"))


@app.route("/admin/apworlds/<module>/delete", methods=["POST"])
@admin_required
def admin_delete_apworld(module):
    with ap_bridge.ap_lock:
        ap_bridge.delete_apworld(module)
    ap_bridge.start_extract()
    flash(f"{module}.apworld entfernt.", "info")
    return redirect(url_for("admin"))


@app.route("/admin/apworlds/versions/<sha256>/activate", methods=["POST"])
@admin_required
@artifact_changes.changing()
def admin_activate_apworld(sha256):
    try:
        with ap_bridge.ap_lock:
            info = ap_bridge.activate_apworld(sha256)
            db.execute("UPDATE community_games SET approved=1 WHERE sha256=?", (sha256,))
        flash(f"{info['module']}: gewählte APWorld-Version aktiviert.", "info")
        ap_bridge.start_extract()
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin"))


@app.route("/admin/apworlds/versions/<sha256>/download")
@admin_required
def admin_download_apworld(sha256):
    try:
        path = ap_bridge.archived_apworld(sha256)
    except ValueError as exc:
        abort(404, description=str(exc))
    return send_file(path, as_attachment=True,
                     download_name=f"{next((v['module'] for v in ap_bridge.list_apworld_versions() if v['sha256'] == sha256), 'world')}.apworld",
                     mimetype="application/octet-stream")


@app.route("/admin/extract", methods=["POST"])
@admin_required
def admin_extract():
    ap_bridge.start_extract()
    flash("Optionen werden neu eingelesen …", "info")
    return redirect(url_for("admin"))


@app.route("/admin/users/<int:uid>/admin", methods=["POST"])
@admin_required
def admin_toggle(uid):
    if uid == g.user["id"]:
        flash("Du kannst dir selbst die Admin-Rechte nicht nehmen.", "error")
    else:
        db.execute("UPDATE users SET is_admin = 1 - is_admin WHERE id = ?", (uid,))
    return redirect(url_for("admin"))


@app.route("/admin/users/<int:uid>/trust", methods=["POST"])
@admin_required
def admin_trust(uid):
    value = request.form.get("trusted")
    if value not in ("0", "1"):
        abort(400)
    user = db.query("SELECT * FROM users WHERE id=?", (uid,), one=True)
    if not user:
        abort(404)
    if user["is_admin"]:
        abort(409, "Administratoren sind automatisch vertrauenswürdig.")
    with ap_bridge.ap_lock:
        db.execute("UPDATE users SET is_trusted=? WHERE id=?", (int(value), uid))
    return redirect(url_for("admin", _anchor="accounts"))


@app.route("/admin/status")
@admin_required
def admin_status():
    return jsonify(ap_bridge.extract_status())


@app.route("/admin/users/<int:uid>/setup", methods=["POST"])
@admin_required
def admin_setup_account(uid):
    user = db.query("SELECT * FROM users WHERE id=?", (uid,), one=True)
    if not user:
        abort(404)
    token = auth.issue_setup(uid, reset=True)
    return render_template("account_code.html", code=token, account=user)
