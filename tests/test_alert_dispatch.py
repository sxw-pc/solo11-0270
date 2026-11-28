import json
import tempfile
import unittest
from pathlib import Path

from spreadcourt.store import connect, one, replay, run

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'fixtures' / 'alert_duty.json'

# Prefixes of alert_duty.json, counting events from 1.
PREFIX_SPLIT = 17          # split window opened, p/q reported, first read
PREFIX_SHARED = 20         # shared-first window fully reported
PREFIX_NARROWED = 23       # probe t (b=0) added to split
PREFIX_RELEASED = 25       # h-a released, roster re-read, c still ready
PREFIX_STALE = 27          # c observed not-ready, split window stale


def load_events():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def feed(db, events, stop=None):
    for index, event in enumerate(events[:stop], start=1):
        run(db, event['command'], event['input'])


class SplitContractRoutingTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(':memory:')
        self.addCleanup(self.db.close)
        feed(self.db, load_events(), PREFIX_SPLIT)

    def ticket(self, **overrides):
        request = {'event_id': 'ticket', 'op': 'ticket-open',
                   'window': 'split', 'contract': 'fixed'}
        request.update(overrides)
        return run(self.db, 'alert-dispatch', request)

    def test_fixed_contract_reserves_all_possible_replicas_and_overflows(self):
        result = self.ticket(event_id='split-fixed')
        self.assertEqual(result['decision'], 'ticket_production')
        self.assertEqual(result['destination'], 'production')
        self.assertEqual(result['status'], 'open')
        self.assertEqual(result['reason'], 'fixed_over_capacity')
        self.assertEqual(sorted(result['basis']['solutions']),
                         [['a', 'c'], ['b']])
        # three named reservations cannot fit two one-seat teams
        self.assertEqual(result['records'], [])

    def test_drill_contract_takes_split_with_continuable_strategy(self):
        result = self.ticket(event_id='split-drill', contract='drill')
        self.assertEqual(result['decision'], 'ticket_drilled')
        self.assertEqual(result['destination'], 'drill')
        self.assertEqual(result['status'], 'active')
        self.assertEqual(result['reason'], 'drill_strategy')

    def test_b_first_occupies_one_seat_and_strategy_keeps_other_paths_open(self):
        from spreadcourt.signals import evidence
        from spreadcourt import alert_dispatch as ad
        self.ticket(event_id='open', contract='drill')
        first = run(self.db, 'alert-dispatch',
                    {'event_id': 'cf-b', 'op': 'ticket-confirm',
                     'window': 'split', 'replica': 'b'})
        self.assertEqual(first['decision'], 'replica_dispatched')
        self.assertEqual(first['records'],
                         [{'event_id': 'cf-b', 'replica': 'b',
                           'stage': 'dispatched', 'team': 'U'}])
        self.assertEqual(first['status'], 'completed')
        # the signed strategy had to prove, before dispatch, that even after
        # consuming a seat on b every legal next confirmation stays completable
        view = evidence(self.db, 'split')
        solutions = ad._solutions(view['roster'], view['readings'])
        teams = ad._team_view(self.db, view['service'])
        remaining = {team['team']: team['seats'] - (1 if team['team'] == 'U' else 0)
                     for team in teams}
        self.assertTrue(ad._can_win(solutions, teams, frozenset('b'), remaining))

    def test_a_then_c_runs_to_completion_along_the_double_failure_solution(self):
        self.ticket(event_id='open', contract='drill')
        a = run(self.db, 'alert-dispatch',
                {'event_id': 'cf-a', 'op': 'ticket-confirm',
                 'window': 'split', 'replica': 'a'})
        self.assertEqual(a['decision'], 'replica_dispatched')
        self.assertEqual(a['status'], 'active')
        c = run(self.db, 'alert-dispatch',
                {'event_id': 'cf-c', 'op': 'ticket-confirm',
                 'window': 'split', 'replica': 'c'})
        self.assertEqual(c['decision'], 'replica_dispatched')
        self.assertEqual(c['status'], 'completed')
        self.assertEqual([(r['replica'], r['team']) for r in c['records']],
                         [('a', 'U'), ('c', 'V')])

    def test_a_or_c_first_routes_to_its_sponsor_team(self):
        for replica, team in (('a', 'U'), ('c', 'V')):
            db = connect(':memory:')
            self.addCleanup(db.close)
            feed(db, load_events(), PREFIX_SPLIT)
            run(db, 'alert-dispatch', {'event_id': 'open', 'op': 'ticket-open',
                                       'window': 'split', 'contract': 'drill'})
            got = run(db, 'alert-dispatch',
                      {'event_id': 'cf-' + replica, 'op': 'ticket-confirm',
                       'window': 'split', 'replica': replica})
            self.assertEqual(got['decision'], 'replica_dispatched')
            self.assertEqual(got['records'][0],
                             {'event_id': 'cf-' + replica, 'replica': replica,
                              'stage': 'dispatched', 'team': team})

    def test_confirmations_incompatible_with_initial_report_are_rejected(self):
        self.ticket(event_id='open', contract='drill')
        run(self.db, 'alert-dispatch',
            {'event_id': 'cf-a', 'op': 'ticket-confirm',
             'window': 'split', 'replica': 'a'})
        # with a confirmed, {b} is ruled out; b cannot also be bad (probe p saw
        # only one failure inside {a,b}), so the confirmation is refused
        rejected = run(self.db, 'alert-dispatch',
                       {'event_id': 'cf-bad-b', 'op': 'ticket-confirm',
                        'window': 'split', 'replica': 'b'})
        self.assertEqual(rejected['decision'], 'confirmation_rejected')
        # nothing was dispatched for the rejected confirmation
        self.assertEqual(len(rejected['records']), 1)

    def test_extra_confirmation_after_completion_is_rejected_as_completed(self):
        self.ticket(event_id='open', contract='drill')
        run(self.db, 'alert-dispatch',
            {'event_id': 'cf-b', 'op': 'ticket-confirm',
             'window': 'split', 'replica': 'b'})
        view = run(self.db, 'alert-dispatch',
                   {'event_id': 'read', 'op': 'ticket-read', 'window': 'split'})
        self.assertEqual(view['status'], 'completed')
        again = run(self.db, 'alert-dispatch',
                    {'event_id': 'cf-b-again', 'op': 'ticket-confirm',
                     'window': 'split', 'replica': 'b'})
        self.assertEqual(again['decision'], 'confirmation_duplicate')
        foreign = run(self.db, 'alert-dispatch',
                      {'event_id': 'cf-a-late', 'op': 'ticket-confirm',
                       'window': 'split', 'replica': 'a'})
        self.assertEqual(foreign['decision'], 'confirmation_completed')
        self.assertEqual(len(foreign['records']), 1)

    def test_confirmation_outside_roster_is_rejected(self):
        self.ticket(event_id='open', contract='drill')
        rejected = run(self.db, 'alert-dispatch',
                       {'event_id': 'cf-spare', 'op': 'ticket-confirm',
                        'window': 'split', 'replica': 'spare'})
        self.assertEqual(rejected['decision'], 'confirmation_rejected')
        self.assertEqual(rejected['records'], [])


