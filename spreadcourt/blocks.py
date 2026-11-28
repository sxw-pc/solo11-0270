"""An offline block cache that stores and independently decompresses real bitstreams.

A migration is a durable two-phase rewrite:

* ``stage`` writes the complete new compressed stream to the cache disk and
  checks that it decodes byte-for-byte back to the original raw bytes while the
  old block is still readable.  It also verifies the real disk peak (current
  dictionaries + live blocks + the staged stream).
* ``commit`` activates the staged stream and drops the old one only now.

At most one staged stream may exist at a time.  A block that already lives in
the target dictionary is never rewritten, so an interrupted retirement can be
repeated safely.
"""
import zlib

from .store import one, rows

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache_blocks(id TEXT PRIMARY KEY, route TEXT, stream BLOB NOT NULL, revision INTEGER);
CREATE TABLE IF NOT EXISTS cache_staged(slot INTEGER PRIMARY KEY CHECK(slot=1), block TEXT UNIQUE NOT NULL, route TEXT, stream BLOB NOT NULL, revision INTEGER NOT NULL, source_revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS block_deliveries(id TEXT PRIMARY KEY, block TEXT, revision INTEGER, output BLOB, wire_bytes INTEGER);
"""

DISK_LIMIT = 261
BASELINE_ORDER = ('P', 'Q', 'H')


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


def cache_usage(db):
    """Real on-disk bytes: dictionaries, live blocks and any uncommitted stream."""
    dictionaries = one(db, "SELECT COALESCE(SUM(LENGTH(payload)),0) n FROM cache_dictionaries")['n']
    live = one(db, "SELECT COALESCE(SUM(LENGTH(stream)),0) n FROM cache_blocks")['n']
    staged = one(db, "SELECT COALESCE(SUM(LENGTH(stream)),0) n FROM cache_staged")['n']
    return {
        'dictionaries': dictionaries,
        'blocks': live,
        'staged': staged,
        'total': dictionaries + live + staged,
    }


def _fail(decision, **extra):
    answer = {'decision': decision}
    answer.update(extra)
    return answer


def stage_block(db, ident, route, revision=None, limit=DISK_LIMIT):
    """Persist a complete new stream without touching the live block."""
    old = one(db, 'SELECT * FROM cache_blocks WHERE id=?', (ident,))
    if not old:
        return _fail('block_missing')
    if old['route'] == route:
        return _fail('block_already_migrated', revision=old['revision'], stored_bytes=len(old['stream']))
    staged = one(db, 'SELECT * FROM cache_staged LIMIT 1')
    if staged:
        same = (staged['block'] == ident and staged['route'] == route
                and staged['source_revision'] == old['revision'])
        if same:
            return _fail('already_staged', revision=staged['revision'], stored_bytes=len(staged['stream']))
        return _fail('staging_in_progress', block=staged['block'])
    if revision is not None and revision not in (old['revision'], old['revision'] + 1):
        return _fail('repack_stale', revision=old['revision'])
    old_dictionary = codec(db, old['route'])
    new_dictionary = codec(db, route)
    if old_dictionary is None or new_dictionary is None:
        return _fail('dictionary_missing')
    try:
        raw = decode(old['stream'], old_dictionary)
    except ValueError:
        return _fail('block_unreadable', block=ident)
    stream = encode(raw, new_dictionary)
    try:
        rebuilt = decode(stream, new_dictionary)
    except ValueError:
        rebuilt = None
    try:
        still_readable = decode(old['stream'], old_dictionary)
    except ValueError:
        still_readable = None
    if rebuilt != raw or still_readable != raw:
        return _fail('staging_verification_failed', block=ident)
    usage = cache_usage(db)
    peak = usage['total'] + len(stream)
    if peak > limit:
        return _fail('disk_peak_exceeded', block=ident, required_bytes=peak,
                     peak_bytes=peak, limit=limit, usage=usage)
    db.execute('INSERT INTO cache_staged VALUES(1,?,?,?,?,?)',
               (ident, route, stream, old['revision'] + 1, old['revision']))
    return {
        'decision': 'block_staged',
        'block': ident,
        'revision': old['revision'] + 1,
        'stored_bytes': len(stream),
        'peak_bytes': peak,
        'usage': cache_usage(db),
    }


def commit_block(db, ident, revision=None, limit=DISK_LIMIT):
    """Activate the staged stream; the old stream disappears only now."""
    staged = one(db, 'SELECT * FROM cache_staged WHERE block=?', (ident,))
    if not staged:
        return _fail('staging_missing')
    old = one(db, 'SELECT * FROM cache_blocks WHERE id=?', (ident,))
    if not old or old['revision'] != staged['source_revision']:
        return _fail('staging_stale')
    if revision is not None and revision not in (old['revision'], staged['revision']):
        return _fail('staging_stale', revision=old['revision'])
    old_dictionary = codec(db, old['route'])
    new_dictionary = codec(db, staged['route'])
    if old_dictionary is None or new_dictionary is None:
        return _fail('dictionary_missing')
    try:
        old_raw = decode(old['stream'], old_dictionary)
        new_raw = decode(staged['stream'], new_dictionary)
    except ValueError:
        return _fail('staging_verification_failed', block=ident)
    if old_raw != new_raw:
        return _fail('staging_verification_failed', block=ident)
    usage = cache_usage(db)
    if usage['total'] > limit:
        return _fail('disk_peak_exceeded', block=ident, required_bytes=usage['total'],
                     peak_bytes=usage['total'], limit=limit, usage=usage)
    db.execute('UPDATE cache_blocks SET route=?,stream=?,revision=? WHERE id=?',
               (staged['route'], staged['stream'], staged['revision'], ident))
    db.execute('DELETE FROM cache_staged WHERE block=?', (ident,))
    return {
        'decision': 'block_committed',
        'block': ident,
        'revision': staged['revision'],
        'stored_bytes': len(staged['stream']),
        'peak_bytes': usage['total'],
        'usage': cache_usage(db),
    }


def abort_block(db, ident):
    staged = one(db, 'SELECT * FROM cache_staged WHERE block=?', (ident,))
    if not staged:
        return _fail('staging_missing')
    db.execute('DELETE FROM cache_staged WHERE block=?', (ident,))
    return {'decision': 'staging_aborted', 'block': ident, 'usage': cache_usage(db)}


def _candidate_bytes(candidates):
    """Validate the catalog of not-yet-installed dictionaries."""
    valid = []
    for item in candidates or []:
        try:
            ident = item['id']
            payload = bytes.fromhex(item['hex'])
        except (KeyError, TypeError, ValueError):
            return None, {'decision': 'retirement_infeasible', 'reason': 'dictionary_invalid'}
        if not isinstance(ident, str) or not ident or not 1 <= len(payload) <= 32768:
            return None, {'decision': 'retirement_infeasible', 'reason': 'dictionary_invalid'}
        valid.append({'id': ident, 'payload': payload})
    return valid, None


def _entries(blocks, payloads, target):
    """Decode every live block and pre-compress it under the target dictionary."""
    entries = []
    for block in blocks:
        source = payloads.get(block['route']) if block['route'] is not None else b''
        if source is None:
            return None, {'status': 'dictionary_missing', 'block': block['id']}
        try:
            raw = decode(block['stream'], source)
        except ValueError:
            return None, {'status': 'block_unreadable', 'block': block['id']}
        stream = encode(raw, target['payload'])
        if decode(stream, target['payload']) != raw:
            return None, {'status': 'recompression_failed', 'block': block['id']}
        entries.append({
            'id': block['id'],
            'from': block['route'],
            'revision': block['revision'],
            'raw': raw,
            'old': len(block['stream']),
            'new': len(stream),
        })
    return entries, None


def _order(entries, target, contract_block):
    """Release space first, then the contracted block, then the rest."""
    pending = [e for e in entries if e['from'] != target]
    return sorted(pending, key=lambda e: (
        -(e['old'] - e['new']),
        0 if e['id'] == contract_block else 1,
        e['id'],
    ))


def _dict_total(payloads, target):
    """Installed dictionaries plus the chosen catalog entry if not installed yet."""
    installed = sum(len(p) for p in payloads.values())
    if target['id'] in payloads:
        return installed
    return installed + len(target['payload'])


def _contract(contract):
    if not contract:
        return None, None
    block = contract.get('block')
    budget = contract.get('budget')
    if not isinstance(block, str) or not isinstance(budget, int) or budget < 0:
        return False, None
    return True, (block, budget)


def _search(entries, target, contract_block, budget, limit, installed):
    """Exact search for the lowest-peak peak-safe order.

    The total after a set of migrated blocks is fixed, so the peak only depends
    on the order in which blocks are written.  Memoising "best peak reached for
    this migrated set" prunes every state that is not an improvement, so this
    is exact (no node cap) and still cheap for these small offline caches.
    """
    pending = [e for e in entries if e['from'] != target['id']]
    base = installed + sum(e['old'] for e in entries)
    preferred = _order(pending, target['id'], contract_block)
    order_index = {e['id']: i for i, e in enumerate(preferred)}
    best = {'score': None, 'peak': None, 'order': None, 'totals': None}
    seen = {}

    def walk(done, total, peak, order, totals):
        if best['peak'] is not None and peak >= best['peak']:
            return
        if seen.get(done) is not None and peak > seen[done]:
            return
        seen[done] = peak
        if len(done) == len(pending):
            score = (peak, [order_index[i] for i in order])
            if best['score'] is None or score < best['score']:
                best.update(score=score, peak=peak, order=list(order), totals=list(totals))
            return
        for entry in sorted((e for e in pending if e['id'] not in done),
                            key=lambda e: order_index[e['id']]):
            required = total + entry['new']
            if required > limit:
                continue
            if contract_block == entry['id'] and entry['new'] > budget:
                continue
            walk(done | {entry['id']}, total + entry['new'] - entry['old'],
                 max(peak, required), order + [entry['id']],
                 totals + [(entry['id'], required, total + entry['new'] - entry['old'])])

    walk(frozenset(), base, base, [], [])
    return best if best['order'] is not None else None


def _simulate(blocks, payloads, target, contract, limit):
    """Is there a complete, peak-safe order that never breaks the contract?"""
    valid_contract, terms = _contract(contract)
    if valid_contract is False:
        return {'status': 'invalid_contract'}
    contract_block, budget = terms if terms else (None, None)
    entries, error = _entries(blocks, payloads, target)
    if error:
        return error
    if contract_block is not None and contract_block not in {e['id'] for e in entries}:
        return {'status': 'invalid_contract', 'block': contract_block}

    installed = _dict_total(payloads, target)
    total = installed + sum(e['old'] for e in entries)
    if contract_block is not None:
        entry = next(e for e in entries if e['id'] == contract_block)
        # The narrow channel must work both before (old stream) and after
        # (new stream) the switch of the contracted block.
        if entry['old'] > budget or entry['new'] > budget:
            return {'status': 'contract_budget_exceeded', 'block': contract_block,
                    'stored_bytes': max(entry['old'], entry['new']),
                    'old_bytes': entry['old'], 'new_bytes': entry['new'], 'budget': budget}

    found = _search(entries, target, contract_block, budget, limit, installed)
    pending = [e for e in entries if e['from'] != target['id']]
    if found is None:
        # Distinguish "nothing fits right now" from "a step fits but the whole
        # sequence cannot."  Both are refusals, but they mean different things.
        fitting = [e for e in pending if total + e['new'] <= limit]
        if fitting:
            return {'status': 'no_complete_path',
                    'initial_bytes': total,
                    'limit': limit,
                    'fitting': [{'block': e['id'], 'required_bytes': total + e['new']} for e in fitting],
                    'order': [], 'steps': []}
        return {'status': 'no_feasible_next_step',
                'initial_bytes': total,
                'limit': limit,
                'blocked': [{'block': e['id'], 'required_bytes': total + e['new'],
                             'new_bytes': e['new']} for e in pending],
                'order': [], 'steps': []}

    by_id = {e['id']: e for e in entries}
    steps = []
    for ident, required, after in found['totals']:
        entry = by_id[ident]
        steps.append({
            'block': ident,
            'from': entry['from'],
            'to': target['id'],
            'old_bytes': entry['old'],
            'new_bytes': entry['new'],
            'required_bytes': required,
            'usage_after': after,
        })

    return {
        'status': 'feasible',
        'order': [s['block'] for s in steps],
        'steps': steps,
        'peak_bytes': found['peak'],
        'initial_bytes': total,
        'final_bytes': installed + sum(e['new'] for e in entries),
        'stored_bytes': {e['id']: e['new'] for e in entries},
        'retire': sorted({e['from'] for e in entries if e['from'] is not None
                          and e['from'] != target['id']}),
    }


def _baseline(blocks, payloads, target, contract, limit):
    """The obvious P/Q/H order with no look-ahead: shows exactly where it stops."""
    valid_contract, terms = _contract(contract)
    if valid_contract is False:
        return {'status': 'invalid_contract'}
    contract_block, budget = terms if terms else (None, None)
    entries, error = _entries(blocks, payloads, target)
    if error:
        return dict(error, dictionary=target['id'])
    if contract_block is not None:
        final_size = next((e['new'] for e in entries if e['id'] == contract_block), None)
        if final_size is None:
            return {'dictionary': target['id'], 'status': 'invalid_contract'}
        if final_size > budget:
            return {'dictionary': target['id'], 'status': 'contract_budget_exceeded',
                    'block': contract_block, 'stored_bytes': final_size, 'budget': budget}

    known = sorted((e for e in entries if e['id'] in BASELINE_ORDER),
                   key=lambda e: BASELINE_ORDER.index(e['id']))
    extra = sorted((e for e in entries if e['id'] not in BASELINE_ORDER), key=lambda e: e['id'])
    total = _dict_total(payloads, target) + sum(e['old'] for e in entries)
    steps = []
    peak = total
    for entry in known + extra:
        if entry['from'] == target['id']:
            continue
        required = total + entry['new']
        if required > limit:
            return {'dictionary': target['id'], 'status': 'stopped_before_step',
                    'block': entry['id'], 'required_bytes': required, 'peak_bytes': required,
                    'limit': limit, 'steps': steps,
                    'completed_bytes': total, 'stages': steps}
        total = total + entry['new'] - entry['old']
        peak = max(peak, required)
        steps.append({'block': entry['id'], 'required_bytes': required, 'usage_after': total})
    if not steps:
        return {'dictionary': target['id'], 'status': 'already_complete'}
    return {'dictionary': target['id'], 'status': 'feasible', 'peak_bytes': peak,
            'final_bytes': len(target['payload']) + sum(e['new'] for e in entries),
            'steps': steps}


def plan(db, command):
    limit = command.get('limit', DISK_LIMIT)
    contract = command.get('contract')
    blocks = rows(db, 'SELECT * FROM cache_blocks')
    payloads = {d['id']: d['payload'] for d in rows(db, 'SELECT id,payload FROM cache_dictionaries')}
    used_routes = sorted({b['route'] for b in blocks if b['route'] is not None})
    candidates, refusal = _candidate_bytes(command.get('candidates'))
    if refusal:
        return refusal
    alternatives = []
    chosen = None
    considered = []
    for target in candidates:
        if target['id'] in payloads and target['id'] not in used_routes:
            # Already installed and unreferenced: evicting needs no rewrite.
            verdict = {'status': 'feasible', 'order': [], 'steps': [],
                       'peak_bytes': sum(len(p) for p in payloads.values())
                       + sum(len(b['stream']) for b in blocks),
                       'initial_bytes': sum(len(p) for p in payloads.values())
                       + sum(len(b['stream']) for b in blocks),
                       'final_bytes': sum(len(p) for p in payloads.values())
                       - len(payloads[target['id']]) + sum(len(b['stream']) for b in blocks),
                       'stored_bytes': {b['id']: len(b['stream']) for b in blocks},
                       'retire': sorted(used_routes)}
        else:
            # A dictionary still in use is fine to install/keep: migrations
            # move blocks off it, and eviction waits for the last real ref.
            verdict = _simulate(blocks, payloads, target, contract, limit)
        verdict['dictionary'] = target['id']
        alternatives.append(verdict)
        considered.append(target)
        if verdict['status'] == 'feasible':
            if chosen is None or (verdict['peak_bytes'], target['id']) < (chosen[0]['peak_bytes'], chosen[0]['id']):
                chosen = (target, verdict)

    if chosen is None:
        baseline = None
        if considered:
            baseline = _baseline(blocks, payloads, considered[0], contract, limit)
        return {
            'decision': 'retirement_infeasible',
            'reason': 'no_candidate_with_a_peak_safe_path',
            'limit': limit,
            'alternatives': alternatives,
            'baseline': baseline,
        }

    target, verdict = chosen
    baseline = _baseline(blocks, payloads, target, contract, limit)
    # After the last rewrite, the retired dictionaries can actually be dropped.
    after_retire = len(target['payload']) + sum(verdict['stored_bytes'].values())
    return {
        'decision': 'retirement_planned',
        'chosen': target['id'],
        'limit': limit,
        'order': verdict['order'],
        'steps': verdict['steps'],
        'stored_bytes': verdict['stored_bytes'],
        'initial_bytes': verdict['initial_bytes'],
        'peak_bytes': verdict['peak_bytes'],
        'final_bytes': verdict['final_bytes'],
        'bytes_after_eviction': after_retire,
        'dictionary_evictions': verdict['retire'],
        'contract': contract,
        'alternatives': alternatives,
        'baseline': baseline,
    }


def handle(db, command):
    ident = command['id']
    op = command['op']
    limit = command.get('limit', DISK_LIMIT)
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
        return {'decision': 'block_read', 'hex': raw.hex(), 'stored_bytes': len(old['stream']),
                'dictionary': old['route'], 'revision': old['revision']}
    if op == 'stage':
        return stage_block(db, ident, command['dictionary'], command.get('revision'), limit)
    if op == 'commit':
        return commit_block(db, ident, command.get('revision'), limit)
    if op == 'abort':
        return abort_block(db, ident)
    if op == 'plan':
        return plan(db, command)
    if op not in ('pack', 'repack'):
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
        if command['dictionary'] == old['route']:
            return {'decision': 'block_already_migrated', 'revision': old['revision'],
                    'stored_bytes': len(old['stream'])}
        raw = decode(old['stream'], codec(db, old['route']))
    stream = encode(raw, dictionary)
    if decode(stream, dictionary) != raw:
        return {'decision': 'staging_verification_failed', 'block': ident}
    if op == 'repack':
        staged = stage_block(db, ident, route, command['revision'], limit)
        if staged['decision'] != 'block_staged':
            return staged
        committed = commit_block(db, ident, command['revision'], limit)
        if committed['decision'] != 'block_committed':
            return committed
        return {'decision': 'block_repacked', 'stored_bytes': committed['stored_bytes'],
                'revision': committed['revision'], 'peak_bytes': staged['peak_bytes'],
                'usage': committed['usage']}
    usage = cache_usage(db)
    # A brand-new block has no old stream to keep, but the dictionaries are
    # still fully on disk while it is written.
    peak = usage['total'] + len(stream)
    if peak > limit:
        return {'decision': 'disk_peak_exceeded', 'block': ident, 'required_bytes': peak,
                'peak_bytes': peak, 'limit': limit, 'usage': usage}
    db.execute('INSERT INTO cache_blocks VALUES(?,?,?,?)',
               (ident, route, stream, 1))
    return {'decision': 'block_packed', 'stored_bytes': len(stream), 'revision': 1,
            'peak_bytes': peak, 'usage': cache_usage(db)}
