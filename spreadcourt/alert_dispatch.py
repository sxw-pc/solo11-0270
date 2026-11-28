"""Dispatch alert tickets from overlapping aggregate probe evidence.

Two contracts are supported against the same evidence/seat entries:

* ``fixed``  - the on-site first-responsibility contract reserves one seat for
  every replica that could possibly be bad, all at once;
* ``drill``  - the drill desk takes the whole order only when a continuable
  assignment strategy exists for every legal confirmation order, then takes
  confirmed bad replicas one at a time.

Evidence is always read through :func:`spreadcourt.signals.evidence` and seats
through :func:`spreadcourt.duty.available`, inside the caller's transaction.
"""

import json

from .duty import available as team_available
from .signals import evidence as read_evidence
from .store import one, rows

SCHEMA = '''
CREATE TABLE IF NOT EXISTS dispatch_tickets(
    window TEXT PRIMARY KEY, service TEXT, contract TEXT,
    destination TEXT, status TEXT, reason TEXT, basis TEXT
);
CREATE TABLE IF NOT EXISTS dispatch_records(
    window TEXT, replica TEXT, team TEXT, stage TEXT, event_id TEXT,
    PRIMARY KEY(window, replica)
);
'''

DRILL = 'drill'
PRODUCTION = 'production'
CLOSED = 'closed'

FIXED = 'fixed'
SEQUENCE = 'drill'


def _solutions(members, readings):
    """All bad-replica subsets simultaneously satisfying every probe count."""
    ordered = sorted(members)
    found = []
    for bits in range(1 << len(ordered)):
        candidate = frozenset(ordered[i] for i in range(len(ordered))
                              if bits & (1 << i))
        if all(sum(1 for member in reading['members'] if member in candidate)
               == reading['failed'] for reading in readings):
            found.append(candidate)
    return found


def _team_view(db, service):
    """Live seat table: teams with current maintenance-backed eligibility."""
    return [{'team': team['team'], 'seats': team['seats'],
             'members': set(team['members'])}
            for team in team_available(db, service)]


def _can_win(solutions, teams, confirmed, remaining):
    """True if every legal next confirmation keeps the order completable.

    ``remaining`` maps team name to seats not yet consumed by this ticket.
    A confirmation is legal while it occurs in at least one solution still
    consistent with every confirmation received so far.
    """
    order = [team['team'] for team in teams]
    eligible = {team['team']: team['members'] for team in teams}
    memo = {}

    def winnable(conf, rem_tuple):
        key = (conf, rem_tuple)
        if key in memo:
            return memo[key]
        consistent = [solution for solution in solutions if conf <= solution]
        if not consistent:
            memo[key] = False
            return False
        legal = set()
        for solution in consistent:
            legal |= solution
        legal -= conf
        if not legal:
            memo[key] = True
            return True
        remaining_now = dict(zip(order, rem_tuple))
        for replica in sorted(legal):
            movable = False
            for team in order:
                if remaining_now[team] <= 0 or replica not in eligible[team]:
                    continue
                trial = dict(remaining_now)
                trial[team] -= 1
                if winnable(conf | {replica},
                            tuple(trial[name] for name in order)):
                    movable = True
                    break
            if not movable:
                memo[key] = False
                return False
        memo[key] = True
        return True

    return winnable(frozenset(confirmed),
                    tuple(remaining[name] for name in order))


def _fixed_match(possible, teams):
    """Capacity-aware bipartite matching of reserved replicas to seats."""
    slots = [(team['team'], index, team['members'])
             for team in teams for index in range(team['seats'])]
    occupied = {}

    def augment(replica, seen):
        for team, index, members in slots:
            slot = (team, index)
            if slot in seen or replica not in members:
                continue
            seen.add(slot)
            if slot not in occupied or augment(occupied[slot], seen):
                occupied[slot] = replica
                return True
        return False

    for replica in possible:
        if not augment(replica, set()):
            return None
    return {replica: team for (team, _index), replica in occupied.items()}


def _records(db, window):
    return rows(db, '''SELECT replica, team, stage, event_id
        FROM dispatch_records WHERE window=? ORDER BY replica''', (window,))


def _payload(db, row, decision):
    return {
        'decision': decision,
        'window': row['window'],
        'service': row['service'],
        'contract': row['contract'],
        'destination': row['destination'],
        'status': row['status'],
        'reason': row['reason'],
        'basis': json.loads(row['basis']) if row['basis'] else None,
        'records': _records(db, row['window']),
    }


def _window_service(db, window):
    row = one(db, 'SELECT service FROM probe_windows WHERE id=?', (window,))
    return row['service'] if row else None


def _basis(view, solutions, teams, reason):
    return json.dumps({
        'reason': reason,
        'readings': view['readings'],
        'roster': sorted(view['roster']),
        'solutions': [sorted(solution) for solution in solutions],
        'teams': [{'team': team['team'], 'seats': team['seats'],
                   'members': sorted(team['members'])} for team in teams],
    }, sort_keys=True)


