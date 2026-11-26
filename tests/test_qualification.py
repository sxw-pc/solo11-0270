from pathlib import Path
import json
import unittest

from spreadcourt.store import connect, run, rows


class QualificationTests(unittest.TestCase):
    def test_measured_result_selects_the_next_physical_position(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        fixture = Path(__file__).resolve().parents[1] / 'fixtures' / 'qualification_bank.json'
        events = json.loads(fixture.read_text(encoding='utf-8'))
        values = {event['input']['event_id']: run(db, event['command'], event['input']) for event in events}
        self.assertEqual([values['p-x']['next_position'], values['q-x']['next_position']], [1, 2])
        self.assertEqual([values['p-y']['outcome'], values['q-y']['outcome']], ['ok', 'ok'])
        self.assertEqual([values['wrong-p-y']['target'], values['wrong-q-y']['outcome']], ['blank', 'busy'])
        self.assertEqual(len(rows(db, 'SELECT * FROM qualification_reads')), 8)
