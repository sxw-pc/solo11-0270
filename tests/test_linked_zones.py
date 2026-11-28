import json, tempfile, unittest
from pathlib import Path

from spreadcourt.store import connect, run, replay, one, rows
from spreadcourt import topology

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'fixtures' / 'linked_zones.json'


def base_setup(db):
    """Four domains a1/a2/a3(a) + b1(b) with four ready replicas r1..r4."""
    for node, uid, zone in [('a1', 'na1', 'a'), ('a2', 'na2', 'a'), ('a3', 'na3', 'a'), ('b1', 'nb1', 'b')]:
        run(db, 'topology', {'event_id': 'n-' + node, 'op': 'domain-register', 'node': node, 'uid': uid, 'zone': zone, 'generation': 1})
    for rid, node, uid in [('r1', 'a1', 'na1'), ('r2', 'a2', 'na2'), ('r3', 'a3', 'na3'), ('r4', 'b1', 'nb1')]:
        run(db, 'topology', {'event_id': 'o-' + rid, 'op': 'replica-observe', 'id': rid, 'service': 'svc', 'uid': 'u' + rid[1:],
                             'node': node, 'node_uid': uid, 'ready': True, 'generation': 1})


def hold_and_capacity(db):
    run(db, 'budget', {'event_id': 'contract', 'op': 'contract', 'service': 'svc', 'min_available': 2, 'max_parallel': 1})
    run(db, 'budget', {'event_id': 'hold', 'op': 'availability-hold', 'id': 'hold', 'case': 'case', 'service': 'svc', 'source': 'r1'})
    run(db, 'rebalance', {'event_id': 'cap', 'op': 'target-capacity', 'node': 'b1', 'slots': 3, 'used': 1, 'generation': 1})


def register_uplink(db, gid='uplink-x', generation=1):
    return run(db, 'topology', {'event_id': 'link-' + gid + str(generation), 'op': 'link-register', 'id': gid, 'service': 'svc',
                                'nodes': ['a2', 'a3'], 'zones': ['a', 'b'], 'generation': generation})


def register_attestation(db, aid='attest-a', generation=1, members=None, zone='a'):
    members = members if members is not None else [{'node': 'a2', 'uid': 'na2'}, {'node': 'a3', 'uid': 'na3'}]
    return run(db, 'topology', {'event_id': 'att-' + aid, 'op': 'attest-register', 'id': aid, 'group': 'uplink-x',
                                'zone': zone, 'group_generation': generation, 'members': members})


def plan(db, **over):
    seq = one(db, 'SELECT COUNT(*) n FROM events')['n']
    body = {'event_id': 'plan-' + str(seq), 'op': 'move-plan', 'id': 'p' + str(seq),
            'claim': 'c' + str(seq), 'service': 'svc', 'source': 'r1',
            'target_node': 'b1', 'hold': 'hold', 'delegation': 'conservative'}
    body.update(over)
    return run(db, 'rebalance', body)


class LinkedZoneFixtureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'linked.sqlite'
        self.db = connect(str(self.path))
        self.results = [run(self.db, v['command'], v['input']) for v in json.loads(FIXTURE.read_text(encoding='utf-8'))]

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_skew_evaluate_enumerates_every_feasible_attribution(self):
        skew = self.results[11]
        self.assertEqual(skew['decision'], 'rebalance_needed')
        self.assertEqual(skew['worst_skew'], 2)
        seen = {tuple(sorted(c['assignments'].items()))[0][1]: c for c in skew['attributions']}
        self.assertEqual(set(seen), {'a', 'b'})
        self.assertEqual(seen['a']['zones'], [['a', 3], ['b', 1]])
        self.assertEqual(seen['b']['zones'], [['a', 1], ['b', 3]])

    def test_conservative_delegation_denies_and_keeps_b_counterexample(self):
        # Current labels are still all 'a'; a label-only rebalance would write 2:2.
        self.assertEqual(one(self.db, "SELECT zone FROM domains WHERE node='a2'")['zone'], 'a')
        self.assertEqual(one(self.db, "SELECT zone FROM domains WHERE node='a3'")['zone'], 'a')
        denied = self.results[15]
        self.assertEqual(denied['decision'], 'move_denied_attribution')
        # The registered field witness exists but must not narrow the conservative set.
        self.assertEqual(one(self.db, "SELECT status FROM zone_attestations WHERE id='attest-a'")['status'], 'active')
        bad = denied['counterexamples']
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]['assignments'], {'uplink-x': 'b'})
        self.assertEqual(bad[0]['before_zones'], [['a', 1], ['b', 3]])
        self.assertEqual(bad[0]['after_zones'], [['a', 0], ['b', 4]])
        self.assertEqual(bad[0]['before_skew'], 2)
        self.assertEqual(bad[0]['after_skew'], 4)
        # No plan and no target claim may be issued for r1 under this delegation.
        self.assertIsNone(one(self.db, "SELECT * FROM move_plans WHERE id='plan-conservative'"))
        self.assertIsNone(one(self.db, "SELECT * FROM target_claims WHERE id='claim-conservative'"))
        stored = rows(self.db, "SELECT status,after_skew FROM linked_attribution_cases WHERE plan='plan-conservative'")
        self.assertEqual({(s['status'], s['after_skew']) for s in stored}, {('feasible', 0), ('counterexample', 4)})

    def test_witness_delegation_checks_out_real_claim_under_zone_a_only(self):
        approved = self.results[16]
        self.assertEqual(approved['decision'], 'move_planned')
        self.assertEqual(approved['attestation'], 'attest-a')
        self.assertEqual(approved['zone'], 'a')
        case = approved['attributions'][0]
        self.assertEqual(case['before_zones'], [['a', 3], ['b', 1]])
        self.assertEqual(case['after_zones'], [['a', 2], ['b', 2]])
        self.assertEqual(case['before_skew'], 2)
        self.assertEqual(case['after_skew'], 0)
        plan_row = one(self.db, "SELECT * FROM move_plans WHERE id='plan-witness'")
        self.assertEqual(plan_row['status'], 'pending')
        claim = one(self.db, "SELECT * FROM target_claims WHERE id='claim-witness'")
        self.assertEqual(claim['node'], 'b1')
        self.assertEqual(claim['node_uid'], 'nb1')
        self.assertEqual(claim['capacity_generation'], 1)
        link = one(self.db, "SELECT * FROM linked_plan_attestations WHERE plan='plan-witness'")
        self.assertEqual(link['attestation'], 'attest-a')
        self.assertEqual(json.loads(link['assignments']), {'uplink-x': 'a'})

    def test_stale_group_generation_makes_witness_atomic_reject(self):
        # Group uplink-x moved to generation 2; attest-a still names generation 1.
        self.assertEqual(self.results[18]['decision'], 'witness_invalid')
        self.assertIsNone(one(self.db, "SELECT * FROM move_plans WHERE id='plan-stale'"))
        self.assertIsNone(one(self.db, "SELECT * FROM target_claims WHERE id='claim-stale'"))
        self.assertIsNone(one(self.db, "SELECT * FROM linked_plan_attestations WHERE plan='plan-stale'"))

    def test_two_legal_but_jointly_contradictory_groups_block_all_moves(self):
        conflict = self.results[21]
        self.assertEqual(conflict['decision'], 'attribution_conflict')
        # The universal check over an empty feasible set must never pass.
        self.assertEqual(conflict['conflict_groups'], ['uplink-x', 'uplink-y'])
        self.assertIsNone(one(self.db, "SELECT * FROM move_plans WHERE id='plan-conflict'"))
        self.assertIsNone(one(self.db, "SELECT * FROM target_claims WHERE id='claim-conflict'"))
        self.assertFalse(rows(self.db, "SELECT * FROM linked_attribution_cases WHERE plan='plan-conflict'"))

    def test_fixture_replays_event_by_event_and_table_by_table(self):
        report = replay(str(self.path))
        self.assertTrue(report['verified'], report['divergences'])
        self.assertEqual(report['decisions'], 22)


class LinkedZoneInlineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(str(Path(self.tmp.name) / 'inline.sqlite'))
        base_setup(self.db)
        run(self.db, 'topology', {'event_id': 'skew', 'op': 'skew-evaluate', 'id': 'skew', 'service': 'svc', 'max_skew': 1})
        register_uplink(self.db)
        hold_and_capacity(self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_attestation_covering_one_node_is_rejected(self):
        register_attestation(self.db, aid='half', members=[{'node': 'a2', 'uid': 'na2'}])
        result = plan(self.db, delegation='witness', attestation='half')
        self.assertEqual(result['decision'], 'witness_invalid')
        self.assertFalse(rows(self.db, 'SELECT * FROM move_plans'))
        self.assertFalse(rows(self.db, 'SELECT * FROM target_claims'))

    def test_attestation_with_changed_uid_is_rejected(self):
        # The credential was issued while na2 was current; the node then rotates
        # UID and the group is refreshed to the new member set. The old credential
        # now names a UID the node no longer has, so the witness cannot be adopted.
        register_attestation(self.db, aid='old-uid', members=[{'node': 'a2', 'uid': 'na2'}, {'node': 'a3', 'uid': 'na3'}])
        run(self.db, 'topology', {'event_id': 'a2-rotate', 'op': 'domain-register', 'node': 'a2', 'uid': 'na2-new', 'zone': 'a', 'generation': 2})
        run(self.db, 'topology', {'event_id': 'link-refresh', 'op': 'link-register', 'id': 'uplink-x', 'service': 'svc',
                                  'nodes': ['a2', 'a3'], 'zones': ['a', 'b'], 'generation': 2})
        # Re-issue against the current group generation, but still naming the old UID.
        register_attestation(self.db, aid='old-uid-2', generation=2,
                             members=[{'node': 'a2', 'uid': 'na2'}, {'node': 'a3', 'uid': 'na3'}])
        result = plan(self.db, delegation='witness', attestation='old-uid-2')
        self.assertEqual(result['decision'], 'witness_invalid')
        self.assertFalse(rows(self.db, 'SELECT * FROM move_plans'))

    def test_missing_attestation_cannot_narrow_witness_delegation(self):
        self.assertEqual(plan(self.db, delegation='witness')['decision'], 'witness_invalid')
        self.assertFalse(rows(self.db, 'SELECT * FROM move_plans'))

    def test_rotated_member_uid_marks_group_in_conflict(self):
        run(self.db, 'topology', {'event_id': 'a2-rotate', 'op': 'domain-register', 'node': 'a2', 'uid': 'na2-new', 'zone': 'a', 'generation': 2})
        result = plan(self.db)
        self.assertEqual(result['decision'], 'attribution_conflict')
        self.assertEqual(result['conflict_groups'], ['uplink-x'])

    def test_capacity_gate_still_applies_under_linked_delegation(self):
        run(self.db, 'rebalance', {'event_id': 'cap-full', 'op': 'target-capacity', 'node': 'b1', 'slots': 1, 'used': 1, 'generation': 2})
        self.assertEqual(plan(self.db)['decision'], 'target_full')
        self.assertFalse(rows(self.db, 'SELECT * FROM move_plans'))

    def test_hold_gate_still_applies_under_linked_delegation(self):
        run(self.db, 'budget', {'event_id': 'release', 'op': 'budget-release', 'hold': 'hold'})
        self.assertEqual(plan(self.db)['decision'], 'plan_denied')
        self.assertFalse(rows(self.db, 'SELECT * FROM move_plans'))

    def test_before_and_after_always_derived_under_same_attribution(self):
        assignments, conflicts = topology.feasible_attributions(self.db, 'svc')
        self.assertEqual(conflicts, [])
        for assignment in assignments:
            case = topology.evaluate_move(self.db, 'svc', 'a1', 'b1', assignment)
            self.assertEqual(case['before_skew'], 2)
            zone = assignment['uplink-x']
            self.assertEqual(case['before_zones'], [['a', 3], ['b', 1]] if zone == 'a' else [['a', 1], ['b', 3]])
            self.assertEqual(case['after_zones'], [['a', 2], ['b', 2]] if zone == 'a' else [['a', 0], ['b', 4]])

    def test_same_domain_move_under_an_attribution_fails(self):
        # If the attested world put a2/a3 in b and the move source were a2, the
        # source and b1 would share zone b in that attribution.
        case = topology.evaluate_move(self.db, 'svc', 'a2', 'b1', {'uplink-x': 'b'})
        self.assertFalse(case['cross_domain'])
        self.assertEqual(case['before_zones'], case['after_zones'])

    def test_link_register_validates_members_and_zones(self):
        self.assertEqual(run(self.db, 'topology', {'event_id': 'bad-node', 'op': 'link-register', 'id': 'g-bad', 'service': 'svc',
                                                   'nodes': ['a2', 'ghost'], 'zones': ['a', 'b'], 'generation': 1})['decision'], 'link_denied')
        self.assertEqual(run(self.db, 'topology', {'event_id': 'dup-node', 'op': 'link-register', 'id': 'g-dup', 'service': 'svc',
                                                   'nodes': ['a2', 'a2'], 'zones': ['a', 'b'], 'generation': 1})['decision'], 'link_denied')
        self.assertEqual(run(self.db, 'topology', {'event_id': 'bad-zone', 'op': 'link-register', 'id': 'g-zone', 'service': 'svc',
                                                   'nodes': ['a2'], 'zones': ['z'], 'generation': 1})['decision'], 'link_denied')
        self.assertEqual(run(self.db, 'topology', {'event_id': 'link-stale', 'op': 'link-register', 'id': 'uplink-x', 'service': 'svc',
                                                   'nodes': ['a2', 'a3'], 'zones': ['a', 'b'], 'generation': 1})['decision'], 'stale_link')

    def test_skew_evaluate_reports_conflict_when_feasible_set_empty(self):
        run(self.db, 'topology', {'event_id': 'nc1', 'op': 'domain-register', 'node': 'c1', 'uid': 'nc1', 'zone': 'c', 'generation': 1})
        run(self.db, 'topology', {'event_id': 'link-y', 'op': 'link-register', 'id': 'uplink-y', 'service': 'svc',
                                  'nodes': ['a2'], 'zones': ['c'], 'generation': 1})
        result = run(self.db, 'topology', {'event_id': 'skew-conflict', 'op': 'skew-evaluate', 'id': 'skew-conflict', 'service': 'svc', 'max_skew': 1})
        self.assertEqual(result['attribution_conflict'], ['uplink-x', 'uplink-y'])

    def test_unknown_delegation_is_denied(self):
        self.assertEqual(plan(self.db, delegation='ad-hoc')['decision'], 'plan_denied')


class ZoneEvidenceRegressionTests(unittest.TestCase):
    def test_original_sixteen_decisions_remain_stable(self):
        tmp = tempfile.TemporaryDirectory()
        path = str(Path(tmp.name) / 'zone.sqlite')
        db = connect(path)
        results = [run(db, v['command'], v['input']) for v in json.loads((ROOT / 'fixtures' / 'zone_evidence.json').read_text(encoding='utf-8'))]
        self.assertEqual([r['decision'] for r in results[-3:]], ['domain_recorded', 'spread_satisfied', 'plan_denied'])
        self.assertEqual(results[8], {'decision': 'rebalance_needed', 'skew': 2})
        self.assertEqual(results[12]['decision'], 'move_planned')
        self.assertEqual(results[14]['skew'], 0)
        report = replay(path)
        self.assertTrue(report['verified'], report['divergences'])
        db.close()
        tmp.cleanup()
