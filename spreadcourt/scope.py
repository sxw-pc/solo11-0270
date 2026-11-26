"""Measure distortion using the channels actually programmed for a run."""
from itertools import combinations

from .store import one, rows

SCHEMA = """
CREATE TABLE IF NOT EXISTS rack_couplings(left_channel TEXT, right_channel TEXT, frequency_sum INTEGER, PRIMARY KEY (left_channel,right_channel,frequency_sum));
CREATE TABLE IF NOT EXISTS rack_sweeps(id TEXT PRIMARY KEY, run TEXT, revision INTEGER, passed INTEGER, collisions INTEGER);
"""


def handle(db, cmd):
    if cmd['op'] == 'couple':
        a, b = sorted((cmd['left'], cmd['right']))
        if a == b or not all(one(db, 'SELECT id FROM rack_channels WHERE id=?', (c,)) for c in (a, b)):
            return {'decision': 'coupling_denied'}
        db.execute('INSERT OR IGNORE INTO rack_couplings VALUES (?,?,?)', (a, b, cmd['frequency_sum']))
        return {'decision': 'coupling_recorded'}
    if cmd['op'] != 'sweep':
        return {'decision': 'unknown_operation'}
    run = one(db, 'SELECT revision FROM rack_runs WHERE id=?', (cmd['run'],))
    if not run or run['revision'] != cmd['revision']:
        return {'decision': 'sweep_stale'}
    settings = rows(db, 'SELECT test,channel,band FROM rack_emitters WHERE run=? ORDER BY channel', (cmd['run'],))
    collisions = []
    for left, right in combinations(settings, 2):
        frequency = left['band'] + right['band']
        if one(db, 'SELECT * FROM rack_couplings WHERE left_channel=? AND right_channel=? AND frequency_sum=?',
               (left['channel'], right['channel'], frequency)):
            collisions.append([left['test'], right['test']])
    db.execute('INSERT INTO rack_sweeps VALUES(?,?,?,?,?)', (cmd['id'], cmd['run'], cmd['revision'], not collisions, len(collisions)))
    return {'decision': 'scope_failed' if collisions else 'scope_passed', 'collisions': collisions, 'revision': run['revision']}
