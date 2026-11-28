"""Compile a two-slot first-match switch table from a device authorization manifest.

The device exposes at most two ordered mask rules and one default target.  A
compiled configuration is only accepted after every one of the eight synthetic
labels has been routed through the real first-match semantics and compared with
the manifest.  Compilation never writes dispatch receipts; publishing is a
separate, version-fenced confirmation.
"""
import itertools
import json

from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS compiled_plans(
    id TEXT PRIMARY KEY,
    table_id TEXT,
    manifest TEXT,
    rules TEXT,
    fallback TEXT,
    expected TEXT,
    base_revision INTEGER,
    status TEXT,
    published_revision INTEGER
);
"""

LABELS = ('000', '001', '010', '011', '100', '101', '110', '111')
RENDER = 'render'
SERVICE = 'service'
BLOCKED = 'blocked'
WORKERS = (RENDER, SERVICE)
FALLBACKS = (BLOCKED, RENDER, SERVICE)

# A switch window authorizes one default destination for unregistered labels.
WINDOW_DEFAULTS = {'isolation': BLOCKED, 'maintenance': SERVICE}
WINDOW_ALIASES = {
    'isolation': 'isolation',
    'isolated': 'isolation',
    'isolate': 'isolation',
    'maintenance': 'maintenance',
    'maintenance-intake': 'maintenance',
    'maintenance_intake': 'maintenance',
    'intake': 'maintenance',
}

PATTERNS = tuple(''.join(bits) for bits in itertools.product('01*', repeat=3))
MAX_SLOTS = 2


def _matches(pattern, label):
    return all(want == '*' or want == got for want, got in zip(pattern, label, strict=True))


def _route(rules, fallback, label):
    """Return the effective destination and matching rule index (None = default)."""
    for index, rule in enumerate(rules):
        if _matches(rule['pattern'], label):
            return rule['worker'], index
    return fallback, None


def _overlaps(rules):
    return [label for label in LABELS if sum(_matches(rule['pattern'], label) for rule in rules) > 1]


def _add_registration(label, worker, mapping, errors):
    if not isinstance(label, str) or len(label) != 3 or set(label) - set('01'):
        errors.append(f'invalid label {label!r}')
        return
    if worker not in WORKERS:
        errors.append(f'invalid worker {worker!r} for label {label}')
        return
    if label in mapping:
        errors.append(f'duplicate registration for label {label}')
        return
    mapping[label] = worker


def normalize_manifest(manifest):
    """Validate and normalize the manifest into slots/window/registered mapping."""
    errors = []
    if not isinstance(manifest, dict):
        return None, ['manifest must be an object']

    slots = manifest.get('slots', MAX_SLOTS)
    if isinstance(slots, bool) or not isinstance(slots, int) or slots < 1:
        errors.append('slots must be a positive integer')
        slots = 0
    elif slots > MAX_SLOTS:
        errors.append(f'slots exceeds device capacity of {MAX_SLOTS}')
        slots = MAX_SLOTS

    raw_window = manifest.get('window')
    window = WINDOW_ALIASES.get(str(raw_window).lower()) if raw_window is not None else None
    if window is None:
        errors.append('window must be isolation or maintenance')

    mapping = {}
    registered = manifest.get('registered', {})
    if isinstance(registered, dict):
        if all(isinstance(value, (list, tuple)) for value in registered.values()):
            for worker, labels in registered.items():
                for label in labels:
                    _add_registration(label, worker, mapping, errors)
        elif all(isinstance(value, str) for value in registered.values()):
            for label, worker in registered.items():
                _add_registration(label, worker, mapping, errors)
        else:
            errors.append('registered must map workers to label lists or labels to workers')
    elif isinstance(registered, (list, tuple)):
        for entry in registered:
            if isinstance(entry, dict) and 'label' in entry and 'worker' in entry:
                _add_registration(entry['label'], entry['worker'], mapping, errors)
            elif isinstance(entry, (list, tuple)) and len(entry) == 2:
                _add_registration(entry[0], entry[1], mapping, errors)
            else:
                errors.append('registered entries must provide label and worker')
    else:
        errors.append('registered must be an object or a list')

    return {
        'slots': slots,
        'window': window,
        'registered': mapping,
        'device': manifest.get('device'),
    }, errors


def expected_targets(registered, window):
    default = WINDOW_DEFAULTS[window]
    return {label: registered.get(label, default) for label in LABELS}


def verify_configuration(rules, fallback, expected):
    """Route all eight labels through first-match order and compare to the manifest."""
    checks = []
    verified = True
    for label in LABELS:
        target, index = _route(rules, fallback, label)
        ok = target == expected.get(label)
        verified = verified and ok
        checks.append({
            'label': label,
            'expected': expected.get(label),
            'target': target,
            'matched_rule': index,
            'source': 'rule' if index is not None else 'default',
            'ok': ok,
        })
    return verified, checks


def _score(rules, fallback, policy, rule_pairs, checks, registered):
    # Prefer fewer slots; then route every registered label through an explicit
    # rule instead of falling through; then the window's default destination;
    # then the most specific (fewest wildcard) rules; then a stable order.
    default_routed = sum(
        1 for check in checks if check['label'] in registered and check['source'] == 'default'
    )
    return (
        len(rules),
        default_routed,
        0 if fallback == policy else 1,
        sum(rule['pattern'].count('*') for rule in rules),
        tuple(rule_pairs),
    )


def compile_manifest(manifest):
    """Jointly choose rule coverage, rule order and the default destination."""
    normalized, errors = normalize_manifest(manifest)
    if errors:
        return {'decision': 'manifest_rejected', 'errors': errors, 'verified': False}

    expected = expected_targets(normalized['registered'], normalized['window'])
    policy = WINDOW_DEFAULTS[normalized['window']]
    unregistered = [label for label in LABELS if label not in normalized['registered']]

    options = [(pattern, worker) for pattern in PATTERNS for worker in WORKERS]
    best = None
    best_key = None
    closest = None
    closest_key = None

    for size in range(normalized['slots'] + 1):
        for sequence in itertools.permutations(options, size):
            if len({pattern for pattern, _ in sequence}) != size:
                continue
            pairs = tuple(f'{pattern}:{worker}' for pattern, worker in sequence)
            rules = [{'pattern': pattern, 'worker': worker} for pattern, worker in sequence]
            for fallback in FALLBACKS:
                verified, checks = verify_configuration(rules, fallback, expected)
                correct = sum(check['ok'] for check in checks)
                key = _score(rules, fallback, policy, pairs, checks, normalized['registered'])
                if verified and (best_key is None or key < best_key):
                    best_key = key
                    best = {'rules': rules, 'fallback': fallback, 'checks': checks}
                closest_key_for = (-correct,) + key
                if closest_key is None or closest_key_for < closest_key:
                    closest_key = closest_key_for
                    closest = {
                        'rules': rules,
                        'fallback': fallback,
                        'checks': checks,
                        'correct': correct,
                    }

    if best is None:
        conflicts = [check['label'] for check in closest['checks'] if not check['ok']]
        return {
            'decision': 'no_configuration',
            'verified': False,
            'slots': normalized['slots'],
            'conflicts': conflicts,
            'expected': expected,
            'unregistered': unregistered,
            'closest': closest,
        }

    return {
        'decision': 'preview_ready',
        'verified': True,
        'order_verified': True,
        'slots': normalized['slots'],
        'window': normalized['window'],
        'rules': best['rules'],
        'fallback': best['fallback'],
        'expected': expected,
        'unregistered': unregistered,
        'overlaps': _overlaps(best['rules']),
        'checks': best['checks'],
    }


def _revision(db, table_id):
    row = one(db, 'SELECT revision FROM switch_tables WHERE id=?', (table_id,))
    return row['revision'] if row else 0


def _plan_payload(plan):
    rules = json.loads(plan['rules'])
    expected = json.loads(plan['expected'])
    fallback = plan['fallback']
    verified, checks = verify_configuration(rules, fallback, expected)
    return {
        'rules': rules,
        'fallback': fallback,
        'expected': expected,
        'overlaps': _overlaps(rules),
        'checks': checks,
        'verified': verified,
        'order_verified': True,
    }


def _compile(db, cmd):
    plan_id = cmd['id']
    table_id = cmd['table']
    manifest = cmd.get('manifest')
    encoded = json.dumps(manifest, sort_keys=True, ensure_ascii=False)

    prior = one(db, 'SELECT * FROM compiled_plans WHERE id=?', (plan_id,))
    if prior:
        if prior['table_id'] != table_id or prior['manifest'] != encoded:
            return {'decision': 'plan_conflict', 'plan': plan_id}
        payload = _plan_payload(prior)
        if prior['status'] == 'published':
            return {
                'decision': 'already_published',
                'plan': plan_id,
                'revision': prior['published_revision'],
                **payload,
            }
        return {'decision': 'preview_ready', 'plan': plan_id, 'revision': prior['base_revision'], **payload}

    result = compile_manifest(manifest)
    current = _revision(db, table_id)
    if result['decision'] != 'preview_ready':
        result['revision'] = current
        return result

    db.execute(
        'INSERT INTO compiled_plans VALUES(?,?,?,?,?,?,?,?,?)',
        (
            plan_id,
            table_id,
            encoded,
            json.dumps(result['rules'], sort_keys=True),
            result['fallback'],
            json.dumps(result['expected'], sort_keys=True),
            current,
            'pending',
            None,
        ),
    )
    return {
        'decision': 'preview_ready',
        'plan': plan_id,
        'revision': current,
        'slots': result['slots'],
        'window': result['window'],
        'rules': result['rules'],
        'fallback': result['fallback'],
        'expected': result['expected'],
        'unregistered': result['unregistered'],
        'overlaps': result['overlaps'],
        'checks': result['checks'],
        'verified': result['verified'],
        'order_verified': result['order_verified'],
    }


def _confirm(db, cmd):
    plan = one(db, 'SELECT * FROM compiled_plans WHERE id=?', (cmd['id'],))
    if not plan:
        return {'decision': 'plan_missing', 'plan': cmd['id']}

    payload = _plan_payload(plan)
    current = _revision(db, plan['table_id'])

    if plan['status'] == 'published':
        return {
            'decision': 'published',
            'plan': plan['id'],
            'revision': plan['published_revision'],
            'idempotent': True,
            **payload,
        }
    if not payload['verified']:
        return {
            'decision': 'verification_failed',
            'plan': plan['id'],
            'revision': current,
            **payload,
        }
    if current != plan['base_revision']:
        # Re-verify against the fresh runtime snapshot, then demand another
        # explicit confirmation.  Never silently overwrite the in-use table.
        db.execute('UPDATE compiled_plans SET base_revision=? WHERE id=?', (current, plan['id']))
        return {
            'decision': 'confirmation_required',
            'plan': plan['id'],
            'revision': current,
            'previous_revision': plan['base_revision'],
            'resnapshot': True,
            **payload,
        }

    published_revision = current + 1
    db.execute(
        'INSERT INTO switch_tables VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
        'revision=excluded.revision,fallback=excluded.fallback,rules=excluded.rules',
        (plan['table_id'], published_revision, plan['fallback'], plan['rules']),
    )
    db.execute(
        "UPDATE compiled_plans SET status='published',published_revision=?,base_revision=? WHERE id=?",
        (published_revision, published_revision, plan['id']),
    )
    return {
        'decision': 'published',
        'plan': plan['id'],
        'revision': published_revision,
        **payload,
    }


def handle(db, cmd):
    op = cmd.get('op')
    if op in ('compile', 'preview'):
        return _compile(db, cmd)
    if op in ('confirm', 'publish'):
        return _confirm(db, cmd)
    return {'decision': 'unknown_operation'}
