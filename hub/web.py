"""Shared Flask instance and presentation configuration; no route imports."""
import hashlib
from pathlib import Path
from flask import Flask
from hub import db, i18n, game_catalog, runtime
from hub.services import game_metadata
app = Flask('hub.app')
_asset_versions = {
    path.name: hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    for path in Path(app.static_folder).iterdir() if path.suffix in ('.css', '.js') and path.is_file()
}


@app.url_defaults
def version_static_asset(endpoint, values):
    if endpoint == 'static' and (version := _asset_versions.get(values.get('filename'))):
        values.setdefault('v', version)


app.teardown_appcontext(db.close)
app.jinja_env.globals['_'] = i18n.t
app.jinja_env.globals['http_error'] = i18n.http_error
app.jinja_env.filters['localdate'] = i18n.format_date
app.jinja_env.filters['localnumber'] = i18n.format_number
app.jinja_env.filters['catalog_label'] = game_catalog.label
app.jinja_env.filters['game_artwork'] = game_metadata.artwork
app.jinja_env.filters['game_title'] = game_metadata.display_name
app.jinja_env.globals['hub_build'] = runtime.BUILD
