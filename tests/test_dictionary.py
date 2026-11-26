import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from spreadcourt.store import connect, replay, run


class DictionaryTests(unittest.TestCase):
    def test_dictionary_references_survive_real_repack_and_replay(self):
        fixture = json.loads(Path('fixtures/dictionary_normal.json').read_text())
        with TemporaryDirectory() as folder:
            database = str(Path(folder) / 'cache.sqlite')
            with closing(connect(database)) as db:
                results = [run(db, event['command'], event['input']) for event in fixture]
            self.assertEqual(results[2]['decision'], 'dictionary_in_use')
            self.assertEqual(results[5]['decision'], 'dictionary_evicted')
            self.assertEqual(results[3]['hex'], results[6]['hex'])
            self.assertLess(results[3]['stored_bytes'], results[6]['stored_bytes'])
            self.assertTrue(replay(database)['verified'])

    def test_downlink_reads_real_stored_footprints(self):
        expected = {
            'b': ['block_delivered', 'wire_budget_exceeded', 'block_delivered'],
            'c': ['wire_budget_exceeded', 'block_delivered', 'block_delivered'],
        }
        for suffix, receipts in expected.items():
            with self.subTest(suffix=suffix), TemporaryDirectory() as folder:
                commands = json.loads(Path(f'fixtures/dictionary_retire_{suffix}.json').read_text())
                database = str(Path(folder) / 'cache.sqlite')
                with closing(connect(database)) as db:
                    results = [run(db, event['command'], event['input']) for event in commands]
                    self.assertEqual([item['decision'] for item in results[-3:]], receipts)
                    self.assertEqual(results[-4]['decision'], 'dictionary_evicted')
                self.assertTrue(replay(database)['verified'])
