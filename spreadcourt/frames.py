"""Play and receipt the actual frame at a reader cursor."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS frame_receipts(id TEXT PRIMARY KEY, handle TEXT, tape TEXT, position INTEGER, frame TEXT);
"""


def handle(db, command):
    if command['op'] != 'play':
        return {'decision': 'unknown_operation'}
    if one(db, 'SELECT id FROM frame_receipts WHERE id=?', (command['id'],)):
        return {'decision': 'frame_denied'}
    cursor = one(db, 'SELECT reader_cursors.* FROM reader_handles JOIN reader_cursors '
                 'ON reader_handles.cursor=reader_cursors.id WHERE reader_handles.id=?', (command['handle'],))
    if not cursor:
        return {'decision': 'frame_denied'}
    tape = one(db, 'SELECT frames FROM frame_tapes WHERE id=?', (cursor['tape'],))
    frames = json.loads(tape['frames'])
    position = cursor['position']
    if position >= len(frames):
        return {'decision': 'tape_ended'}
    frame = frames[position]
    db.execute('INSERT INTO frame_receipts VALUES (?,?,?,?,?)',
               (command['id'], command['handle'], cursor['tape'], position, frame))
    db.execute('UPDATE reader_cursors SET position=? WHERE id=?', (position + 1, cursor['id']))
    return {'decision': 'played', 'position': position, 'frame': frame}
