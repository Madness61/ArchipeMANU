import unittest

from hub.services.player_presence import Presence


class PlayerPresenceTests(unittest.TestCase):
    def setUp(self):
        self.address = (1, 'server', 1234)
        self.presence = Presence()
        self.presence.begin(self.address)
        self.players = {1: dict(name='Reader', type=1), 2: dict(name='Player', type=1, game='Test World')}

    def packet(self, kind, at=1, **fields):
        self.presence.observe(dict(type=kind, **(dict(team=0, slot=2) | fields)),
                              self.players, 0, 'Reader', at)

    def state(self, *, covered=True, own=True):
        return self.presence.snapshot(self.address, covered, {'Player'} if own else set()).get('Player', {})

    def test_connections_without_a_baseline(self):
        self.assertEqual(self.state(), {})
        self.packet('Join', tags=['Tracker', 'ArchipeMANU-Reader'])
        self.packet('Join', tags=['TextOnly', 'AP'])
        self.assertEqual(self.state(), dict(state='unknown'))
        self.packet('Join', at=2, tags=['AP', 'DeathLink'])
        self.packet('Join', at=3, tags=['AP'])
        self.packet('Part', at=4, data=[dict(text="Player left. Client(0.6.8), ['TextOnly'].")])
        self.assertEqual(self.state(own=False), dict(state='connected'))
        self.packet('Part', at=5, tags=['AP'])
        self.assertEqual(self.state()['state'], 'connected')
        self.packet('Part', at=6, tags=['AP'])
        self.assertEqual(self.state(), dict(state='unknown', joined_at=3, observed_at=5))

    def test_roster_proves_absence_then_follows_multiple_connections(self):
        self.packet('CommandResult', data=[dict(text='1 players of 2 connected :: Team #1: Reader (Player)')])
        self.assertEqual(self.state(), dict(state='disconnected', observed_at=1))
        self.packet('Join', at=2, tags=['TextOnly'])
        self.packet('Join', at=3, tags=['AP'])
        self.packet('TagsChanged', at=4, tags=['AP', 'DeathLink'])
        self.packet('Part', at=5, tags=['AP'])
        self.assertEqual(self.state()['state'], 'unknown')
        self.packet('Part', at=6, tags=['TextOnly'])
        self.assertEqual(self.state()['state'], 'disconnected')
        self.assertNotIn('parted_at', self.state())
        self.packet('Join', at=7, tags=['AP'])
        self.packet('Part', at=8, data=[dict(text="Player has left the game. Client(0.6.8), ['AP'].")])
        self.assertEqual(self.state(), dict(state='disconnected', observed_at=8, joined_at=7, parted_at=8))

    def test_private_status_counts_only_prove_absence(self):
        def roster(connections):
            text = f'Player Status on team 0:\nReader has 1 connection. (0/20)\nPlayer has {connections} connections. (20/20)'
            self.packet('CommandResult', data=[dict(text=text)])

        roster(2)
        self.assertEqual(self.state(), dict(state='unknown'))
        roster(0)
        self.assertEqual(self.state()['state'], 'disconnected')
        self.packet('Join', tags=['Tracker'])
        self.assertEqual(self.state()['state'], 'disconnected')
        self.packet('Join', tags=['AP'])
        self.assertEqual(self.state()['state'], 'connected')

    def test_native_client_without_ap_tag_keeps_presence_when_toggling_deathlink(self):
        self.packet('CommandResult', data=[dict(text='1 players of 2 connected :: Team #1: Reader (Player)')])
        self.packet('Join', at=2, tags=[], data=[
            dict(text='Player (Team #1) playing Test World has joined. Client(0.6.4), set().')])
        self.assertEqual(self.state()['state'], 'connected')
        self.packet('Join', at=3, tags=['Tracker', 'AP'])
        self.packet('TagsChanged', at=4, tags=['DeathLink'], data=[
            dict(text="Player (Team #1) has changed tags from set() to {'DeathLink'}.")])
        self.assertEqual(self.state()['state'], 'connected')
        self.packet('Part', at=5, data=[
            dict(text="Player (Team #1) has left the game. Client(0.6.4), {'DeathLink'}.")])
        self.assertEqual(self.state()['state'], 'disconnected')

    def test_tracker_role_and_non_native_announcements_are_not_positive_evidence(self):
        self.packet('Join', tags=['Tracker'], data=[
            dict(text="Player (Team #1) playing Test World has joined. Client(0.6.4), {'Tracker'}.")])
        self.packet('Join', tags=['DeathLink'], data=[
            dict(text="Player (Team #1) playing Other Game has joined. Client(0.6.4), {'DeathLink'}.")])
        self.packet('Chat', tags=[], data=[
            dict(text='Player (Team #1) playing Test World has joined. Client(0.6.4), set().')])
        self.assertEqual(self.state(), dict(state='unknown'))

    def test_gap_and_address_change_discard_current_evidence(self):
        self.packet('Join', tags=['AP'])
        self.assertEqual(self.state(covered=False)['state'], 'stale')
        self.presence.gap()
        self.presence.begin(self.address)
        self.assertEqual(self.state()['state'], 'stale')
        self.packet('Join', at=2, tags=['AP'])
        self.assertEqual(self.state()['state'], 'connected')
        self.presence.begin((1, 'server', 4321))
        self.assertEqual(self.state(), {})

    def test_tags_are_required_and_unrelated_packets_are_ignored(self):
        self.packet('Join', tags=['UnknownCustomClient'])
        self.packet('Join', team=1, tags=['AP'])
        self.packet('Join', slot=True, tags=['AP'])
        self.packet('Chat', tags=['AP'])
        self.packet('CommandResult', data=[dict(text='1 players of 2 connected :: Team #1: (Reader) Player')])
        self.assertEqual(self.state(), dict(state='unknown'))