class SharedFirstTests(unittest.TestCase):
    def test_both_contracts_route_to_production_despite_per_solution_fits(self):
        # each single failure set admits a perfect seat match in isolation:
        # {a,b} -> U(a)+V(b) and {b,c} -> U(b)+V(c); the duty desk must not
        # rely on knowing which set is real when it signs.
        for contract, reason in (
                ('fixed', 'fixed_over_capacity'),
                ('drill', 'drill_no_safe_sequence')):
            db = connect(':memory:')
            self.addCleanup(db.close)
            feed(db, load_events(), PREFIX_SHARED)
            result = run(db, 'alert-dispatch',
                         {'event_id': 'sf-' + contract, 'op': 'ticket-open',
                          'window': 'shared-first', 'contract': contract})
            self.assertEqual(result['decision'], 'ticket_production', contract)
            self.assertEqual(result['destination'], 'production')
            self.assertEqual(result['reason'], reason)
            self.assertEqual(sorted(result['basis']['solutions']),
                             [['a', 'b'], ['b', 'c']])
            self.assertEqual(result['records'], [])

    def test_each_solution_alone_would_have_fitted_the_seats(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_SHARED)
        view = None
        from spreadcourt.signals import evidence
        from spreadcourt import alert_dispatch as ad
        view = evidence(db, 'shared-first')
        solutions = ad._solutions(view['roster'], view['readings'])
        teams = ad._team_view(db, view['service'])
        for solution in solutions:
            self.assertIsNotNone(ad._fixed_match(sorted(solution), teams))


