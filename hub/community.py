"""Shared game library for all logged-in group members.

Trusted members activate uploads. Other members submit archives for review.
Archive validation never imports code.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import hashlib
import re
from urllib.parse import urlsplit

import yaml
from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for

from hub.services import artifact_changes, game_metadata
from . import ap_bridge, apworld_library, auth, config, db, game_catalog, i18n

bp = Blueprint("community", __name__)
YAML_LIMIT = 512 * 1024


def migrate():
    with db.transaction() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS community_games(
            sha256 TEXT PRIMARY KEY,
            module TEXT NOT NULL,
            display_name TEXT NOT NULL,
            version TEXT NOT NULL DEFAULT '',
            created_by INTEGER NOT NULL REFERENCES users(id),
            yaml_file TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            approved INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS community_game_modules ON community_games(module);
        CREATE TABLE IF NOT EXISTS game_metadata(
            module TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            cover BLOB,
            description TEXT NOT NULL DEFAULT '',
            genres TEXT NOT NULL DEFAULT '[]',
            tags TEXT NOT NULL DEFAULT '[]',
            author INTEGER REFERENCES users(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """)
        conn.execute("BEGIN IMMEDIATE")
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(community_games)")}
        if "yaml_sha256" not in columns:
            conn.execute("ALTER TABLE community_games ADD COLUMN yaml_sha256 TEXT NOT NULL DEFAULT ''")
            for row in conn.execute("SELECT sha256 FROM community_games WHERE yaml_file=sha256").fetchall():
                path = config.DATA / "community" / row["sha256"] / "options.yaml"
                if path.is_file():
                    conn.execute("UPDATE community_games SET yaml_sha256=? WHERE sha256=?",
                                 (hashlib.sha256(path.read_bytes()).hexdigest(),row["sha256"]))
        metadata_columns = {row["name"] for row in conn.execute("PRAGMA table_info(game_metadata)")}
        if "title" not in metadata_columns:
            conn.execute("ALTER TABLE game_metadata ADD COLUMN title TEXT NOT NULL DEFAULT ''")
        if "cover" not in metadata_columns:
            conn.execute("ALTER TABLE game_metadata ADD COLUMN cover BLOB")


def all_games(search=""):
    """Installed game list plus community uploads not yet loaded into AP."""
    installed = ap_bridge.index().get("games", {})
    uploads = db.query("""SELECT cg.*, u.username FROM community_games cg
        JOIN users u ON u.id=cg.created_by ORDER BY cg.created_at DESC""")
    library = {}
    for slug, item in installed.items():
        library[slug] = {
            "slug": slug, "name": item.get("game", slug), "version": item.get("version", ""),
            "installed": True, "custom": item.get("custom", False),
            "added_by": "", "pending": False, "versions": [],
        }
    for row in uploads:
        key = row["module"]
        if key not in library:
            library[key] = {"slug": key, "name": row["display_name"],
                            "version": row["version"], "installed": False,
                            "custom": True, "added_by": row["username"],
                            "pending": True, "versions": []}
        library[key]["versions"].append(dict(row))
        if not library[key]["added_by"]:
            library[key]["added_by"] = row["username"]
    # Include legacy Admin uploads and older versions in the same shared library.
    tracked = {v["sha256"] for info in library.values() for v in info["versions"]}
    active_worlds = {}
    for version in ap_bridge.list_apworld_versions():
        module = version["module"]
        if version["active"]:
            active_worlds[module] = version["sha256"]
        if module not in library:
            library[module] = {"slug": module, "name": version["game"] or module,
                               "version": version["version"], "installed": False,
                               "custom": True, "added_by": "Legacy-Upload",
                               "pending": not version["active"], "versions": []}
        if version["sha256"] not in tracked:
            library[module]["versions"].append({
                "sha256": version["sha256"], "version": version["version"],
                "username": "Legacy/Admin", "approved": bool(version["active"]),
                "yaml_file": "", "source_url": version.get("source_url", ""),
            })
    for module, item in library.items():
        item["active"] = module in active_worlds
        if item["installed"] and (item["active"] or item["custom"]):
            item["installed"] = not ap_bridge.world_error(module, active_worlds=active_worlds)
        for version in item["versions"]:
            version["active"] = version["sha256"] == active_worlds.get(module)
    from hub.services import guides
    saved_guides = guides.all_by_slug()
    metadata = game_metadata.by_slug()
    owned_modules = {row["module"] for row in uploads if g.get("user") and row["created_by"] == g.user["id"]}
    for item in library.values():
        item["native_name"] = item["name"]
        item["name"] = game_metadata.display_name(item["slug"], item["native_name"])
        item["metadata"] = metadata.get(item["slug"], {})
        item["guide"] = saved_guides.get(item["slug"])
        item["can_edit_metadata"] = bool(g.get("user") and (g.user["is_admin"] or item["slug"] in owned_modules))
    return sorted([v for v in library.values() if
                   search.casefold() in " ".join((v["name"], v["native_name"], v["slug"], v["added_by"])).casefold()],
                  key=lambda v: v["name"].casefold())


