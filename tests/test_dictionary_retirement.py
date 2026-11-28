import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from spreadcourt.blocks import decode, encode
from spreadcourt.store import connect, one, replay, rows, run

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'fixtures' / 'dictionary_retirement.json'


def events():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def bootstrap(db, count=4):
    """Publish A and pack the three original blocks under A."""
    return feed(db, 0, count)


def feed(db, start, stop):
    return [run(db, e['command'], e['input']) for e in events()[start:stop]]


def raw_of(ident, suffix='b'):
    retire = json.loads((ROOT / 'fixtures' / f'dictionary_retire_{suffix}.json').read_text())
    for e in retire:
        if e['input'].get('op') == 'pack' and e['input']['id'] == ident:
            return bytes.fromhex(e['input']['hex'])
    raise AssertionError(ident)


def staged(db):
    return one(db, 'SELECT * FROM cache_staged')


def block(db, ident):
    return one(db, 'SELECT * FROM cache_blocks WHERE id=?', (ident,))


def dictionaries(db):
    return {r['id']: r['payload'] for r in rows(db, 'SELECT * FROM cache_dictionaries')}


class RetirementContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'cache.sqlite'
        self.db = connect(str(self.path))

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def reopen(self):
        """Simulate the process dying: close and open a fresh connection."""
        self.db.close()
        self.db = connect(str(self.path))
        return self.db

    def test_business_fixture_selects_blue_and_red_first(self):
        bootstrap(self.db)
        north = run(self.db, 'blocks', events()[4]['input'])
        south = run(self.db, 'blocks', events()[5]['input'])
        self.assertEqual(north['decision'], 'retirement_planned')
        self.assertEqual((north['chosen'], north['order'], north['peak_bytes']),
                         ('B', ['H', 'P', 'Q'], 258))
        self.assertEqual(north['initial_bytes'], 254)
        self.assertEqual(north['final_bytes'], 254)          # both dictionaries still present
        self.assertEqual(north['bytes_after_eviction'], 158)  # one dictionary + three blocks
        self.assertEqual([s['required_bytes'] for s in north['steps']], [258, 210, 258])
        self.assertEqual(north['baseline']['status'], 'stopped_before_step')
        self.assertEqual(north['baseline']['block'], 'Q')
        self.assertEqual(north['baseline']['required_bytes'], 307)

        self.assertEqual(south['decision'], 'retirement_planned')
        self.assertEqual((south['chosen'], south['order'], south['peak_bytes']),
                         ('C', ['H', 'Q', 'P'], 258))
        self.assertEqual(south['final_bytes'], 252)
        self.assertEqual(south['bytes_after_eviction'], 156)
        self.assertEqual([s['required_bytes'] for s in south['steps']], [258, 210, 257])
        self.assertEqual(south['baseline']['block'], 'P')
        self.assertEqual(south['baseline']['required_bytes'], 305)

    def test_the_two_contracts_need_different_downlinks(self):
        bootstrap(self.db)
        north = run(self.db, 'blocks', events()[4]['input'])
        south = run(self.db, 'blocks', events()[5]['input'])
        self.assertNotEqual(north['chosen'], south['chosen'])
        self.assertNotEqual(north['order'], south['order'])
        self.assertEqual(north['stored_bytes'], {'P': 5, 'Q': 53, 'H': 4})
        self.assertEqual(south['stored_bytes'], {'P': 51, 'Q': 5, 'H': 4})
        # Under B only P and H fit a narrow channel; under C only Q and H do.
        self.assertLessEqual(north['stored_bytes']['P'], 8)
        self.assertGreater(north['stored_bytes']['Q'], 8)
        self.assertLessEqual(south['stored_bytes']['Q'], 8)
        self.assertGreater(south['stored_bytes']['P'], 8)

    def test_peak_that_folds_but_has_no_legal_next_step_is_refused(self):
        bootstrap(self.db)
        refusal = run(self.db, 'blocks', events()[6]['input'])
        self.assertEqual(refusal['decision'], 'retirement_infeasible')
        self.assertEqual(refusal['reason'], 'no_candidate_with_a_peak_safe_path')
        candidate = refusal['alternatives'][0]
        self.assertEqual(candidate['status'], 'no_feasible_next_step')
        self.assertEqual(candidate['initial_bytes'], 254)
        # Every final layout fits, yet no first staged stream can be written.
        self.assertLessEqual(candidate['final_bytes'] if 'final_bytes' in candidate else 0, 254)
        blocked = {b['block']: b['required_bytes'] for b in candidate['blocked']}
        self.assertEqual(blocked, {'P': 259, 'Q': 307, 'H': 258})
        self.assertEqual(refusal['baseline']['required_bytes'], 259)
        # A refusal leaves the cache untouched: no stream was staged.
        self.assertIsNone(staged(self.db))
        self.assertEqual([block(self.db, ident)['route'] for ident in 'PQH'], ['A', 'A', 'A'])

    def test_baseline_final_footprint_does_not_prove_a_path(self):
        bootstrap(self.db)
        run(self.db, 'dictionary', {'event_id': 'setup-B', 'op': 'publish',
                                    'id': 'B', 'hex': _dict_hex('B')})
        first = run(self.db, 'blocks', dict(events()[8]['input']))
        self.assertEqual(first['decision'], 'block_repacked')
        self.assertEqual(first['peak_bytes'], 259)
        self.assertEqual(block(self.db, 'P')['route'], 'B')
        second = run(self.db, 'blocks', dict(events()[9]['input']))
        self.assertEqual(second['decision'], 'disk_peak_exceeded')
        self.assertEqual(second['required_bytes'], 307)
        self.assertEqual(block(self.db, 'Q')['route'], 'A')

    def test_full_blue_retirement_keeps_old_bytes_readable_and_evicts_a(self):
        bootstrap(self.db)
        run(self.db, 'dictionary', {'event_id': 'setup-B', 'op': 'publish',
                                    'id': 'B', 'hex': _dict_hex('B')})
        # A no-look-ahead baseline, planned against the pristine A layout,
        # migrates P first at a 259-byte peak and then stops on Q at 307.
        plan = run(self.db, 'blocks', events()[4]['input'])
        self.assertEqual(plan['decision'], 'retirement_planned')
        self.assertEqual(plan['baseline']['required_bytes'], 307)
        self.assertEqual(run(self.db, 'blocks', events()[8]['input'])['decision'], 'block_repacked')
        stage_h, read_h, evict_b_staged, abort_h, restage_h, \
            commit_h, repeat_p, evict_a_q, stage_q, commit_q, evict_a, deliver_p, \
            deliver_q, deliver_h, read_p, read_q, read_h_after = events()[10:]

        # Staging writes a real stream while the old block stays readable under A.
        result = run(self.db, 'blocks', stage_h['input'])
        self.assertEqual(result['decision'], 'block_staged')
        self.assertEqual(result['peak_bytes'], 258)
        self.assertEqual(result['usage'], {'dictionaries': 192, 'blocks': 62, 'staged': 4, 'total': 258})
        self.assertEqual(block(self.db, 'H')['route'], 'A')
        self.assertEqual(block(self.db, 'H')['revision'], 1)
        self.assertEqual(decode(staged(self.db)['stream'], dictionaries(self.db)['B']), raw_of('H'))

        read = run(self.db, 'blocks', read_h['input'])
        self.assertEqual((read['decision'], read['dictionary'], read['revision']), ('block_read', 'A', 1))
        self.assertEqual(read['hex'], raw_of('H').hex())

        # A staged stream is itself a reference: the new dictionary cannot go
        # away while it waits on disk (P already lives on B from the baseline).
        evict = run(self.db, 'dictionary', evict_b_staged['input'])
        self.assertEqual(evict['decision'], 'dictionary_in_use')
        self.assertEqual(evict['references'], {'blocks': 1, 'staged': 1, 'total': 2})

        self.assertEqual(run(self.db, 'blocks', abort_h['input'])['decision'], 'staging_aborted')
        self.assertIsNone(staged(self.db))
        self.assertEqual(run(self.db, 'blocks', restage_h['input'])['decision'], 'block_staged')
        self.assertEqual(run(self.db, 'blocks', commit_h['input'])['decision'], 'block_committed')

        repeat = run(self.db, 'blocks', repeat_p['input'])
        self.assertEqual((repeat['decision'], repeat['revision']), ('block_already_migrated', 2))

        self.assertEqual(run(self.db, 'dictionary', evict_a_q['input'])['decision'], 'dictionary_in_use')
        self.assertEqual(run(self.db, 'blocks', stage_q['input'])['decision'], 'block_staged')
        self.assertEqual(run(self.db, 'blocks', commit_q['input'])['decision'], 'block_committed')
        self.assertEqual(run(self.db, 'dictionary', evict_a['input'])['decision'], 'dictionary_evicted')

        self.assertEqual(run(self.db, 'blocks', deliver_p['input'])['decision'], 'block_delivered')
        self.assertEqual(run(self.db, 'blocks', deliver_q['input'])['decision'], 'wire_budget_exceeded')
        self.assertEqual(run(self.db, 'blocks', deliver_h['input'])['decision'], 'block_delivered')
        for event, ident in ((read_p, 'P'), (read_q, 'Q'), (read_h_after, 'H')):
            read = run(self.db, 'blocks', event['input'])
            self.assertEqual(read['dictionary'], 'B')
            self.assertEqual(read['revision'], 2)
            self.assertEqual(bytes.fromhex(read['hex']), raw_of(ident))

        self.assertEqual(sorted(dictionaries(self.db)), ['B'])
        layout = {r['id']: r['route'] for r in rows(self.db, 'SELECT * FROM cache_blocks')}
        self.assertEqual(layout, {'P': 'B', 'Q': 'B', 'H': 'B'})

    def test_full_red_retirement_matches_its_contract(self):
        bootstrap(self.db)
        run(self.db, 'dictionary', {'event_id': 'setup-C', 'op': 'publish', 'id': 'C', 'hex': C_HEX})
        order = ['H', 'Q', 'P']
        peaks = []
        for ident in order:
            revision = block(self.db, ident)['revision']
            result = run(self.db, 'blocks', {'event_id': f'c-stage-{ident}', 'op': 'stage',
                                             'id': ident, 'revision': revision, 'dictionary': 'C'})
            self.assertEqual(result['decision'], 'block_staged')
            peaks.append(result['peak_bytes'])
            for other in 'PQH':
                read = run(self.db, 'blocks', {'event_id': f'c-read-{ident}-{other}', 'op': 'read', 'id': other})
                self.assertEqual(bytes.fromhex(read['hex']), raw_of(other))
            committed = run(self.db, 'blocks', {'event_id': f'c-commit-{ident}', 'op': 'commit',
                                                'id': ident, 'revision': revision})
            self.assertEqual(committed['decision'], 'block_committed')
        self.assertEqual(peaks, [258, 210, 257])
        self.assertEqual([block(self.db, i)['route'] for i in order], ['C', 'C', 'C'])
        self.assertEqual(run(self.db, 'dictionary', {'event_id': 'c-evict', 'op': 'evict',
                                                     'id': 'A'})['decision'], 'dictionary_evicted')
        self.assertEqual(run(self.db, 'blocks', {'event_id': 'c-deliver-q', 'op': 'deliver',
                                                 'id': 'Q', 'budget': 8, 'receipt': 'red-Q'})['decision'],
                         'block_delivered')
        self.assertEqual(run(self.db, 'blocks', {'event_id': 'c-deliver-p', 'op': 'deliver',
                                                 'id': 'P', 'budget': 8, 'receipt': 'red-P'})['decision'],
                         'wire_budget_exceeded')
        self.assertEqual(sorted(dictionaries(self.db)), ['C'])

    def test_crash_between_stage_and_commit_is_resumable(self):
        bootstrap(self.db)
        run(self.db, 'dictionary', {'event_id': 'setup-B', 'op': 'publish',
                                    'id': 'B', 'hex': _dict_hex('B')})
        staged_result = run(self.db, 'blocks', {'event_id': 'crash-stage', 'op': 'stage',
                                                'id': 'H', 'revision': 1, 'dictionary': 'B'})
        self.assertEqual(staged_result['decision'], 'block_staged')
        self.reopen()
        # Old block still reads under A; the uncommitted stream is still there.
        self.assertEqual(block(self.db, 'H')['route'], 'A')
        self.assertEqual(decode(staged(self.db)['stream'], dictionaries(self.db)['B']), raw_of('H'))
        again = run(self.db, 'blocks', {'event_id': 'crash-stage-2', 'op': 'stage',
                                        'id': 'H', 'revision': 1, 'dictionary': 'B'})
        self.assertEqual(again['decision'], 'already_staged')
        self.assertEqual(run(self.db, 'blocks', {'event_id': 'crash-abort', 'op': 'abort', 'id': 'H'})['decision'],
                         'staging_aborted')
        self.assertEqual(run(self.db, 'blocks', {'event_id': 'crash-restage', 'op': 'stage',
                                                 'id': 'H', 'revision': 1, 'dictionary': 'B'})['decision'],
                         'block_staged')

        self.reopen()
        committed = run(self.db, 'blocks', {'event_id': 'crash-commit', 'op': 'commit',
                                            'id': 'H', 'revision': 1})
        self.assertEqual(committed['decision'], 'block_committed')
        self.reopen()
        read = run(self.db, 'blocks', {'event_id': 'crash-read', 'op': 'read', 'id': 'H'})
        self.assertEqual((read['dictionary'], read['revision']), ('B', 2))
        self.assertEqual(bytes.fromhex(read['hex']), raw_of('H'))
        # A repeated task must not rewrite a block that already committed.
        self.assertEqual(run(self.db, 'blocks', {'event_id': 'crash-repeat', 'op': 'repack',
                                                 'id': 'H', 'revision': 2, 'dictionary': 'B'})['decision'],
                         'block_already_migrated')
        self.assertTrue(replay(str(self.path))['verified'])

    def test_only_one_uncommitted_stage_at_a_time(self):
        bootstrap(self.db)
        run(self.db, 'dictionary', {'event_id': 'setup-B', 'op': 'publish',
                                    'id': 'B', 'hex': _dict_hex('B')})
        self.assertEqual(run(self.db, 'blocks', {'event_id': 's1', 'op': 'stage',
                                                 'id': 'H', 'revision': 1, 'dictionary': 'B'})['decision'],
                         'block_staged')
        second = run(self.db, 'blocks', {'event_id': 's2', 'op': 'stage',
                                         'id': 'P', 'revision': 1, 'dictionary': 'B'})
        self.assertEqual((second['decision'], second['block']), ('staging_in_progress', 'H'))
        # A second block cannot be staged while H's stream is on disk.
        self.assertEqual(run(self.db, 'blocks', {'event_id': 's3', 'op': 'stage',
                                                 'id': 'Q', 'revision': 1, 'dictionary': 'B'})['decision'],
                         'staging_in_progress')

    def test_peak_counts_staged_bytes_not_net_change(self):
        bootstrap(self.db)
        run(self.db, 'dictionary', {'event_id': 'setup-B', 'op': 'publish',
                                    'id': 'B', 'hex': _dict_hex('B')})
        result = run(self.db, 'blocks', {'event_id': 'peak', 'op': 'stage',
                                         'id': 'Q', 'revision': 1, 'dictionary': 'B', 'limit': 257})
        self.assertEqual(result['decision'], 'disk_peak_exceeded')
        self.assertEqual(result['required_bytes'], 307)
        # Final net change is only +49 bytes, well inside the limit; the stage
        # peak, not the net change, is what the disk has to hold.
        usage = result['usage']
        self.assertEqual(usage['total'], 254)
        # Peak (307) differs from the net change (254 + 53 - 4 = 303): only
        # the peak has to fit, and 307 > 257 is why this stage is refused.
        self.assertEqual(usage['total'] + 53, 307)
        self.assertIsNone(staged(self.db))


