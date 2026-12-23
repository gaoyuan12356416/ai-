import unittest
from unittest.mock import patch,Mock
import check_two_ad_pages_1223 as c
import grant_913 as g
import schedule_913 as q
import grant_rotation as rot

class Trial(unittest.TestCase):
    def setUp(self):
        self.mark={'at':c.BLOCK,'reason':c.ERROR}
        self.s=dict(phase='cooldown',blocked_at=c.BLOCK,next=c.BLOCK+180000,last_write=c.BLOCK-5,
                    jobs={p:dict(status='ready') for p in c.PAGES.values()},
                    ad_scope={'extra':list(c.PAGES.values()),'shared':[]})
        self.r=dict(result=c.ERROR,at=1797959368,before=[],desired=['MODERATE'],
                    writer='1',operator='1',graph_user=c.TARGETS['1'].graph,system_user=c.TARGETS['1'].member,
                    business=g.BM)
        for m in (patch.object(rot,'validate_scope',return_value=set(c.PAGES.values())|{c.SYSTEM_PAGE}),
                  patch.object(q,'PAUSE',Mock(exists=Mock(return_value=False)))):
            m.start()
            self.addCleanup(m.stop)

    def test_bounded(self):
        for a,p in c.PAGES.items():
            prior=self.r if a=='1' else None
            c.eligible(self.s,a,p,prior,self.mark,c.BLOCK+800)
            for prev,mark,now in ((dict(self.r,result='unknown'),self.mark,c.BLOCK+700),
                (prior,dict(self.mark,at=c.BLOCK+1),c.BLOCK+700),(prior,self.mark,c.UNTIL)):
                with self.assertRaises(g.Failure):c.eligible(self.s,a,p,prev,mark,now)
            with self.assertRaises(g.Failure):c.eligible(self.s,a,'99999',prior,self.mark,c.BLOCK+800)

    def test_one_new_system_recipient_with_available_admin(self):
        p=c.SYSTEM_PAGE
        self.s.update(blocked_at=c.SECOND_BLOCK,last_write=1798018608)
        self.s[c.TAG]=dict(c.PAGES)
        self.s['ad_scope']['extra'].append(p)
        self.s['jobs'][p]=dict(status='ready')
        mark=dict(at=c.SECOND_BLOCK,reason=c.ERROR)
        with patch.object(q,'previous',side_effect=lambda page:
           dict(confirmed=True,writer='248',observed=['MODERATE'],probe={'read_ok':True})
           if page==c.PAGES['248'] else self.r):
            c.eligible(self.s,'913',p,None,mark,c.SECOND_BLOCK+400)
            self.assertEqual(c.sender('913'),'248')
            with self.assertRaises(g.Failure):c.eligible(self.s,'913',p,self.r,mark,c.SECOND_BLOCK+400)
            with self.assertRaises(g.Failure):c.eligible(self.s,'913',c.PAGES['1'],None,mark,c.SECOND_BLOCK+400)

    def test_same_actor_once_and_no_release(self):
        a='248'
        page=c.PAGES[a]
        sessions={'1':Mock(),'177':Mock()}
        with patch.object(q,'previous',return_value=None),patch.object(g,'read',side_effect=lambda path:
           self.s if path==q.STATE else self.mark),patch.object(c.ads,'posts',return_value=('id',)), \
           patch.object(g,'ts',return_value=c.BLOCK+500),patch.object(g,'atomic'), \
           patch.object(c.ads,'missing',return_value=True),patch.object(g,'pair',return_value=[]), \
           patch.object(g,'assign',return_value=True) as send,patch.object(q,'save'),patch.object(q,'log'), \
           patch.object(q,'check_result') as check,patch.object(c.time,'sleep'):
            c.submit(self.s,sessions,a,page,None,('id',))
            self.assertEqual(self.s['phase'],'cooldown')
            self.assertEqual(self.s['next'],c.BLOCK+180000)
            send.assert_called_once_with(sessions['177'],page,['MODERATE'],c.TARGETS[a].member)
            self.assertTrue(check.call_args.kwargs['ad'])
            with self.assertRaises(g.Failure):c.submit(self.s,sessions,a,page,None,('id',))
            self.assertEqual(send.call_count,1)
