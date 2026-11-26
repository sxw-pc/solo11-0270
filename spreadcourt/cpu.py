"""Execute one real unit of ready rack work per logical tick."""
from .latches import release_owned
from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS rack_cpu_tick(tick INTEGER PRIMARY KEY, job TEXT, remaining INTEGER);
"""


def handle(db, cmd):
    if cmd['op'] != 'tick':
        return {'decision': 'unknown_operation'}
    tick = cmd['tick']
    latest = one(db, 'SELECT MAX(tick) t FROM rack_cpu_tick')['t']
    if tick != (0 if latest is None else latest + 1):
        return {'decision': 'tick_denied'}
    job = one(db, 'SELECT * FROM rack_jobs WHERE remaining>0 AND waiting IS NULL ORDER BY priority DESC, id LIMIT 1')
    if not job:
        db.execute('INSERT INTO rack_cpu_tick VALUES (?,NULL,0)', (tick,))
        return {'decision': 'idle'}
    remaining = job['remaining'] - 1
    db.execute('UPDATE rack_jobs SET remaining=? WHERE id=?', (remaining, job['id']))
    if not remaining:
        release_owned(db, job['id'])
    db.execute('INSERT INTO rack_cpu_tick VALUES (?,?,?)', (tick, job['id'], remaining))
    return {'decision': 'ran', 'job': job['id'], 'remaining': remaining}
