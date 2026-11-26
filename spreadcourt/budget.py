from .store import one
SCHEMA='''
CREATE TABLE IF NOT EXISTS service_contracts(service TEXT PRIMARY KEY,min_available INTEGER,max_parallel INTEGER);
CREATE TABLE IF NOT EXISTS disruption_holds(id TEXT PRIMARY KEY,service TEXT,source_replica TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS availability_cases(id TEXT PRIMARY KEY,service TEXT,ready INTEGER,held INTEGER,status TEXT);
'''
def handle(db,x):
    if x['op']=='contract':
        if x['min_available']<1 or x['max_parallel']<1:return {'decision':'invalid_contract'}
        db.execute('INSERT INTO service_contracts VALUES(?,?,?) ON CONFLICT(service) DO UPDATE SET min_available=excluded.min_available,max_parallel=excluded.max_parallel',(x['service'],x['min_available'],x['max_parallel']))
        return {'decision':'contract_active'}
    if x['op']=='availability-hold':
        c=one(db,'SELECT * FROM service_contracts WHERE service=?',(x['service'],))
        r=one(db,'SELECT * FROM replicas WHERE id=?',(x['source'],))
        ready=one(db,"SELECT COUNT(*) n FROM replicas r JOIN domains d ON d.node=r.node AND d.uid=r.node_uid WHERE r.service=? AND r.ready=1 AND r.status='active' AND d.status='active'",(x['service'],))['n']
        held=one(db,"SELECT COUNT(*) n FROM disruption_holds WHERE service=? AND status='active'",(x['service'],))['n']
        if not c or not r or r['service']!=x['service'] or not r['ready'] or ready-held<=c['min_available'] or held>=c['max_parallel']:
            return {'decision':'availability_denied','ready':ready,'held':held}
        db.execute('INSERT INTO disruption_holds VALUES(?,?,?,?)',(x['id'],x['service'],x['source'],'active'))
        db.execute('INSERT INTO availability_cases VALUES(?,?,?,?,?)',(x['case'],x['service'],ready,held+1,'held'))
        return {'decision':'availability_held'}
    if x['op']=='budget-release':
        h=one(db,'SELECT * FROM disruption_holds WHERE id=?',(x['hold'],))
        if not h or h['status']!='active':return {'decision':'release_denied'}
        db.execute("UPDATE disruption_holds SET status='released' WHERE id=?",(h['id'],))
        return {'decision':'budget_released'}
    return {'decision':'unknown_operation'}
