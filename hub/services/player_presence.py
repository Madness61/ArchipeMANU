"""Presence evidence from the existing, seed-verified room reader."""
import re
import threading


_AUXILIARY = {'TextOnly', 'Tracker', 'PopTracker', 'HintGame', 'ArchipeMANU-Reader'}
# MultiServer 0.6.8 prints join and part tags in a single server-generated part.
_CLIENT_SUFFIX = re.compile(r" Client\(\d+\.\d+\.\d+\), (.+)\.$")
_TAG = re.compile(r"'([\w .:/+-]{1,80})'")


def _valid_tags(tags):
    return isinstance(tags, list) and all(isinstance(tag, str) for tag in tags)


def _client_kind(tags):
    if not _valid_tags(tags):
        return None
    if _AUXILIARY.intersection(tags):
        return 'aux'
    return 'game' if 'AP' in tags else None


def _announcement(packet):
    parts = packet.get('data')
    if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
        return ''
    text = parts[0].get('text')
    return text if isinstance(text, str) and len(text) <= 2000 else ''


def _printed_tags(value):
    if value in ('[]', 'set()'):
        return []
    if not (value.startswith('[') and value.endswith(']') or value.startswith('{') and value.endswith('}')):
        return None
    tags = [_TAG.fullmatch(field) for field in value[1:-1].split(', ')]
    return [tag[1] for tag in tags] if all(tags) else None


def _joining_kind(packet, team, game):
    tags = packet.get('tags')
    role = _client_kind(tags)
    if role or not game or not _valid_tags(tags):
        return role
    # Some native clients omit AP or send only DeathLink. MultiServer's
    # authenticated Join identifies the game role explicitly in that case.
    text = _announcement(packet)
    suffix = _CLIENT_SUFFIX.search(text)
    if suffix and text[:suffix.start()].endswith(f' (Team #{team + 1}) playing {game} has joined.'):
        reported = _printed_tags(suffix[1])
        if reported is not None and set(reported) == set(tags):
            return 'game'
    return None


def _departing_kind(packet, team):
    tags = packet.get('tags')
    role = _client_kind(tags)
    if role:
        return role
    text = _announcement(packet)
    suffix = _CLIENT_SUFFIX.search(text)
    if not suffix:
        return None
    reported = _printed_tags(suffix[1])
    if reported is None or (tags is not None and (not _valid_tags(tags) or set(tags) != set(reported))):
        return None
    role = _client_kind(reported)
    if role is None and text[:suffix.start()].endswith(f' (Team #{team + 1}) has left the game.'):
        return 'game'
    return role


def _old_tags(packet, team):
    tags = packet.get('tags')
    text = _announcement(packet)
    _, marker, change = text.partition(f' (Team #{team + 1}) has changed tags from ')
    if marker and change.endswith('.') and _valid_tags(tags):
        before, separator, after = change[:-1].rpartition(' to ')
        reported = _printed_tags(after)
        if separator and reported is not None and set(reported) == set(tags):
            return _printed_tags(before)
    return None


def _remove_connection(counts, role):
    for known in ('game', 'aux'):
        if role is None or known == role:
            counts[known] = max(0, counts[known] - 1)


def _change_tags(counts, packet, team):
    old = _old_tags(packet, team)
    new = _client_kind(packet.get('tags'))
    old_group = None
    if old is not None:
        old_group = 'aux' if _AUXILIARY.intersection(old) else 'game'
    new_group = 'aux' if new == 'aux' else 'game'
    if old_group == new_group:
        # A feature toggle on the same connection preserves the observed lower bound.
        if new:
            counts[new] = max(1, counts[new])
        return
    _remove_connection(counts, old_group)
    if new:
        counts[new] += 1


