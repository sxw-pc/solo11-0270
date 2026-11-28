import json
import tempfile
import unittest
from pathlib import Path

from spreadcourt.store import connect, run, replay, one, rows

ROOT = Path(__file__).resolve().parents[1]


def events():
    return json.loads((ROOT / 'fixtures' / 'radio_handoff.json').read_text(encoding='utf-8'))


class RadioHandoffTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(':memory:')
        self.addCleanup(self.db.close)

    def feed(self, items, db=None):
        return [run(db or self.db, item['command'], item['input']) for item in items]

    def test_fixed_delegation_receipts_follow_registered_sites(self):
        results = self.feed(events())
        self.assertEqual(results[1], {'decision': 'handoff_opened', 'stages': 1})
        self.assertEqual(results[2]['decision'], 'sign_issued')
        self.assertEqual(results[2]['workorder'], 'closed')
        self.assertEqual((results[3]['decision'], results[3]['crew']), ('heard', 'D'))
        first = one(self.db, "SELECT * FROM radio_receipts WHERE id='fixed-east-loss'")
        self.assertIsNotNone(first, 'first legal call after D joins must write a real receipt')
        self.assertEqual((first['crew'], first['station'], first['heard']), ('D', 'east', '?11'))
        self.assertEqual(results[4]['crew'], 'B')
        self.assertEqual(results[5]['crew'], 'C')
        self.assertEqual(results[6]['decision'], 'site_required')
        self.assertEqual(results[7]['decision'], 'site_unknown')
        self.assertEqual(results[8]['crew'], 'D')
        self.assertEqual(one(self.db, "SELECT COUNT(*) n FROM radio_receipts WHERE board='fixed'")['n'], 4)

    def test_roving_delegation_honours_every_stage(self):
        results = self.feed(events())
        self.assertEqual(results[10]['decision'], 'handoff_unsafe')
        self.assertEqual(results[11]['crew'], 'B')
        self.assertEqual(results[12], {'decision': 'handoff_opened', 'stages': 5})
        self.assertEqual(results[13]['decision'], 'board_busy')
        self.assertEqual(results[14]['decision'], 'machine_busy')
        self.assertEqual(results[15]['decision'], 'sign_issued')
        self.assertEqual((results[16]['crew'], results[17]['crew']), ('B', 'B'))
        self.assertEqual(results[18]['decision'], 'stage_unexpected')
        self.assertEqual(results[19]['crew'], 'B')
        self.assertEqual(results[20]['decision'], 'sign_issued')
        self.assertEqual((results[21]['decision'], results[22]['decision']), ('sign_retired', 'sign_retired'))
        self.assertEqual(results[23]['decision'], 'unheard')
        self.assertEqual(results[24]['decision'], 'sign_issued')
        self.assertEqual(results[24]['workorder'], 'closed')
        self.assertEqual([r['crew'] for r in results[25:28]], ['D', 'B', 'C'])
        self.assertEqual(results[28], results[15])
        signs = rows(self.db, "SELECT crew, code, status FROM radio_signs WHERE board='roving' ORDER BY crew, code")
        self.assertEqual([(s['crew'], s['code'], s['status']) for s in signs], [
            ('A', '000', 'active'), ('B', '011', 'retired'), ('B', '022', 'active'),
            ('C', '101', 'retired'), ('C', '202', 'active'), ('D', '111', 'active')])
        self.assertEqual(one(self.db, 'SELECT COUNT(*) n FROM radio_receipts')['n'], 11)

    def test_unsafe_roving_plan_is_refused_before_work_starts(self):
        results = self.feed(events()[:12])
        self.assertEqual(results[10]['decision'], 'handoff_unsafe')
        self.assertEqual(results[10]['stage'], 1)
        self.assertIsNone(one(self.db, "SELECT id FROM radio_workorders WHERE id='wo-roving-212'"))
        self.assertEqual(one(self.db, "SELECT COUNT(*) n FROM radio_signs WHERE board='roving' AND status='active'")['n'], 3)
        self.assertEqual(results[11]['crew'], 'B')

    def test_early_retire_credential_cannot_drop_a_receiving_sign(self):
        results = self.feed(events()[:19])
        self.assertEqual(results[18]['decision'], 'stage_unexpected')
        sign = one(self.db, "SELECT * FROM radio_signs WHERE board='roving' AND crew='B' AND code='011'")
        self.assertEqual(sign['status'], 'active')
        probe = run(self.db, 'radio', {'event_id': 'early-probe', 'op': 'hear', 'id': 'early-probe',
                                       'board': 'roving', 'heard': '?11'})
        self.assertEqual(probe['crew'], 'B')

    def test_retire_waits_for_in_flight_drain_confirmation(self):
        self.feed(events()[:21])
        denied = run(self.db, 'radio_handoff', {'event_id': 'retire-b-undrained', 'op': 'retire',
                                                'id': 'retire-b-undrained', 'wo': 'wo-roving',
                                                'crew': 'B', 'code': '011'})
        self.assertEqual(denied['decision'], 'retire_denied')
        self.assertEqual(one(self.db, "SELECT status FROM radio_signs WHERE board='roving' AND crew='B' AND code='011'")['status'],
                         'active')
        done = run(self.db, 'radio_handoff', {'event_id': 'retire-b-drained', 'op': 'retire',
                                              'id': 'retire-b-drained', 'wo': 'wo-roving',
                                              'crew': 'B', 'code': '011', 'drained': True})
        self.assertEqual(done['decision'], 'sign_retired')

    def test_verbatim_credential_replay_and_conflicting_reuse(self):
        results = self.feed(events())
        self.assertEqual(results[28], results[15])
        self.assertEqual(one(self.db, "SELECT COUNT(*) n FROM events WHERE event_id='roving-issue-b'")['n'], 1)
        self.assertEqual(one(self.db, "SELECT COUNT(*) n FROM radio_signs WHERE board='roving' AND code='022'")['n'], 1)
        self.assertEqual(one(self.db, "SELECT generation FROM radio_boards WHERE id='roving'")['generation'], 6)
        changed = dict(events()[15]['input'], code='212')
        self.assertEqual(run(self.db, 'radio_handoff', changed)['decision'], 'event_identity_conflict')

    def test_interrupt_and_reopen_still_awaits_both_return_vouchers(self):
        roving = [item for item in events() if item['input']['event_id'].startswith('roving-')]
        split = next(i for i, item in enumerate(roving)
                     if item['input']['event_id'] == 'roving-issue-c') + 1
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'handoff.sqlite')
            db = connect(path)
            first = self.feed(roving[:split], db)
            self.assertEqual(first[-1]['decision'], 'sign_issued')
            db.close()
            db = connect(path)
            wo = one(db, "SELECT * FROM radio_workorders WHERE id='wo-roving'")
            self.assertEqual((wo['status'], wo['stage']), ('open', 2))
            active = rows(db, "SELECT crew, code FROM radio_signs WHERE board='roving' AND status='active' ORDER BY crew, code")
            self.assertEqual([(s['crew'], s['code']) for s in active],
                             [('A', '000'), ('B', '011'), ('B', '022'), ('C', '101'), ('C', '202')])
            still_b = run(db, 'radio', {'event_id': 'reopen-b', 'op': 'hear', 'id': 'reopen-b',
                                        'board': 'roving', 'heard': '?11'})
            still_c = run(db, 'radio', {'event_id': 'reopen-c', 'op': 'hear', 'id': 'reopen-c',
                                        'board': 'roving', 'heard': '1?1'})
            self.assertEqual((still_b['crew'], still_c['crew']), ('B', 'C'))
            premature = run(db, 'radio_handoff', {'event_id': 'reopen-early-d', 'op': 'issue',
                                                  'id': 'reopen-early-d', 'wo': 'wo-roving',
                                                  'crew': 'D', 'station': 'east', 'code': '111'})
            self.assertEqual(premature['decision'], 'stage_unexpected')
            rest = self.feed(roving[split:], db)
            self.assertEqual([r['decision'] for r in rest[:4]],
                             ['sign_retired', 'sign_retired', 'unheard', 'sign_issued'])
            self.assertEqual([r['crew'] for r in rest[4:7]], ['D', 'B', 'C'])
            self.assertEqual(rest[7], first[5])
            db.close()
            report = replay(path)
            self.assertTrue(report['verified'], report['divergences'])

    def test_full_fixture_replays_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'handoff.sqlite')
            db = connect(path)
            self.feed(events(), db)
            db.close()
            report = replay(path)
            self.assertEqual(report['decisions'], 28)
            self.assertTrue(report['verified'], report['divergences'])

    def test_wholesale_table_jump_cannot_replace_the_handoff(self):
        base = [
            {'crew': 'A', 'station': 'east', 'code': '000'},
            {'crew': 'B', 'station': 'west', 'code': '011'},
            {'crew': 'C', 'station': 'west', 'code': '101'}]
        final = [
            {'crew': 'A', 'station': 'east', 'code': '000'},
            {'crew': 'B', 'station': 'west', 'code': '022'},
            {'crew': 'C', 'station': 'west', 'code': '202'},
            {'crew': 'D', 'station': 'east', 'code': '111'}]
        run(self.db, 'callsigns', {'event_id': 'jump-0', 'op': 'load', 'id': 'jump',
                                   'if_generation': 0, 'signs': base})
        run(self.db, 'callsigns', {'event_id': 'jump-1', 'op': 'load', 'id': 'jump',
                                   'if_generation': 1, 'signs': final})
        stolen = run(self.db, 'radio', {'event_id': 'jump-2', 'op': 'hear', 'id': 'jump-2',
                                        'board': 'jump', 'heard': '?11'})
        self.assertEqual(stolen['crew'], 'D')
        both = [
            {'crew': 'A', 'station': 'east', 'code': '000'},
            {'crew': 'B', 'station': 'west', 'code': '011'},
            {'crew': 'B', 'station': 'west', 'code': '022'},
            {'crew': 'C', 'station': 'west', 'code': '101'},
            {'crew': 'C', 'station': 'west', 'code': '202'},
            {'crew': 'D', 'station': 'east', 'code': '111'}]
        run(self.db, 'callsigns', {'event_id': 'keep-0', 'op': 'load', 'id': 'keep',
                                   'if_generation': 0, 'signs': both})
        ambiguous = run(self.db, 'radio', {'event_id': 'keep-1', 'op': 'hear', 'id': 'keep-1',
                                           'board': 'keep', 'heard': '?11'})
        self.assertEqual(ambiguous, {'decision': 'ambiguous', 'crews': ['B', 'D']})