class NarrowedEvidenceTests(unittest.TestCase):
    def test_zero_fault_reading_lets_fixed_contract_fit_drill_seats(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_NARROWED)
        result = run(db, 'alert-dispatch',
                     {'event_id': 'narrow-fixed', 'op': 'ticket-open',
                      'window': 'split', 'contract': 'fixed'})
        self.assertEqual(result['decision'], 'ticket_drilled')
        self.assertEqual(result['destination'], 'drill')
        self.assertEqual(result['status'], 'reserved')
        self.assertEqual(result['basis']['solutions'], [['a', 'c']])
        teams = {record['replica']: record['team'] for record in result['records']}
        self.assertEqual(teams, {'a': 'U', 'c': 'V'})

    def test_releasing_hold_a_sends_both_contracts_to_production(self):
        for contract in ('fixed', 'drill'):
            db = connect(':memory:')
            self.addCleanup(db.close)
            feed(db, load_events(), PREFIX_RELEASED)
            result = run(db, 'alert-dispatch',
                         {'event_id': 'rel-' + contract, 'op': 'ticket-open',
                          'window': 'split', 'contract': contract})
            self.assertEqual(result['decision'], 'ticket_production', contract)
            self.assertEqual(result['destination'], 'production')
            # U now only sponsors b; replica a cannot be covered by any team
            self.assertIn(result['reason'],
                          ('fixed_over_capacity', 'drill_no_safe_sequence'))
            self.assertEqual(result['records'], [])


