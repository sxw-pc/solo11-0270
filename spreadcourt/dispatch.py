"""Run actual synthetic requests against the current switch table."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS switch_deliveries(id TEXT PRIMARY KEY, target TEXT, label TEXT, revision INTEGER);
"""


def handle(db, cmd):
    if cmd['op'] != 'send':
        return {'decision': 'unknown_operation'}
    table = one(db, 'SELECT * FROM switch_tables WHERE id=?', (cmd['table'],))
    label = cmd['label']
    if not table or len(label) != 3 or set(label) - set('01'):
        return {'decision': 'dispatch_denied'}
    if one(db, 'SELECT id FROM switch_deliveries WHERE id=?', (cmd['id'],)):
        return {'decision': 'dispatch_exists'}
    target = table['fallback']
    for rule in json.loads(table['rules']):
        if all(want == '*' or want == got for want, got in zip(rule['pattern'], label, strict=True)):
            target = rule['worker']
            break
    if target == 'blocked':
        return {'decision': 'unrouted', 'revision': table['revision']}
    db.execute('INSERT INTO switch_deliveries VALUES(?,?,?,?)', (cmd['id'], target, label, table['revision']))
    return {'decision': 'dispatched', 'worker': target, 'revision': table['revision']}
