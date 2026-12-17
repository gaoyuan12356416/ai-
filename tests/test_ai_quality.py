import unittest
from datetime import datetime
from test_ai_cut_effects import payload, post, reports, sources, OWNER, ADMIN


def entry(i, mid, ai, views=10, clicks=2, **kwargs):
    extras = dict(second=36000, income={}, samples={'1':[views,1,1]},
                  clicks={'2026-12-15': clicks} if clicks is not None else None)
    extras.update(kwargs)
    return post(str(mid), i, '20261215_A' if ai else '', **extras)


def compare(*rows, actor=ADMIN, **options):
    data = payload(*rows)
    result = reports.report(data, {k:[v] for k,v in dict(mode='quality', **options).items()},
                            actor, datetime.fromisoformat('2026-12-16T16:01:00+08:00'))
    return {p['platform']:p for p in result['quality']}


class QualityTests(unittest.TestCase):
    def test_exact_scope_and_time_window(self):
        baseline = [entry(1,1,True),entry(2,2,False,second=43200),entry(3,3,False,second=43201),
                    entry(4,4,False,lang='fr'),entry(5,5,False,account='7'),
                    entry(6,6,False,day='2026-12-14'),entry(7,7,False,platform='fb')]
        x = compare(*baseline)['x']
        self.assertEqual((x['paired'],x['control_posts']),(1,1))
        self.assertEqual(x['items'][0]['examples'][0]['mid'],'2')
        self.assertEqual(compare(*baseline,match='account')['x']['control_posts'],2)
        self.assertEqual(compare(*baseline,match='story')['x']['control_posts'],3)
        self.assertEqual(compare(entry(1,1,True,lang='unknown'),entry(2,2,False,lang='unknown'))['x']['paired'],0)
        self.assertEqual(sources.local_time('2026-12-15T16:00:13Z').hour,0)

    def test_repeated_cuts_and_reference_reuse(self):
        rows = [entry(1,1,True,clicks=6), entry(2,1,True,clicks=2),
                entry(3,2,True,clicks=0,account='8'), entry(4,3,False,clicks=3),
                entry(5,4,False,clicks=5),entry(6,5,False,clicks=2,account='8')]
        x = compare(*rows)['x']
        clicks = x['metrics']['clicks']
        self.assertEqual((clicks['ai'], clicks['other'], clicks['materials']), (2,3,2))
        self.assertEqual((clicks['posts'],clicks['controls'],clicks['total']), (3,3,8))
        self.assertEqual(x['items'][0]['metrics']['clicks']['ai'],4)
        self.assertEqual(x['items'][0]['controls'],2)
        self.assertEqual(x['metrics']['revenue']['ai'],0)

    def test_alternative_time_range_separate_and_owner_scoped(self):
        rows=[entry(1,1,True,clicks=7),entry(2,2,False,clicks=3),
              entry(3,3,False,clicks=17,second=72000),entry(4,4,False,clicks=100,owner='other')]
        x=compare(*rows,actor=OWNER)['x']
        self.assertEqual((x['metrics']['clicks']['other'],x['alternate_clicks']['other']),(3,10))
        self.assertEqual(x['control_posts'],1)
        self.assertNotIn('alternate_clicks',compare(*rows,match='story')['x'])
        only_wide=compare(rows[0],rows[2],actor=OWNER)['x']
        self.assertEqual(only_wide['paired'],0)
        self.assertEqual(only_wide['alternate_clicks']['other'],17)

    def test_joint_coverage_and_weighted_yield(self):
        x=compare(entry(1,1,True,views=None,clicks=9),entry(2,2,True,views=0,clicks=1),
                  entry(3,3,True,views=200,clicks=0),entry(4,4,True,views=100,clicks=6),
                  entry(5,5,False,views=100,clicks=2),entry(6,6,False,views=200,clicks=None))['x']
        m=x['metrics']
        self.assertEqual((m['views']['posts'],m['views']['controls']), (3,2))
        self.assertEqual((m['clicks']['posts'],m['clicks']['controls']), (4,1))
        self.assertEqual((m['click_yield']['posts'],m['click_yield']['controls']), (2,1))
        self.assertEqual((m['click_yield']['ai'],m['click_yield']['other']), (20,20))
        self.assertNotIn('click_yield',x['items'][1]['metrics'])
        self.assertNotIn('views',x['items'][0]['metrics'])

    def test_ownership_shared_money_and_incomplete_samples(self):
        rows = [entry(1,1,True,shared=True,known=False),entry(2,2,False),
                entry(3,3,False,owner='other'),entry(4,4,False,tenant='2'),
                entry(5,5,True,day='2026-12-16'),entry(6,6,True,owner='other')]
        x = compare(*rows,actor=OWNER)['x']
        self.assertEqual((x['posts'],x['mature'],x['paired'],x['control_posts']),(2,1,1,1))
        self.assertNotIn('revenue',x['metrics'])
        self.assertEqual([r['mid'] for r in x['items']],['1','5'])
        self.assertEqual(x['items'][1]['metrics'],{})
        for role in ({}, {'moboreels_report':True}, {'x_material_effects':True}):
            with self.assertRaises(PermissionError):
                compare(*rows, actor=dict(OWNER, permissions=role))
        self.assertFalse(compare(*rows,age='3')['x']['paired'])
        with self.assertRaises(ValueError):
            compare(*rows, age='0')

    def test_missing_time_never_widens_and_distinct_orders(self):
        rows=[entry(1,1,True,second=None),entry(2,2,False, income={'2026-12-15':[1,0,'2.10','0','0']}),
              entry(3,3,True),entry(4,4,True)]
        x = compare(*rows)['x']
        self.assertEqual((x['missing_time'],x['paired'],x['control_posts']), (1,2,1))
        self.assertEqual(x['metrics']['revenue']['other_orders'],1)
        self.assertEqual(x['metrics']['revenue']['other_positive'],1)
        self.assertEqual(x['metrics']['revenue']['positive'],0)
        self.assertEqual(x['metrics']['revenue']['other'],2.1)
        self.assertEqual(compare(*rows,match='account')['x']['paired'],3)
        self.assertEqual(compare(*rows,platform='fb')['fb']['items'],[])
