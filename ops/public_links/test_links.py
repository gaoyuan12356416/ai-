from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from urllib.parse import urlencode,parse_qs,urlsplit
from unittest import mock
import links
import serve
import public_link_ids as ids


def sample(site='2250',key='101',name='internal-name',dp='abcdef1234567'):
    url=links.BASE+site+'/view?'+urlencode(dict(af_c_id=key,af_dp=dp,c=name,af_adset_id='109',af_ad_id='12',af_channel='TT',
                                  af_ad='campaign-sensitive',af_adset='user-name'))
    return links.source(url,site),url


class Public(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path=Path(self.directory.name)/'temp.sqlite3'
        self.db=links.connect(path,True)
        self.addCleanup(self.db.close)
        self.m=mock.patch.object(ids,'DB',path)
        self.m.start()
        self.addCleanup(self.m.stop)
        self.db.execute("INSERT INTO meta VALUES('activate','1')")
        self.db.commit()

    def test_corrected_mobo_route(self):
        row,url=sample('2116')
        m='https://ai.yingliangads.com/m/abc-123_DEF'
        self.db.execute("INSERT INTO meta VALUES(?,?)",('mobo:'+row.identity,m))
        self.db.commit()
        routes=links.mobo_routes(self.db)
        self.assertEqual(links.render(row,'101',routes),links.wrapper(m))
        self.assertNotIn(b'dramawave',links.render(row,'101',routes))
        for bad in (m+'?c=abc',m+'#tag',m+'/more',m.replace('ai.yingliangads.com','elsewhere.invalid')):
            with self.assertRaises(ValueError):
                links.render(row,'101',{row.identity:bad})
        other,_=sample('2310')
        self.assertEqual(links.render(other,'101',routes),links.wrapper(links.address('2310','101',other.dp)))

    def test_cross_platform(self):
        for site in ('2116','2250','2284','2310'):
            r,url=sample(site)
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                key=links.assign(self.db,r,collision=True)
            self.assertEqual(links.reserve(self.db,r),key)
            self.assertRegex(key,r'^[0-9a-f]{32}$')
            row=dict(site_id=site,campaign_id=key,adset_id='',ad_id=None,campaign='',revenue_cents=125,
                     conversions=1,clicks=3,installs=2,refund_cents=4)
            old=ids.normalize([row])[0]
            self.assertEqual(old['campaign_id'],'101')
            self.assertEqual(old['revenue_cents'],125)
            if site=='2310':
                self.assertEqual((old['adset_id'],old['ad_id']),('109','12'))
                bad=dict(row,ad_id='other')
                self.assertEqual(ids.normalize([bad])[0],bad)
            if site=='2250':
                self.assertEqual(old['campaign'],r.name)
                self.assertEqual(ids.normalize([dict(row,campaign='other')])[0]['campaign'],'other')
            self.assertEqual(ids.normalize([dict(row,site_id='2049')])[0]['campaign_id'],key)
        self.assertEqual(self.db.execute('select count(distinct public) from links').fetchone()[0],4)

    def test_unique_and_alias(self):
        for key in ('12345','2bbdefac-09a2-478e-a123-14a4828f2038'):
            self.assertEqual(links.reserve(self.db,sample('2284',key)[0]),key)
            self.assertNotEqual(links.reserve(self.db,sample('2310',key[:32])[0]),key[:32])

    def test_resolver(self):
        for site in ('2250','2284'):
            data=[]
            for n in ('first','second') if site=='2250' else ('first',):
                r,url=sample(site,name=n)
                item=dict(code='ABC2',content_id=r.dp,query_type='code',route_mode='code_exact',target_url=url,owner='private')
                result=serve.resolve(self.db,site,item,dict(query='ABC2',source='Search'))['item']
                self.assertNotIn('owner',result)
                q=parse_qs(urlsplit(result['target_url']).query)
                self.assertEqual(set(q),{'af_c_id','af_dp'})
                data.append(q['af_c_id'][0])
                self.assertEqual(links.reserve(self.db,r),data[-1])
                if site=='2250':
                    clone=dict(item,query_type='content_id',route_mode='published_clone',target_url=url.replace('af_channel=TT','af_channel=Search'))
                    self.assertEqual(serve.resolve(self.db,site,clone,dict(query=r.dp,source='Search'))['item']['target_url'],result['target_url'])
                marker='-'+('tl2' if site=='2250' else 'yl2')+'-'+'b'*24
                tx=dict(cid=data[-1],name='',channel='',label=marker)
                restored=ids.outcome_records([tx],site,'2099-01-01')[0]
                self.assertEqual((restored['cid'],restored['name'],restored['channel']),(r.original,n,ids.MARKER))
            self.assertEqual(len(set(data)),len(data))

    def test_tt_generic_is_stable_per_entry_and_title(self):
        def resolve(dp, channel):
            url=links.BASE+'2250/view?'+urlencode(dict(af_dp=dp,af_c_id='0001',c='TTpost',af_channel=channel))
            item=dict(content_id=dp,query_type='content_id',route_mode='generic_fallback',target_url=url)
            result=serve.resolve(self.db,'2250',item,dict(query=dp,source=channel))['item']
            fields=parse_qs(urlsplit(result['target_url']).query)
            self.assertEqual(set(fields),{'af_c_id','af_dp'})
            self.assertEqual(fields['af_dp'],[dp])
            return fields['af_c_id'][0]
        a,b='abcdefghij','abcdefghik'
        keys=[resolve(a,'Search'),resolve(a,'Featured'),resolve(b,'Search')]
        self.assertEqual(len(set(keys)),3)
        self.assertEqual(keys[0],resolve(a,'Search'))
        for key in keys:
            self.assertRegex(key,r'^[0-9a-f]{32}$')
        raw=dict(site_id='2250',campaign_id=keys[0],campaign='None',date='2099-01-01')
        row=ids.normalize([raw])[0]
        self.assertEqual((row['campaign_id'],row['tiktok_landing_drama'],row['tiktok_landing_source']),
                         (keys[0],a,'Search'))
        self.assertEqual(ids.normalize([dict(raw,campaign='TTpost')])[0],row)
        for changes in [dict(campaign_id='0001'),dict(campaign='different'),dict(date='2026-01-01'),
                        dict(site_id='2284')]:
            other=dict(raw,**changes)
            self.assertEqual(ids.normalize([other]),[other])
        outcome=dict(cid=keys[0],name='',label='-tl2-'+'0'*24,channel='')
        restored=ids.outcome_records([outcome],'2250','2099-01-01')[0]
        self.assertEqual((restored['cid'],restored['name']),('0001','TTpost'))
        yt=sample('2284','yt_landing_search','YouTubeSearch')[0]
        self.assertEqual(links.reserve(self.db,yt),'yt_landing_search')

    def test_safety(self):
        _,url=sample('2310')
        for bad in (url+'&af_dp=xyz',url.replace('www.dramawavew2a.com','untrusted.example'),url+'#abc',url+'&af_c_id=2'):
            with self.assertRaises(ValueError):
                links.source(bad,'2310')
        legacy=url.replace('101/2310','0/2049')
        r=links.source(legacy,'2310')
        b=links.wrapper(links.address(r.site,r.original,r.dp))
        self.assertNotIn(b'2049',b)
        for key in (b'fbclid',b'af_ad',b'?c=',b'af_channel',b'location.search'):
            self.assertNotIn(key,b)
        with self.assertRaises(FileNotFoundError):
            links.locate('/s2l/../../etc/passwd')
        self.assertEqual(links.locate('/s2l/8'+'1'*18+'.html')[1],'2250')
        self.assertEqual(links.locate('/s2l/83.html')[1],'2116')


if __name__=='__main__':
    unittest.main()
