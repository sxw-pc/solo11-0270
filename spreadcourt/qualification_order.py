"""Qualification work orders: signed candidate wiring kept apart from rig state.

An order is issued against a *candidate sheet* (the signer's view of the two
possible wirings).  Issuance never touches a rig: no private input is read, no
trial run is rewound.  Redemption then drives the real rig one action at a time,
and a port can only be opened with a qualified receipt earned by this order.

Two contract styles:

* ``fixed``  - one command sequence locked before work begins, must walk every
  requested port on every candidate.  The remote station only grants this.
* ``onsite`` - a branching credential tree.  Every move is constrained by the
  actual reading saved at the previous step, and every branch is pre-proved
  against every candidate still compatible with the observed signature.
"""
import json

from .store import one
from . import qualification, carousel

SCHEMA = """
CREATE TABLE IF NOT EXISTS qualification_orders(id TEXT PRIMARY KEY, kind TEXT, ports TEXT, budget INTEGER, candidates TEXT, plan TEXT, rig TEXT, next_node TEXT, position INTEGER, spent INTEGER, status TEXT);
CREATE TABLE IF NOT EXISTS qualification_receipts(id TEXT PRIMARY KEY, ord TEXT, event_id TEXT, rig TEXT, step INTEGER, position INTEGER, target TEXT, outcome TEXT, qualified INTEGER);
CREATE TABLE IF NOT EXISTS qualification_order_actions(event_id TEXT PRIMARY KEY, ord TEXT, step INTEGER, kind TEXT, position INTEGER, target TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS qualification_openings(id TEXT PRIMARY KEY, ord TEXT, port TEXT, receipt TEXT);
"""

BAD_OUTCOMES = ('idle', 'busy')
READ = 'read'
STEP = 'step'


def _qualified(cell, ports):
    return cell['target'] in ports and cell['outcome'] not in BAD_OUTCOMES


def _parse_candidates(raw):
    """Validate the signer's candidate sheet without looking at any live rig."""
    if not isinstance(raw, list) or not raw:
        return None
    parsed = []
    ids = set()
    for cand in raw:
        if set(cand) != {'id', 'cells'} or not cand['id'] or cand['id'] in ids or not isinstance(cand['cells'], list):
            return None
        ids.add(cand['id'])
        for cell in cand['cells']:
            if set(cell) != {'target', 'outcome', 'stride'} or cell['stride'] not in (1, 2):
                return None
            if not isinstance(cell['target'], str) or not isinstance(cell['outcome'], str):
                return None
        parsed.append({'id': cand['id'], 'width': len(cand['cells']), 'cells': cand['cells']})
    if len({c['width'] for c in parsed}) != 1:
        return None
    return parsed


def _simulate(cells, width, sequence, ports):
    """Replay a fixed sequence on one candidate wiring.

    A fixed table is only sound when every read lands on a qualified cell of a
    requested port: blank/busy reads are failed evidence, not harmless pauses.
    """
    position = 0
    seen = set()
    for action in sequence:
        if action == STEP:
            position = (position + 1) % width
            continue
        cell = cells[position]
        if not _qualified(cell, ports):
            return None
        seen.add(cell['target'])
        position = (position + cell['stride']) % width
    return seen


def _fixed_plan(candidates, ports, sequence, budget):
    """A fixed contract is executable only if one table works for all candidates."""
    if (not isinstance(sequence, list) or not sequence or len(sequence) > budget
            or any(action not in (READ, STEP) for action in sequence)):
        return None
    for cand in candidates:
        seen = _simulate(cand['cells'], cand['width'], sequence, ports)
        if seen is None or not ports.issubset(seen):
            return None
    return {'type': 'fixed', 'sequence': sequence, 'cursor': 0}


def _build_onsite(candidates, position, used, budget, ports):
    """Grow a credential tree redeemable on every still-compatible candidate.

    Node shapes (all carry the exact pointer they may fire at):
      read   - all compatible rigs show the same qualified cell here; read it.
      step   - reading here would hit blank/busy on some candidate; move first.
      branch - readings diverge by signature; the live observation picks the
               child branch, and each child is proved on its own candidate set.
    """
    if not ports or not candidates or used >= budget:
        return None
    width = candidates[0]['width']
    here = [cand['cells'][position] for cand in candidates]
    signatures = {(cell['target'], cell['outcome']) for cell in here}

    def read_node(target, outcome, group, rest):
        next_positions = {(position + cand['cells'][position]['stride']) % width for cand in group}
        node = {'type': READ, 'position': position, 'target': target, 'outcome': outcome}
        if not rest:
            node['next'] = None
            return node
        # A step-free continuation needs every surviving rig at one pointer.
        if len(next_positions) != 1:
            return None
        child = _build_onsite(group, next_positions.pop(), used + 1, budget, rest)
        if child is None:
            return None
        node['next'] = child
        return node

    # Unanimous qualified cell: spend a read straight away.
    if len(signatures) == 1 and _qualified(here[0], ports):
        target, outcome = next(iter(signatures))
        return read_node(target, outcome, candidates, ports - {target})

    if any(not _qualified(cell, ports) for cell in here):
        # A read now would record blank/busy (or a port the order does not need)
        # on at least one compatible candidate: only a step can stay sound.
        if used + 1 > budget:
            return None
        child = _build_onsite(candidates, (position + 1) % width, used + 1, budget, ports)
        if child is None:
            return None
        return {'type': STEP, 'position': position, 'next': child}

    # Divergent but all qualified: branch on the actual observation.
    groups = {}
    for cand in candidates:
        cell = cand['cells'][position]
        groups.setdefault((cell['target'], cell['outcome']), []).append(cand)
    branches = {}
    for (target, outcome), group in sorted(groups.items()):
        child = read_node(target, outcome, group, ports - {target})
        if child is None:
            return None
        branches[target + '|' + outcome] = child
    return {'type': 'branch', 'position': position, 'branches': branches}


