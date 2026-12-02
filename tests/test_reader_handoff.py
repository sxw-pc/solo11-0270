import json
import tempfile
import unittest
from pathlib import Path

from spreadcourt.store import connect, one, replay, rows, run

ROOT = Path(__file__).resolve().parents[1]


def load():
    return json.loads((ROOT / 'fixtures' / 'reader_handoff.json').read_text(encoding='utf-8'))


class ReaderHandoffTests(unittest.TestCase):
    def setUp(self):
        self.events = load()
        self.db = {'source': connect(':memory:'),
                   'formal': connect(':memory:'), 'drill': connect(':memory:')}
        self.seen = {}
        self.last = {}
        for event in self.events:
            event_id = event['input']['event_id']
            result = run(self.db[event['db']], event['command'], dict(event['input']))
            self.seen.setdefault(event_id, result)
            self.last[event_id] = result

    def tearDown(self):
        for db in self.db.values():
            db.close()

    def first(self, event_id):
        return self.seen[event_id]

    def frame(self, event_id):
        return self.first(event_id)['frame']

    def test_source_shared_lines_keep_their_own_sequence(self):
        self.assertEqual([self.frame('boundary-A'), self.frame('boundary-A2')], ['P', 'P'])
        self.assertEqual([self.frame('boundary-X'), self.frame('boundary-Y')], ['U', 'U'])
        self.assertEqual(rows(self.db['source'], 'SELECT id, position FROM reader_cursors ORDER BY id'),
                         [{'id': 'A', 'position': 1}, {'id': 'A2', 'position': 1},
                          {'id': 'X', 'position': 1}, {'id': 'Y', 'position': 1}])

    def test_freeze_blocks_new_play_and_seek_but_keeps_old_receipts(self):
        for event_id in ('frozen-A-play', 'frozen-B-play', 'frozen-X-play', 'audit-boundary-A'):
            self.assertEqual(self.last[event_id]['decision'], 'frame_denied')
        for event_id in ('frozen-A-seek', 'frozen-X-seek'):
            self.assertEqual(self.last[event_id]['decision'], 'reader_denied')
        self.assertEqual(self.last['src-open-again']['decision'], 'handoff_denied')
        self.assertEqual(self.frame('boundary-A'), 'P')
        self.assertEqual(self.frame('boundary-Y'), 'U')
        self.assertEqual(rows(self.db['source'], 'SELECT handle, handoff FROM reader_freezes ORDER BY handle'),
                         [{'handle': 'A', 'handoff': 'h1'}, {'handle': 'B', 'handoff': 'h1'},
                          {'handle': 'X', 'handoff': 'i1'}, {'handle': 'Y', 'handoff': 'i1'}])
        # The same source ticket can be accepted by the formal and drill targets independently.
        self.assertEqual(self.last['f-accept']['job'], 'formal')
        self.assertEqual(one(self.db['formal'], 'SELECT progress FROM reader_handles WHERE id=?', ('A',))['progress'],
                         one(self.db['drill'], 'SELECT progress FROM reader_handles WHERE id=?', ('A',))['progress'])

    def test_each_accept_adds_exactly_one_physical_reader(self):
        # Before this target accepts, the successors exist nowhere on it.
        for event_id in ('f-before-A', 'd-before-A'):
            self.assertEqual(self.last[event_id]['decision'], 'frame_denied')
        for db, event_id in (('formal', 'f-accept'), ('formal', 'f-ind-accept'), ('drill', 'd-accept')):
            self.assertEqual(self.last[event_id]['decision'], 'handoff_accepted')
        self.assertEqual(self.last['f-accept-retry']['decision'], 'handoff_denied')
        expected = {'formal': ['C', 'R1', 'R2', 'T'], 'drill': ['C', 'R1', 'T']}
        for db, ids in expected.items():
            self.assertEqual([x['id'] for x in rows(self.db[db], 'SELECT id FROM reader_cursors ORDER BY id')], ids)
        self.assertNotIn('R9', [x['id'] for x in rows(self.db['formal'], 'SELECT id FROM reader_cursors')])

    def test_formal_successors_share_the_same_live_line(self):
        self.assertEqual(self.frame('f-A'), 'Q')
        self.assertEqual(self.frame('f-C1'), 'Q')   # C happened to sit at same tape/offset too
        self.assertEqual(self.frame('f-B'), 'R')
        self.assertEqual(self.frame('f-A2'), 'P')          # B rewound the shared line, A follows
        self.assertEqual([self.frame('f-late-C')], ['R'])  # C keeps advancing its own tape
        self.assertEqual(self.last['f-B-rewind'], {'decision': 'cursor_set', 'position': 0,
                                                   'progress': 'h1:A'})

    def test_independent_source_readers_never_join_formal(self):
        # X and Y were independent source cursors at the same tape and offset.
        self.assertEqual(self.frame('f-X'), 'V')
        self.assertEqual(self.frame('f-Y'), 'V')
        # Y still read V: X advancing its own line did not move Y's line.
        for line in ('i1:X', 'i1:Y'):
            self.assertEqual(one(self.db['formal'], 'SELECT position FROM reader_progress WHERE id=?',
                                 (line,))['position'], 2)

    def test_drill_successors_start_together_and_rewind_apart(self):
        # Same ticket, same target initial state, accepted as drill: Q, Q then split rewind.
        self.assertEqual([self.frame('d-A'), self.frame('d-B')], ['Q', 'Q'])
        self.assertEqual(self.frame('d-C1'), 'Q')   # coincident tape/offset is still C's own line
        self.assertEqual(self.last['d-B-rewind'], {'decision': 'cursor_set', 'position': 0,
                                                   'progress': 'h1:B'})
        self.assertEqual(self.frame('d-A2'), 'R')
        self.assertEqual(self.frame('d-B2'), 'P')
        self.assertEqual(one(self.db['drill'], 'SELECT position FROM reader_progress WHERE id=?',
                             ('h1:A',))['position'], 3)
        self.assertEqual(one(self.db['drill'], 'SELECT position FROM reader_progress WHERE id=?',
                             ('h1:B',))['position'], 1)

    def test_replayed_play_returns_its_receipt_without_advancing(self):
        # `f-A` was replayed after the shared line had moved; the first decision stands.
        self.assertEqual(self.first('f-A'), {'decision': 'played', 'position': 1,
                                            'frame': 'Q', 'progress': 'h1:A'})
        self.assertEqual(self.last['f-A']['decision'], 'event_identity_conflict')
        # A replayed seek returns the earlier `cursor_set` and does not move the line again.
        self.assertEqual(self.last['f-B-rewind'], {'decision': 'cursor_set', 'position': 0,
                                                   'progress': 'h1:A'})
        self.assertEqual(one(self.db['formal'], 'SELECT position FROM reader_progress WHERE id=?',
                             ('h1:A',))['position'], 1)

    def test_conflicting_reuse_is_rejected_and_positions_hold(self):
        before = rows(self.db['formal'], 'SELECT id, position FROM reader_progress ORDER BY id')
        self.assertEqual(self.last['f-A']['decision'], 'event_identity_conflict')
        after = rows(self.db['formal'], 'SELECT id, position FROM reader_progress ORDER BY id')
        self.assertEqual(after, before)

    def test_every_play_receipts_the_actual_bytes(self):
        for event in self.events:
            x = event['input']
            if x['op'] != 'play' or self.last[x['event_id']].get('decision') != 'played':
                continue
            receipt = one(self.db[event['db']], 'SELECT * FROM frame_receipts WHERE id=?', (x['event_id'],))
            tape = one(self.db[event['db']], 'SELECT frames FROM frame_tapes WHERE id=?', (receipt['tape'],))
            self.assertEqual(json.loads(tape['frames'])[receipt['position']], receipt['frame'])

    def test_replay_all_databases(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {name: Path(tmp) / f'{name}.sqlite' for name in self.db}
            dbs = {name: connect(str(path)) for name, path in paths.items()}
            for event in self.events:
                run(dbs[event['db']], event['command'], event['input'])
            for db in dbs.values():
                db.close()
            for path in paths.values():
                self.assertTrue(replay(str(path))['verified'])

    def test_failed_accept_leaves_no_half_open_reader(self):
        target = connect(':memory:')
        self.addCleanup(target.close)
        run(target, 'reader', {'event_id': 'tape', 'op': 'tape', 'id': 't1', 'frames': ['P', 'Q']})
        run(target, 'reader', {'event_id': 'A', 'op': 'open', 'id': 'A', 'tape': 't1'})
        run(target, 'frames', {'event_id': 'b', 'op': 'play', 'id': 'b', 'handle': 'A'})
        opened = run(target, 'handoff', {'event_id': 'h', 'op': 'handoff-open', 'id': 'h',
                                         'target': 'T', 'boundary': 'b', 'handles': ['A']})
        self.assertEqual(opened['decision'], 'handoff_opened')
        bad = run(target, 'handoff', {'event_id': 'bad', 'op': 'handoff-accept', 'id': 'bad',
                                      'ticket': opened['ticket'], 'job': 'formal', 'reader': 'A'})
        self.assertEqual(bad['decision'], 'handoff_denied')
        self.assertEqual(rows(target, 'SELECT id FROM reader_cursors'), [{'id': 'A'}])
        self.assertEqual(one(target, 'SELECT status FROM reader_handoffs WHERE id=?', ('h',))['status'], 'frozen')

    def test_accept_denied_when_one_line_tape_is_missing(self):
        target = connect(':memory:')
        self.addCleanup(target.close)
        run(target, 'reader', {'event_id': 't1', 'op': 'tape', 'id': 't1', 'frames': ['P', 'Q']})
        run(target, 'reader', {'event_id': 'A', 'op': 'open', 'id': 'A', 'tape': 't1'})
        run(target, 'reader', {'event_id': 'B', 'op': 'open', 'id': 'B', 'tape': 't1'})
        run(target, 'frames', {'event_id': 'p', 'op': 'play', 'id': 'p', 'handle': 'A'})
        opened = run(target, 'handoff', {'event_id': 'h', 'op': 'handoff-open', 'id': 'h',
                                         'target': 'T', 'boundary': 'p', 'handles': ['A', 'B']})
        ticket = opened['ticket']
        ticket['groups'][0]['tape'] = 't-missing'
        bad = run(target, 'handoff', {'event_id': 'bad', 'op': 'handoff-accept', 'id': 'bad',
                                      'ticket': ticket, 'job': 'drill', 'reader': 'R1'})
        self.assertEqual(bad['decision'], 'handoff_denied')
        self.assertEqual([x['id'] for x in rows(target, 'SELECT id FROM reader_cursors ORDER BY id')],
                         ['A', 'B'])
        self.assertEqual(rows(target, 'SELECT * FROM reader_progress'), [])
        self.assertEqual(rows(target, 'SELECT * FROM handoff_accepts'), [])


if __name__ == '__main__':
    unittest.main()