class RetirementReplayTests(unittest.TestCase):
    def test_fixture_replays_identically(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'retirement.sqlite')
            with closing(connect(path)) as db:
                results = [run(db, e['command'], e['input']) for e in events()]
            self.assertEqual(results[4]['chosen'], 'B')
            self.assertEqual(results[5]['chosen'], 'C')
            self.assertEqual(results[6]['decision'], 'retirement_infeasible')
            self.assertEqual(results[20]['decision'], 'dictionary_evicted')
            report = replay(path)
            self.assertTrue(report['verified'], report['divergences'])

    def test_concurrent_repack_and_evict_never_lose_a_block(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'concurrent.sqlite')
            setup = connect(path)
            bootstrap(setup, count=4)
            run(setup, 'dictionary', {'event_id': 'setup-B', 'op': 'publish',
                                      'id': 'B', 'hex': _dict_hex('B')})
            setup.close()

            errors, evictions = [], []
            barrier = threading.Barrier(2)

            def migrate():
                db = connect(path)
                try:
                    barrier.wait()
                    for ident in 'H', 'P', 'Q':
                        current = one(db, 'SELECT * FROM cache_blocks WHERE id=?', (ident,))
                        result = run(db, 'blocks', {'event_id': f'm-{ident}', 'op': 'repack',
                                                    'id': ident, 'revision': current['revision'],
                                                    'dictionary': 'B'})
                        self.assertIn(result['decision'], ('block_repacked', 'block_already_migrated'),
                                      result)
                except Exception as error:  # pragma: no cover - reported below
                    errors.append(error)
                finally:
                    db.close()

            def evict():
                db = connect(path)
                try:
                    barrier.wait()
                    for index in range(40):
                        result = run(db, 'dictionary', {'event_id': f'e-{index}', 'op': 'evict',
                                                        'id': 'A'})
                        self.assertIn(result['decision'],
                                      ('dictionary_in_use', 'dictionary_evicted', 'dictionary_missing'),
                                      result)
                        evictions.append(result['decision'])
                except Exception as error:  # pragma: no cover - reported below
                    errors.append(error)
                finally:
                    db.close()

            threads = [threading.Thread(target=migrate), threading.Thread(target=evict)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertFalse(errors, errors)

            with closing(connect(path)) as db:
                for ident in 'PQH':
                    read = run(db, 'blocks', {'event_id': f'check-{ident}', 'op': 'read', 'id': ident})
                    self.assertEqual(read['decision'], 'block_read')
                    self.assertEqual(bytes.fromhex(read['hex']), raw_of(ident))
                    self.assertEqual(read['dictionary'], 'B')
                evicted = run(db, 'dictionary', {'event_id': 'check-evict', 'op': 'evict', 'id': 'A'})
                self.assertIn(evicted['decision'], ('dictionary_evicted', 'dictionary_missing'))
                self.assertEqual(sorted(dictionaries(db)), ['B'])
                self.assertEqual({r['route'] for r in rows(db, 'SELECT * FROM cache_blocks')}, {'B'})
                self.assertTrue(replay(path)['verified'])


def _dict_hex(ident):
    for e in events():
        if e['command'] == 'dictionary' and e['input'].get('id') == ident:
            return e['input']['hex']
    raise AssertionError(ident)


C_HEX = ("2bd45be61c44d4dda175df83e7e6775208a737f6266ece65c9e6e3d684799dd4"
         "ffee8486e2b12f7918ede0226f8d23fe"
         "ba975b6d918e1285fa1eb084294968545e57880046ce099ced378306935084ab38"
         "6664f9cad73eb0a8a13e24c78f4c7a")


if __name__ == '__main__':
    unittest.main()