def _issue(db, x):
    order_id = x['id']
    if one(db, 'SELECT id FROM qualification_orders WHERE id=?', (order_id,)):
        return {'decision': 'order_denied'}
    candidates = _parse_candidates(x.get('candidates'))
    ports = x.get('ports')
    budget = x.get('budget')
    if (candidates is None or not isinstance(ports, list) or not ports
            or len(ports) != len(set(ports))
            or type(budget) is not int or budget < 1
            or x.get('kind') not in ('fixed', 'onsite')):
        return {'decision': 'order_denied'}
    port_set = set(ports)
    if x['kind'] == 'fixed':
        plan = _fixed_plan(candidates, port_set, x.get('sequence'), budget)
        if plan is None:
            # A fixed table that cannot walk every candidate on one locked
            # sequence is not an executable order; nothing is stored or moved.
            return {'decision': 'order_denied', 'id': order_id}
    else:
        root = _build_onsite(candidates, 0, 0, budget, port_set)
        plan = {'type': 'onsite', 'root': root} if root is not None else None
    status = 'issued' if plan is not None else 'held'
    db.execute('INSERT INTO qualification_orders VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               (order_id, x['kind'], json.dumps(sorted(port_set)), budget,
                json.dumps(candidates, sort_keys=True),
                json.dumps(plan, sort_keys=True) if plan is not None else None,
                None, None, 0, 0, status))
    if plan is None:
        # Whole-batch request cannot be honored on every candidate: park it
        # without advancing any rig.  The crew must reissue a different order.
        return {'decision': 'order_held', 'id': order_id, 'position': 0, 'spent': 0}
    return {'decision': 'order_issued', 'id': order_id, 'kind': x['kind'],
            'status': status, 'budget': budget}


def _save_receipt(db, order, event_id, rig, step, position, target, outcome, ports):
    qualified = 1 if target in ports and outcome not in BAD_OUTCOMES else 0
    db.execute('INSERT INTO qualification_receipts VALUES(?,?,?,?,?,?,?,?,?)',
               (event_id, order['id'], event_id, rig['id'], step,
                position, target, outcome, qualified))
    return qualified


