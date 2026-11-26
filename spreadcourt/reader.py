"""Model a bounded fixture player with shared or independent cursors."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS frame_tapes(id TEXT PRIMARY KEY, frames TEXT);
CREATE TABLE IF NOT EXISTS reader_cursors(id TEXT PRIMARY KEY, tape TEXT, position INTEGER);
CREATE TABLE IF NOT EXISTS reader_handles(id TEXT PRIMARY KEY, cursor TEXT);
"""


def handle(db, command):
    op, key = command['op'], command['id']
    if op == 'tape':
        if one(db, 'SELECT id FROM frame_tapes WHERE id=?', (key,)):
            return {'decision': 'reader_denied'}
        db.execute('INSERT INTO frame_tapes VALUES (?,?)', (key, json.dumps(command['frames'])))
        return {'decision': 'tape_ready'}
    if op == 'seek':
        cursor = one(db, 'SELECT reader_cursors.* FROM reader_handles JOIN reader_cursors '
                     'ON reader_handles.cursor=reader_cursors.id WHERE reader_handles.id=?', (key,))
        position = command['position']
        if not cursor or type(position) is not int or position < 0:
            return {'decision': 'reader_denied'}
        db.execute('UPDATE reader_cursors SET position=? WHERE id=?', (position, cursor['id']))
        return {'decision': 'cursor_set', 'position': position}
    if op not in ('open', 'alias') or one(db, 'SELECT id FROM reader_handles WHERE id=?', (key,)):
        return {'decision': 'reader_denied'}
    if op == 'open':
        tape = command['tape']
        if not one(db, 'SELECT id FROM frame_tapes WHERE id=?', (tape,)):
            return {'decision': 'reader_denied'}
        db.execute('INSERT INTO reader_cursors VALUES (?,?,0)', (key, tape))
        cursor = key
    else:
        source = one(db, 'SELECT cursor FROM reader_handles WHERE id=?', (command['source'],))
        if not source:
            return {'decision': 'reader_denied'}
        cursor = source['cursor']
    db.execute('INSERT INTO reader_handles VALUES (?,?)', (key, cursor))
    return {'decision': 'reader_opened', 'cursor': cursor}