class EvidenceFailureTests(unittest.TestCase):
    def test_stale_window_goes_to_production_with_evidence_reason(self):
        for contract in ('fixed', 'drill'):
            db = connect(':memory:')
            self.addCleanup(db.close)
            feed(db, load_events(), PREFIX_STALE)
            result = run(db, 'alert-dispatch',
                         {'event_id': 'stale-' + contract, 'op': 'ticket-open',
                          'window': 'split', 'contract': contract})
            self.assertEqual(result['decision'], 'ticket_production')
            self.assertEqual(result['destination'], 'production')
            self.assertEqual(result['reason'], 'window_stale')
            self.assertEqual(result['records'], [])

    def test_unknown_window_goes_to_production(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_SPLIT)
        result = run(db, 'alert-dispatch',
                     {'event_id': 'ghost', 'op': 'ticket-open',
                      'window': 'ghost', 'contract': 'drill'})
        self.assertEqual(result['decision'], 'ticket_production')
        self.assertEqual(result['reason'], 'window_unknown')

    def test_window_without_readings_goes_to_production(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), 14)  # window split opened, no probe reported
        result = run(db, 'alert-dispatch',
                     {'event_id': 'blank', 'op': 'ticket-open',
                      'window': 'split', 'contract': 'drill'})
        self.assertEqual(result['decision'], 'ticket_production')
        self.assertEqual(result['reason'], 'no_readings')

    def test_contradictory_readings_are_unsat(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_SPLIT)
        run(db, 'signals', {'event_id': 'probe-x', 'op': 'probe-report',
                            'window': 'split', 'probe': 'x',
                            'members': ['a'], 'failed': 1})
        run(db, 'signals', {'event_id': 'probe-y', 'op': 'probe-report',
                            'window': 'split', 'probe': 'y',
                            'members': ['a'], 'failed': 0})
        result = run(db, 'alert-dispatch',
                     {'event_id': 'unsat', 'op': 'ticket-open',
                      'window': 'split', 'contract': 'drill'})
        self.assertEqual(result['decision'], 'ticket_production')
        self.assertEqual(result['reason'], 'unsat')
        self.assertEqual(result['basis']['solutions'], [])

    def test_all_healthy_solution_closes_the_ticket(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), 14)
        run(db, 'signals', {'event_id': 'p0', 'op': 'probe-report',
                            'window': 'split', 'probe': 'p',
                            'members': ['a', 'b'], 'failed': 0})
        run(db, 'signals', {'event_id': 'q0', 'op': 'probe-report',
                            'window': 'split', 'probe': 'q',
                            'members': ['b', 'c'], 'failed': 0})
        result = run(db, 'alert-dispatch',
                     {'event_id': 'healthy', 'op': 'ticket-open',
                      'window': 'split', 'contract': 'fixed'})
        self.assertEqual(result['decision'], 'ticket_closed')
        self.assertEqual(result['destination'], 'closed')
        self.assertEqual(result['status'], 'closed')
        self.assertEqual(result['reason'], 'all_healthy')


class SequentialQualificationTests(unittest.TestCase):
    def test_lost_qualification_mid_drill_transfers_remainder_to_production(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_SPLIT)
        run(db, 'alert-dispatch',
            {'event_id': 'open', 'op': 'ticket-open',
             'window': 'split', 'contract': 'drill'})
        # a arrives first and occupies U's single seat
        first = run(db, 'alert-dispatch',
                    {'event_id': 'cf-a', 'op': 'ticket-confirm',
                     'window': 'split', 'replica': 'a'})
        self.assertEqual(first['decision'], 'replica_dispatched')
        self.assertEqual(first['status'], 'active')
        # maintenance backing V's access to c is withdrawn
        run(db, 'budget', {'event_id': 'drop-c', 'op': 'budget-release',
                           'hold': 'h-c'})
        follow = run(db, 'alert-dispatch',
                     {'event_id': 'cf-c', 'op': 'ticket-confirm',
                      'window': 'split', 'replica': 'c'})
        self.assertEqual(follow['decision'], 'ticket_transferred')
        self.assertEqual(follow['destination'], 'production')
        self.assertEqual(follow['status'], 'transferred')
        self.assertEqual(follow['reason'], 'continuation_unfulfillable')
        # the earlier dispatch stays in force
        self.assertEqual(follow['records'],
                         [{'event_id': 'cf-a', 'replica': 'a',
                           'stage': 'dispatched', 'team': 'U'}])
        later = run(db, 'alert-dispatch',
                    {'event_id': 'cf-c-2', 'op': 'ticket-confirm',
                     'window': 'split', 'replica': 'c'})
        self.assertEqual(later['decision'], 'confirmation_with_production')

    def test_stale_evidence_mid_drill_transfers_remainder(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_SPLIT)
        run(db, 'alert-dispatch',
            {'event_id': 'open', 'op': 'ticket-open',
             'window': 'split', 'contract': 'drill'})
        run(db, 'alert-dispatch',
            {'event_id': 'cf-b', 'op': 'ticket-confirm',
             'window': 'split', 'replica': 'b'})
        run(db, 'topology',
            {'event_id': 'c-down', 'op': 'replica-observe', 'id': 'c',
             'uid': 'c-uid', 'service': 'catalog', 'node': 'n2',
             'node_uid': 'n2-uid', 'ready': False, 'generation': 2})
        follow = run(db, 'alert-dispatch',
                     {'event_id': 'cf-a', 'op': 'ticket-confirm',
                      'window': 'split', 'replica': 'a'})
        self.assertEqual(follow['decision'], 'ticket_transferred')
        self.assertEqual(follow['reason'], 'window_stale')
        self.assertEqual(len(follow['records']), 1)


