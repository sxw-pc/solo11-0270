"""Two-slot first-match dispatch tables for a local switch simulator."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS switch_tables(id TEXT PRIMARY KEY, revision INTEGER, fallback TEXT, rules TEXT);
"""


def handle(db, cmd):
    if cmd['op'] != 'load':
        return {'decision': 'unknown_operation'}
    prior = one(db, 'SELECT revision FROM switch_tables WHERE id=?', (cmd['id'],))
    current = prior['revision'] if prior else 0
    if cmd['revision'] != current:
        return {'decision': 'table_stale', 'revision': current}
    rules = cmd['rules']
    if not isinstance(rules, list) or len(rules) > 2 or not cmd['fallback']:
        return {'decision': 'table_rejected'}
    for r in rules:
        pattern = r['pattern']
        if len(pattern) != 3 or set(pattern) - set('01*') or not r['worker']:
            return {'decision': 'table_rejected'}
    db.execute('INSERT INTO switch_tables VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,fallback=excluded.fallback,rules=excluded.rules',
               (cmd['id'], current + 1, cmd['fallback'], json.dumps(rules, sort_keys=True)))
    return {'decision': 'table_loaded', 'revision': current + 1}