def parse_metadata(form):
    description = form.get("description", "").strip()
    if len(description) > 1500:
        raise ValueError("Die Beschreibung darf höchstens 1500 Zeichen enthalten.")
    genres, seen = [], set()
    for raw in re.split(r"[,;\n]", form.get("genres", "")):
        genre = " ".join(raw.split())
        if not genre:
            continue
        key = genre.casefold()
        if key == "all":
            raise ValueError("Der Begriff 'all' ist für die Filterauswahl reserviert.")
        if len(genre) > 40 or any(ord(char) < 32 for char in genre):
            raise ValueError("Genres dürfen höchstens 40 Zeichen enthalten.")
        if key not in seen:
            genres.append(genre)
            seen.add(key)
    if len(genres) > 12:
        raise ValueError("Bitte höchstens 12 Genres angeben.")
    return dict(description=description, genres=genres)


def save_metadata(slug, values):
    db.execute("""INSERT INTO game_metadata(module,description,genres,author)
        VALUES (?,?,?,?) ON CONFLICT(module) DO UPDATE SET
        description=excluded.description,genres=excluded.genres,
        author=excluded.author,updated_at=CURRENT_TIMESTAMP""",
        (slug, values["description"], db.dumps(values["genres"]), g.user["id"]))


def save_metadata_field(slug, field, value):
    """Update one validated catalog field without overwriting another editor's work."""
    if field not in ("description", "genres", "title", "cover"):
        raise ValueError("Unbekanntes Katalogfeld.")
    db.execute(f"""INSERT INTO game_metadata(module,{field},author) VALUES (?,?,?)
        ON CONFLICT(module) DO UPDATE SET {field}=excluded.{field},
        author=excluded.author,updated_at=CURRENT_TIMESTAMP""",
        (slug, value, g.user["id"]))


@bp.get("/games/<slug>/cover")
def game_cover(slug):
    if g.user is None:
        abort(404)
    row = db.query("SELECT cover FROM game_metadata WHERE module=? AND cover IS NOT NULL", (slug,), one=True)
    if row is None:
        abort(404)
    return send_file(BytesIO(row["cover"]), mimetype="image/webp")


@bp.route("/games/<slug>/metadata/edit", methods=["GET", "POST"])
def metadata_edit(slug):
    if not g.user:
        return redirect(url_for("login", next=request.path))
    item = next((row for row in game_catalog.enrich(all_games()) if row["slug"] == slug), None)
    if item is None:
        abort(404)
    if not item["can_edit_metadata"]:
        abort(403)
    section = request.form.get("_section", "") if request.method == "POST" else ""
    if section and section not in ("description", "genres", "title", "cover"):
        abort(400)
    values = dict(title=item["name"], description=item["catalog"]["description"],
                  genres=", ".join(item["catalog"]["genres"] if item["catalog"]["genres"] != ["Noch nicht zugeordnet"] else []))
    if request.method == "POST":
        values = {**values, **request.form}
        if request.form.get("_action") == "reset":
            if section == "cover":
                save_metadata_field(slug, "cover", None)
            elif not section:
                db.execute("DELETE FROM game_metadata WHERE module=?", (slug,))
            else:
                abort(400)
            flash("Eigene Katalogangaben zurückgesetzt.", "info")
        else:
            try:
                if section == "title":
                    save_metadata_field(slug, section, game_metadata.validate_title(request.form.get("title", "")))
                elif section == "cover":
                    save_metadata_field(slug, section, game_metadata.prepare_cover(request.files.get("cover")))
                elif section:
                    value = parse_metadata({section: request.form.get(section, "")})[section]
                    save_metadata_field(slug, section, db.dumps(value) if section == "genres" else value)
                else:
                    save_metadata(slug, parse_metadata(request.form))
            except ValueError as exc:
                flash(str(exc), "error")
                return render_template("game_metadata.html", item=item, values=values, section=section), 400
            flash("Spielangaben gespeichert.", "info")
        return redirect(url_for("game", slug=slug, _anchor="game-" + section if section else "game-overview"))
    return render_template("game_metadata.html", item=item, values=values)


