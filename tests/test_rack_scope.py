"""A programmed channel pairing changes the measured result."""
import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from spreadcourt.store import connect, replay, run


class RackScopeTests(unittest.TestCase):
    def test_moving_emitters_changes_measured_collisions(self):
        fixture = json.loads(Path('fixtures/rack_scope.json').read_text())
        with tempfile.TemporaryDirectory() as folder:
            db_path = str(Path(folder) / 'rack.sqlite')
            with closing(connect(db_path)) as db:
                results = [run(db, event['command'], event['input']) for event in fixture]
            self.assertEqual(results[8]['collisions'], [['x', 'y']])
            self.assertEqual(results[10]['decision'], 'scope_passed')
            self.assertEqual(results[12]['decision'], 'scope_passed')
            self.assertEqual(results[14]['decision'], 'scope_passed')
            self.assertTrue(replay(db_path)['verified'])
