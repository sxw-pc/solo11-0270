"""Store fixed dictionaries for an offline cache's interoperable bitstreams.

A dictionary can only be evicted once the last *real* reference to it is gone:
``cache_blocks.route`` for live blocks and ``cache_staged.route`` for streams
that have been written to disk but not committed yet.
"""
from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache_dictionaries(id TEXT PRIMARY KEY, payload BLOB NOT NULL);
"""


def references(db, ident):
    live = one(db, 'SELECT COUNT(*) n FROM cache_blocks WHERE route=?', (ident,))['n']
    staged = one(db, 'SELECT COUNT(*) n FROM cache_staged WHERE route=?', (ident,))['n']
    return {'blocks': live, 'staged': staged, 'total': live + staged}


def handle(db, command):
    ident = command['id']
    if command['op'] == 'publish':
        if one(db, 'SELECT id FROM cache_dictionaries WHERE id=?', (ident,)):
            return {'decision': 'dictionary_exists'}
        try:
            data = bytes.fromhex(command['hex'])
        except (TypeError, ValueError):
            return {'decision': 'dictionary_invalid'}
        if not 1 <= len(data) <= 32768:
            return {'decision': 'dictionary_invalid'}
        db.execute('INSERT INTO cache_dictionaries VALUES (?,?)', (ident, data))
        return {'decision': 'dictionary_published', 'bytes': len(data)}
    if command['op'] == 'evict':
        refs = references(db, ident)
        if refs['total']:
            return {'decision': 'dictionary_in_use', 'references': refs}
        cursor = db.execute('DELETE FROM cache_dictionaries WHERE id=?', (ident,))
        return {'decision': 'dictionary_evicted' if cursor.rowcount else 'dictionary_missing'}
    return {'decision': 'unknown_operation'}
