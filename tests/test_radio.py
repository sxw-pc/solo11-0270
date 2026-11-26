from pathlib import Path
import json
import unittest

from spreadcourt.store import connect, run, rows


class RadioTests(unittest.TestCase):
    def test_station_and_generation_change_actual_receipt(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        fixture = Path(__file__).resolve().parents[1] / 'fixtures' / 'radio_overlap.json'
        events = json.loads(fixture.read_text(encoding='utf-8'))
        results = [run(db, event['command'], event['input']) for event in events]
        self.assertEqual(results[1]['crew'], 'B')
        self.assertEqual(results[3], {'decision': 'ambiguous', 'crews': ['B', 'D']})
        self.assertEqual(results[4]['crew'], 'D')
        self.assertEqual(results[5]['crew'], 'B')
        self.assertEqual(results[6], {'decision': 'ambiguous', 'crews': ['C', 'D']})
        self.assertEqual([result['crew'] for result in results[8:]], ['D', 'B', 'C'])
        self.assertEqual(len(rows(db, 'SELECT * FROM radio_receipts')), 6)
