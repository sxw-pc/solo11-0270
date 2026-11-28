import json
from .store import one,rows
from . import topology
SCHEMA='''
CREATE TABLE IF NOT EXISTS move_plans(id TEXT PRIMARY KEY,service TEXT,source TEXT,target_node TEXT,hold TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS target_claims(id TEXT PRIMARY KEY,plan TEXT,node TEXT,node_uid TEXT,capacity_generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS move_receipts(id TEXT PRIMARY KEY,plan TEXT,replica TEXT,uid TEXT,ready INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS target_capacity(node TEXT PRIMARY KEY,slots INTEGER,used INTEGER,generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS linked_attribution_cases(id TEXT PRIMARY KEY,plan TEXT,assignments TEXT,before_zones TEXT,after_zones TEXT,before_skew INTEGER,after_skew INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS linked_plan_attestations(plan TEXT PRIMARY KEY,attestation TEXT,zone TEXT,assignments TEXT,status TEXT);
'''
def handle(db,x):
    if x['op']=='target-capacity':
        n=one(db,'SELECT * FROM domains WHERE node=?',(x['node'],))
        old=one(db,'SELECT * FROM target_capacity WHERE node=?',(x['node'],))
        if not n or n['status']!='active' or x['slots']<x['used'] or (old and x['generation']<=old['generation']):return {'decision':'capacity_denied'}
        db.execute('INSERT INTO target_capacity VALUES(?,?,?,?,?) ON CONFLICT(node) DO UPDATE SET slots=excluded.slots,used=excluded.used,generation=excluded.generation,status=excluded.status',(x['node'],x['slots'],x['used'],x['generation'],'active'))
        return {'decision':'capacity_recorded'}
    if x['op']=='move-plan':
        if topology.linked_groups(db,x['service']):
            return _linked_move_plan(db,x)
        snap=one(db,"SELECT * FROM topology_snapshots WHERE service=? ORDER BY rowid DESC LIMIT 1",(x['service'],))
        hold=one(db,'SELECT * FROM disruption_holds WHERE id=?',(x['hold'],))
        target=one(db,'SELECT * FROM domains WHERE node=?',(x['target_node'],))
        source=one(db,'SELECT * FROM replicas WHERE id=?',(x['source'],))
        capacity=one(db,'SELECT * FROM target_capacity WHERE node=?',(x['target_node'],))
        if not snap or snap['status']!='imbalanced' or not hold or hold['status']!='active' or hold['source_replica']!=x['source'] or not target or target['status']!='active' or not source or source['service']!=x['service']:
            return {'decision':'plan_denied'}
        src_node=one(db,'SELECT * FROM domains WHERE node=?',(source['node'],))
        if not src_node or src_node['zone']==target['zone']:return {'decision':'same_domain'}
        other=one(db,"SELECT COUNT(*) n FROM move_plans WHERE target_node=? AND status='pending'",(x['target_node'],))['n']
        if not capacity or capacity['status']!='active' or capacity['slots']-capacity['used']-other<=0:return {'decision':'target_full'}
        db.execute('INSERT INTO move_plans VALUES(?,?,?,?,?,?)',(x['id'],x['service'],x['source'],target['node'],hold['id'],'pending'))
        db.execute('INSERT INTO target_claims VALUES(?,?,?,?,?,?)',(x['claim'],x['id'],target['node'],target['uid'],capacity['generation'],'active'))
        return {'decision':'move_planned'}
    if x['op']=='move-ack':
        p=one(db,'SELECT * FROM move_plans WHERE id=?',(x['plan'],))
        claim=one(db,'SELECT * FROM target_claims WHERE plan=?',(x['plan'],))
        node=one(db,'SELECT * FROM domains WHERE node=?',(p['target_node'],)) if p else None
        capacity=one(db,'SELECT * FROM target_capacity WHERE node=?',(p['target_node'],)) if p else None
        hold=one(db,'SELECT * FROM disruption_holds WHERE id=?',(p['hold'],)) if p else None
        if not p or p['status']!='pending' or not claim or not node or node['status']!='active' or node['uid']!=claim['node_uid']:
            return {'decision':'ack_denied'}
        if not hold or hold['status']!='active' or not capacity or capacity['generation']!=claim['capacity_generation'] or capacity['slots']<=capacity['used']:
            return {'decision':'ack_capacity_or_budget_stale'}
        db.execute('INSERT INTO move_receipts VALUES(?,?,?,?,?,?)',(x['id'],p['id'],x['replica'],x['uid'],int(x['ready']),'ready' if x['ready'] else 'waiting'))
        if not x['ready']:return {'decision':'target_not_ready'}
        db.execute('INSERT INTO replicas VALUES(?,?,?,?,?,?,?,?)',(x['replica'],p['service'],x['uid'],p['target_node'],node['uid'],1,1,'active'))
        db.execute("UPDATE replicas SET status='retired' WHERE id=?",(p['source'],))
        db.execute('UPDATE target_capacity SET used=used+1 WHERE node=?',(p['target_node'],))
        db.execute("UPDATE move_plans SET status='done' WHERE id=?",(p['id'],))
        db.execute("UPDATE disruption_holds SET status='released' WHERE id=?",(p['hold'],))
        return {'decision':'move_complete'}
    return {'decision':'unknown_operation'}

MAX_SKEW=1

