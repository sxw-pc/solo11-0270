"""Play and receipt the actual frame at a reader cursor."""
import json

from .store import one
from .reader import frozen

SCHEMA = """
CREATE TABLE IF NOT EXISTS frame_receipts(id TEXT PRIMARY KEY, handle TEXT, tape TEXT, position INTEGER, frame TEXT);
CREATE TABLE IF NOT EXISTS frame_progress_receipts(id TEXT PRIMARY KEY, handle TEXT, progress TEXT, tape TEXT, position INTEGER, frame TEXT);
"""


def handle(db, command):
    if command['op'] != 'play':
        return {'decision': 'unknown_operation'}
    if one(db, 'SELECT id FROM frame_receipts WHERE id=?', (command['id'],)):
        return {'decision': 'frame_denied'}
    if frozen(db, command['handle']):
        return {'decision': 'frame_denied'}
    bound = one(db, 'SELECT cursor, progress FROM reader_handles WHERE id=?', (command['handle'],))
    if not bound:
        return {'decision': 'frame_denied'}
    if bound['progress']:
        return play_progress(db, command, bound)
    cursor = one(db, 'SELECT * FROM reader_cursors WHERE id=?', (bound['cursor'],))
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


def play_progress(db, command, bound):
    """Play the frame owned by this handle's logical line through the one physical reader."""
    progress = one(db, 'SELECT * FROM reader_progress WHERE id=?', (bound['progress'],))
    if not progress:
        return {'decision': 'frame_denied'}
    reader = one(db, 'SELECT * FROM reader_cursors WHERE id=?', (progress['reader'],))
    tape = one(db, 'SELECT frames FROM frame_tapes WHERE id=?', (progress['tape'],))
    if not reader or not tape:
        return {'decision': 'frame_denied'}
    frames = json.loads(tape['frames'])
    position = progress['position']
    if position >= len(frames):
        return {'decision': 'tape_ended'}
    # Park the single physical device on this line's logical offset before playing.
    db.execute('UPDATE reader_cursors SET tape=?, position=? WHERE id=?',
               (progress['tape'], position, reader['id']))
    frame = frames[position]
    db.execute('INSERT INTO frame_receipts VALUES (?,?,?,?,?)',
               (command['id'], command['handle'], progress['tape'], position, frame))
    db.execute('INSERT INTO frame_progress_receipts VALUES (?,?,?,?,?,?)',
               (command['id'], command['handle'], progress['id'], progress['tape'], position, frame))
    db.execute('UPDATE reader_progress SET position=? WHERE id=?', (position + 1, progress['id']))
    db.execute('UPDATE reader_cursors SET tape=?, position=? WHERE id=?',
               (progress['tape'], position + 1, reader['id']))
    return {'decision': 'played', 'position': position, 'frame': frame, 'progress': progress['id']}
