import hashlib, html, json, os, re, sqlite3, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.parse import parse_qs, urlsplit
import report as r, split as s

def page(url):
    url=html.escape(url)
    return ('<meta content="0;url='+url+'"><link rel="canonical" href="'+url+'"><a href="'+url+'">').encode()

class AB(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root=Path(td.name).resolve()
        self.reg=self.root/'reg.db'
        self.db=self.root/'db'
        self.t=20500*86400+100
        self.w={'start':self.t,'end':self.t+604800}
        self.path='/s2l/fb/12.html'
        normal=page('https://www.dramawavew2a.com/ads/101/2310/view?af_c_id=12&af_dp=ab')
        web=page('https://popsreel.com/series/ab/1?pixel_id=1&c=gyshemei&af_c_id=12')
        for file,b in [('public',normal),('public/alt',web)]:
            p=self.root/file/self.path[1:]
            p.parent.mkdir(parents=True)
            p.write_bytes(b)
        c=sqlite3.connect(self.reg)
        c.executescript("""CREATE TABLE links(identity,site,public,dp,alias);CREATE TABLE paths(path,identity,body_sha);
        CREATE TABLE meta(key);INSERT INTO links VALUES('x','2310','12','ab','12');""")
        c.execute('INSERT INTO paths VALUES(?,?,?)',(self.path,'x',hashlib.sha256(normal).hexdigest()))
        c.commit();c.close()
        s.init(self.db)
    def hit(self,arm,seed):
        doc=s.issue(arm,seed*32,'ios',self.path,self.t,self.db,self.root,self.reg)
        if doc is None:return
        url=html.unescape(re.search('href="([^"]+)"',doc.decode())[1])
        q=parse_qs(urlsplit(url).query)
        if arm=='A':
            self.assertEqual(q['af_c_id'],['12'])
            return q['af_adset'][0]
        return q['af_c_id'][0]
    def test_sticky_and_counts(self):
        a=self.hit('A','a');b=self.hit('B','b')
        self.assertEqual(self.hit('B','b'),b)
        self.assertNotEqual(self.hit('B','f'),b)
        self.assertRegex(a,'^-vd3-[a-f0-9]{24}$')
        self.assertRegex(b,'^[a-f0-9]{32}$')
        with self.assertRaises(ValueError):self.hit('B','a')
        visits,links,hits=r.ledger(20500,self.db)
        self.assertEqual((len(visits),len(links),hits[20500,'B']),(3,3,3))
        self.assertIsNone(s.issue('A','a'*32,'pc',self.path,self.t,self.db,self.root,self.reg))
        c=sqlite3.connect(self.reg);c.execute("INSERT INTO meta VALUES('mobo:x')");c.commit();c.close()
        self.assertIsNone(self.hit('B','d'))
    def test_maturation(self):
        a=self.hit('A','a'); b=self.hit('B','b')
        ledger=r.ledger(20510,self.db)
        install=dict(tag=a,user='u',site='2310',cid='12',type='install',kind='install',
                     first=self.t+1,ts=self.t+1,amount=0)
        pay=dict(install,kind='af_purchase',ts=self.t+9,amount=100000)
        def web(tag=b,n=1,amt=200000):return dict(tag=tag,users=n,n=1,i=amt,a=0,p=1)
        day0=([pay,install,dict(pay,first=self.t-1),dict(install,user='old',type='re-engagement'),
               dict(pay,type='re-attribution'),dict(pay,user='other'),dict(pay,cid='history')],
              [web(),web('history')])
        original=r.evaluate(self.w,20500,ledger,{20500:day0})
        self.assertEqual(original['A']['income'],5500000)
        self.assertEqual(original['B']['income'],16000000)
        self.assertEqual(original['paying_users'],1)
        self.assertEqual(original['A']['p'],1)
        self.assertEqual(original['filtered'],1)
        self.assertEqual(original,r.evaluate(self.w,20500,ledger,{20500:day0}))
        days={20500:(day0[0],[web(amt=220000)]),20501:([],[web(n=0,amt=10000)])}
        revised=r.evaluate(self.w,20501,ledger,days)
        self.assertEqual(revised['B']['income'],18400000)
        msg=r.compose(revised,original)
        self.assertIn('+1.60',msg)
        self.assertIn('18.40',msg)
        for d in range(20502,20508):days[d]=([],[web('unrelated')])
        days[20507]=([dict(pay,ts=self.t+604800)],[web()])
        late=r.evaluate(self.w,20507,ledger,days)
        self.assertEqual(late['B']['income'],18400000)
        self.assertEqual(late['A']['p'],1)
        self.assertIsNone(r.gap(r.evaluate(self.w,20502,ledger,{20500:day0})))
        unverified=r.evaluate(self.w,20500,ledger,{20500:(day0[0],[web(n=0)])})
        self.assertEqual(unverified['B']['income'],0)
        self.assertEqual(unverified['excluded']['h5_unknown'],200000)
        self.assertIsNone(r.gap(unverified))
        self.assertIn('当日转化和收入待核',r.compose(unverified))
        # Missing one arm on a new day must not cause a spurious loss stop.
        v,links,hits=ledger
        v=dict(v,second=('B',self.t+86400))
        partial=r.evaluate(self.w,20501,(v,links,hits),{20500:day0,20501:([],[web('history')])})
        self.assertIsNone(r.gap(partial))
        self.assertIn(r.iso(20501)+' H5',partial['missing'])
        partial=r.evaluate(self.w,20500,ledger,{20500:(day0[0],[dict(web(),invalid=1)])})
        self.assertIsNone(r.gap(partial))
        self.assertEqual(partial['B']['income'],0)
    def test_expire(self):
        with patch.object(s,'SLOT',self.root/'window'),patch.object(s,'STOP',self.root/'stop'):
            self.assertFalse(s.active(self.t))
            s.SLOT.write_text(json.dumps(self.w))
            self.assertFalse(s.active(self.t-1))
            self.assertTrue(s.active(self.t+604799))
            self.assertFalse(s.active(self.t+604800))
            s.STOP.touch()
            self.assertFalse(s.active(self.t))
    def test_delivery_window_and_loss(self):
        self.hit('A','a');self.hit('B','b')
        snap=r.evaluate(self.w,20500,r.ledger(20500,self.db),{})
        first=20501*86400+2*3600
        with patch.object(r,'OUT',self.root),patch.object(r,'SLOT',self.root/'config'),patch.object(r,'STOP',self.root/'stop'), \
             patch.object(r,'deliver',return_value='sample') as send,patch.object(r,'compute',return_value=snap) as calc, \
             patch('board.publish') as publish:
            r.SLOT.write_text(json.dumps(self.w))
            r.due(first-86400+1800)
            r.due(first+600)
            calc.assert_called_once_with(self.w,20500,[])
            self.assertFalse(send.called)
            self.assertFalse(r.STOP.exists())
            r.due(first+1800)
            self.assertEqual(send.call_count,1)
            self.assertEqual(send.call_args.args[0],r.iso(20500))
            self.assertIn('待补齐',send.call_args.args[1])
            r.due(first+1800+13*86400)
            self.assertIn('观察结束',send.call_args.args[1])
            r.due(first+1800+14*86400)
            self.assertEqual(send.call_count,2)
            with patch.object(r,'gap',return_value=-201):
                r.due(first+600+86400)
                self.assertTrue(r.STOP.is_file())
    def test_private_once(self):
        import requests
        target='ou_'+'f'*32
        with patch.dict(os.environ,TRIAL_OPEN_ID=target,TRIAL_BOT='test',FEISHU_APP_ID='test',
                        FEISHU_APP_SECRET='unused'),patch.object(r,'OUT',self.root),patch.object(requests,'post') as post:
            post.side_effect=[Mock(**{'json.return_value':dict(tenant_access_token='unused')}),
                              Mock(**{'json.return_value':dict(code=0,data={'message_id':'mock'})})]
            self.assertEqual(r.deliver('one','sample'),'sent')
            self.assertEqual(r.deliver('one','sample'),'already claimed')
            self.assertEqual(post.call_count,2)
            self.assertEqual(post.call_args[1]['params']['receive_id_type'],'open_id')
            self.assertEqual(post.call_args[1]['json']['receive_id'],target)
            post.side_effect=[Mock(**{'json.return_value':dict(tenant_access_token='unused')}),TimeoutError()]
            with self.assertRaises(TimeoutError):r.deliver('two','sample')
            self.assertEqual(r.deliver('two','sample'),'already claimed')
            self.assertEqual(post.call_count,4)
if __name__=='__main__':unittest.main()
