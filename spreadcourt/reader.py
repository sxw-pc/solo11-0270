"""Model a bounded fixture player with shared or independent cursors."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS frame_tapes(id TEXT PRIMARY KEY, frames TEXT);
CREATE TABLE IF NOT EXISTS reader_cursors(id TEXT PRIMARY KEY, tape TEXT, position INTEGER);
CREATE TABLE IF NOT EXISTS reader_handles(id TEXT PRIMARY KEY, cursor TEXT, progress TEXT);
CREATE TABLE IF NOT EXISTS reader_progress(id TEXT PRIMARY KEY, reader TEXT, tape TEXT, position INTEGER);
CREATE TABLE IF NOT EXISTS reader_freezes(handle TEXT PRIMARY KEY, handoff TEXT, cursor TEXT);
"""


def frozen(db, key):
    return one(db, 'SELECT handle, handoff FROM reader_freezes WHERE handle=?', (key,))


def handle(db, command):
    op, key = command['op'], command['id']
    if op == 'tape':
        if one(db, 'SELECT id FROM frame_tapes WHERE id=?', (key,)):
            return {'decision': 'reader_denied'}
        db.execute('INSERT INTO frame_tapes VALUES (?,?)', (key, json.dumps(command['frames'])))
        return {'decision': 'tape_ready'}
    if op == 'seek':
        bound = one(db, 'SELECT cursor, progress FROM reader_handles WHERE id=?', (key,))
        if not bound or frozen(db, key):
            return {'decision': 'reader_denied'}
        position = command['position']
        if type(position) is not int or position < 0:
            return {'decision': 'reader_denied'}
        if bound['progress']:
            progress = one(db, 'SELECT * FROM reader_progress WHERE id=?', (bound['progress'],))
            if not progress:
                return {'decision': 'reader_denied'}
            db.execute('UPDATE reader_progress SET position=? WHERE id=?', (position, progress['id']))
            db.execute('UPDATE reader_cursors SET tape=?, position=? WHERE id=?',
                       (progress['tape'], position, progress['reader']))
            return {'decision': 'cursor_set', 'position': position, 'progress': progress['id']}
        cursor = one(db, 'SELECT reader_cursors.* FROM reader_cursors '
                     'WHERE reader_cursors.id=?', (bound['cursor'],))
        if not cursor:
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
    db.execute('INSERT INTO reader_handles VALUES (?,?,NULL)', (key, cursor))
    return {'decision': 'reader_opened', 'cursor': cursor}
