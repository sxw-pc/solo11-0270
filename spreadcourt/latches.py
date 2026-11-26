"""Manage local work items and their synthetic rack latches."""
from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS rack_jobs(id TEXT PRIMARY KEY, priority INTEGER, remaining INTEGER, waiting TEXT);
CREATE TABLE IF NOT EXISTS job_latches(id TEXT PRIMARY KEY, owner TEXT);
"""


def release_owned(db, owner):
    for (latch,) in db.execute('SELECT id FROM job_latches WHERE owner=? ORDER BY id', (owner,)).fetchall():
        winner = one(db, 'SELECT id FROM rack_jobs WHERE waiting=? AND remaining>0 ORDER BY priority DESC, id LIMIT 1', (latch,))
        db.execute('UPDATE job_latches SET owner=? WHERE id=?', (winner['id'] if winner else None, latch))
        if winner:
            db.execute('UPDATE rack_jobs SET waiting=NULL WHERE id=?', (winner['id'],))


def handle(db, cmd):
    key = cmd['id']
    if cmd['op'] == 'job':
        if cmd['remaining'] < 1 or one(db, 'SELECT id FROM rack_jobs WHERE id=?', (key,)):
            return {'decision': 'job_denied'}
        db.execute('INSERT INTO rack_jobs VALUES (?,?,?,NULL)', (key, cmd['priority'], cmd['remaining']))
        return {'decision': 'job_created'}
    if cmd['op'] != 'lock':
        return {'decision': 'unknown_operation'}
    job = one(db, 'SELECT remaining, waiting FROM rack_jobs WHERE id=?', (key,))
    latch = cmd['latch']
    current = one(db, 'SELECT owner FROM job_latches WHERE id=?', (latch,))
    if not job or not job['remaining'] or job['waiting'] or (current and current['owner'] == key):
        return {'decision': 'lock_denied'}
    if current and current['owner']:
        db.execute('UPDATE rack_jobs SET waiting=? WHERE id=?', (latch, key))
        return {'decision': 'latch_waiting', 'owner': current['owner']}
    db.execute('INSERT INTO job_latches VALUES (?,?) ON CONFLICT(id) DO UPDATE SET owner=excluded.owner', (latch, key))
    return {'decision': 'latch_granted', 'owner': key}
