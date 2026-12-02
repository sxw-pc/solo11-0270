"""Freeze source readers and hand distinct progress lines to one target head.

A handoff ticket records the source *sharing* relationship, not a fixed ownership split:
handles that read through one source cursor travel together in one group, while independent
cursors stay in separate groups even when their tape bytes and positions happen to match.

At accept time the job decides how those groups become progress lines: ``formal`` keeps a
group on one line, so the successors continue the same on-site progress line; ``drill``
gives every handle its own line so two successors can rehearse and rewind separately.
Either way one accept allocates exactly one physical reader head and every line is served
from it by parking the head at that line's own logical offset before each play or seek.
"""
from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS reader_handoffs(id TEXT PRIMARY KEY, job TEXT, target TEXT, boundary TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS reader_lineages(id TEXT PRIMARY KEY, handoff TEXT, handle TEXT, source TEXT, tape TEXT, position INTEGER);
CREATE TABLE IF NOT EXISTS handoff_accepts(id TEXT PRIMARY KEY, job TEXT, boundary TEXT, reader TEXT, status TEXT);
"""

JOBS = ('formal', 'drill')


def line_id_for(handoff, owner):
    return f'{handoff}:{owner}'


def _ticket_groups(db, handles):
    """Group handles by physical source cursor; independent cursors stay apart."""
    groups = {}
    for key in handles:
        bound = one(db, 'SELECT * FROM reader_handles WHERE id=?', (key,))
        cursor = one(db, 'SELECT * FROM reader_cursors WHERE id=?', (bound['cursor'],)) if bound else None
        if not cursor:
            return None
        groups.setdefault(bound['cursor'], {'cursor': bound['cursor'],
                                            'tape': cursor['tape'],
                                            'position': cursor['position'],
                                            'handles': []})['handles'].append(key)
    return list(groups.values())


def open_handoff(db, command):
    key = command['id']
    if one(db, 'SELECT id FROM reader_handoffs WHERE id=?', (key,)):
        return {'decision': 'handoff_denied'}
    job = command.get('job', 'formal')
    if job not in JOBS:
        return {'decision': 'handoff_denied'}
    boundary = one(db, 'SELECT * FROM frame_receipts WHERE id=?', (command['boundary'],))
    if not boundary or boundary['frame'] != command.get('boundary_frame', boundary['frame']):
        return {'decision': 'handoff_denied'}
    if any(one(db, 'SELECT handle FROM reader_freezes WHERE handle=?', (x,)) for x in command['handles']):
        return {'decision': 'handoff_denied'}
    groups = _ticket_groups(db, command['handles'])
    if not groups:
        return {'decision': 'handoff_denied'}
    ticket = {'id': key, 'job': job, 'target': command.get('target'),
              'boundary': command['boundary'], 'boundary_frame': boundary['frame'],
              'groups': groups}
    db.execute('INSERT INTO reader_handoffs VALUES (?,?,?,?,?)',
               (key, job, command.get('target'), command['boundary'], 'frozen'))
    for group in groups:
        for handle in group['handles']:
            source = one(db, 'SELECT cursor FROM reader_handles WHERE id=?', (handle,))['cursor']
            db.execute('INSERT INTO reader_lineages VALUES (?,?,?,?,?,?)',
                       (f'{key}/{handle}', key, handle, source, group['tape'], group['position']))
            db.execute('INSERT INTO reader_freezes VALUES (?,?,?)', (handle, key, source))
    return {'decision': 'handoff_opened', 'boundary': boundary['frame'],
            'groups': len(groups), 'ticket': ticket}


def _plan_lines(ticket, job):
    """Turn source groups into logical progress lines owned by the target."""
    lines = []
    seen = set()
    for group in ticket['groups']:
        handles = group['handles']
        if job == 'drill':
            parts = [(handle, [handle]) for handle in handles]
        else:
            parts = [(group['cursor'], handles)]
        for owner, owned in parts:
            if owner in seen or not owned:
                return None
            seen.add(owner)
            lines.append({'owner': owner, 'handles': owned,
                          'tape': group['tape'], 'position': group['position']})
    return lines


def accept_handoff(db, command):
    ticket = command.get('ticket')
    job = command.get('job')
    if not isinstance(ticket, dict) or job not in JOBS or not ticket.get('groups'):
        return {'decision': 'handoff_denied'}
    if one(db, 'SELECT id FROM handoff_accepts WHERE id=?', (ticket.get('id'),)):
        return {'decision': 'handoff_denied'}
    lines = _plan_lines(ticket, job)
    if not lines:
        return {'decision': 'handoff_denied'}
    reader = command.get('reader')
    if not reader or one(db, 'SELECT id FROM reader_cursors WHERE id=?', (reader,)):
        return {'decision': 'handoff_denied'}
    handles = [handle for line in lines for handle in line['handles']]
    if len(set(handles)) != len(handles):
        return {'decision': 'handoff_denied'}
    for line in lines:
        if type(line['position']) is not int or line['position'] < 0:
            return {'decision': 'handoff_denied'}
        if not one(db, 'SELECT id FROM frame_tapes WHERE id=?', (line['tape'],)):
            return {'decision': 'handoff_denied'}
    for handle in handles:
        if one(db, 'SELECT id FROM reader_handles WHERE id=?', (handle,)):
            return {'decision': 'handoff_denied'}
    # Every precondition passed: allocate the one new physical reader and bind each line.
    first = lines[0]
    db.execute('INSERT INTO reader_cursors VALUES (?,?,?)', (reader, first['tape'], first['position']))
    progress = []
    for line in lines:
        line_id = line_id_for(ticket['id'], line['owner'])
        db.execute('INSERT INTO reader_progress VALUES (?,?,?,?)',
                   (line_id, reader, line['tape'], line['position']))
        progress.append(line_id)
        for handle in line['handles']:
            db.execute('INSERT INTO reader_handles VALUES (?,?,?)', (handle, reader, line_id))
    db.execute('INSERT INTO handoff_accepts VALUES (?,?,?,?,?)',
               (ticket['id'], job, ticket.get('boundary'), reader, 'accepted'))
    return {'decision': 'handoff_accepted', 'job': job, 'reader': reader,
            'handles': handles, 'progress': progress}


def handle(db, command):
    if command['op'] == 'handoff-open':
        return open_handoff(db, command)
    if command['op'] == 'handoff-accept':
        return accept_handoff(db, command)
    return {'decision': 'unknown_operation'}
