import json
from .store import one,rows
SCHEMA='''
CREATE TABLE IF NOT EXISTS domains(node TEXT PRIMARY KEY,uid TEXT,zone TEXT,generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS replicas(id TEXT PRIMARY KEY,service TEXT,uid TEXT,node TEXT,node_uid TEXT,ready INTEGER,generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS topology_snapshots(id TEXT PRIMARY KEY,service TEXT,zones TEXT,skew INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS linked_zone_groups(id TEXT PRIMARY KEY,service TEXT,zones TEXT,generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS linked_zone_members(grp TEXT,node TEXT,uid TEXT,PRIMARY KEY(grp,node));
CREATE TABLE IF NOT EXISTS zone_attestations(id TEXT PRIMARY KEY,grp TEXT,zone TEXT,group_generation INTEGER,members TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS linked_skew_cases(id TEXT PRIMARY KEY,snapshot TEXT,assignments TEXT,zones TEXT,skew INTEGER,status TEXT);
'''
def handle(db,x):
    if x['op']=='domain-register':
        old=one(db,'SELECT * FROM domains WHERE node=?',(x['node'],))
        if old and x['generation']<=old['generation']:return {'decision':'stale_domain'}
        db.execute('INSERT INTO domains VALUES(?,?,?,?,?) ON CONFLICT(node) DO UPDATE SET uid=excluded.uid,zone=excluded.zone,generation=excluded.generation,status=excluded.status',(x['node'],x['uid'],x['zone'],x['generation'],'active'))
        if old and old['uid']!=x['uid']:db.execute("UPDATE replicas SET status='stale' WHERE node=? AND node_uid<>?",(x['node'],x['uid']))
        return {'decision':'domain_recorded'}
    if x['op']=='replica-observe':
        node=one(db,'SELECT * FROM domains WHERE node=?',(x['node'],))
        old=one(db,'SELECT * FROM replicas WHERE id=?',(x['id'],))
        if not node or node['status']!='active' or node['uid']!=x['node_uid'] or old and x['generation']<=old['generation']:
            return {'decision':'replica_denied'}
        db.execute('INSERT INTO replicas VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET uid=excluded.uid,node=excluded.node,node_uid=excluded.node_uid,ready=excluded.ready,generation=excluded.generation,status=excluded.status',(x['id'],x['service'],x['uid'],x['node'],node['uid'],int(x['ready']),x['generation'],'active'))
        return {'decision':'replica_observed'}
    if x['op']=='skew-evaluate':
        nodes=rows(db,"SELECT * FROM domains WHERE status='active'")
        counts={n['zone']:0 for n in nodes}
        for r in rows(db,"SELECT r.*,d.zone FROM replicas r JOIN domains d ON d.node=r.node AND d.uid=r.node_uid WHERE r.service=? AND r.ready=1 AND r.status='active' AND d.status='active'",(x['service'],)):
            counts[r['zone']]+=1
        if len(counts)<2:return {'decision':'insufficient_domains'}
        skew=max(counts.values())-min(counts.values())
        db.execute('INSERT INTO topology_snapshots VALUES(?,?,?,?,?)',(x['id'],x['service'],str(sorted(counts.items())),skew,'imbalanced' if skew>x['max_skew'] else 'balanced'))
        result={'decision':'rebalance_needed' if skew>x['max_skew'] else 'spread_satisfied','skew':skew}
        groups=linked_groups(db,x['service'])
        if groups:
            assignments,conflicts=feasible_attributions(db,x['service'])
            if conflicts:
                result['attribution_conflict']=conflicts
            else:
                cases=[]
                for assignment in assignments:
                    dist=distribution(db,x['service'],assignment)
                    case_skew=max(dist.values())-min(dist.values())
                    encoded=json.dumps(assignment,sort_keys=True,ensure_ascii=False)
                    db.execute('INSERT INTO linked_skew_cases VALUES(?,?,?,?,?,?)',(x['id']+'|'+encoded,x['id'],encoded,json.dumps(dist,ensure_ascii=False),case_skew,'feasible'))
                    cases.append({'assignments':assignment,'zones':_pairs(dist),'skew':case_skew})
                result['attributions']=cases
                result['worst_skew']=max(c['skew'] for c in cases)
        return result
    if x['op']=='domain-fail':
        n=one(db,'SELECT * FROM domains WHERE node=?',(x['node'],))
        if not n:return {'decision':'unknown_domain'}
        db.execute("UPDATE domains SET status='failed' WHERE node=?",(x['node'],))
        db.execute("UPDATE topology_snapshots SET status='review' WHERE service IN (SELECT service FROM replicas WHERE node=?)",(x['node'],))
        return {'decision':'domain_failed'}
    if x['op']=='link-register':
        return _link_register(db,x)
    if x['op']=='attest-register':
        return _attest_register(db,x)
    return {'decision':'unknown_operation'}

def _link_register(db,x):
    nodes=x['nodes'];zones=x['zones']
    if not nodes or len(nodes)!=len(set(nodes)) or not zones or len(zones)!=len(set(zones)):
        return {'decision':'link_denied'}
    active={d['node']:d for d in rows(db,"SELECT * FROM domains WHERE status='active'")}
    known_zones={d['zone'] for d in active.values()}
    if any(n not in active for n in nodes) or any(z not in known_zones for z in zones):
        return {'decision':'link_denied'}
    old=one(db,'SELECT * FROM linked_zone_groups WHERE id=?',(x['id'],))
    if old and x['generation']<=old['generation']:return {'decision':'stale_link'}
    db.execute('INSERT INTO linked_zone_groups VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET service=excluded.service,zones=excluded.zones,generation=excluded.generation,status=excluded.status',(x['id'],x['service'],json.dumps(sorted(zones),ensure_ascii=False),x['generation'],'active'))
    db.execute('DELETE FROM linked_zone_members WHERE grp=?',(x['id'],))
    db.executemany('INSERT INTO linked_zone_members VALUES(?,?,?)',[(x['id'],n,active[n]['uid']) for n in nodes])
    return {'decision':'link_recorded','group':x['id'],'zones':sorted(zones),'generation':x['generation']}

