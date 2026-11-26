from .store import one,rows
SCHEMA='''
CREATE TABLE IF NOT EXISTS domains(node TEXT PRIMARY KEY,uid TEXT,zone TEXT,generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS replicas(id TEXT PRIMARY KEY,service TEXT,uid TEXT,node TEXT,node_uid TEXT,ready INTEGER,generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS topology_snapshots(id TEXT PRIMARY KEY,service TEXT,zones TEXT,skew INTEGER,status TEXT);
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
        return {'decision':'rebalance_needed' if skew>x['max_skew'] else 'spread_satisfied','skew':skew}
    if x['op']=='domain-fail':
        n=one(db,'SELECT * FROM domains WHERE node=?',(x['node'],))
        if not n:return {'decision':'unknown_domain'}
        db.execute("UPDATE domains SET status='failed' WHERE node=?",(x['node'],))
        db.execute("UPDATE topology_snapshots SET status='review' WHERE service IN (SELECT service FROM replicas WHERE node=?)",(x['node'],))
        return {'decision':'domain_failed'}
    return {'decision':'unknown_operation'}