class Presence:
    def __init__(self):
        self.lock = threading.Lock()
        self.address = None
        self.current = {}
        self.last = {}

    def begin(self, address):
        with self.lock:
            if self.address != address:
                self.last.clear()
            self.address = address
            self.current.clear()

    def gap(self):
        with self.lock:
            self.current.clear()

    def observe(self, packet, players, team, observer_slot, at, aliases=None):
        kind = packet.get('type')
        with self.lock:
            if kind == 'CommandResult':
                self.roster(packet, players, team, observer_slot, at)
                self.status_roster(packet, players, team, at, aliases or {})
                return
            number = packet.get('slot')
            if (type(number) is not int or type(packet.get('team')) is not int or packet['team'] != team
                    or number not in players
                    or players[number]['type'] != 1):
                return
            slot = players[number]['name']
            counts = self.current.setdefault(slot, dict(total=None, game=0, aux=0))
            previous = self.state(counts)
            if kind == 'Join':
                client = _joining_kind(packet, team, players[number].get('game'))
                if counts['total'] is not None:
                    counts['total'] += 1
                if client in ('game', 'aux'):
                    counts[client] += 1
            elif kind == 'Part':
                _remove_connection(counts, _departing_kind(packet, team))
                if counts['total'] is not None:
                    counts['total'] = counts['total'] - 1 if counts['total'] else None
            elif kind == 'TagsChanged':
                _change_tags(counts, packet, team)
            else:
                return
            if counts['total'] is not None and counts['total'] < counts['game'] + counts['aux']:
                counts['total'] = None
            self.remember(slot, counts, at, kind, client if kind == 'Join' else None, previous)

    def roster(self, packet, players, team, observer_slot, at):
        # MultiServer broadcasts its small-room !players roster. Only entries
        # explicitly marked absent provide a baseline. No command is sent here.
        names = [p['name'] for _, p in sorted(players.items()) if p['type'] == 1]
        if not 0 < len(names) < 10 or any(not re.fullmatch(r'[^()\s]+', name) for name in names):
            return
        parts = packet.get('data')
        if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
            return
        text = parts[0].get('text')
        if not isinstance(text, str) or len(text) > 2000:
            return
        roster = ' '.join(rf'({re.escape(name)}|\({re.escape(name)}\))' for name in names)
        match = re.fullmatch(rf'(\d+) players of {len(names)} connected :: Team #{team + 1}: {roster}', text)
        if not match or not observer_slot or f'({observer_slot})' in match.groups()[1:]:
            return
        present = sum(not field.startswith('(') for field in match.groups()[1:])
        if int(match[1]) != present:
            return
        for name, field in zip(names, match.groups()[1:]):
            if field.startswith('('):
                self.current[name] = counts = dict(total=0, game=0, aux=0)
                self.remember(name, counts, at, 'Roster')

    def status_roster(self, packet, players, team, at, aliases):
        # MultiServer's private !status reply reports socket counts by alias.
        # Socket counts can rule out a client, but cannot prove gameplay.
        data = packet.get('data')
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
            return
        text = data[0].get('text')
        prefix = f'Player Status on team {team}:\n'
        if not isinstance(text, str) or not text.startswith(prefix) or len(text) > 65536:
            return
        names = {}
        for number, player in players.items():
            alias = aliases.get(number) or player['name']
            if '\n' in alias or alias in names:
                return
            names[alias] = player
        observed = {}
        for line in text[len(prefix):].splitlines():
            match = re.fullmatch(r'(.+) has (\d{1,6}) connections?(?: and (?:has finished|is ready))?\. \(\d+/\d+\)', line)
            if not match or match[1] not in names or match[1] in observed:
                return
            observed[match[1]] = int(match[2])
        for alias, count in observed.items():
            player = names[alias]
            if player['type'] != 1:
                continue
            slot = player['name']
            counts = self.current.setdefault(slot, dict(total=None, game=0, aux=0))
            if count < counts['game'] + counts['aux']:
                counts.update(game=0, aux=0)
            counts['total'] = count
            self.remember(slot, counts, at, 'Roster')

    def remember(self, slot, counts, at, event, client=None, previous=None):
        state = self.state(counts)
        if state == 'unknown':
            return
        last = self.last.setdefault(slot, {})
        last['observed_at'] = at
        if event == 'Join' and client == 'game':
            last['joined_at'] = at
        if event == 'Part' and previous == 'connected' and state == 'disconnected':
            last['parted_at'] = at

    @staticmethod
    def state(counts):
        if counts['game']:
            return 'connected'
        if counts['total'] == counts['aux']:
            return 'disconnected'
        return 'unknown'

    def snapshot(self, address, covered, own):
        with self.lock:
            if address != self.address:
                return {}
            result = {}
            for slot in self.current.keys() | self.last.keys():
                state = self.state(self.current[slot]) if covered and slot in self.current else 'unknown'
                if state == 'unknown' and (not covered or slot not in self.current) and slot in self.last:
                    state = 'stale'
                details = self.last.get(slot, {}) if slot in own else {}
                result[slot] = dict(state=state, **details)
            return result