def _open_ticket(db, request):
    window, contract = request['window'], request['contract']
    if contract not in (FIXED, SEQUENCE):
        return {'decision': 'ticket_denied', 'window': window}
    existing = one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                   (window,))
    if existing:
        return _payload(db, existing, 'ticket_returned')

    view = read_evidence(db, window)
    service = view.get('service') or _window_service(db, window)

    def write_production(reason, solutions=(), teams=()):
        basis = _basis(view, solutions, teams, reason) \
            if view['decision'] == 'readings_current' else \
            json.dumps({'reason': reason, 'readings': [], 'roster': [],
                        'solutions': [], 'teams': []}, sort_keys=True)
        db.execute('INSERT INTO dispatch_tickets VALUES(?,?,?,?,?,?,?)',
                   (window, service, contract, PRODUCTION, 'open', reason, basis))
        return _payload(db, one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                                (window,)), 'ticket_production')

    if view['decision'] != 'readings_current':
        return write_production(view['decision'])
    if not view['readings']:
        return write_production('no_readings')

    solutions = _solutions(view['roster'], view['readings'])
    teams = _team_view(db, view['service'])
    if not solutions:
        return write_production('unsat', solutions, teams)
    if solutions == [frozenset()]:
        basis = _basis(view, solutions, teams, 'all_healthy')
        db.execute('INSERT INTO dispatch_tickets VALUES(?,?,?,?,?,?,?)',
                   (window, service, contract, CLOSED, 'closed', 'all_healthy',
                    basis))
        return _payload(db, one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                                (window,)), 'ticket_closed')

    possible = sorted(set().union(*solutions))
    if contract == FIXED:
        matching = _fixed_match(possible, teams)
        if matching is None:
            return write_production('fixed_over_capacity', solutions, teams)
        basis = _basis(view, solutions, teams, 'fixed_reserved')
        db.execute('INSERT INTO dispatch_tickets VALUES(?,?,?,?,?,?,?)',
                   (window, service, contract, DRILL, 'reserved',
                    'fixed_reserved', basis))
        for replica in possible:
            db.execute('INSERT INTO dispatch_records VALUES(?,?,?,?,?)',
                       (window, replica, matching[replica], 'reserved',
                        request['event_id']))
        return _payload(db, one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                                (window,)), 'ticket_drilled')

    remaining = {team['team']: team['seats'] for team in teams}
    if not _can_win(solutions, teams, frozenset(), remaining):
        return write_production('drill_no_safe_sequence', solutions, teams)
    basis = _basis(view, solutions, teams, 'drill_strategy')
    db.execute('INSERT INTO dispatch_tickets VALUES(?,?,?,?,?,?,?)',
               (window, service, contract, DRILL, 'active',
                'drill_strategy', basis))
    return _payload(db, one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                            (window,)), 'ticket_drilled')


def _transfer(db, ticket, reason):
    db.execute('''UPDATE dispatch_tickets
        SET destination=?, status=?, reason=? WHERE window=?''',
               (PRODUCTION, 'transferred', reason, ticket['window']))


def _confirm(db, request):
    window, replica = request['window'], request['replica']
    ticket = one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                 (window,))
    if not ticket:
        return {'decision': 'ticket_unknown', 'window': window}
    if ticket['contract'] != SEQUENCE:
        return _payload(db, ticket, 'ticket_not_drill')
    if ticket['status'] == 'transferred':
        return _payload(db, ticket, 'confirmation_with_production')

    records = _records(db, window)
    confirmed = frozenset(record['replica'] for record in records)
    if replica in confirmed:
        return _payload(db, ticket, 'confirmation_duplicate')

    view = read_evidence(db, window)
    if view['decision'] != 'readings_current':
        _transfer(db, ticket, view['decision'])
        return _payload(db, one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                                (window,)), 'ticket_transferred')
    if replica not in view['roster']:
        return _payload(db, ticket, 'confirmation_rejected')

    solutions = _solutions(view['roster'], view['readings'])
    consistent = [solution for solution in solutions if confirmed <= solution]
    legal = set()
    for solution in consistent:
        legal |= solution
    legal -= confirmed
    if replica not in legal:
        if ticket['status'] == 'completed':
            return _payload(db, ticket, 'confirmation_completed')
        return _payload(db, ticket, 'confirmation_rejected')

    teams = _team_view(db, view['service'])
    consumed = {team['team']: 0 for team in teams}
    for record in records:
        if record['team'] in consumed:
            consumed[record['team']] += 1
    remaining = {team['team']: team['seats'] - consumed[team['team']]
                 for team in teams}

    chosen = None
    for team in teams:
        name = team['team']
        if remaining[name] <= 0 or replica not in team['members']:
            continue
        trial = dict(remaining)
        trial[name] -= 1
        if _can_win(solutions, teams, confirmed | {replica}, trial):
            chosen = name
            break
    if chosen is None:
        _transfer(db, ticket, 'continuation_unfulfillable')
        return _payload(db, one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                                (window,)), 'ticket_transferred')

    db.execute('INSERT INTO dispatch_records VALUES(?,?,?,?,?)',
               (window, replica, chosen, 'dispatched', request['event_id']))
    next_confirmed = confirmed | {replica}
    next_consistent = [solution for solution in solutions
                       if next_confirmed <= solution]
    next_legal = set()
    for solution in next_consistent:
        next_legal |= solution
    next_legal -= next_confirmed
    status = 'completed' if not next_legal else 'active'
    db.execute('UPDATE dispatch_tickets SET status=? WHERE window=?',
               (status, window))
    return _payload(db, one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                            (window,)), 'replica_dispatched')


def handle(db, request):
    op = request['op']
    if op == 'ticket-open':
        return _open_ticket(db, request)
    if op == 'ticket-confirm':
        return _confirm(db, request)
    if op == 'ticket-read':
        ticket = one(db, 'SELECT * FROM dispatch_tickets WHERE window=?',
                     (request['window'],))
        if not ticket:
            return {'decision': 'ticket_unknown', 'window': request['window']}
        return _payload(db, ticket, 'ticket_view')
    return {'decision': 'unknown_operation'}
