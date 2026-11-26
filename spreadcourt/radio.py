"""Receive a maintenance call with at most one marked gap."""
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS radio_receipts(id TEXT PRIMARY KEY, board TEXT, generation INTEGER, heard TEXT, station TEXT, crew TEXT);
"""


def handle(db, request):
    if request['op'] != 'hear':
        return {'decision': 'unknown_operation'}
    board = one(db, 'SELECT * FROM radio_boards WHERE id=?', (request['board'],))
    if not board or one(db, 'SELECT id FROM radio_receipts WHERE id=?', (request['id'],)):
        return {'decision': 'radio_denied'}
    heard = request['heard']
    if len(heard) != 3 or set(heard) - set('012?') or heard.count('?') > 1:
        return {'decision': 'radio_denied'}
    station = request.get('station')
    crews = sorted({sign['crew'] for sign in json.loads(board['signs'])
                    if (station is None or sign['station'] == station)
                    and all(h == '?' or h == c for h, c in zip(heard, sign['code']))})
    if len(crews) != 1:
        return {'decision': 'ambiguous' if crews else 'unheard', 'crews': crews}
    db.execute('INSERT INTO radio_receipts VALUES (?,?,?,?,?,?)',
               (request['id'], request['board'], board['generation'], heard, station, crews[0]))
    return {'decision': 'heard', 'crew': crews[0], 'generation': board['generation']}
