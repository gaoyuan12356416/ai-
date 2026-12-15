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
        data=self.view(by=['variant'])
        self.assertNotIn(TOKEN,json.dumps(data))
        m=[row['metrics'] for row in data['experiment']]
        self.assertEqual([r['activations'] for r in m],[1,0,1])
        self.assertEqual([r['activation_rate'] for r in m],[100,0,100])
        self.assertEqual([r['revenue'] for r in m],[1.2343,0,0.75])
        self.assertEqual([r['orders'] for r in m],[1,0,1])
        self.assertEqual(m[0]['outbound'],2)
        self.assertEqual(m[0]['eligible'],1)
        self.assertEqual(data['total']['metrics']['revenue'],1.9843)
        self.assertEqual(self.view(cut=['variant:abc_c'])['rows'][0]['metrics']['revenue'],0.75)
        self.assertEqual(self.view(cut=['code:AB12'])['total']['metrics']['activations'],1)
        self.assertEqual(self.view(cut=['source:Search'])['total']['metrics']['revenue'],1.2343)
        self.assertIsNone(self.view(by=['referrer'])['rows'][0]['metrics']['activations'])
        author=dict(self.admin,user_id='author',role='user')
        private=self.view(author)
        self.assertEqual(private['total']['metrics']['revenue'],1.2343)
        self.assertIsNone(private['experiment'][2]['metrics']['activations'])
        self.assertIsNone(self.view(dict(author,user_id='other'))['total']['metrics']['revenue'])
        self.assertIsNone(self.view(dict(self.admin,tenant_key='foreign'))['total']['metrics']['activations'])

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
