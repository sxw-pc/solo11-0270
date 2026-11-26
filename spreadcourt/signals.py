"""Local aggregate probe readings bound to a ready replica roster."""

import json

from .store import one, rows

SCHEMA = '''
CREATE TABLE IF NOT EXISTS probe_windows(id TEXT PRIMARY KEY, service TEXT, roster TEXT);
CREATE TABLE IF NOT EXISTS probe_readings(
    window TEXT, probe TEXT, members TEXT, failed INTEGER, PRIMARY KEY(window, probe)
);
'''


def ready_roster(db, service):
    return {
        replica['id']: [replica['uid'], replica['generation'], replica['node_uid']]
        for replica in rows(db, '''
            SELECT r.id, r.uid, r.generation, r.node_uid FROM replicas r
            JOIN domains d ON r.node=d.node AND r.node_uid=d.uid
            WHERE r.service=? AND r.ready=1 AND r.status='active' AND d.status='active'
            ORDER BY r.id
        ''', (service,))
    }


def evidence(db, window_id):
    window = one(db, 'SELECT * FROM probe_windows WHERE id=?', (window_id,))
    if not window:
        return {'decision': 'window_unknown'}
    roster = json.loads(window['roster'])
    current = ready_roster(db, window['service'])
    if any(current.get(replica) != identity for replica, identity in roster.items()):
        return {'decision': 'window_stale'}
    readings = rows(db,
        'SELECT probe, members, failed FROM probe_readings WHERE window=? ORDER BY probe',
        (window_id,))
    return {'decision': 'readings_current', 'service': window['service'], 'roster': roster,
            'readings': [dict(reading, members=json.loads(reading['members'])) for reading in readings]}


def handle(db, request):
    op = request['op']
    if op == 'window-open':
        members = request['members']
        roster = ready_roster(db, request['service'])
        if (not members or len(set(members)) != len(members)
                or any(member not in roster for member in members)
                or one(db, 'SELECT id FROM probe_windows WHERE id=?', (request['id'],))):
            return {'decision': 'window_denied'}
        bound = {member: roster[member] for member in members}
        db.execute('INSERT INTO probe_windows VALUES (?,?,?)',
                   (request['id'], request['service'], json.dumps(bound, sort_keys=True)))
        return {'decision': 'window_opened'}
    if op == 'window-read':
        return evidence(db, request['window'])
    if op == 'probe-report':
        view = evidence(db, request['window'])
        if view['decision'] != 'readings_current':
            return view
        members, failed = request['members'], request['failed']
        if (not members or len(set(members)) != len(members)
                or any(member not in view['roster'] for member in members)
                or type(failed) is not int or not 0 <= failed <= len(members)
                or any(reading['probe'] == request['probe'] for reading in view['readings'])):
            return {'decision': 'reading_denied'}
        db.execute('INSERT INTO probe_readings VALUES (?,?,?,?)',
                   (request['window'], request['probe'], json.dumps(sorted(members)), failed))
        return {'decision': 'reading_accepted'}
    return {'decision': 'unknown_operation'}