def _attest_register(db,x):
    g=one(db,"SELECT * FROM linked_zone_groups WHERE id=? AND status='active'",(x['group'],))
    if not g or x['zone'] not in json.loads(g['zones']):return {'decision':'attest_denied'}
    member_nodes={m['node'] for m in rows(db,'SELECT node FROM linked_zone_members WHERE grp=?',(x['group'],))}
    members=x.get('members',[])
    if not members or any(m['node'] not in member_nodes for m in members):return {'decision':'attest_denied'}
    db.execute('INSERT INTO zone_attestations VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET grp=excluded.grp,zone=excluded.zone,group_generation=excluded.group_generation,members=excluded.members,status=excluded.status',(x['id'],x['group'],x['zone'],x['group_generation'],json.dumps(members,sort_keys=True,ensure_ascii=False),'active'))
    return {'decision':'attest_recorded','attestation':x['id'],'group':x['group'],'zone':x['zone']}

def linked_groups(db,service):
    out=[]
    for g in rows(db,"SELECT * FROM linked_zone_groups WHERE service=? AND status='active' ORDER BY id",(service,)):
        members=rows(db,'SELECT * FROM linked_zone_members WHERE grp=? ORDER BY node',(g['id'],))
        out.append({'id':g['id'],'zones':json.loads(g['zones']),'generation':g['generation'],'members':members})
    return out

def feasible_attributions(db,service):
    """Enumerate every joint zone assignment allowed by the registered groups.

    Returns (assignments, conflict_groups). An empty assignments list paired
    with conflict groups means the feasible set is empty — callers must deny
    rather than treat the universal check as vacuously satisfied.
    """
    groups=linked_groups(db,service)
    if not groups:return [],[]
    domains={d['node']:d for d in rows(db,"SELECT * FROM domains WHERE status='active'")}
    gmap={g['id']:g for g in groups}
    covering={}
    conflicts=set()
    for g in groups:
        for m in g['members']:
            d=domains.get(m['node'])
            if not d or d['uid']!=m['uid']:conflicts.add(g['id'])
            covering.setdefault(m['node'],[]).append(g['id'])
    for node,gids in covering.items():
        if len(gids)<2:continue
        shared=set(gmap[gids[0]]['zones'])
        for gid in gids[1:]:shared&=set(gmap[gid]['zones'])
        if not shared:
            for i in range(len(gids)):
                for j in range(i+1,len(gids)):
                    if not (set(gmap[gids[i]]['zones'])&set(gmap[gids[j]]['zones'])):
                        conflicts.add(gids[i]);conflicts.add(gids[j])
    if conflicts:return [],sorted(conflicts)
    assignments=[{}]
    for g in groups:
        assignments=[dict(a,**{g['id']:z}) for a in assignments for z in g['zones']]
    def coherent(a):
        return all(len({a[gid] for gid in gids})==1 for gids in covering.values() if len(gids)>1)
    return [a for a in assignments if coherent(a)],[]

def node_zone_map(db,service,assignment):
    groups={g['id']:g for g in linked_groups(db,service)}
    nz={d['node']:d['zone'] for d in rows(db,"SELECT * FROM domains WHERE status='active'")}
    for gid,zone in assignment.items():
        for m in groups[gid]['members']:nz[m['node']]=zone
    return nz

def distribution(db,service,assignment=None):
    """Ready-replica zone counts under one concrete attribution."""
    assignment=assignment or {}
    nz=node_zone_map(db,service,assignment)
    counts={d['zone']:0 for d in rows(db,"SELECT * FROM domains WHERE status='active'")}
    for r in rows(db,"SELECT r.* FROM replicas r JOIN domains d ON d.node=r.node AND d.uid=r.node_uid WHERE r.service=? AND r.ready=1 AND r.status='active' AND d.status='active'",(service,)):
        zone=nz.get(r['node'])
        if zone is not None:counts[zone]=counts.get(zone,0)+1
    return dict(sorted(counts.items()))

def _skew(counts):return max(counts.values())-min(counts.values())

def _pairs(counts):return [[z,n] for z,n in sorted(counts.items())]

def evaluate_move(db,service,source_node,target_node,assignment):
    """Derive before/after distributions under the SAME attribution.

    The move is counted as source zone minus one, target zone plus one; mixing
    the before view of one attribution with the after view of another is
    impossible because both are computed from one assignment.
    """
    nz=node_zone_map(db,service,assignment)
    before=distribution(db,service,assignment)
    src_zone=nz.get(source_node);tgt_zone=nz.get(target_node)
    after=dict(before)
    if src_zone is not None:after[src_zone]-=1
    if tgt_zone is not None:after[tgt_zone]=after.get(tgt_zone,0)+1
    after=dict(sorted(after.items()))
    return {'assignments':dict(sorted(assignment.items())),
            'before_zones':_pairs(before),'after_zones':_pairs(after),
            'before_skew':_skew(before),'after_skew':_skew(after),
            'cross_domain':src_zone!=tgt_zone}
