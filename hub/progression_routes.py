"""Spoiler-gated seed search and own-slot progression. Old UT routes stay retired."""
from flask import Blueprint, abort, g, jsonify, render_template, request, session
from werkzeug.exceptions import HTTPException
from progression_model import digest
from . import ap_bridge, auth, console_routes, db, i18n, progression, live_store, rounds
from .services.item_finder import helpful_singles, player_items
from .services import round_cooperation as cooperation
from .services import group_progression

bp = Blueprint('progression',__name__)
PREFIX = '/sessions/<int:sid>/builds/<int:build_id>/progression'


@bp.errorhandler(HTTPException)
def error(exc):
    if exc.code == 401:
        return auth.login_required_response()
    return jsonify(error=i18n.http_error(exc)),exc.code


@bp.after_request
def private(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def access(sid,bid,reveal=True):
    room, build, own = console_routes.access(sid,bid)
    if reveal and bid not in session.get('progression_spoilers',[]):
        abort(403,'Bitte die Fundort-Spoiler zuerst bewusst freigeben.')
    return room,build,own


@bp.route(PREFIX)
def page(sid,build_id):
    room,build,own = access(sid,build_id,False)
    slots = db.loads(build['snapshot']).get('slots', [])
    return render_template('progression.html', room=room, build=build, own=own, slots=slots,
                           round_colors=rounds.player_colors(slots))


@bp.route(PREFIX+'/consent',methods=['POST'])
def consent(sid,build_id):
    access(sid,build_id,False)
    grants = session.get('progression_spoilers',[])
    grants = [b for b in grants if b!=build_id]
    if request.form.get('reveal') == '1':
        grants.append(build_id)
    session['progression_spoilers'] = grants[-20:]
    return jsonify(revealed=build_id in grants)


@bp.route(PREFIX+'/state')
def state(sid,build_id):
    _,build,_ = access(sid,build_id,False)
    revealed = build_id in session.get('progression_spoilers', [])
    if request.args.get('consent_only') == '1':
        return jsonify(revealed=revealed)
    evidence = progression.manifest(build)
    summary,rows = progression.placements(build)
    return jsonify(revealed=revealed,
                   support='partial' if evidence and evidence.get('static',{}).get('state')=='ready' else 'basic',
                   available=rows is not None, static_available=bool(evidence and evidence.get('static',{}).get('state')=='ready'))


@bp.route(PREFIX+'/items')
def items(sid,build_id):
    recipient = request.args.get('recipient')
    _,build,own = access(sid,build_id,reveal=recipient is None)
    category = request.args.get('category','all')
    owner = request.args.get('owner','all')
    status = request.args.get('status','all')
    receipt = request.args.get('receipt', 'all')
    if (category not in ('all','progression','useful','filler','trap') or owner not in ('all','mine')
            or status not in ('all','checked','unchecked','unknown')
            or receipt not in ('all', 'received', 'not_received', 'unknown')):
        abort(400)
    try:
        page = int(request.args.get('page','1'))
        limit = int(request.args.get('limit','50'))
        if page<1 or not 1<=limit<=50:
            raise ValueError()
    except ValueError:
        abort(400)
    slots = {slot['slot'] for slot in db.loads(build['snapshot']).get('slots', [])}
    query = request.args.get('q', '').strip()[:100]
    if recipient is not None:
        focus = request.args.get('focus', 'all')
        world = request.args.get('world', 'all')
        if (recipient not in slots or world not in ('all', 'other', 'outgoing')
                or focus not in ('all', 'open', 'received', 'unknown', 'needed', 'found', 'help', 'useful', 'others')
                or (world != 'all' and focus not in ('all', 'open', 'received', 'unknown'))):
            abort(400)
        reveal = build_id in session.get('progression_spoilers', [])
        if (focus == 'others' or world != 'all') and not reveal:
            abort(403, 'Bitte die Fundort-Spoiler zuerst bewusst freigeben.')
        cached = None
        if focus == 'useful':
            if not reveal:
                abort(403, 'Bitte die Fundort-Spoiler zuerst bewusst freigeben.')
            slot = next((slot for slot in own if slot['slot'] == recipient), None)
            if not slot:
                abort(403, 'Du kannst nur deinen eigenen Spielslot analysieren.')
            cached = progression.job(build, slot, g.user['id'])
        return jsonify(player_items(build, own, recipient, query, receipt, reveal, page, limit, focus, cached,
                                    world=world))
    finder_slot = request.args.get('finder_player') or None
    recipient_slot = request.args.get('recipient_player') or None
    if any(name is not None and name not in slots for name in (finder_slot, recipient_slot)):
        abort(400)
    return jsonify(progression.find(build, own, query, category, owner, status, page, limit,
                                    recipient_slot=recipient_slot, finder_slot=finder_slot, receipt_filter=receipt,
                                    location_query=request.args.get('location', '').strip()[:100]))


def own_slot(own):
    name = request.values.get('slot',own[0]['slot'] if len(own)==1 else '')
    slot = next((slot for slot in own if slot['slot']==name),None)
    if not slot:
        abort(403,'Du kannst nur deinen eigenen Spielslot analysieren.')
    return slot


@bp.route(PREFIX+'/group', methods=['GET', 'POST'])
def group(sid, build_id):
    _, build, own = access(sid, build_id)
    if not own:
        abort(403)
    reachability = request.args.get('reachability', 'reachable')
    page = request.args.get('page', 1, type=int)
    if reachability not in group_progression.REACHABILITY or page < 1:
        abort(400)
    start = request.method == 'POST'
    if start:
        if build['completed_at']:
            abort(409)
        limited = auth.consume_attempt('progression-analysis', str(g.user['id']), 30)
        if limited:
            return limited
    return jsonify(group_progression.overview(build, reachability, page, start))


@bp.route(PREFIX+'/cooperation', methods=['GET', 'POST'])
def cooperation_data(sid, build_id):
    _, build, own = access(sid, build_id)
    uid = g.user['id']
    if request.method == 'GET':
        view = request.args.get('view', 'tasks')
        if view == 'marks':
            slot = own_slot(own)
            return jsonify(ids=[row['location_id'] for row in db.query(
                'SELECT location_id FROM check_bookmarks WHERE build_id=? AND user_id=? AND slot=?',
                (build_id, uid, slot['slot']))])
        if view == 'checks':
            return jsonify(cooperation.bookmarks(build, uid, own_slot(own)))
        if view == 'comments':
            task_id = request.args.get('task', type=int)
            if task_id is None or not 1 <= task_id < 2**63:
                abort(400)
            return jsonify(comments=cooperation.comments(build_id, task_id))
        page = request.args.get('page', 1, type=int)
        if view != 'tasks' or not 1 <= page <= 200:
            abort(400)
        return jsonify(cooperation.tasks(build, own, uid, page))
    if build['completed_at']:
        abort(409, 'Diese Runde ist abgeschlossen. Die gespeicherten Angaben bleiben lesbar.')
    form = request.form
    action = form.get('action')
    if action in ('bookmark', 'forget', 'edit_check'):
        slot = own_slot(own)
        location = form.get('location', type=int)
        mark, note = form.get('mark', 'later'), form.get('note', '').strip()
        if location is None or not -(2**63) <= location < 2**63 or mark not in cooperation.MARKS or len(note) > 280:
            abort(400)
        marked = cooperation.bookmark(build, uid, slot, location, action, mark, note)
        if action == 'bookmark' and not marked:
            abort(404)
        return jsonify(marked=marked)
    if action == 'create_task':
        accepted = cooperation.create_task(build, uid, own, form)
    elif action == 'create_group_task':
        if not own:
            abort(403)
        limited = auth.consume_attempt('progression-analysis', str(uid), 30)
        if limited:
            return limited
        copy = group_progression.task_candidate(build, form)
        if not copy:
            abort(409, 'Diese Empfehlung hat sich geändert. Aktualisiere die Gruppenanalyse.')
        accepted = cooperation.create_task(build, uid, own, form, group_copy=copy)
    else:
        task_id = form.get('task', type=int)
        if task_id is None or not 1 <= task_id < 2**63:
            abort(400)
        accepted = cooperation.change_task(build, uid, task_id, action, form)
    if not accepted:
        abort(400, 'Diese Aufgabe konnte nicht geändert werden.')
    return jsonify(ok=True)


def analysis_overview(result):
    overview = {key: result[key] for key in ('state', 'reason', 'observed_at', 'singles_complete') if key in result}
    if result['state'] != 'ready':
        return overview
    reachable = result.get('reachable', [])
    overview['reachable_count'] = len(reachable)
    if reachable:
        overview['next_check'] = reachable[0]['name']
        return overview

    best = next(helpful_singles(result), None)
    if best:
        item = best['items'][0]
        overview['next_item'] = dict(name=item['name'], checks=len(best['new_checks']),
                                     regions=len(best['new_regions']))
    return overview


@bp.route(PREFIX+'/analysis',methods=['GET','POST'])
def analysis(sid,build_id):
    _,build,own = access(sid,build_id)
    slot = own_slot(own)
    mode = request.values.get('mode','items')
    if mode not in ('items','goal'):
        abort(400)
    overview = request.args.get('overview') == '1'
    target = None
    kind = request.values.get('target_kind','')
    if overview and (request.method != 'GET' or mode != 'items' or kind):
        abort(400)
    if kind:
        if kind == 'location':
            try:
                target=dict(kind=kind,id=int(request.values.get('target_id','')))
            except ValueError:
                abort(400)
        elif kind == 'region':
            target=dict(kind=kind,name=request.values.get('target_name','')[:200])
        else:
            abort(400)
    if request.method=='POST':
        limited = auth.consume_attempt('progression-analysis',str(g.user['id']),30)
        if limited:
            return limited
    if target:
        evidence=progression.manifest(build)
        if evidence:
            pid=next((p['id'] for p in evidence['model']['players'] if p['name']==slot['slot']),None)
            valid=(any(l['player']==pid and l['id']==target['id'] for l in evidence['model']['locations'])
                   if target['kind']=='location' else any(r['player']==pid and r['name']==target['name'] for r in evidence['model'].get('regions',[])))
            if not valid:
                abort(400)
    automatic = request.values.get('automatic') == '1'
    if automatic and (mode != 'items' or target):
        abort(400)
    result = progression.job(build, slot, g.user['id'], request.method == 'POST', target, mode,
                             automatic=automatic)
    result.pop('bookmark_scope', None)
    if mode == 'goal':
        # Only explicit, fixed seed options are reliable without game-specific rules.
        goal = slot.get('values', {}).get('goal')
        result['goal_name'] = goal if isinstance(goal, str) and goal and not goal.startswith('random') else None
        summary = live_store.round_summary(live_store.current(build_id), build)
        player = next((p for p in summary['players'] if p['name'] == slot['slot']), {})
        result['goal_reached'] = player.get('goal')
        result['goal_stale'] = player.get('stale', True)
    if overview:
        return jsonify(analysis_overview(result))
    if result.get('reason') == 'runtime_changed' and slot.get('apworld_sha256'):
        active = next((world for world in ap_bridge.list_apworld_versions()
                       if world['module'] == slot['game'] and world['active']), None)
        if active and active['sha256'] != slot['apworld_sha256']:
            result['world_version'] = dict(expected=slot.get('game_version'), active=active['version'])
    # Static sphere positions are theoretical progression, never current reachability.
    evidence = progression.manifest(build)
    static = evidence.get('static', {}) if evidence else {}
    spheres = static.get('spheres', [])
    observe_spheres = bool(spheres) and mode == 'items'
    rows = (progression.find(build, own, limit=0, owner='all' if observe_spheres else 'mine')['rows']
            if observe_spheres or result['state'] == 'ready' else [])
    if result['state'] == 'ready':
        verified = {(r['finder'], r['location_id']): r for r in rows if r['recipient_player']['name'] == slot['slot']}
        for row in result.get('singles',[]) + result.get('combinations',[]):
            for item in row['items']:
                item['placements'] = [verified[(loc['finder'],loc['location_id'])] for loc in item['locations']
                                      if (loc['finder'],loc['location_id']) in verified]
        for row in result.get('necessity',[]):
            row['placement'] = verified.get((row['finder'],row['location_id']))
    if evidence:
        pid = next((p['id'] for p in evidence['model']['players'] if p['name']==slot['slot']),None)
        checks = {row['location_id']: row['check_status'] for row in rows if row['finder'] == pid}
        steps = []
        for number, sphere in enumerate(spheres, 1):
            locations = []
            for loc in sphere['locations']:
                if loc['player'] == pid:
                    check = checks.get(loc['id'], 'unknown') if type(loc['id']) is int else 'unknown'
                    locations.append(dict(loc, check_status=check) if observe_spheres else loc)
            steps.append(dict(number=number, unreachable=sphere['unreachable'], locations=locations))
        result['static'] = dict(complete=static.get('complete', False), spheres=steps)
    result['slot'] = slot['slot']
    if mode == 'items':
        metadata = {key: result[key] for key in ('slot', 'state', 'reason', 'inventory_stale', 'observed_at',
                                                 'singles_complete', 'signature', 'world_version') if key in result}
        revision = digest({key: value for key, value in result.items() if key != 'observed_at'})
        if request.args.get('known') == revision:
            return jsonify(**metadata, revision=revision, unchanged=True)
        result['revision'] = revision
    return jsonify(result)
