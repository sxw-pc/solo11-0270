"""An offline block cache that stores and independently decompresses real bitstreams."""
import zlib

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache_blocks(id TEXT PRIMARY KEY, route TEXT, stream BLOB NOT NULL, revision INTEGER);
CREATE TABLE IF NOT EXISTS block_deliveries(id TEXT PRIMARY KEY, block TEXT, revision INTEGER, output BLOB, wire_bytes INTEGER);
"""


def codec(db, ident):
    if ident is None:
        return b''
    row = one(db, 'SELECT payload FROM cache_dictionaries WHERE id=?', (ident,))
    return row['payload'] if row else None


def encode(raw, dictionary):
    compressor = zlib.compressobj(level=9, wbits=-15, zdict=dictionary)
    return compressor.compress(raw) + compressor.flush()


def decode(stream, dictionary):
    inflater = zlib.decompressobj(wbits=-15, zdict=dictionary)
    raw = inflater.decompress(stream) + inflater.flush()
    if not inflater.eof or inflater.unused_data:
        raise ValueError('invalid cached stream')
    return raw


def handle(db, command):
    ident = command['id']
    op = command['op']
    old = one(db, 'SELECT * FROM cache_blocks WHERE id=?', (ident,))
    if op == 'deliver':
        if not old or len(old['stream']) > command['budget']:
            return {'decision': 'wire_budget_exceeded' if old else 'block_missing'}
        if one(db, 'SELECT id FROM block_deliveries WHERE id=?', (command['receipt'],)):
            return {'decision': 'delivery_exists'}
        output = decode(old['stream'], codec(db, old['route']))
        db.execute('INSERT INTO block_deliveries VALUES (?,?,?,?,?)',
                   (command['receipt'], ident, old['revision'], output, len(old['stream'])))
        return {'decision': 'block_delivered', 'receipt': command['receipt'], 'wire_bytes': len(old['stream'])}
    if op == 'read':
        if not old:
            return {'decision': 'block_missing'}
        raw = decode(old['stream'], codec(db, old['route']))
        return {'decision': 'block_read', 'hex': raw.hex(), 'stored_bytes': len(old['stream']), 'dictionary': old['route'], 'revision': old['revision']}
    if op not in ('pack','repack'):
        return {'decision': 'unknown_operation'}
    route = command['dictionary']
    dictionary = codec(db, route)
    if dictionary is None:
        return {'decision': 'dictionary_missing'}
    if op == 'pack':
        if old:
            return {'decision': 'block_exists'}
        try:
            raw = bytes.fromhex(command['hex'])
        except (TypeError, ValueError):
            return {'decision': 'block_invalid'}
    else:
        if not old or old['revision'] != command['revision']:
            return {'decision': 'repack_stale'}
        raw = decode(old['stream'], codec(db, old['route']))
    stream = encode(raw, dictionary)
    revision = old['revision'] + 1 if old else 1
    db.execute('INSERT INTO cache_blocks VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET route=excluded.route,stream=excluded.stream,revision=excluded.revision', (ident,route,stream,revision))
    return {'decision': 'block_packed' if op == 'pack' else 'block_repacked', 'stored_bytes': len(stream), 'revision': revision}
