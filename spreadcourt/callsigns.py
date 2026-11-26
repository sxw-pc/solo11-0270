"""Manual generation changes for the synthetic maintenance radio desk."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS radio_boards(id TEXT PRIMARY KEY, generation INTEGER, signs TEXT);
"""


def handle(db, request):
    if request['op'] != 'load':
        return {'decision': 'unknown_operation'}
    board = one(db, 'SELECT generation FROM radio_boards WHERE id=?', (request['id'],))
    generation = board['generation'] if board else 0
    if request['if_generation'] != generation:
        return {'decision': 'board_stale', 'generation': generation}
    signs = request['signs']
    seen = set()
    for sign in signs:
        key = sign['station'], sign['code']
        if (len(sign['code']) != 3 or set(sign['code']) - set('012') or not sign['station']
                or not sign['crew'] or key in seen):
            return {'decision': 'board_invalid'}
        seen.add(key)
    db.execute('INSERT INTO radio_boards VALUES (?,?,?) '
               'ON CONFLICT(id) DO UPDATE SET generation=excluded.generation, signs=excluded.signs',
               (request['id'], generation + 1, json.dumps(signs, sort_keys=True)))
    return {'decision': 'board_loaded', 'generation': generation + 1}
