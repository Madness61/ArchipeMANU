"""Ephemeral website presence for fellow participants in current rounds only."""
import threading
import time

from flask import current_app

from hub import db

TTL = 65
_lock = threading.Lock()


def heartbeat(user_id, requested):
    # A heartbeat anywhere in the Hub counts for each shared active round.
    # After generation the seed, not a mutable lobby, defines the team.
    rows = db.query("""
        WITH membership AS (
            SELECT session_id FROM lobby_members WHERE user_id=?
            UNION SELECT session_id FROM entries WHERE user_id=?
        )
        SELECT s.id, s.locked, b.status, b.snapshot
        FROM sessions s JOIN membership m ON m.session_id=s.id
        LEFT JOIN seed_builds b ON b.id=(
            SELECT MAX(id) FROM seed_builds WHERE session_id=s.id)
        WHERE s.completed_at IS NULL
          AND (s.locked=0 OR b.completed_at IS NULL)
    """, (user_id, user_id))
    teams = {}
    for row in rows:
        sid = row['id']
        if row['locked'] and row['status'] == 'succeeded':
            members = {slot.get('player_id') for slot in db.loads(row['snapshot']).get('slots', [])}
            if user_id not in members:
                continue
        elif sid in requested:
            members = {r['user_id'] for r in db.query("""
                SELECT user_id FROM lobby_members WHERE session_id=?
                UNION SELECT user_id FROM entries WHERE session_id=?""", (sid, sid))}
        else:
            members = set()
        teams[sid] = members

    with _lock:
        now = time.monotonic()
        expires = current_app.extensions.setdefault('hub_presence', {})
        for key in list(expires):
            if expires[key] <= now or (key[1] == user_id and key[0] not in teams):
                del expires[key]
        for sid in teams:
            expires[sid, user_id] = now + TTL
        return {str(sid): sorted(uid for uid in members if (sid, uid) in expires)
                for sid, members in teams.items() if sid in requested}