def valid_yaml(data: bytes, game_name: str):
    if not data:
        return ""
    if len(data) > YAML_LIMIT:
        raise ValueError("YAML-Vorlage ist größer als 512 KiB.")
    try:
        text = data.decode("utf-8-sig")
        parsed = yaml.safe_load(text)
    except (UnicodeError, yaml.YAMLError) as exc:
        raise ValueError("Die YAML-Vorlage ist ungültig oder nicht UTF-8.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Die YAML-Vorlage muss ein YAML-Objekt enthalten.")
    if "name" not in parsed or "game" not in parsed:
        raise ValueError("Die YAML-Vorlage benötigt name und game.")
    if parsed["game"] != game_name:
        raise ValueError("Der game-Eintrag muss zum hinterlegten APWorld-Spielnamen passen.")
    return text


def lobby_context():
    sid = request.args.get("session", type=int)
    if sid and db.query(
        "SELECT 1 FROM sessions s JOIN lobby_members m ON m.session_id=s.id "
        "WHERE s.id=? AND s.locked=0 AND m.user_id=?", (sid, g.user["id"]), one=True
    ):
        return sid
    return None


def upload_state(row):
    slug, sha = row["module"], row["sha256"]
    active = any(v["active"] and v["sha256"] == sha for v in ap_bridge.list_apworld_versions())
    if not active:
        return "archived" if row["approved"] else "review"
    if not ap_bridge.world_error(slug, sha):
        return "ready"
    progress = ap_bridge.extract_activity()
    if progress.get("status") == "queued":
        return "queued"
    if progress.get("status") == "running":
        return "activating" if progress.get("phase") == "sync" else "reading"
    # Publication may have finished between the first schema read and the status read.
    return "ready" if not ap_bridge.world_error(slug, sha) else "failed"


@bp.get("/games/community/uploads/<sha256>")
def upload_status(sha256):
    if not g.user:
        return auth.login_required_response(request.full_path.rstrip("?"))
    row = db.query("SELECT * FROM community_games WHERE sha256=?", (sha256,), one=True)
    if not row:
        abort(404)
    state = upload_state(row)
    if request.accept_mimetypes.best == "application/json":
        response = jsonify(state=state)
        response.headers["Cache-Control"] = "no-store"
        return response
    return render_template("community_add.html", upload=row, state=state, lobby=lobby_context())


