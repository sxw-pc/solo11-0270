import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from spreadcourt.compile_table import (
    LABELS,
    compile_manifest,
    verify_configuration,
)
from spreadcourt.store import connect, one, replay, run

ROOT = Path(__file__).resolve().parents[1]

BASE_MANIFEST = {
    'device': 'rack-switch-7',
    'slots': 2,
    'registered': {
        'render': ['000', '010', '100'],
        'service': ['110'],
    },
}

IMPOSSIBLE_MANIFEST = {
    'device': 'rack-switch-7',
    'slots': 2,
    'registered': {
        'render': ['000', '011', '101'],
        'service': ['110'],
    },
}


class CompilerUnitTests(unittest.TestCase):
    def test_isolation_compiles_ordered_two_slot_table_with_blocked_default(self):
        result = compile_manifest(dict(BASE_MANIFEST, window='isolation'))
        self.assertEqual(result['decision'], 'preview_ready')
        self.assertTrue(result['verified'])
        self.assertEqual(result['fallback'], 'blocked')
        self.assertEqual(result['rules'], [
            {'pattern': '110', 'worker': 'service'},
            {'pattern': '**0', 'worker': 'render'},
        ])
        # Overlap is intentional: 110 is matched before **0, so first-match order
        # is what keeps the registered service label out of render.
        self.assertEqual(result['overlaps'], ['110'])

    def test_maintenance_compiles_same_coverage_with_service_default(self):
        result = compile_manifest(dict(BASE_MANIFEST, window='maintenance'))
        self.assertEqual(result['decision'], 'preview_ready')
        self.assertTrue(result['verified'])
        self.assertEqual(result['fallback'], 'service')
        targets = {check['label']: check['target'] for check in result['checks']}
        self.assertEqual(targets['001'], 'service')
        self.assertEqual(targets['110'], 'service')
        for label in ('000', '010', '100'):
            self.assertEqual(targets[label], 'render')

    def test_every_label_and_relative_order_is_verified(self):
        for window in ('isolation', 'maintenance'):
            result = compile_manifest(dict(BASE_MANIFEST, window=window))
            self.assertEqual([check['label'] for check in result['checks']], list(LABELS))
            service_check = next(c for c in result['checks'] if c['label'] == '110')
            render_check = next(c for c in result['checks'] if c['label'] == '100')
            self.assertLess(service_check['matched_rule'], render_check['matched_rule'])

    def test_unregistered_labels_never_route_to_render(self):
        for window in ('isolation', 'maintenance'):
            result = compile_manifest(dict(BASE_MANIFEST, window=window))
            for check in result['checks']:
                if check['label'] not in ('000', '010', '100', '110'):
                    self.assertNotEqual(check['target'], 'render', (window, check))

    def test_minimizing_three_mutually_exclusive_render_points_is_not_required(self):
        # Adjacent render points share a slot via a wildcard; a per-worker
        # disjoint-mask minimizer would demand three render slots and reject.
        result = compile_manifest(dict(BASE_MANIFEST, window='isolation'))
        render_rules = [r for r in result['rules'] if r['worker'] == 'render']
        self.assertEqual(len(render_rules), 1)

    def test_unsatisfiable_manifest_reports_conflicts_and_stores_nothing(self):
        result = compile_manifest(dict(IMPOSSIBLE_MANIFEST, window='isolation'))
        self.assertEqual(result['decision'], 'no_configuration')
        self.assertFalse(result['verified'])
        self.assertIn('101', result['conflicts'])
        self.assertLess(result['closest']['correct'], len(LABELS))

    def test_manifest_rejects_bad_shape(self):
        self.assertEqual(compile_manifest('nope')['decision'], 'manifest_rejected')
        bad_window = compile_manifest(dict(BASE_MANIFEST, window='default'))
        self.assertEqual(bad_window['decision'], 'manifest_rejected')
        too_many = compile_manifest(dict(BASE_MANIFEST, window='isolation', slots=3))
        self.assertEqual(too_many['decision'], 'manifest_rejected')
        duplicate = compile_manifest({
            'window': 'isolation',
            'registered': {'render': ['000'], 'service': ['000']},
        })
        self.assertEqual(duplicate['decision'], 'manifest_rejected')

    def test_verifier_routes_through_real_first_match_semantics(self):
        expected = {
            '000': 'render', '001': 'blocked', '010': 'render', '011': 'blocked',
            '100': 'render', '101': 'blocked', '110': 'service', '111': 'blocked',
        }
        rules = [{'pattern': '**0', 'worker': 'render'}, {'pattern': '110', 'worker': 'service'}]
        verified, checks = verify_configuration(rules, 'blocked', expected)
        self.assertFalse(verified)
        bad = next(c for c in checks if c['label'] == '110')
        self.assertEqual(bad['target'], 'render')
        self.assertFalse(bad['ok'])


class CompiledDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / 'switch.sqlite')
        self.db = connect(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def load_fixture(self, name='compiled_dispatch.json', until=None):
        events = json.loads((ROOT / 'fixtures' / name).read_text(encoding='utf-8'))
        if until is not None:
            events = events[:until]
        return events, [run(self.db, e['command'], e['input']) for e in events]

    def decisions_by_event(self, events, decisions):
        return {e['input']['event_id']: d for e, d in zip(events, decisions)}

    def test_fixture_two_windows_read_real_destinations(self):
        events, decisions = self.load_fixture()
        by_id = self.decisions_by_event(events, decisions)
        # Isolation window: registered render/service dispatched, every
        # unregistered label blocked at the default.
        for label in ('000', '010', '100'):
            self.assertEqual(by_id[f'iso-send-{label}']['worker'], 'render')
        self.assertEqual(by_id['iso-send-110']['worker'], 'service')
        for label in ('001', '011', '101', '111'):
            self.assertEqual(by_id[f'iso-send-{label}']['decision'], 'unrouted')
        # Maintenance window: unregistered labels now reach the signed-off
        # service worker and really produce receipts.
        for label in ('001', '011', '101', '111'):
            self.assertEqual(by_id[f'maint-send-{label}']['worker'], 'service')
        for label in ('000', '010', '100'):
            self.assertEqual(by_id[f'maint-send-{label}']['worker'], 'render')
        self.assertEqual(by_id['maint-send-110']['worker'], 'service')

    def test_repeated_confirmation_reads_back_original_publication(self):
        events, decisions = self.load_fixture()
        by_id = self.decisions_by_event(events, decisions)
        first = by_id['iso-confirm']
        again = by_id['iso-confirm-again']
        self.assertEqual(first['decision'], 'published')
        self.assertEqual(again['decision'], 'published')
        self.assertTrue(again['idempotent'])
        self.assertEqual(again['revision'], first['revision'])
        self.assertEqual(len(one_all(self.db, 'switch_tables', "id='switch'")), 1)

    def test_unsatisfiable_preview_never_takes_over_live_table(self):
        # Stop after the isolation window's full publish + dispatch cycle and
        # the unsatisfiable maintenance-window preview attempt.
        events, decisions = self.load_fixture(until=24)
        by_id = self.decisions_by_event(events, decisions)
        self.assertEqual(by_id['impossible-preview']['decision'], 'no_configuration')
        self.assertEqual(by_id['impossible-confirm']['decision'], 'plan_missing')
        self.assertIsNone(one(self.db, "SELECT * FROM compiled_plans WHERE id='impossible'"))
        # The maintenance-window table published earlier is still in use.
        table = one(self.db, "SELECT * FROM switch_tables WHERE id='switch'")
        self.assertEqual(table['revision'], 2)
        self.assertEqual(table['fallback'], 'service')

    def test_preview_writes_no_dispatch_receipts(self):
        _events, decisions = self.load_fixture(until=1)
        self.assertEqual(decisions[0]['decision'], 'preview_ready')
        self.assertEqual(one(self.db, 'SELECT COUNT(*) n FROM switch_deliveries')['n'], 0)
        self.assertIsNone(one(self.db, "SELECT * FROM switch_tables WHERE id='switch'"))

    def test_changed_switch_revision_forces_fresh_confirmation(self):
        # Through the manual interim load (index 25) and the first re-confirm.
        events, decisions = self.load_fixture(until=27)
        by_id = self.decisions_by_event(events, decisions)
        self.assertEqual(by_id['manual-load']['decision'], 'table_loaded')
        stale = by_id['resnap-confirm']
        self.assertEqual(stale['decision'], 'confirmation_required')
        self.assertTrue(stale['resnapshot'])
        self.assertTrue(stale['verified'])
        # The manual interim table was preserved, not silently overwritten.
        interim = one(self.db, "SELECT * FROM switch_tables WHERE id='switch'")
        self.assertEqual(interim['revision'], 3)
        self.assertEqual(interim['fallback'], 'blocked')
        # A second explicit confirmation publishes against the fresh snapshot.
        remaining = json.loads((ROOT / 'fixtures' / 'compiled_dispatch.json').read_text(encoding='utf-8'))[27:]
        result = {e['input']['event_id']: run(self.db, e['command'], e['input']) for e in remaining}
        published = result['resnap-confirm-again']
        self.assertEqual(published['decision'], 'published')
        self.assertEqual(published['revision'], 4)
        self.assertEqual(result['resnap-send-001']['worker'], 'service')

    def test_compiled_configuration_really_dispatches_on_two_slot_executor(self):
        # Isolation release must route 110 through service before **0 render.
        table = {
            'rules': [
                {'pattern': '110', 'worker': 'service'},
                {'pattern': '**0', 'worker': 'render'},
            ],
            'fallback': 'blocked',
            'expected': {
                '000': 'render', '001': 'blocked', '010': 'render', '011': 'blocked',
                '100': 'render', '101': 'blocked', '110': 'service', '111': 'blocked',
            },
        }
        self.assertEqual(run(self.db, 'compile_table', {
            'event_id': 'load-switch', 'op': 'compile', 'id': 'direct',
            'table': 'switch', 'manifest': dict(BASE_MANIFEST, window='isolation'),
        })['decision'], 'preview_ready')
        self.assertEqual(run(self.db, 'compile_table', {
            'event_id': 'confirm-switch', 'op': 'confirm', 'id': 'direct',
        })['decision'], 'published')
        stored = one(self.db, "SELECT * FROM switch_tables WHERE id='switch'")
        self.assertEqual(json.loads(stored['rules']), table['rules'])
        self.assertEqual(stored['fallback'], table['fallback'])
        service_receipt = run(self.db, 'dispatch', {
            'event_id': 'send-service', 'op': 'send', 'id': 'r-service',
            'table': 'switch', 'label': '110',
        })
        self.assertEqual(service_receipt['worker'], 'service')
        blocked = run(self.db, 'dispatch', {
            'event_id': 'send-001', 'op': 'send', 'id': 'r-001',
            'table': 'switch', 'label': '001',
        })
        self.assertEqual(blocked['decision'], 'unrouted')
        self.assertEqual(one(self.db, "SELECT target FROM switch_deliveries WHERE id='r-001'"), None)

    def test_conflicting_plan_identity_is_rejected(self):
        first = run(self.db, 'compile_table', {
            'event_id': 'p1', 'op': 'compile', 'id': 'plan',
            'table': 'switch', 'manifest': dict(BASE_MANIFEST, window='isolation'),
        })
        self.assertEqual(first['decision'], 'preview_ready')
        conflict = run(self.db, 'compile_table', {
            'event_id': 'p2', 'op': 'compile', 'id': 'plan',
            'table': 'switch', 'manifest': dict(BASE_MANIFEST, window='maintenance'),
        })
        self.assertEqual(conflict['decision'], 'plan_conflict')

    def test_replay_reconstructs_every_table(self):
        self.load_fixture()
        report = replay(self.path)
        self.assertTrue(report['verified'], report['divergences'])
        self.assertEqual(report['decisions'], 29)


def one_all(db, table, where):
    return [dict(row) for row in db.execute(f'SELECT * FROM {table} WHERE {where}')]


if __name__ == '__main__':
    unittest.main()
