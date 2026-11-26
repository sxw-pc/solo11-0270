import json,tempfile,unittest
from pathlib import Path
import spreadcourt
from spreadcourt.store import connect,run,replay,one,rows

ROOT=Path(__file__).resolve().parents[1]
class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'db.sqlite';self.db=connect(str(self.path))
    def tearDown(self):self.db.close();self.tmp.cleanup()
    def feed(self,name):
        commands=json.loads((ROOT/'fixtures'/name).read_text(encoding='utf-8'))
        return [run(self.db,v['command'],v['input']) for v in commands]
    def test_end_to_end_persists_independent_decisions(self):
        result=self.feed('path.json')
        self.assertGreaterEqual(len(result),10)
        self.assertEqual(one(self.db,"SELECT status FROM move_plans WHERE id='plan'")['status'],'done')
        self.assertEqual(one(self.db,"SELECT status FROM replicas WHERE id='r1'")['status'],'retired')
    def test_failure_changes_result_without_erasing_prior_state(self):
        results=self.feed('path.json')
        self.assertIn('insufficient_domains',[r['decision'] for r in results])
        self.assertTrue(rows(self.db,'SELECT * FROM events'))
    def test_replay_and_event_conflict(self):
        self.feed('path.json')
        event=json.loads((ROOT/'fixtures'/'path.json').read_text(encoding='utf-8'))[0]
        self.assertEqual(run(self.db,event['command'],event['input']),json.loads(one(self.db,'SELECT result FROM events WHERE event_id=?',(event['input']['event_id'],))['result']))
        changed=dict(event['input'],op='changed')
        self.assertEqual(run(self.db,event['command'],changed)['decision'],'event_identity_conflict')
        report=replay(str(self.path))
        self.assertTrue(report['verified'],report['divergences'])
    def test_six_fixtures_are_runnable(self):
        for command in ['topology', 'budget', 'rebalance']:
            for kind in ('normal','failure'):
                with self.subTest(command=command,kind=kind):
                    db=connect(':memory:')
                    for v in json.loads((ROOT/'fixtures'/f'{command}_{kind}.json').read_text(encoding='utf-8')):
                        run(db,v['command'],v['input'])
                    self.assertGreaterEqual(one(db,'SELECT COUNT(*) n FROM events')['n'],1)
                    db.close()
    def test_module_origin(self):
        self.assertEqual(Path(spreadcourt.__file__).resolve().parents[1],ROOT)
    def test_target_capacity_and_readiness_both_gate_source_release(self):
        events=json.loads((ROOT/'fixtures'/'path.json').read_text(encoding='utf-8'))
        for event in events[:11]:run(self.db,event['command'],event['input'])
        plan=events[12]['input']
        self.assertEqual(run(self.db,'rebalance',dict(plan,event_id='no-capacity'))['decision'],'target_full')
        for event in events[11:14]:run(self.db,event['command'],event['input'])
        self.assertEqual(one(self.db,"SELECT status FROM replicas WHERE id='r1'")['status'],'active')
        self.assertEqual(one(self.db,"SELECT status FROM disruption_holds WHERE id='hold'")['status'],'active')
    def test_domain_failure_reopens_distribution_evidence(self):
        self.feed('path.json')
        self.assertEqual(one(self.db,"SELECT status FROM topology_snapshots WHERE id='skew'")['status'],'review')
    def test_capacity_generation_change_blocks_planned_ack(self):
        events=json.loads((ROOT/'fixtures'/'path.json').read_text(encoding='utf-8'))
        for event in events[:13]:run(self.db,event['command'],event['input'])
        self.assertEqual(run(self.db,'rebalance',{'event_id':'cap-shrink','op':'target-capacity','node':'b1','slots':1,'used':1,'generation':2})['decision'],'capacity_recorded')
        self.assertEqual(run(self.db,'rebalance',{'event_id':'ready-late','op':'move-ack','id':'ready-late','plan':'plan','replica':'r5','uid':'u5','ready':True})['decision'],'ack_capacity_or_budget_stale')
        self.assertEqual(one(self.db,"SELECT status FROM replicas WHERE id='r1'")['status'],'active')
    def test_released_hold_and_rebuilt_node_cannot_commit_old_move(self):
        events=json.loads((ROOT/'fixtures'/'path.json').read_text(encoding='utf-8'))
        for event in events[:13]:run(self.db,event['command'],event['input'])
        self.assertEqual(run(self.db,'budget',{'event_id':'release','op':'budget-release','hold':'hold'})['decision'],'budget_released')
        self.assertEqual(run(self.db,'rebalance',{'event_id':'ready-unfunded','op':'move-ack','id':'ready-unfunded','plan':'plan','replica':'r5','uid':'u5','ready':True})['decision'],'ack_capacity_or_budget_stale')
        self.assertEqual(run(self.db,'topology',{'event_id':'rebuild','op':'domain-register','node':'a1','uid':'na1-new','zone':'a','generation':2})['decision'],'domain_recorded')
        self.assertEqual(one(self.db,"SELECT status FROM replicas WHERE id='r1'")['status'],'stale')

print('module_file',spreadcourt.__file__)
