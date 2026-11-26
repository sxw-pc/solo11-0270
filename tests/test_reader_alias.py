from pathlib import Path
import json
import unittest

from spreadcourt.store import connect, run, rows


class ReaderAliasTests(unittest.TestCase):
    def test_per_handle_receipts_follow_the_shared_cursor(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        fixture = Path(__file__).resolve().parents[1] / 'fixtures' / 'reader_alias.json'
        events = json.loads(fixture.read_text(encoding='utf-8'))
        results = [run(db, event['command'], event['input']) for event in events]
        self.assertEqual([r['frame'] for r in results if r['decision'] == 'played'], list('PQPRQ'))
        self.assertEqual(rows(db, 'SELECT id, position FROM reader_cursors ORDER BY id'),
                         [{'id': 'A', 'position': 3}, {'id': 'C', 'position': 2}])
        self.assertEqual(run(db, events[3]['command'], events[3]['input']), results[3])
        self.assertEqual(len(rows(db, 'SELECT * FROM frame_receipts')), 5)
