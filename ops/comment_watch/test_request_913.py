import unittest
from unittest.mock import patch
import request_913 as req
from request_913 import g,s,AT,PAGE,ERROR

class Bounds(unittest.TestCase):
    def test_pin(self):
        st=dict(mode='ai',blocked_at=AT,phase='cooldown',last_write=AT,next=AT+172800)
        r=dict(page=PAGE,system_user=g.USER,business=g.BM,at=1797845660,result=ERROR,
               confirmed=False,before=[],observed=[],desired=['MODERATE'])
        mark=dict(at=AT,reason=ERROR)
        with patch.object(g,'read',return_value=mark),patch.object(s,'PAUSE') as pause,patch.object(g,'ts',return_value=AT+80000):
            pause.exists.return_value=False
            req.eligible(st,PAGE,'913',[],r)
            for a,p,tasks,receipt in [('1',PAGE,[],r),('913','222',[],r),('913',PAGE,['MODERATE'],r),
                ('913',PAGE,[],dict(r,result='unknown')),('913',PAGE,[],dict(r,requested=True))]:
                with self.assertRaises(g.Failure):req.eligible(st,p,a,tasks,receipt)
            mark['after']=90000
            with self.assertRaises(g.Failure):req.eligible(st,PAGE,'913',[],r)
