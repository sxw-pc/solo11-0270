import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from spreadcourt.store import connect, replay, run


class FilterTests(unittest.TestCase):
    def test_order_and_default_drive_actual_dispatch(self):
        fixture = json.loads(Path('fixtures/first_match.json').read_text())
        with tempfile.TemporaryDirectory() as folder:
            db_path = str(Path(folder) / 'switch.sqlite')
            with closing(connect(db_path)) as db:
                decisions = [run(db, cmd['command'], cmd['input']) for cmd in fixture]
            self.assertEqual(decisions[7]['worker'], 'render')
            self.assertEqual(decisions[16]['worker'], 'service')
            self.assertEqual(decisions[11]['decision'], 'unrouted')
            self.assertEqual(decisions[20]['worker'], 'service')
            self.assertTrue(replay(db_path)['verified'])
