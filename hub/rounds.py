"""Task-oriented round navigation; reads existing records without new persistence."""
import io
import json
import re
from pathlib import Path
import zipfile

from flask import g

from . import ap_bridge, config, db


def catalog():
    uid = g.user["id"]
    rows = db.query("""SELECT s.*,u.username AS host_name,
        (SELECT COUNT(DISTINCT user_id) FROM (
            SELECT user_id FROM lobby_members WHERE session_id=s.id
            UNION SELECT user_id FROM entries WHERE session_id=s.id)) AS member_count,
        (SELECT COUNT(*) FROM entries e WHERE e.session_id=s.id) AS game_count,
        (s.created_by=? OR EXISTS(SELECT 1 FROM lobby_members m WHERE m.session_id=s.id AND m.user_id=?)
         OR EXISTS(SELECT 1 FROM entries e WHERE e.session_id=s.id AND e.user_id=?)) AS is_member
        FROM sessions s LEFT JOIN users u ON u.id=s.created_by
        WHERE s.locked=0 OR ?=1 OR s.created_by=?
        OR EXISTS(SELECT 1 FROM lobby_members m WHERE m.session_id=s.id AND m.user_id=?)
        OR EXISTS(SELECT 1 FROM entries e WHERE e.session_id=s.id AND e.user_id=?)
        ORDER BY s.id DESC""", (uid, uid, uid, g.user["is_admin"], uid, uid, uid))
    result = []
    for row in rows:
        room = dict(row)
        build = db.query("SELECT * FROM seed_builds WHERE session_id=? ORDER BY id DESC LIMIT 1", (room["id"],), one=True)
        state, label = phase(room, build if room["locked"] else None)
        room.update(phase=state, phase_label=label, latest_build=build)
        games = ap_bridge.index()["games"]
        room["game_names"] = [games.get(r["game"], {}).get("game", r["game"]) for r in db.query(
            "SELECT DISTINCT game FROM entries WHERE session_id=?", (room["id"],))]
        from .services.selection import session_entries, can_manage_session
        entries = session_entries(room['id'])
        room['participants'] = participants(room['id'], entries)
        if build and build['status'] == 'succeeded' and state != 'preparation':
            slots = db.loads(build['snapshot']).get('slots', [])
            room['participants'] = [dict(name=s['slot'], game=s['game_name'], ready=False) for s in slots]
            room['game_names'] = list(dict.fromkeys(s['game_name'] for s in slots))
            room['member_count'] = len({s.get('player_id') for s in slots})
            room['game_count'] = len(slots)
        own = [e for e in entries if e['user_id'] == uid]
        room['needs_selection'] = bool(not room['locked'] and (not own or any(not e['ready_valid'] for e in own)))
        ready = bool(entries) and all(p['ready'] for p in room['participants'])
        manager = can_manage_session(room)
        action, anchor = 'Zur Runde', 'play'
        if state == 'completed':
            action, anchor = 'Rückblick öffnen', 'round-recap'
        elif state == 'generating':
            action, anchor = 'Generierung ansehen', 'gen'
        elif state == 'setup':
            action, anchor = ('Verbindung einrichten', 'round-host-connection') if manager else ('Spiel vorbereiten', 'setup')
        elif state == 'running':
            action = 'Konsole öffnen' if not db.loads(build['snapshot']).get('race') else 'Jetzt spielen'
        elif not own:
            action, anchor = 'Spiel auswählen', 'game-selection'
        elif room['needs_selection']:
            action, anchor = 'Bereit melden', 'game-selection'
        elif build and room["locked"] and build["status"] in ("failed", "cancelled"):
            action, anchor = 'Generierung ansehen', 'gen'
        elif manager and ready:
            action, anchor = 'Seed generieren', 'host-controls'
        room.update(next_action=action, action_anchor=anchor)
        room['priority'] = (0 if room['needs_selection'] else 1 if manager and state == 'setup'
                            or manager and ready and state == 'preparation' else
                            {'running': 2, 'setup': 3, 'generating': 4, 'preparation': 5, 'completed': 6}[state])
        result.append(room)
    return sorted(result, key=lambda r: (not r['is_member'], r['priority'], -r['id']))


def participants(sid, entries=None):
    from .services.selection import session_entries
    entries = session_entries(sid) if entries is None else entries
    rows = [dict(name=e['username'], game=e['game_name'], ready=e['ready_valid']) for e in entries]
    selected = {e['user_id'] for e in entries}
    rows.extend(dict(name=u['username'], game=None, ready=False) for u in db.query(
        'SELECT u.id,u.username FROM lobby_members m JOIN users u ON u.id=m.user_id WHERE m.session_id=? ORDER BY u.username',
        (sid,)) if u['id'] not in selected)
    return rows


