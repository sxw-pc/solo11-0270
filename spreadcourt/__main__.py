import argparse,json
from pathlib import Path
from .store import connect,run,replay,rows
from . import MODULES

def main():
    p=argparse.ArgumentParser()
    p.add_argument('command',choices=[*MODULES,'demo','replay','report'])
    p.add_argument('--db',default='demo.sqlite')
    p.add_argument('--target-db',action='append',default=[],metavar='[NAME=]PATH')
    p.add_argument('--fixture')
    p.add_argument('--op')
    p.add_argument('--input')
    a=p.parse_args()
    if a.command=='replay':
        result=replay(a.db)
    else:
        db=connect(a.db)
        if a.command=='report':result=rows(db,'SELECT * FROM events ORDER BY seq')
        elif a.command=='demo':
            result=[]
            for path in [Path('fixtures')/'path.json']:
                for item in json.loads(path.read_text(encoding='utf-8')):
                    result.append({'command':item['command'],'result':run(db,item['command'],item['input'])})
        else:
            if a.fixture: commands=json.loads(Path(a.fixture).read_text(encoding='utf-8'))
            elif a.input: commands=[json.loads(a.input)]
            else:p.error('provide --fixture or --input')
            if a.op:
                for x in commands:x['op']=a.op
            dbs={'source':db}
            for spec in a.target_db:
                name,path=(spec.split('=',1) if '=' in spec else ('target',spec))
                dbs[name]=connect(path)
            unknown={x['db'] for x in commands if 'db' in x}-set(dbs)
            if unknown:p.error('fixture names unwired databases: '+', '.join(sorted(unknown)))
            try:
                result=[run(dbs[x['db']],x['command'],x['input']) if 'db' in x else run(db,x['command'],x['input']) for x in commands]
            finally:
                for name,other in dbs.items():
                    if name!='source':other.close()
        db.close()
    print(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True))
    if a.command=='replay' and not result['verified']:raise SystemExit(2)

if __name__=='__main__':main()