def _plan_gates(db,x):
    """Re-read node generations, remaining capacity and hold on current state."""
    snap=one(db,"SELECT * FROM topology_snapshots WHERE service=? ORDER BY rowid DESC LIMIT 1",(x['service'],))
    hold=one(db,'SELECT * FROM disruption_holds WHERE id=?',(x['hold'],))
    target=one(db,'SELECT * FROM domains WHERE node=?',(x['target_node'],))
    source=one(db,'SELECT * FROM replicas WHERE id=?',(x['source'],))
    capacity=one(db,'SELECT * FROM target_capacity WHERE node=?',(x['target_node'],))
    if not snap or snap['status']!='imbalanced' or not hold or hold['status']!='active' or hold['source_replica']!=x['source'] or not target or target['status']!='active' or not source or source['service']!=x['service']:
        return {'decision':'plan_denied'}
    src_node=one(db,'SELECT * FROM domains WHERE node=?',(source['node'],))
    if not src_node or src_node['status']!='active':return {'decision':'plan_denied'}
    other=one(db,"SELECT COUNT(*) n FROM move_plans WHERE target_node=? AND status='pending'",(x['target_node'],))['n']
    if not capacity or capacity['status']!='active' or capacity['slots']-capacity['used']-other<=0:return {'decision':'target_full'}
    return {'hold':hold,'target':target,'source':source,'src_node':src_node,'capacity':capacity}

def _record_cases(db,plan_id,cases):
    for c in cases:
        encoded=json.dumps(c['assignments'])
        db.execute('INSERT INTO linked_attribution_cases VALUES(?,?,?,?,?,?,?,?)',
                   (plan_id+'|'+encoded,plan_id,encoded,json.dumps(c['before_zones']),
                    json.dumps(c['after_zones']),c['before_skew'],c['after_skew'],
                    'counterexample' if c['fails'] else 'feasible'))

def _write_plan(db,x,gates,evidence):
    target=gates['target']
    db.execute('INSERT INTO move_plans VALUES(?,?,?,?,?,?)',(x['id'],x['service'],x['source'],target['node'],gates['hold']['id'],'pending'))
    db.execute('INSERT INTO target_claims VALUES(?,?,?,?,?,?)',(x['claim'],x['id'],target['node'],target['uid'],gates['capacity']['generation'],'active'))
    db.execute('INSERT INTO linked_plan_attestations VALUES(?,?,?,?,?)',
               (x['id'],evidence.get('attestation',''),evidence.get('zone',''),
                json.dumps(evidence['assignments']),evidence['status']))

def _linked_move_plan(db,x):
    delegation=x.get('delegation','conservative')
    assignments,conflicts=topology.feasible_attributions(db,x['service'])
    if conflicts:
        # Empty feasible set: the universal check must never vacuously pass.
        return {'decision':'attribution_conflict','conflict_groups':conflicts}
    evidence={'attestation':'','zone':'','assignments':assignments[0],'status':'conservative'}
    if delegation=='witness':
        evidence=_attested_assignment(db,x)
        if evidence is None:return {'decision':'witness_invalid'}
        chosen=[a for a in assignments if all(a.get(g)==z for g,z in evidence['assignments'].items())]
        if not chosen:return {'decision':'witness_invalid'}
    elif delegation!='conservative':
        return {'decision':'plan_denied'}
    else:
        chosen=assignments
    gates=_plan_gates(db,x)
    if 'decision' in gates:return gates
    source=gates['source'];target=gates['target']
    cases=[]
    for assignment in chosen:
        # Before and after are always derived from the SAME concrete attribution.
        c=topology.evaluate_move(db,x['service'],source['node'],target['node'],assignment)
        c['fails']=not c['cross_domain'] or not (c['after_skew']<c['before_skew']) or c['after_skew']>MAX_SKEW
        cases.append(c)
    bad=[c for c in cases if c['fails']]
    if bad:
        # Persist the concrete deteriorating branch (e.g. 1:3 -> 0:4); no claim
        # is issued and the plan row is never written.
        _record_cases(db,x['id'],cases)
        return {'decision':'witness_rejected' if delegation=='witness' else 'move_denied_attribution','counterexamples':bad}
    _record_cases(db,x['id'],cases)
    _write_plan(db,x,gates,evidence)
    out={'decision':'move_planned',
         'attributions':[{'assignments':c['assignments'],'before_zones':c['before_zones'],'after_zones':c['after_zones'],'before_skew':c['before_skew'],'after_skew':c['after_skew']} for c in cases]}
    if delegation=='witness':
        out['attestation']=evidence['attestation']
        out['zone']=evidence['zone']
    return out

def _attested_assignment(db,x):
    """Validate a device-shift attestation before narrowing the feasible set.

    The attestation must be active, name the group's current generation, cover
    every member node with that node's current UID, and the attested zone must
    still be a feasible assignment. Registered field-witness evidence never
    narrows a conservative plan; an explicitly cited attestation does, and only
    after all of these checks pass.
    """
    att=one(db,"SELECT * FROM zone_attestations WHERE id=? AND status='active'",(x.get('attestation',''),))
    if not att:return None
    grp=one(db,"SELECT * FROM linked_zone_groups WHERE id=? AND status='active'",(att['grp'],))
    if not grp or grp['generation']!=att['group_generation']:return None
    members={m['node']:m['uid'] for m in rows(db,'SELECT * FROM linked_zone_members WHERE grp=?',(att['grp'],))}
    covered=json.loads(att['members'])
    if not covered or {m['node'] for m in covered}!=set(members):return None
    for m in covered:
        if m['node'] not in members or m.get('uid')!=members[m['node']]:return None
    if att['zone'] not in json.loads(grp['zones']):return None
    return {'attestation':att['id'],'zone':att['zone'],
            'assignments':{att['grp']:att['zone']},'status':'attested'}
