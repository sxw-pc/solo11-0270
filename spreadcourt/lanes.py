"""Program local accelerator-rack channels for commissioning runs."""
from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS rack_channels(id TEXT PRIMARY KEY, frequency_limit INTEGER);
CREATE TABLE IF NOT EXISTS rack_runs(id TEXT PRIMARY KEY, revision INTEGER);
CREATE TABLE IF NOT EXISTS rack_emitters(run TEXT, test TEXT, channel TEXT, band INTEGER, PRIMARY KEY (run,test), UNIQUE (run,channel));
"""


def handle(db, cmd):
    op = cmd['op']
    if op == 'channel':
        limit = cmd['frequency_limit']
        if type(limit) is not int or limit <= 0 or one(db, 'SELECT id FROM rack_channels WHERE id=?', (cmd['id'],)):
            return {'decision': 'channel_denied'}
        db.execute('INSERT INTO rack_channels VALUES(?,?)', (cmd['id'], limit))
        return {'decision': 'channel_recorded'}
    if op != 'program':
        return {'decision': 'unknown_operation'}
    old = one(db, 'SELECT revision FROM rack_runs WHERE id=?', (cmd['id'],))
    revision = old['revision'] if old else 0
    if revision != cmd['if_revision']:
        return {'decision': 'stale_program', 'revision': revision}
    tests = set()
    channels = set()
    for setting in cmd['settings']:
        channel = one(db, 'SELECT frequency_limit FROM rack_channels WHERE id=?', (setting['channel'],))
        band = setting['band']
        if (not channel or type(band) is not int or not 0 < band <= channel['frequency_limit']
                or setting['test'] in tests or setting['channel'] in channels):
            return {'decision': 'program_denied'}
        tests.add(setting['test'])
        channels.add(setting['channel'])
    db.execute('INSERT INTO rack_runs VALUES (?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision', (cmd['id'], revision + 1))
    db.execute('DELETE FROM rack_emitters WHERE run=?', (cmd['id'],))
    db.executemany('INSERT INTO rack_emitters VALUES (?,?,?,?)', [(cmd['id'], s['test'], s['channel'], s['band']) for s in cmd['settings']])
    return {'decision': 'programmed', 'revision': revision + 1}
