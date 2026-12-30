import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import board
import report as r


class Revenue(unittest.TestCase):
    def setUp(self):
        t = 20500*r.DAY+100
        self.w = dict(start=t, end=t+604800)
        self.visits = {'v1': ('A',t), 'v2': ('B',t), 'v3': ('B',t+r.DAY)}
        links = {'xa':('v1','12','2310',t), 'xb':('v2','12','2310',t),
                 'xc':('v3','12','2310',t+r.DAY)}
        self.ledger = self.visits, links, {(20500,'A'):2, (20500,'B'):1, (20501,'B'):1}
        self.profile = {v:(a,at//r.DAY,'2310','ios','testDP') for v,(a,at) in self.visits.items()}
        install = dict(tag='xa',user='user-secret',site='2310',cid='12',type='install',
                       kind='install',first=t+1,ts=t+1,amount=0)
        pay = dict(install,kind='af_purchase',ts=t+7,amount=100000)
        nextpay = dict(pay,ts=t+r.DAY+1)
        delayed = dict(install,first=t+r.DAY+3,ts=t+r.DAY+3,user='late-user')
        web = dict(tag='xb',users=1,n=1,i=200000,a=0,p=1)
        self.days = {20500:([install,pay,dict(pay,ts=t+9)], [web]),
                     20501:([nextpay,dict(nextpay,kind='refund',amount=-10000),
                        delayed,dict(delayed,kind='ad_revenue',amount=30000,ts=t+r.DAY+4)],
                        [dict(web,i=50000),dict(web,tag='xc',i=60000,a=10000)])}
        self.facts = []
        self.snap = r.evaluate(self.w,20501,self.ledger,self.days,self.facts)

    def test_income_and_conservation(self):
        rows = board.aggregate(self.snap,self.facts,self.profile)
        agg = {(d,arm,cohort): dict(zip(board.FIELDS,vals)) for d,arm,cohort,*rest in rows for vals in [rest[3:]]}
        a0,a1 = agg[0,'A',0],agg[1,'A',0]
        self.assertEqual((a0['p'],a0['paid'],a0['firstPaid']), (2,1,1))
        self.assertEqual((a1['paid'],a1.get('firstPaid',0),a1['refund']), (1,0,-10000))
        self.assertEqual(a1['fa'],30000)  # A later installation is fresh but not enrollment D0
        self.assertEqual(agg[1,'B',0].get('fi',0),0)  # Second DNU on a known key
        self.assertEqual(agg[1,'B',1]['fi'],60000)
        self.assertEqual(self.snap['A']['income'],330000*55)
        self.assertEqual(self.snap['B']['income'],320000*80)
        self.assertEqual(self.snap['days'][r.iso(20501)]['A']['fresh'],30000)
        self.assertEqual(self.snap['days'][r.iso(20501)]['B']['fresh'],70000)
        self.assertEqual(r.evaluate(self.w,20501,self.ledger,self.days),self.snap)
        msg = r.compose(self.snap)
        self.assertIn('当日纯新增分成 1.65，此前新增贡献 5.50，当日合计 7.15',msg)
        self.assertIn('估算）分成 5.60，此前新增贡献 4.00',msg)
        self.assertIn(r.URL,msg)
        with self.assertRaises(ValueError):
            board.aggregate(self.snap,self.facts[:-1],self.profile)

    def test_correction_is_not_another_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            d0 = r.evaluate(self.w,20500,({'v1':self.visits['v1'],'v2':self.visits['v2']},
                                         *self.ledger[1:]),self.days)
            d0['A']['i']-=100000
            d0['days'][r.iso(20500)]['A']['i']-=100000
            r.save(root/(r.iso(20500)+'.json'),d0)
            a = board.archive(self.snap,root)
            self.assertEqual(a[r.iso(20500)]['A'][0],[100000,0])
            self.assertNotIn(r.iso(20501),a)
            self.assertEqual(self.snap['days'][r.iso(20501)]['A']['i'],100000)

    def test_only_aggregates_and_keep_on_failure(self):
        evil = '</script><script>alert(1)</script>'
        with tempfile.TemporaryDirectory() as tmp, patch('board.enrollments',return_value=self.profile), \
                patch('board.titles',return_value={'testDP':(evil,'en')}):
            root=Path(tmp)
            with patch.object(r,'OUT',root):
                self.assertTrue(board.publish(self.snap,self.facts,10,root))
                out=root/'index.html'
                html=out.read_text(encoding='utf-8')
                for key in ('late-user','user-secret',evil,'/*SNAPSHOT*/','/*LOGIC*/'):
                    self.assertNotIn(key,html)
                data=json.loads(html.split('type="application/json">')[1].split('</script>')[0])
                self.assertEqual(data['titles']['testDP'][0],evil)
                incomplete=copy.deepcopy(self.snap)
                incomplete['missing']=['H5']
                self.assertFalse(board.publish(incomplete,[],11,root))
                self.assertEqual(out.read_text(encoding='utf-8'),html)

    def test_no_work_after_observation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            r.save(path/'schedule.json',self.w)
            with patch.object(r,'SLOT',path/'schedule.json'),patch.object(r,'STOP',path/'stop'), \
                    patch.object(r,'compute') as compute:
                board.refresh(self.w['end']+8*r.DAY,path)
                compute.assert_not_called()


if __name__=='__main__':
    unittest.main()
