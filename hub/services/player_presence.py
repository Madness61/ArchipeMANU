"""Presence evidence from the existing, seed-verified room reader."""
import re
import threading


_AUXILIARY = {'TextOnly', 'Tracker', 'PopTracker', 'HintGame', 'ArchipeMANU-Reader'}
# MultiServer 0.6.8 describes Part tags in a single server-generated text part.
_PART_TAGS = re.compile(r" Client\(\d+\.\d+\.\d+\), (?:\[([^\[\]]*)\]|\{([^{}]*)\}|set\(\))\.$")
_TAG = re.compile(r"'([\w .:/+-]{1,80})'")


def _client_kind(tags):
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        return None
    if _AUXILIARY.intersection(tags):
        return 'aux'
    # AP is the standard gameplay tag. Custom tags alone are ambiguous.
    return 'game' if 'AP' in tags else None


def _departing_kind(packet):
    if 'tags' in packet:
        return _client_kind(packet['tags'])
    data = packet.get('data')
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return None
    text = data[0].get('text')
    match = _PART_TAGS.search(text) if isinstance(text, str) and len(text) <= 2000 else None
    if not match:
        return None
    fields = (match[1] or match[2] or '').split(', ')
    tags = [_TAG.fullmatch(field) for field in fields]
    return _client_kind([tag[1] for tag in tags]) if all(tags) else None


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
            if (type(number) is not int or packet.get('team') != team or number not in players
                    or players[number]['type'] != 1):
                return
            slot = players[number]['name']
            counts = self.current.setdefault(slot, dict(total=None, game=0, aux=0))
            previous = self.state(counts)
            if kind == 'Join':
                client = _client_kind(packet.get('tags'))
                if counts['total'] is not None:
                    counts['total'] += 1
                if client in ('game', 'aux'):
                    counts[client] += 1
            elif kind in ('Part', 'TagsChanged'):
                client = _departing_kind(packet) if kind == 'Part' else None
                # Without a socket ID, an ambiguous departure could remove one
                # of the gameplay connections we previously observed.
                for role in ('game', 'aux'):
                    if client is None or client == role:
                        counts[role] = max(0, counts[role] - 1)
                if kind == 'Part' and counts['total'] is not None:
                    counts['total'] = counts['total'] - 1 if counts['total'] else None
                if kind == 'TagsChanged':
                    new_kind = _client_kind(packet.get('tags'))
                    if new_kind in ('game', 'aux'):
                        counts[new_kind] += 1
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
