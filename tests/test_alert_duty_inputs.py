import json
from pathlib import Path
import tempfile
import unittest

from spreadcourt.store import connect, replay, run

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'alert_duty.json'


class AlertDutyInputTests(unittest.TestCase):
    def test_reading_intersections_and_sponsor_loss_survive_replay(self):
        events = json.loads(FIXTURE.read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'exercise.sqlite')
            with connect(path) as db:
                results = {event['input']['event_id']: run(db, event['command'], event['input'])
                           for event in events}
                self.assertEqual(results['read-split']['readings'], [
                    {'probe': 'p', 'members': ['a', 'b'], 'failed': 1},
                    {'probe': 'q', 'members': ['b', 'c'], 'failed': 1},
                ])
                initial = results['roster-initial']['teams']
                self.assertEqual([(team['team'], team['seats'], team['members']) for team in initial],
                                 [('U', 1, ['a', 'b']), ('V', 1, ['b', 'c'])])
                self.assertEqual(results['read-narrowed']['readings'][-1]['failed'], 0)
                self.assertEqual(results['roster-released']['teams'][0]['members'], ['b'])
                self.assertEqual(results['read-stale']['decision'], 'window_stale')
            db.close()
            self.assertEqual(replay(path), {'verified': True, 'decisions': len(events), 'divergences': []})

    def test_rejects_reading_outside_the_window(self):
        events = json.loads(FIXTURE.read_text(encoding='utf-8'))
        db = connect(':memory:')
        self.addCleanup(db.close)
        for event in events[:14]:
            run(db, event['command'], event['input'])
        result = run(db, 'signals', {'event_id': 'foreign', 'op': 'probe-report', 'window': 'split',
                                    'probe': 'foreign', 'members': ['spare'], 'failed': 1})
        self.assertEqual(result, {'decision': 'reading_denied'})
