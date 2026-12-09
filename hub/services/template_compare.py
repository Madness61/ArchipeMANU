"""Read and compare authorized YAML sources without changing the source files."""
from hashlib import sha256
import re

import yaml
from flask import abort, current_app, g
from itsdangerous import BadSignature, URLSafeTimedSerializer

from hub import ap_bridge, db, i18n, yamlgen
from hub.services import rounds
from hub.services.selection import entry_preset, group_default_ref, user_values


def _historical_build(build_id):
    build = db.query("SELECT * FROM seed_builds WHERE id=? AND status='succeeded'", (build_id,), one=True)
    if build is None:
        return None
    room = rounds._session(build['session_id'])
    snapshot = db.loads(build['snapshot'])
    if snapshot.get('race') or not rounds._allowed(room) or not rounds.seed_yaml_access(room, snapshot):
        return None
    return build, room, snapshot


def _history_label(build, room, slot):
    return f"{room['name']} · {build['seed_name'] or '#' + str(build['id'])} · {slot['slot']}"


def _history_refs(schema):
    uid = g.user['id']
    # Keep the picker bounded. An authorized older seed can also enter from its round page.
    builds = db.query("""SELECT b.id FROM seed_builds b JOIN sessions s ON s.id=b.session_id
        WHERE b.status='succeeded' AND json_valid(b.snapshot)
        AND NOT COALESCE(json_extract(b.snapshot, '$.race'), 0)
        AND EXISTS (SELECT 1 FROM json_each(b.snapshot, '$.slots') x WHERE x.type='object'
                    AND json_extract(x.value, '$.game')=?)
        AND (? OR s.created_by=? OR EXISTS (SELECT 1 FROM json_each(b.snapshot, '$.slots') x
                    WHERE x.type='object' AND json_extract(x.value, '$.player_id')=?))
        ORDER BY b.id DESC LIMIT 50""", (schema['slug'], g.user['is_admin'], uid, uid))
    for candidate in builds:
        historical = _historical_build(candidate['id'])
        if historical is None:
            continue
        build, room, snapshot = historical
        for index, slot in enumerate(snapshot.get('slots', [])):
            if slot.get('game') == schema['slug'] and slot.get('slot', '') + '.yaml' in snapshot.get('yamls', {}):
                yield f"seed:{build['id']}:{index}", _history_label(build, room, slot)


def _historical_source(schema, ref):
    match = re.fullmatch(r'seed:(\d{1,12}):(\d{1,6})', ref)
    if not match:
        return None
    build_id, index = map(int, match.groups())
    historical = _historical_build(build_id)
    if historical is None:
        return None
    build, room, snapshot = historical
    slots = snapshot.get('slots', [])
    if index >= len(slots) or slots[index].get('game') != schema['slug']:
        return None
    slot = slots[index]
    _, contents, issue = rounds.original_yaml(build_id, snapshot, slot)
    if issue:
        return None
    try:
        document, = yamlgen.load_documents(contents)
    except (ValueError, RecursionError, yaml.YAMLError):
        return None
    stored = document.get(slot['game_name'])
    if not isinstance(stored, dict):
        return None
    version = slot.get('game_version')
    comparable_defaults = bool(version and version == schema.get('version')
        and (slot.get('apworld_sha256') or '') == (schema.get('world_sha256') or '')
        and snapshot.get('archipelago_version') and snapshot['archipelago_version'] != '?'
        and snapshot['archipelago_version'] == ap_bridge.index().get('ap_version'))
    return _source(schema, _history_label(build, room, slot), stored, version=version,
                   known_defaults=comparable_defaults, historical=True)


def _source(schema, label, stored, *, version=None, known_defaults=True, historical=False, effective=None):
    return dict(label=label, stored=stored, version=version, historical=historical,
                known_defaults=known_defaults,
                effective=(yamlgen.effective_values(schema, stored) if known_defaults else stored)
                if effective is None else effective)


def _lobby_source(schema, lobby):
    if lobby is None:
        return None
    entry = db.query("SELECT * FROM entries WHERE session_id=? AND user_id=? AND game=? ORDER BY id LIMIT 1",
                     (lobby, g.user['id'], schema['slug']), one=True)
    if entry is None:
        return None
    _, template, found, _ = entry_preset(schema, entry)
    if not found:
        return None
    overrides = db.loads(entry['option_overrides'])
    personal = yamlgen.global_overrides_for(schema, db.loads(g.user['overrides']))
    return _source(schema, i18n.t('Meine Lobby-Einstellungen'), template | personal | overrides,
                   version=schema.get('version'), effective=user_values(schema, template, g.user, overrides))