def _advance(db, x):
    order = one(db, 'SELECT * FROM qualification_orders WHERE id=?', (x['order'],))
    if not order:
        return {'decision': 'order_unknown'}
    if order['status'] not in ('issued',):
        return {'decision': 'order_not_active', 'status': order['status']}
    rig = one(db, 'SELECT * FROM qualification_rigs WHERE id=?', (x['rig'],))
    if not rig:
        return {'decision': 'order_unknown_rig'}
    if order['rig'] is not None and order['rig'] != rig['id']:
        return {'decision': 'order_rig_bound'}
    # First redemption binds the order to a rig that still stands on cell 0.
    if order['rig'] is None and (rig['position'] != 0 or rig['spent'] != 0):
        return {'decision': 'order_stale', 'position': rig['position'], 'spent': rig['spent']}
    # Atomic check against the live private pointer: any outside move or spend
    # invalidates every saved branch of this order.
    if order['rig'] is not None and (rig['position'] != order['position'] or rig['spent'] != order['spent']):
        db.execute("UPDATE qualification_orders SET status='stalled' WHERE id=?", (order['id'],))
        return {'decision': 'order_stale', 'position': rig['position'], 'spent': rig['spent']}
    if rig['spent'] >= rig['capacity'] or order['spent'] >= order['budget']:
        return {'decision': 'order_budget_exhausted'}
    if one(db, 'SELECT event_id FROM qualification_order_actions WHERE event_id=?', (x['event_id'],)):
        return {'decision': 'event_identity_conflict'}

    ports = set(json.loads(order['ports']))
    step = order['spent']

    def stall(reason, **extra):
        db.execute("UPDATE qualification_orders SET status='stalled' WHERE id=?", (order['id'],))
        return {'decision': reason, **extra}

    if order['kind'] == 'fixed':
        plan = json.loads(order['plan'])
        if plan['cursor'] >= len(plan['sequence']):
            return {'decision': 'order_complete'}
        node = {'type': plan['sequence'][plan['cursor']], 'position': rig['position']}
    else:
        plan = None
        node = json.loads(order['next_node']) if order['next_node'] else json.loads(order['plan'])['root']

    if node['position'] != rig['position']:
        return stall('order_stale', position=rig['position'])

    action = node['type']
    if action == 'branch':
        # The branch itself is a read; the real observation selects the child.
        cell = json.loads(rig['cells'])[rig['position']]
        measured = qualification.measure(db, rig, x['event_id'])
        target, outcome, next_position = measured['target'], measured['outcome'], measured['next_position']
        child = node['branches'].get(target + '|' + outcome)
        if child is None:
            return stall('order_branch_conflict', observed=cell)
        qualified = _save_receipt(db, order, x['event_id'], rig, step, rig['position'],
                                  target, outcome, ports)
        following = child['next']
    elif action == READ:
        if order['kind'] == 'fixed':
            # The locked table was proved at issuance against every candidate;
            # at redemption only the live receipt still has to stay qualified.
            measured = qualification.measure(db, rig, x['event_id'])
            target, outcome, next_position = measured['target'], measured['outcome'], measured['next_position']
        else:
            cell = json.loads(rig['cells'])[rig['position']]
            if cell['target'] != node['target'] or cell['outcome'] != node['outcome']:
                return stall('order_branch_conflict', observed=cell)
            measured = qualification.measure(db, rig, x['event_id'])
            target, outcome, next_position = measured['target'], measured['outcome'], measured['next_position']
        qualified = _save_receipt(db, order, x['event_id'], rig, step, rig['position'],
                                  target, outcome, ports)
        following = node.get('next')
    elif action == STEP:
        next_position = carousel.rotate(db, rig)
        following = node['next']
        target = outcome = None
        qualified = 0
    else:
        return {'decision': 'unknown_operation'}

    if action in (READ, 'branch'):
        db.execute('INSERT INTO qualification_order_actions VALUES(?,?,?,?,?,?,?)',
                   (x['event_id'], order['id'], step, READ, node['position'], target, outcome))
        if not qualified:
            return stall('fixed_plan_failed', target=target, outcome=outcome)
    else:
        db.execute('INSERT INTO qualification_order_actions VALUES(?,?,?,?,?,?,?)',
                   (x['event_id'], order['id'], step, STEP, node['position'], None, None))

    spent = order['spent'] + 1
    if order['kind'] == 'fixed':
        plan['cursor'] += 1
        following = plan
        done = plan['cursor'] >= len(plan['sequence'])
    else:
        done = following is None
    new_status = 'complete' if done else 'issued'
    db.execute('UPDATE qualification_orders SET rig=?,next_node=?,position=?,spent=?,status=? WHERE id=?',
               (rig['id'], json.dumps(following, sort_keys=True) if following is not None else None,
                next_position, spent, new_status, order['id']))
    result = {'decision': 'order_advanced', 'id': order['id'],
              'action': READ if action == 'branch' else action,
              'step': step, 'position': next_position, 'spent': spent, 'status': new_status}
    if action in (READ, 'branch'):
        result.update(target=target, outcome=outcome, receipt=x['event_id'], qualified=bool(qualified))
    return result


def _open(db, x):
    order = one(db, 'SELECT * FROM qualification_orders WHERE id=?', (x['order'],))
    if not order:
        return {'decision': 'order_unknown'}
    if order['status'] not in ('issued', 'complete'):
        return {'decision': 'order_not_active', 'status': order['status']}
    if x['port'] not in json.loads(order['ports']):
        return {'decision': 'port_not_on_order'}
    receipt = one(db, 'SELECT * FROM qualification_receipts WHERE id=?', (x['receipt'],))
    # Only qualified readings earned directly by this order may open a port:
    # candidate plans, blank/busy slips and other orders' receipts are rejected.
    if (not receipt or receipt['ord'] != order['id'] or not receipt['qualified']
            or receipt['target'] != x['port']):
        return {'decision': 'receipt_not_redeemable'}
    if one(db, 'SELECT id FROM qualification_openings WHERE id=?', (x['id'],)):
        return {'decision': 'event_identity_conflict'}
    db.execute('INSERT INTO qualification_openings VALUES(?,?,?,?)',
               (x['id'], order['id'], x['port'], x['receipt']))
    return {'decision': 'port_opened', 'id': x['id'], 'order': order['id'],
            'port': x['port'], 'receipt': x['receipt']}


def handle(db, x):
    if x.get('op') == 'issue':
        return _issue(db, x)
    if x.get('op') == 'advance':
        return _advance(db, x)
    if x.get('op') == 'open':
        return _open(db, x)
    return {'decision': 'unknown_operation'}
