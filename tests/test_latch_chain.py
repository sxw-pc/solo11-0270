from pathlib import Path
import json
import unittest

from spreadcourt.store import connect, run, rows


class LatchChainTests(unittest.TestCase):
    def play(self, name):
        db = connect(':memory:')
        self.addCleanup(db.close)
        fixture = Path(__file__).resolve().parents[1] / 'fixtures' / name
        events = json.loads(fixture.read_text(encoding='utf-8'))
        results = [run(db, event['command'], event['input']) for event in events]
        return results[10:], db

    def test_running_an_owner_changes_the_ready_queue(self):
        normal, db = self.play('latch_chain.json')
        raised, _ = self.play('latch_owner_priority.json')
        self.assertEqual([r['job'] for r in normal], list('MMMCCDBA'))
        self.assertEqual([r['job'] for r in raised], list('CCDMMMBA'))
        self.assertEqual(rows(db, 'SELECT * FROM job_latches ORDER BY id'),
                         [{'id': 'inner', 'owner': None}, {'id': 'outer', 'owner': None}])