def phase(room, build):
    from .services.rounds import ACTIVE_GENERATION

    if (build and build["completed_at"]) or (not build and room["completed_at"]):
        return "completed", "Abgeschlossen"
    if build:
        if build["status"] in ACTIVE_GENERATION:
            return "generating", "Generierung"
        if build["status"] == "succeeded":
            configured = db.query("SELECT 1 FROM hosted_rooms WHERE build_id=?", (build["id"],), one=True)
            return ("running", "Laufend") if configured else ("setup", "Server einrichten")
        return "preparation", "Generierung abgebrochen" if build["status"] == "cancelled" else "Generierung fehlgeschlagen"
    return "preparation", "Vorbereitung" if not room["locked"] else "Lobby geschlossen"


def player_colors(slots):
    """Use immutable seed order for the same slot colors on every round surface."""
    colors = {}
    for index, slot in enumerate(slots, 1):
        if index <= 8:
            color = f'var(--player-color-{index})'
        else:
            hue = (index * 137.508) % 360
            color = f'light-dark(hsl({hue:.1f} 65% 35%), hsl({hue:.1f} 76% 74%))'
        colors[slot['slot']] = color
    return colors


def navigation(room, build, active, snapshot, distribution, *, live_access):
    from hub.services.rounds import _manager
    stage, label = phase(room, build)
    slots = snapshot.get('slots', [])
    return dict(round_active=active, round_ready=build['status'] == 'succeeded',
                round_phase=stage, phase_label=label, manage=_manager(room), live_access=live_access,
                race=bool(snapshot.get('race')), slots=slots, round_colors=player_colors(slots),
                round_analysis_available=bool(distribution))


def generation_error(log):
    text = log.lower()
    if 'fillerror' in text:
        return 'Archipelago konnte mit diesen Einstellungen keine gültige Itemverteilung erstellen. Prüfe die Spieleinstellungen und versuche es erneut.'
    if 'apworld-version' in text:
        return 'Eine APWorld-Version wurde geändert. Öffne die Lobby, prüfe die Spielversionen und bestätige die Einstellungen erneut.'
    if (re.search(r'\broms?\b.*\b(missing|invalid|not found|fehlt|ungültig)\b', text)
            or any(word in text for word in ('filenotfounderror', 'no such file'))):
        return 'Eine benötigte Spieldatei fehlt oder ist ungültig. Prüfe die Originaldateien und Pfade auf dem Generator-Rechner.'
    return 'Archipelago hat die Generierung abgebrochen. Die genaue Ursache steht im Fehlerprotokoll. Du kannst es mit denselben Einstellungen erneut versuchen.'


def dashboard():
    rooms = catalog()
    own = [r for r in rooms if r["is_member"]]
    focus = own[0] if own else None
    others = [r for r in rooms if (r["is_member"] or not r["locked"]) and (not focus or r["id"] != focus["id"])]
    return focus, others[:8]


def selected_build(room, history, explicit=None):
    if explicit is not None:
        from flask import abort
        match = next((b for b in history if b["id"] == explicit), None)
        if match is None:
            abort(404)
        return match
    return history[0] if room["locked"] and history else None


def personal_files(build, slots, assets, distribution):
    """Attribute patches only by container identity or an exact AP-generated filename.

    Never guess by filename substring, game alone, archive order, or lobby entry order.
    Unverified files remain downloadable in the general area.
    """
    result = {slot["slot"]: [] for slot in slots}
    players = {p["name"]: p for p in (distribution or {}).get("players", [])}
    archive_path = config.SESSIONS / "_seeds" / str(build["id"]) / "output" / build["zip_name"]
    try:
        with zipfile.ZipFile(archive_path) as archive:
            for asset in assets:
                name = Path(asset["name"]).name
                if not Path(name).suffix.lower().startswith(".ap"):
                    continue
                manifest = None
                if asset["size"] <= 16 * 1024 * 1024:
                    payload = archive.read(archive.infolist()[asset["index"]])
                    try:
                        with zipfile.ZipFile(io.BytesIO(payload)) as patch:
                            info = patch.getinfo("archipelago.json")
                            if info.file_size <= 64 * 1024 and (not info.compress_size or info.file_size / info.compress_size <= 100):
                                manifest = json.loads(patch.read(info))
                    except (zipfile.BadZipFile, KeyError, ValueError, UnicodeError):
                        pass
                for slot in slots:
                    player = players.get(slot["slot"])
                    matched = False
                    if isinstance(manifest, dict) and manifest.get("game") == slot["game_name"]:
                        if manifest.get("player_name"):
                            matched = manifest["player_name"] == slot["slot"]
                        elif player:
                            matched = manifest.get("player") == player["id"]
                    elif manifest is None and player and build["seed_name"]:
                        matched = name == f"{build['seed_name']}_P{player['id']}_{slot['slot']}{Path(name).suffix}"
                    if matched:
                        result[slot["slot"]].append(asset)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        pass
    return result
