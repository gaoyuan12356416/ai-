"""TT exit -> verified installation -> subsequent bill, including date and ACL boundaries."""
from contextlib import closing
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.tt_landing.collect import database, ingest
from features.tt_landing.outcomes import (FIRST_DAY, SNAPSHOT, attribute, campaign_key, exit_index,
                                          read_day, refresh, window)
from features.tt_landing.report import render


DAY = FIRST_DAY.isoformat()
START = window(DAY)[0]
WHEN = START + 10*3600 + 10
ROUTE = campaign_key('12', 'MyPost')
TOKEN = '334513db74999bf565311a89'


def bill(event, *, owner='u1', token=TOKEN, units=0, ts=WHEN, t0=0, cid='12', name='MyPost',
         channel='TT', installed=WHEN):
    return dict(event=event, identity=owner, label='-tl1-'+token if token else '',
                units=units, ts=ts, installed=installed, t0=t0, cid=cid, name=name, channel=channel)


def receipt_day(rows):
    reader=Mock()
    reader.query.return_value=rows
    return read_day(reader, DAY)


def line(second, path, arm='', visit=''):
    req='GET' if arm else 'POST'
    status=200 if arm else 204
    suffix=f' "tt={arm}:{visit}" "eo=-"' if arm else ''
    return (f'198.51.100.1 - - [15/Dec/2026:10:00:{second:02d} +0000] "{req} {path} HTTP/2.0" '
            f'{status} 20 "-" "Mobile Safari" "-"{suffix}\n').encode()


