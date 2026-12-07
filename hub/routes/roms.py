"""Authenticated ROM mutations. ROM bytes have no HTTP read route."""
from flask import abort, flash, g, jsonify, redirect, request, url_for

from hub import auth, i18n
from hub.routes.security import admin_required, login_required
from hub.services import rom_library
from hub.web import app


@app.post("/games/<slug>/rom")
@login_required
def upload_rom(slug):
    if not auth.trusted(g.user):
        abort(403)
    if not rom_library.capability(slug):
        abort(404)
    file = request.files.get("rom")
    destination = (url_for("admin", rom_game=slug, _anchor="rom-library")
                   if g.user["is_admin"] and request.form.get("origin") == "admin"
                   else url_for("game", slug=slug, tab="installation", session=request.form.get("session", type=int), _anchor="base-rom"))
    error, status = "", 200
    try:
        if not file or request.form.get("lawful") != "1":
            raise ValueError("Wähle deine rechtmäßig bereitgestellte ROM aus und bestätige den Upload.")
        rom_library.upload(slug, request.form.get("setting"), request.form.get("revision"), file, g.user["id"])
    except PermissionError:
        abort(403)
    except rom_library.Conflict as exc:
        error, status = str(exc), 409
    except ValueError as exc:
        error, status = str(exc), 400
    except OSError:
        error, status = "Die ROM konnte nicht gespeichert werden.", 500
    if request.accept_mimetypes.best == "application/json":
        if error:
            return jsonify(error=i18n.t(error)), status
        flash("ROM gespeichert und validiert.", "info")
        return jsonify(redirect=destination)
    flash(error or "ROM gespeichert und validiert.", "error" if error else "info")
    return redirect(destination, code=303)


@app.post("/admin/roms/<slug>/<setting>/delete")
@admin_required
def admin_delete_rom(slug, setting):
    try:
        rom_library.delete(slug, setting)
    except rom_library.Conflict as exc:
        flash(str(exc), "error")
    else:
        flash("ROM-Zuordnung gelöscht.", "info")
    return redirect(url_for("admin", rom_game=slug, _anchor="rom-library"), code=303)


@app.post("/admin/roms/<slug>/mapping")
@admin_required
def admin_rom_mapping(slug):
    try:
        lines = [line.split("|", 3) for line in request.form.get("requirements", "").splitlines() if line.strip()]
        if request.form.get("mode") == "required" and any(len(line) < 3 for line in lines):
            raise ValueError("Gib AP-Einstellung, Dateiendung und eine gültige MD5- oder SHA-256-Prüfsumme an.")
        rom_library.set_mapping(slug, request.form.get("revision"), lines, request.form.get("mode"))
    except ValueError as exc:
        flash(str(exc), "error")
    else:
        flash("ROM-Anforderungen gespeichert.", "info")
    return redirect(url_for("admin", rom_game=slug, _anchor="rom-library"), code=303)
