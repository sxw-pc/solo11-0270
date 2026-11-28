"""Staged non-interrupting callsign handoff work orders for the radio desk.

A work order plans the whole sign swap up front: which crew picks up which
new paper sign, which old signs are handed back, and when the overtime crew
may go live.  The plan only opens when every intermediate physical stage
keeps lossless receipt for every crew still on duty.  Credentials then
arrive one at a time -- picking up a new sign and clearing an old sign are
separate vouchers, executed strictly in plan order.  There is only one swap
machine, so a second work order cannot open while another is running.
"""
import json

from .store import one, rows

SCHEMA = """
CREATE TABLE IF NOT EXISTS radio_signs(id TEXT PRIMARY KEY, board TEXT, crew TEXT, station TEXT, code TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS radio_sites(board TEXT, site TEXT, PRIMARY KEY(board, site));
CREATE TABLE IF NOT EXISTS radio_workorders(id TEXT PRIMARY KEY, board TEXT, kind TEXT, plan TEXT, stage INTEGER, status TEXT);
"""

KINDS = ('fixed', 'roving')


def _expand(code):
    """The complete code plus every copy with one digit lost to a ``?``."""
    yield code
    for i in range(len(code)):
        yield code[:i] + '?' + code[i + 1:]


def _matches(heard, code):
    return all(h == '?' or h == c for h, c in zip(heard, code))


def _lossless(signs, kind):
    """True while every crew holding a usable sign uniquely receives its calls.

    Any complete or one-digit-missed message a crew can send must resolve to
    that crew alone.  Old and new signs of one crew count as that single
    crew, never as two.  A fixed duty room settles calls inside each
    registered station; the roving shared line settles against the whole
    board because no station marker travels with the message.
    """
    if kind == 'fixed':
        scopes = [[sign for sign in signs if sign['station'] == station]
                  for station in sorted({sign['station'] for sign in signs})]
    else:
        scopes = [signs]
    for scope in scopes:
        for sign in scope:
            for heard in _expand(sign['code']):
                crews = {other['crew'] for other in scope if _matches(heard, other['code'])}
                if crews != {sign['crew']}:
                    return False
    return True


def _active_signs(db, board):
    return rows(db, "SELECT * FROM radio_signs WHERE board=? AND status='active'", (board,))


def _valid_stage(stage, sites):
    if not isinstance(stage, dict) or stage.get('action') not in ('issue', 'retire'):
        return False
    code = stage.get('code')
    if not stage.get('crew') or not isinstance(code, str) or len(code) != 3 or set(code) - set('012'):
        return False
    if stage['action'] == 'issue':
        station = stage.get('station')
        if not station or (sites is not None and station not in sites):
            return False
    return True


def _apply(signs, stage):
    """Fold one planned stage into the sign list; None if it cannot physically happen."""
    if stage['action'] == 'issue':
        return signs + [{'crew': stage['crew'], 'station': stage['station'], 'code': stage['code']}]
    kept = [sign for sign in signs if not (sign['crew'] == stage['crew'] and sign['code'] == stage['code'])]
    return kept if len(kept) < len(signs) else None