class Attribution(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/'events.sqlite3'
        self.reader=Mock()
        routes={'AB12':('12','StoryABCDE',ROUTE,DAY+'T09:00:00Z')}
        self.tokens=[]
        log=self.root/'access.log'
        with log.open('wb') as f:
            for i,arm in enumerate(['abc_a','abc_b','abc_c'],1):
                visit=str(i)*32
                f.write(line(i,'/tt',arm,visit))
                code=i<3
                mode='code_exact' if code else 'generic_fallback'
                source='Search' if code else 'Featured'
                cid='StoryABCDE'
                key='|'.join([visit,source,mode,'AB12' if code else '',cid])
                token=hashlib.sha256(key.encode()).hexdigest()[:24]
                self.tokens.append(token)
                event='continue' if code else 'featured_open'
                query='AB12' if code else cid
                path=(f'/api/public/tt-landing/event?event={event}&source={source}&visit={visit}'
                      f'&q={query}&mode={mode}&cid={cid}&tl={token}')
                f.write(line(i+3,path))
                if i==1:
                    f.write(line(i+4,path))
            f.write(line(9,'/tt','abc_b','4'*32))
        with closing(database(self.path)) as db:
            ingest(db,log,b'x'*32,routes)
            with db:
                db.execute('INSERT INTO instrumentation(start,stop) VALUES (?,?)',
                           (DAY+'T09:00:00Z',DAY+'T11:00:00Z'))
        self.admin=dict(user_id='admin',role='admin',tenant_key='one')
        self.post=dict(tenant='one',owner='author',platform='tiktok',drama='StoryABCDE',drama_label='Story',
                       link_id='post:12',channel='tiktok:123',publications=[dict(date=DAY)])
        self.catalog=({ROUTE:[('12',self.post)]},{},'one')

    def view(self,actor=None,**extra):
        return render(actor or self.admin,dict(start=[DAY],end=[DAY],**extra),
                      path=self.path,catalog=self.catalog)

    def test_clip_cohort_scoped_mature_and_legacy(self):
        log=self.root/'clip.log'
        routes={'AB12':('12','StoryABCDE',ROUTE,DAY+'T09:00:00Z')}
        calls=[]
        for i,arm in enumerate(('clip1_a','clip1_b','clip1_b'),1):
            vid=str(i+5)*32
            calls.append(line(i,'/tt?variant=abc_c',arm,vid))
            if i == 3:
                continue
            key='|'.join([vid,'Search','code_exact','AB12','StoryABCDE'])
            tag=hashlib.sha256(key.encode()).hexdigest()[:24]
            calls.append(line(i+4,'/api/public/tt-landing/event?event=continue&source=Search&visit='+vid+
                              '&q=AB12&mode=code_exact&cid=StoryABCDE&tl='+tag))
        log.write_bytes(b''.join(calls))
        with closing(database(self.path)) as db:
            ingest(db,log,b'x'*32,routes)
            ingest(db,log,b'x'*32,routes)
            with db:
                db.execute("UPDATE cursor SET last='2026-12-16T12:00:00Z'")
                db.execute("UPDATE instrumentation SET stop='2026-12-16T12:00:00Z'")
        exits=exit_index(self.path)
        self.assertEqual(exits[tag]['arm'],'clip1_b')
        def rows():
            data=self.view(by=['clip_ab'])
            self.assertNotIn('site_installs',data['columns'])
            self.assertEqual([r['key'] for r in data['rows']],['clip1_a','clip1_b'])
            return [r['metrics'] for r in data['rows']]
        a,b=rows()
        self.assertEqual([a['pv'],b['pv'],b['visit_rate']],[1,2,50.0])
        self.assertIsNone(b['rate_24h'])
        self.assertIsNone(b['visit_activation'])
        facts=receipt_day([bill('install',token=tag),bill('install',token=TOKEN,owner='legacy')])
        sums=attribute({DAY:facts},exits)
        self.assertEqual(sums[tag]['activated_24h'],1)
        late=receipt_day([bill('install',token=tag,installed=WHEN+86400)])
        self.assertNotIn('activated_24h',attribute({DAY:late},exits)[tag])
        (self.root/SNAPSHOT).write_text(json.dumps(dict(covered=[DAY,'2026-12-16'],totals=sums,
            through='2026-12-16T11:00:00Z',refreshed='2026-12-16T11:05:00Z')))
        a,b=rows()
        self.assertEqual((a['rate_24h'],b['mature_pv'],b['activated_24h'],b['rate_24h'],b['visit_activation']),
                         (0,2,1,50,50))
        self.assertEqual(self.view(cut=['clip_ab:clip1_b'])['total']['metrics']['pv'],2)
        self.assertIsNone(self.view(by=['clip_ab'],owner=['author'])['total']['metrics']['rate_24h'])
        self.assertEqual(self.view()['total']['metrics']['pv'],7)

    def test_cohort_replay_settlement_and_ownership(self):
        self.assertEqual(len(exit_index(self.path)),3)
        self.assertEqual(self.tokens[0],TOKEN)
        self.reader.query.return_value=[
            bill('install'),bill('install',t0=1),bill('install'),
            bill('af_purchase',units=12300),bill('af_purchase',units=45600,t0=1),
            bill('ad_revenue',token='',units=43,ts=START),
            bill('install',owner='u2',cid='0001',name='TTpost',channel='Featured',token=self.tokens[2]),
            bill('af_purchase',owner='u2',cid='0001',name='TTpost',channel='Featured',units=7500,token=self.tokens[2])]
        for _ in range(2):
            self.assertEqual(refresh(self.reader,self.root,FIRST_DAY)['activations'],2)
        data=self.view()
        self.assertNotIn(TOKEN,json.dumps(data))
        m=data['rows'][0]['metrics']
        self.assertEqual((m['activations'],m['eligible'],m['activation_rate']),(2,3,66.67))
        self.assertEqual((m['outbound'],m['orders'],m['revenue']),(4,2,1.9843))
        self.assertEqual(self.view(cut=['source:Featured'])['total']['metrics']['revenue'],0.75)
        self.assertEqual(self.view(cut=['code:AB12'])['total']['metrics']['activations'],1)
        self.assertEqual(self.view(cut=['source:Search'])['total']['metrics']['revenue'],1.2343)
        self.assertIsNone(self.view(by=['referrer'])['rows'][0]['metrics']['activations'])
        author=dict(self.admin,user_id='author',role='user')
        private=self.view(author)
        self.assertEqual(private['total']['metrics']['revenue'],1.2343)
        self.assertEqual(private['total']['metrics']['activations'],1)
        self.assertIsNone(self.view(dict(author,user_id='other'))['total']['metrics']['revenue'])
        self.assertIsNone(self.view(dict(self.admin,tenant_key='foreign'))['total']['metrics']['activations'])

    def test_all_three_rounds_follow_the_opening_even_after_a_switch(self):
        with closing(database(self.path)) as db, db:
            db.execute("UPDATE tt_visit SET arm=substr(arm,5) WHERE arm IN ('abc_a','abc_b') AND visit<>?",
                       ('4'*32,))
            db.execute("UPDATE tt_experiment SET start=? WHERE name='tt-detail-abc-v1'",(DAY+'T10:00:03Z',))
            db.executemany("INSERT INTO tt_experiment VALUES (?,?)",
                           [('tt-detail-v1',DAY+'T10:00:01Z'),('tt-detail-sticky-v1',DAY+'T10:00:02Z')])
        self.reader.query.return_value=[]
        for i,token in enumerate(self.tokens,1):
            dest=dict(owner='u'+str(i),token=token)
            if i==3:
                dest.update(channel='Featured',cid='0001',name='TTpost')
            self.reader.query.return_value.extend([
                bill('install',**dest),bill('af_purchase',units=10000*i,**dest),
                bill('ad_revenue',units=i,ts=START,**dest)])
        self.reader.query.return_value.extend([
            bill('install',token='',owner='unknown'),bill('af_purchase',token='',owner='unknown',units=999000)])
        self.assertEqual(refresh(self.reader,self.root,FIRST_DAY)['activations'],3)
        result=self.view()
        self.assertNotIn('bills',result)
        self.assertFalse(any('experiment' in key for key in result))
        self.assertEqual(result['rows'][0]['metrics']['activations'],3)
        self.assertEqual(result['total']['metrics']['revenue'],6.0006)
        # Move the first opening outside the test. Its exits, receipts and
        # payments still occur during the test, and must all be excluded.
        with closing(database(self.path)) as db, db:
            db.execute("UPDATE tt_experiment SET start=? WHERE name='tt-detail-v1'",(DAY+'T10:00:02Z',))
        self.assertNotIn(TOKEN,exit_index(self.path))
        self.assertEqual(self.view()['total']['metrics']['revenue'],5.0005)
        self.assertEqual(refresh(self.reader,self.root,FIRST_DAY)['activations'],2)
        self.assertEqual(self.view()['total']['metrics']['revenue'],5.0005)

    def test_untagged_bills_never_replace_the_experiment_totals(self):
        self.reader.query.return_value=[bill('install',token=''),bill('af_purchase',token='',units=12000)]
        refresh(self.reader,self.root,FIRST_DAY)
        # A report may start before the prior event-day cache is replaced.
        path=self.root/SNAPSHOT
        previous=json.loads(path.read_text())
        previous['bills']={DAY:{'channels':{'TT':{'activations':32,'iap':99999}}}}
        path.write_text(json.dumps(previous))
        data=self.view()
        self.assertNotIn('bills',data)
        self.assertEqual(data['total']['metrics']['activations'],0)
        self.assertEqual(data['total']['metrics']['revenue'],0)
        self.assertEqual(sum(r['metrics']['activations'] or 0 for r in data['rows']),0)
        with closing(database(self.path)) as db, db:
            db.execute("DELETE FROM tt_experiment")
        self.assertEqual(self.view()['rows'],[])
        self.assertIsNone(self.view()['total']['metrics']['activations'])

    def test_no_receipts_or_pending_do_not_mean_zero(self):
        self.assertIsNone(self.view()['total']['metrics']['activations'])
        self.reader.query.return_value=[bill('install',t0=1,token='',ts=WHEN-60)]
        refresh(self.reader,self.root,FIRST_DAY)
        m=self.view()['total']['metrics']
        self.assertEqual((m['tracked'],m['eligible'],m['activations'],m['revenue']),(3,0,None,None))
        previous=(self.root/SNAPSHOT).read_bytes()
        self.reader.query.side_effect=RuntimeError('unavailable')
        with self.assertRaises(RuntimeError):
            refresh(self.reader,self.root,FIRST_DAY)
        self.assertEqual((self.root/SNAPSHOT).read_bytes(),previous)

    def test_cross_day_billing_follows_install_and_originating_exit(self):
        self.reader.query.side_effect=[
            [bill('install',t0=1),bill('af_purchase',t0=1,units=4000)],
            [bill('af_purchase',ts=WHEN+86400,units=2000),bill('ad_revenue',ts=START+86400,units=23)]]
        refresh(self.reader,self.root,FIRST_DAY+timedelta(days=1))
        self.assertEqual(self.view()['rows'][0]['metrics']['revenue'],0.6023)
        self.assertEqual(self.view()['total']['metrics']['orders'],2)

    def test_later_install_is_credited_even_if_no_installs_on_exit_date(self):
        following=WHEN+86400
        self.reader.query.side_effect=[[],[
            bill('install',installed=following,ts=following),
            bill('af_purchase',installed=following,ts=following+15,units=4321)]]
        refresh(self.reader,self.root,FIRST_DAY+timedelta(days=1))
        data=self.view()
        self.assertEqual(data['total']['metrics']['activations'],1)
        self.assertEqual(data['rows'][0]['metrics']['revenue'],0.4321)
        self.assertEqual(data['total']['metrics']['eligible'],1)

    def test_midnight_exit_converts_its_opening_once_and_keeps_the_bill_on_exit_day(self):
        yesterday=(FIRST_DAY-timedelta(days=1)).isoformat()
        with closing(database(self.path)) as db, db:
            opened=yesterday+'T23:59:38Z'
            db.execute("UPDATE tt_experiment SET start=?",(opened,))
            db.execute("UPDATE instrumentation SET start=?",(opened,))
            db.execute("UPDATE cursor SET first=?",(opened,))
            db.execute("UPDATE event SET stamp=? WHERE kind='page' AND stamp=?",(opened,DAY+'T10:00:01Z'))
        self.reader.query.side_effect=[[],[bill('install'),bill('af_purchase',units=5000)]]
        refresh(self.reader,self.root,FIRST_DAY)
        def daily(end):
            return render(self.admin,dict(start=[yesterday],end=[end]),path=self.path,catalog=self.catalog)
        first=daily(yesterday)['total']['metrics']
        self.assertEqual((first['pv'],first['converted'],first['visit_rate']),(1,1,100))
        self.assertEqual(first['outbound'],0)
        self.assertIsNone(first['revenue'])
        both=daily(DAY)
        self.assertEqual(both['rows'][0]['metrics']['converted'],1)
        self.assertEqual(both['rows'][1]['metrics']['revenue'],0.5)
        self.assertEqual(both['total']['metrics']['converted'],3)
        self.assertEqual(sum(r['metrics']['converted'] for r in both['rows']),3)
        self.assertEqual(self.view()['total']['metrics']['revenue'],0.5)

    def test_old_navigation_signals_neither_display_nor_create_exits(self):
        log=self.root/'direct.log'
        def event(kind, token, vid=2):
            return line(8, '/api/public/tt-landing/event?event='+kind+
                        '&source=Search&visit='+str(vid)*32+'&q=AB12&mode=code_exact&cid=StoryABCDE&tl='+token)
        token=self.tokens[1]
        log.write_bytes(event('nav_hidden',token)*2 + event('nav_return',token) +
                        event('nav_stay',token,4) + event('w2a_view',token))
        with closing(database(self.path)) as db:
            with db:
                db.execute('INSERT INTO tt_experiment VALUES (?,?)',('tt-direct-abc-v1',DAY+'T10:00:02Z'))
            ingest(db,log,b'x'*32,{})
            self.assertEqual(db.execute('SELECT count(*) FROM tt_navigation').fetchone()[0],2)
        self.reader.query.return_value=[bill('install'),bill('install',token=token,owner='b')]
        refresh(self.reader,self.root,FIRST_DAY)
        data=self.view()
        self.assertFalse(set(data['columns']).intersection({'nav_hidden','nav_stay','nav_return'}))
        self.assertNotIn('variant',data['dimensions'])
        self.assertNotIn('experiment',data)
        m=data['total']['metrics']
        self.assertEqual((m['pv'],m['converted'],m['outbound']),(4,3,4))
        self.assertFalse(any(k.startswith('nav_') for k in m))
        self.assertEqual(data['total']['metrics']['activations'],2)
        self.assertNotIn(token,json.dumps(data))

    def test_reject_mismatched_unproven_or_ambiguous_bills(self):
        for records in [
            [bill('install',token='f'*24)],
            [bill('install',name='mypost')],
            [bill('install',channel='Search')],
            [bill('install',installed=WHEN-10)],
            [bill('install'),bill('install',token=self.tokens[1])],
            [bill('af_purchase',units=9999)],
        ]:
            self.assertEqual(attribute({DAY:receipt_day(records)},exit_index(self.path)),{})
        data=receipt_day([bill('install'),bill('af_purchase',units=99,token=self.tokens[1]),
                          bill('af_purchase',ts=WHEN-1,units=88),bill('af_purchase',name='other',units=100)])
        self.assertEqual(attribute({DAY:data},exit_index(self.path))[TOKEN],{'activations':1})


if __name__ == '__main__':
    unittest.main()
