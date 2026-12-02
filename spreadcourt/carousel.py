"""Store the synthetic rack qualification rig's cells and live index."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS qualification_rigs(id TEXT PRIMARY KEY, cells TEXT, position INTEGER, capacity INTEGER, spent INTEGER);
"""


def rotate(db, rig):
    """Turn the carousel one cell on the real rig and spend one action."""
    position = (rig['position'] + 1) % len(json.loads(rig['cells']))
    db.execute('UPDATE qualification_rigs SET position=?, spent=spent+1 WHERE id=?', (position, rig['id']))
    return position


def handle(db, command):
    rig_id = command['id']
    if command['op'] == 'load':
        cells = command['cells']
        if (not cells or type(command['capacity']) is not int or command['capacity'] < 1
                or any(cell['stride'] not in (1, 2) for cell in cells)
                or one(db, 'SELECT id FROM qualification_rigs WHERE id=?', (rig_id,))):
            return {'decision': 'rig_denied'}
        db.execute('INSERT INTO qualification_rigs VALUES (?,?,0,?,0)', (rig_id, json.dumps(cells, sort_keys=True), command['capacity']))
        return {'decision': 'rig_loaded'}
    if command['op'] == 'step':
        rig = one(db, 'SELECT * FROM qualification_rigs WHERE id=?', (rig_id,))
        if not rig or rig['spent'] >= rig['capacity']:
            return {'decision': 'rig_denied'}
        return {'decision': 'rig_stepped', 'position': rotate(db, rig)}
    return {'decision': 'unknown_operation'}
