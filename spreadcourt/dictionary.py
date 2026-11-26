"""Store fixed dictionaries for an offline cache's interoperable bitstreams."""
from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache_dictionaries(id TEXT PRIMARY KEY, payload BLOB NOT NULL);
"""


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
        if one(db, 'SELECT id FROM cache_blocks WHERE route=? LIMIT 1', (ident,)):
            return {'decision': 'dictionary_in_use'}
        cursor = db.execute('DELETE FROM cache_dictionaries WHERE id=?', (ident,))
        return {'decision': 'dictionary_evicted' if cursor.rowcount else 'dictionary_missing'}
    return {'decision': 'unknown_operation'}