@bp.route("/games/community/add", methods=["GET", "POST"])
@artifact_changes.changing()
def game_add():
    if g.user is None:
        return auth.login_required_response()
    lobby = lobby_context()
    wants_json = request.accept_mimetypes.best == "application/json"

    def upload_error(message):
        if wants_json:
            return jsonify(error=i18n.t(message)), 400
        flash(message, "error")
        return render_template("community_add.html", lobby=lobby), 400

    if request.method == "GET":
        return render_template("community_add.html", lobby=lobby)
    archive = request.files.get("apworld")
    if not archive or not archive.filename.lower().endswith(".apworld"):
        return upload_error("Bitte eine .apworld-Datei auswählen.")
    source = request.form.get("source_url", "").strip()
    label = request.form.get("name", "").strip()
    try:
        metadata = parse_metadata(request.form)
        data = archive.stream.read(apworld_library.MAX_UPLOAD + 1)
        info = apworld_library.inspect_bytes(data)
        if not label:
            label = info["game"] or info["module"]
        if len(label) > 100:
            raise ValueError("Spielname ist zu lang.")
        if source:
            u = urlsplit(source)
            if u.scheme != "https" or not u.hostname or u.username or u.password or len(source) > 500:
                raise ValueError("Die Quelle muss eine gültige HTTPS-URL sein.")
        yaml_upload = request.files.get("yaml")
        yaml_data = b""
        if yaml_upload and yaml_upload.filename:
            if not yaml_upload.filename.lower().endswith((".yaml", ".yml")):
                raise ValueError("YAML-Datei muss auf .yaml oder .yml enden.")
            yaml_data = yaml_upload.stream.read(YAML_LIMIT + 1)
            valid_yaml(yaml_data, info["game"] or label)
        # Save only after all inputs pass validation.
        has_metadata = bool(metadata["description"] or metadata["genres"])
        existing_module = next((row for row in all_games() if row["slug"] == info["module"]), None)
        if has_metadata and existing_module and not existing_module["can_edit_metadata"]:
            raise ValueError("Katalogangaben bestehender Spiele können nur der Uploader oder ein Admin ändern.")
        with ap_bridge.ap_lock:
            actor = db.query("SELECT * FROM users WHERE id=?", (g.user["id"],), one=True)
            activate = auth.trusted(actor)
            if db.query("SELECT 1 FROM community_games WHERE sha256=?", (info["sha256"],), one=True):
                raise ValueError("Diese APWorld-Version ist bereits in der Bibliothek vorhanden.")
            apworld_library.store(data, source_url=source, activate=activate)
            yaml_relative = ""
            if yaml_data:
                folder = config.DATA / "community" / info["sha256"]
                folder.mkdir(parents=True, exist_ok=True)
                with (folder / "options.yaml").open("xb") as original:
                    original.write(yaml_data)
                yaml_relative = info["sha256"]
            db.execute("""INSERT INTO community_games
                     (sha256,module,display_name,version,created_by,yaml_file,source_url,approved,yaml_sha256)
                     VALUES (?,?,?,?,?,?,?,?,?)""",
                       (info["sha256"], info["module"], label, info["version"],
                        g.user["id"], yaml_relative, source, int(activate), hashlib.sha256(yaml_data).hexdigest() if yaml_data else ""))
            # New APWorld versions without metadata never erase existing catalog edits.
            if has_metadata:
                save_metadata(info["module"], metadata)
    except (ValueError, OSError) as exc:
        return upload_error(str(exc))
    if activate:
        try:
            ap_bridge.start_extract()
        except (OSError, RuntimeError):
            from flask import current_app
            current_app.logger.exception("Could not start APWorld option extraction")
    status_url = url_for("community.upload_status", sha256=info["sha256"], session=lobby)
    return (jsonify(url=status_url), 201) if wants_json else redirect(status_url)


@bp.route("/games/community/<sha256>/yaml")
def download_yaml(sha256):
    if g.user is None:
        abort(401)
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        abort(404)
    row = db.query("SELECT yaml_file FROM community_games WHERE sha256=?", (sha256,), one=True)
    if not row or row["yaml_file"] != sha256:
        abort(404)
    path = config.DATA / "community" / sha256 / "options.yaml"
    if not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, download_name="options.yaml",
                     mimetype="text/yaml")


@bp.route("/games/community/<sha256>/apworld")
def download_apworld(sha256):
    if g.user is None:
        abort(401)
    try:
        path = ap_bridge.archived_apworld(sha256)
    except ValueError:
        abort(404)
    module = apworld_library.inspect_bytes(path.read_bytes())["module"]
    return send_file(path, as_attachment=True, download_name=module + ".apworld",
                     mimetype="application/octet-stream")


@bp.route("/games/community/<sha256>/approve", methods=["POST"])
@artifact_changes.changing()
def approve(sha256):
    if not g.user:
        abort(401)
    if not auth.trusted(g.user):
        abort(403)
    row = db.query("SELECT * FROM community_games WHERE sha256=?", (sha256,), one=True)
    if row is None:
        try:
            path = ap_bridge.archived_apworld(sha256)
            info = apworld_library.inspect_bytes(path.read_bytes())
            row = dict(display_name=info['game'] or info['module'])
        except ValueError:
            abort(404)
    if not ap_bridge.trusted_custom_execution():
        flash("Aktivierung benötigt HUB_TRUSTED_APWORLDS=1. Eine Python-Sandbox ist nicht vorhanden.", "error")
        return redirect(url_for("games"))
    try:
        with ap_bridge.ap_lock:
            if not auth.trusted(db.query("SELECT * FROM users WHERE id=?", (g.user["id"],), one=True)):
                abort(403)
            ap_bridge.activate_apworld(sha256)
        db.execute("UPDATE community_games SET approved=1 WHERE sha256=?", (sha256,))
        ap_bridge.start_extract()
        flash(f"{row['display_name']} aktiviert. Spieloptionen werden eingelesen.", "info")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("games"))
