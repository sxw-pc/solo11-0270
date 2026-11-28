"""Receive a maintenance call with at most one marked gap."""
from .store import one, rows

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
    sites = {r['site'] for r in rows(db, 'SELECT site FROM radio_sites WHERE board=?', (request['board'],))}
    if sites:
        # Fixed duty room: only the trusted marker of a registered receiving
        # station counts.  A bare call, an unknown site, or a place name the
        # caller wrote into the message body never becomes a receipt.
        if station is None:
            return {'decision': 'site_required'}
        if station not in sites:
            return {'decision': 'site_unknown'}
    signs = rows(db, "SELECT crew, station, code FROM radio_signs WHERE board=? AND status='active'",
                 (request['board'],))
    crews = sorted({sign['crew'] for sign in signs
                    if (station is None or sign['station'] == station)
                    and all(h == '?' or h == c for h, c in zip(heard, sign['code']))})
    if len(crews) != 1:
        return {'decision': 'ambiguous' if crews else 'unheard', 'crews': crews}
    db.execute('INSERT INTO radio_receipts VALUES (?,?,?,?,?,?)',
               (request['id'], request['board'], board['generation'], heard, station, crews[0]))
    return {'decision': 'heard', 'crew': crews[0], 'generation': board['generation']}