def sources(schema, templates, lobby):
    result = {}
    for template in templates:
        if template.get('unavailable') and not (template.get('has_source') and _matches_original(schema, template)):
            continue
        requirement = template.get('requires', {}).get('game', {})
        version = requirement.get(schema['game']) if isinstance(requirement, dict) else None
        if isinstance(version, dict):
            minimum, maximum = version.get('min'), version.get('max')
            version = minimum if minimum == maximum else ' · '.join(
                bound + ' ' + value for bound, value in (('≥', minimum), ('≤', maximum)) if isinstance(value, str))
        current = template['ref'] == 'default' or template['ref'].startswith('preset:')
        label = template['source'] + ' · ' + template['name'] if template['ref'] != 'default' else i18n.t('APWorld-Standard')
        result[template['ref']] = _source(schema, label, template['values'],
                                          version=schema.get('version') if current else version if isinstance(version, str) else None)
    default_ref = group_default_ref(schema['slug'])
    standard = result.get(default_ref, result['default'])
    result['group'] = {**standard, 'label': i18n.t('Gruppen-Standard') + ' · ' + standard['label']}
    lobby_source = _lobby_source(schema, lobby)
    if lobby_source is not None:
        result['lobby'] = lobby_source
    return result


def _matches_original(schema, template):
    row = db.query('SELECT source_yaml,source_sha256 FROM templates WHERE id=?', (template['id'],), one=True)
    if not row or sha256(row['source_yaml'].encode('utf-8')).hexdigest() != row['source_sha256']:
        return False
    try:
        return any(isinstance(doc, dict) and doc.get(schema['game']) == template['values']
                   for doc in yamlgen.load_documents(row['source_yaml']))
    except (ValueError, RecursionError, yaml.YAMLError):
        return False


def _get_source(schema, available, ref):
    source = available.get(ref) or _historical_source(schema, ref)
    if source is None:
        abort(404)
    return source


def comparison(schema, templates, lobby, left_ref, right_ref, *, choices=False):
    available = sources(schema, templates, lobby)
    left = _get_source(schema, available, left_ref)
    right = _get_source(schema, available, right_ref)
    opts = yamlgen.options_by_key(schema)
    defaults = yamlgen.effective_values(schema)
    left_errors = yamlgen.validate_values(schema, left['effective'])
    right_errors = yamlgen.validate_values(schema, right['effective'])
    keys = opts.keys() | left['stored'].keys() | right['stored'].keys()
    missing = object()
    rows = []
    for key in sorted(keys, key=lambda key: (opts.get(key, {}).get('name', key).casefold(), key)):
        opt = opts.get(key, {})
        left_value, right_value = left['effective'].get(key, missing), right['effective'].get(key, missing)
        left_explicit, right_explicit = key in left['stored'], key in right['stored']
        equal_values = left_value is right_value or (left_value is not missing and right_value is not missing
            and yamlgen._same(opt or {'kind': ''}, left_value, right_value))
        if equal_values and left_explicit == right_explicit:
            continue
        rows.append(dict(key=key, name=opt.get('name', key), current=_value(opt, defaults.get(key, missing), missing),
                         left=_value(opt, left_value, missing, left_explicit, left_errors.get(key)),
                         right=_value(opt, right_value, missing, right_explicit, right_errors.get(key)),
                         transferable=right_value is not missing and key not in right_errors,
                         explicit_only=equal_values))
    options = dict((ref, source['label']) for ref, source in available.items())
    if choices:
        options.update(_history_refs(schema))
    options.update({left_ref: left['label'], right_ref: right['label']})
    revision = sha256(db.dumps([schema, left_ref, left, right_ref, right]).encode('utf-8')).hexdigest()
    return dict(left=left, right=right, left_ref=left_ref, right_ref=right_ref, rows=rows,
                revision=revision, sources=options, omitted=sorted(set(left_errors) & left['stored'].keys()))


def _value(option, value, missing, explicit=False, error=None):
    if value is missing:
        return dict(missing=True)
    complex_value = isinstance(value, (dict, list))
    return dict(explicit=explicit, error=error,
                label=yamlgen.display_value(option, value) if option and not complex_value else str(value),
                yaml=yamlgen.dump(value).strip() if complex_value else None)


def selected_values(result, picked, revision):
    if result['revision'] != revision:
        abort(409, 'Die Vergleichsgrundlage hat sich geändert. Bitte öffne den Vergleich erneut.')
    allowed = {row['key'] for row in result['rows'] if row['transferable']}
    if not set(picked) <= allowed:
        abort(400)
    base = {key: value for key, value in result['left']['stored'].items() if key not in result['omitted']}
    return base | {key: result['right']['effective'][key] for key in picked}


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='yaml-comparison-v1')


def sign_draft(schema, values):
    return _signer().dumps({'uid': g.user['id'], 'game': schema['slug'], 'values': values})


def read_draft(schema, token):
    try:
        draft = _signer().loads(token, max_age=8 * 60 * 60)
    except BadSignature:
        abort(409, 'Der Vergleichsentwurf ist abgelaufen. Bitte öffne den Vergleich erneut.')
    if draft['uid'] != g.user['id'] or draft['game'] != schema['slug']:
        abort(403)
    return draft['values']
