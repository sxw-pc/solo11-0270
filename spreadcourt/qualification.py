"""Take a real synthetic measurement and apply its rig advance."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS qualification_reads(id TEXT PRIMARY KEY, rig TEXT, position INTEGER, target TEXT, outcome TEXT);
"""


def measure(db, rig, read_id):
    """Read the rig's current cell, record the receipt, then apply its stride.

    Shared by the bare ``read`` command and by order-driven redemption so every
    real measurement moves the same private pointer and spends the same quota.
    """
    cells = json.loads(rig['cells'])
    position = rig['position']
    cell = cells[position]
    db.execute('INSERT INTO qualification_reads VALUES (?,?,?,?,?)',
               (read_id, rig['id'], position, cell['target'], cell['outcome']))
    next_position = (position + cell['stride']) % len(cells)
    db.execute('UPDATE qualification_rigs SET position=?, spent=spent+1 WHERE id=?', (next_position, rig['id']))
    return {'target': cell['target'], 'outcome': cell['outcome'], 'next_position': next_position}


def handle(db, request):
    if request['op'] != 'read':
        return {'decision': 'unknown_operation'}
    rig = one(db, 'SELECT * FROM qualification_rigs WHERE id=?', (request['rig'],))
    if not rig or rig['spent'] >= rig['capacity'] or one(db, 'SELECT id FROM qualification_reads WHERE id=?', (request['id'],)):
        return {'decision': 'read_denied'}
    measured = measure(db, rig, request['id'])
    return {'decision': 'measured', **measured}