def _open(db, x):
    if one(db, "SELECT id FROM radio_workorders WHERE status='open'"):
        return {'decision': 'machine_busy'}
    if one(db, 'SELECT id FROM radio_workorders WHERE id=?', (x['id'],)):
        return {'decision': 'workorder_duplicate'}
    board = one(db, 'SELECT * FROM radio_boards WHERE id=?', (x['board'],))
    if not board:
        return {'decision': 'board_unknown'}
    kind = x.get('kind')
    plan = x.get('plan')
    if kind not in KINDS or not isinstance(plan, list) or not plan:
        return {'decision': 'handoff_invalid'}
    sites = None
    if kind == 'fixed':
        sites = x.get('sites')
        if not isinstance(sites, list) or not sites or not all(sites) or len(set(sites)) != len(sites):
            return {'decision': 'handoff_invalid'}
        sites = sorted(set(sites))
    elif rows(db, 'SELECT site FROM radio_sites WHERE board=?', (x['board'],)):
        return {'decision': 'handoff_invalid'}
    signs = _active_signs(db, x['board'])
    if not _lossless(signs, kind):
        return {'decision': 'handoff_unsafe', 'stage': 'initial'}
    for i, stage in enumerate(plan):
        if not _valid_stage(stage, sites):
            return {'decision': 'handoff_invalid', 'stage': i}
        signs = _apply(signs, stage)
        if signs is None:
            return {'decision': 'handoff_invalid', 'stage': i}
        if not _lossless(signs, kind):
            return {'decision': 'handoff_unsafe', 'stage': i}
    db.execute('INSERT INTO radio_workorders VALUES (?,?,?,?,?,?)',
               (x['id'], x['board'], kind, json.dumps(plan, sort_keys=True), 0, 'open'))
    for site in sites or ():
        db.execute('INSERT OR IGNORE INTO radio_sites VALUES (?,?)', (x['board'], site))
    return {'decision': 'handoff_opened', 'stages': len(plan)}


def _advance(db, wo, action, x):
    plan = json.loads(wo['plan'])
    stage = wo['stage'] + 1
    status = 'closed' if stage >= len(plan) else 'open'
    db.execute('UPDATE radio_workorders SET stage=?, status=? WHERE id=?', (stage, status, wo['id']))
    signs = rows(db, "SELECT crew, station, code FROM radio_signs WHERE board=? AND status='active' "
                     'ORDER BY crew, station, code', (wo['board'],))
    db.execute('UPDATE radio_boards SET generation=generation+1, signs=? WHERE id=?',
               (json.dumps(signs, sort_keys=True), wo['board']))
    generation = one(db, 'SELECT generation FROM radio_boards WHERE id=?', (wo['board'],))['generation']
    return {'decision': 'sign_issued' if action == 'issue' else 'sign_retired',
            'crew': x['crew'], 'code': x['code'], 'stage': stage,
            'generation': generation, 'workorder': status}


def _credential(db, x, action):
    wo = one(db, 'SELECT * FROM radio_workorders WHERE id=?', (x.get('wo'),))
    if not wo or wo['status'] != 'open':
        return {'decision': 'handoff_closed'}
    stage = json.loads(wo['plan'])[wo['stage']]
    if (stage['action'] != action or stage['crew'] != x.get('crew') or stage['code'] != x.get('code')
            or (action == 'issue' and stage.get('station') != x.get('station'))):
        return {'decision': 'stage_unexpected', 'stage': wo['stage']}
    if action == 'retire' and not x.get('drained'):
        return {'decision': 'retire_denied', 'reason': 'in_flight_unread'}
    signs = _active_signs(db, wo['board'])
    if action == 'issue':
        candidate = signs + [{'crew': x['crew'], 'station': x['station'], 'code': x['code']}]
    else:
        held = [sign for sign in signs if sign['crew'] == x['crew'] and sign['code'] == x['code']]
        if not held:
            return {'decision': 'sign_unknown'}
        candidate = [sign for sign in signs if sign['id'] != held[0]['id']]
    if not _lossless(candidate, wo['kind']):
        return {'decision': 'handoff_unsafe', 'stage': wo['stage']}
    if action == 'issue':
        db.execute('INSERT INTO radio_signs VALUES (?,?,?,?,?,?)',
                   ('%s:%s' % (wo['id'], wo['stage']), wo['board'], x['crew'], x['station'], x['code'], 'active'))
    else:
        db.execute("UPDATE radio_signs SET status='retired' WHERE id=?", (held[0]['id'],))
    return _advance(db, wo, action, x)


def handle(db, x):
    if x['op'] == 'open':
        return _open(db, x)
    if x['op'] == 'issue':
        return _credential(db, x, 'issue')
    if x['op'] == 'retire':
        return _credential(db, x, 'retire')
    return {'decision': 'unknown_operation'}
