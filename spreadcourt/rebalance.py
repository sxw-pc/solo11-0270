from .store import one
SCHEMA='''
CREATE TABLE IF NOT EXISTS move_plans(id TEXT PRIMARY KEY,service TEXT,source TEXT,target_node TEXT,hold TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS target_claims(id TEXT PRIMARY KEY,plan TEXT,node TEXT,node_uid TEXT,capacity_generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS move_receipts(id TEXT PRIMARY KEY,plan TEXT,replica TEXT,uid TEXT,ready INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS target_capacity(node TEXT PRIMARY KEY,slots INTEGER,used INTEGER,generation INTEGER,status TEXT);
'''
def handle(db,x):
    if x['op']=='target-capacity':
        n=one(db,'SELECT * FROM domains WHERE node=?',(x['node'],))
        old=one(db,'SELECT * FROM target_capacity WHERE node=?',(x['node'],))
        if not n or n['status']!='active' or x['slots']<x['used'] or (old and x['generation']<=old['generation']):return {'decision':'capacity_denied'}
        db.execute('INSERT INTO target_capacity VALUES(?,?,?,?,?) ON CONFLICT(node) DO UPDATE SET slots=excluded.slots,used=excluded.used,generation=excluded.generation,status=excluded.status',(x['node'],x['slots'],x['used'],x['generation'],'active'))
        return {'decision':'capacity_recorded'}
    if x['op']=='move-plan':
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