class IdempotencyAndReplayTests(unittest.TestCase):
    def _db_path(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return str(Path(directory.name) / 'dispatch.sqlite')

    def test_repeated_open_returns_original_assignment(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_SPLIT)
        first = run(db, 'alert-dispatch',
                    {'event_id': 'once', 'op': 'ticket-open',
                     'window': 'split', 'contract': 'fixed'})
        second = run(db, 'alert-dispatch',
                     {'event_id': 'once', 'op': 'ticket-open',
                      'window': 'split', 'contract': 'fixed'})
        third = run(db, 'alert-dispatch',
                    {'event_id': 'different-event', 'op': 'ticket-open',
                     'window': 'split', 'contract': 'fixed'})
        self.assertEqual(second, first)
        self.assertEqual(third['decision'], 'ticket_returned')
        self.assertEqual(third['destination'], first['destination'])
        self.assertEqual(third['reason'], first['reason'])
        self.assertEqual(one(db, 'SELECT COUNT(*) n FROM dispatch_tickets')['n'], 1)

    def test_one_ticket_per_window_ignores_second_contract(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_SPLIT)
        run(db, 'alert-dispatch',
            {'event_id': 'fixed-first', 'op': 'ticket-open',
             'window': 'split', 'contract': 'fixed'})
        again = run(db, 'alert-dispatch',
                    {'event_id': 'drill-second', 'op': 'ticket-open',
                     'window': 'split', 'contract': 'drill'})
        self.assertEqual(again['decision'], 'ticket_returned')
        self.assertEqual(again['contract'], 'fixed')

    def test_fixture_tail_and_all_prefixes_replay_deterministically(self):
        path = self._db_path()
        db = connect(path)
        events = load_events()
        for event in events:
            run(db, event['command'], event['input'])
        db.close()
        report = replay(path)
        self.assertTrue(report['verified'], report['divergences'])
        self.assertEqual(report['decisions'], len(events))

    def test_ticket_read_back_through_cli_shapes(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_NARROWED)
        run(db, 'alert-dispatch',
            {'event_id': 'fixed', 'op': 'ticket-open',
             'window': 'split', 'contract': 'fixed'})
        view = run(db, 'alert-dispatch',
                   {'event_id': 'readback', 'op': 'ticket-read',
                    'window': 'split'})
        self.assertEqual(view['decision'], 'ticket_view')
        self.assertEqual(view['window'], 'split')
        self.assertEqual(view['contract'], 'fixed')
        self.assertEqual(view['destination'], 'drill')
        self.assertEqual(len(view['records']), 2)
        unknown = run(db, 'alert-dispatch',
                      {'event_id': 'read-missing', 'op': 'ticket-read',
                       'window': 'missing'})
        self.assertEqual(unknown, {'decision': 'ticket_unknown',
                                   'window': 'missing'})

    def test_fixed_ticket_rejects_confirmation_operations(self):
        db = connect(':memory:')
        self.addCleanup(db.close)
        feed(db, load_events(), PREFIX_NARROWED)
        run(db, 'alert-dispatch',
            {'event_id': 'fixed', 'op': 'ticket-open',
             'window': 'split', 'contract': 'fixed'})
        result = run(db, 'alert-dispatch',
                     {'event_id': 'cf-a', 'op': 'ticket-confirm',
                      'window': 'split', 'replica': 'a'})
        self.assertEqual(result['decision'], 'ticket_not_drill')


if __name__ == '__main__':
    unittest.main()
