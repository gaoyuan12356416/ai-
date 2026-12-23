import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features.tt_discovery import build, source
from features.tt_discovery.server import folded, search


class ResourceDiscoveryTest(unittest.TestCase):
    def fixture(self, root):
        base='/tt-discovery-assets/episodes/'+'a'*20+'/'
        row=dict(l='https://dramawave.onelink.me/demo?is_retargeting=true',pid='test',sub5=3,
                 stid=2250,gld='',lb='7d',tp=0,aip=False)
        settings=dict(source='https://www.dramawavew2a.com/ads/101/2250/view',pixel='',row=row)
        fields=dict(c='example',af_c_id='1',af_adset='',af_adset_id='',af_ad='',af_ad_id='',af_channel='TT')
        card=dict(code='B000',content_id='ENdrama0000',title='Sample',language='en',description='',cover_url='',
                  poster=base+'B000.webp',routes=dict(code=fields,content_id=dict(fields,af_channel='Search')))
        (Path(root)/'abc-v1.json').write_text(json.dumps(dict(media=base,cards=[card],settings=settings)))

    def test_mobile_renditions_are_optional_and_lazy(self):
        item=dict(series='sample',cid='MixedCase0',rank=1,title='Film',cover='https://cdn.usrgrow.com/a.jpg',
                  tags=[],fallback=False)
        slots={item['cover']:{'avif':'/small.avif','webp':'/small.webp'}}
        self.assertNotIn('<picture>',build.markup(item,0))
        card=build.markup(item,2,mobile=slots)
        self.assertIn('srcset="/small.avif"',card)
        self.assertLess(card.index('image/avif'),card.index('image/webp'))
        self.assertIn('src="https://cdn.usrgrow.com/a.jpg"',card)
        later=build.markup(item,3,mobile=slots)
        self.assertIn('data-srcset="/small.avif"',later)
        self.assertNotIn(' srcset=',later)
        self.assertIn('data-src="https://cdn.usrgrow.com/a.jpg"',later)
        with patch.object(build,'urlopen',side_effect=OSError('unavailable')):
            self.assertEqual(build.phone_posters(item['cover']),{})

    def test_b_page_only_sends_current_language(self):
        items=[dict(series='123',published='2026-12-14',revenue=1234,codes={},
                    variants=[dict(cid='MixedCase0',lang='en',title='Autumn',cover='',tags=[])])]
        with tempfile.TemporaryDirectory() as tmp,patch.object(build,'BASE',Path(tmp)):
            self.fixture(tmp)
            stats=build.build(items,['2026-12-13'],activate=False)
            snap=Path(tmp)/'snapshots'/stats['version']
            for lang in build.LOCALES:
                page=(snap/'html'/('b-'+lang+'.html')).read_text(encoding='utf8')
                original=(snap/'html'/('a-'+lang+'.html')).read_text(encoding='utf8')
                self.assertEqual(page.split('<body>')[1].split('<script')[0],
                                 original.split('<body>')[1].split('<script')[0])
                self.assertIn('data-arm="b"',page)
                self.assertNotIn('"ttClip"',original)
                self.assertIn('/tt-discovery-assets/clip.',page)
                config=json.loads(page.split('id="copy">')[1].split('</script>')[0])
                cfg=config.pop('ttClip')
                self.assertEqual(set(cfg),{'source','row'})
                self.assertNotIn('aip',cfg['row'])
                self.assertEqual(config,build.LOCALES[lang])
                messages=json.loads((snap/'feed'/lang/'1.json').read_text(encoding='utf8'))['messages']
                self.assertEqual(config['watch'],messages['watch'])
                self.assertTrue(messages['action'])
                self.assertNotIn('"revenue"',page)

    def test_income_and_codes_are_grouped_by_resource_before_localization(self):
        ids=['FirstEnglish01','FirstChinese01','SecondEnglish1','ThirdEnglish01']
        versions={'A':{},'B':{},'C':{}}
        mapping=dict(zip(ids,('A','A','B','C')))
        for cid,series in mapping.items():
            lang='zh-tw' if cid==ids[1] else 'en'
            versions[series][(lang,cid)]=((1,),dict(cid=cid,lang=lang,title=cid,cover='',tags=[]))
        evidence=({cid:{'B%03d'%i:i} for i,cid in enumerate(ids)},
                  dict(zip(ids,('2026-11-30','2026-12-01','2026-12-02','2026-12-03'))),
                  dict(zip(ids,(500,400,800,0))),['day1','day2','day3'])
        with patch.object(source,'evidence',return_value=evidence), patch.object(source,'resource_metadata',return_value=(mapping,versions)):
            ranked,days=source.catalog(None)
        self.assertEqual([(r['series'],r['revenue']) for r in ranked],[('A',900),('B',800),('C',0)])
        self.assertEqual(len(ranked[0]['codes']),2)
        self.assertEqual(ranked[0]['published'],'2026-12-01')

    def test_missing_catalog_artwork_checks_the_public_player_before_fallback(self):
        ids=['EnglishCID01','NorwegianCID01','FrenchCID01']
        art='https://static-v1.mydramawave.com/en.jpg'
        public_art='https://cdn.usrgrow.com/fr.jpg'
        rows=[['100',cid,lang,title,cover,'Drama','com.dramawave.app','2026-12-01']
              for cid,lang,title,cover in zip(ids,('en','nb','fr'),('English','Norwegian','French'),(art,'',''))]
        with patch.object(source,'batch_select',side_effect=([[cid,'100'] for cid in ids],rows+[rows[1]])), \
                patch.object(source,'W2AHTMLClient') as client:
            client.return_value.fetch.side_effect=[source.ResourceNotFoundError(),{'cover_url':public_art}]
            _,versions=source.resource_metadata(set(ids))
            self.assertEqual(client.return_value.fetch.call_count,2)
        resource=dict(series='100',variants=[item for _,item in versions['100'].values()])
        fallback=build.card(resource,'nb',8)
        self.assertEqual((fallback['cid'],fallback['fallback']),(ids[0],True))
        self.assertEqual(build.card(resource,'fr',8)['cover'],public_art)

    def test_localized_resource_paging_and_fuzzy_identities(self):
        resources=[]
        for i in range(15):
            cid='ENdrama%04d'%i
            zh='ZHdrama%04d'%i
            variants=[dict(cid=cid,lang='en',title='Boat Janitor '+str(i),cover='',tags=['Drama','Hidden Identity'])]
            if i!=2:
                variants.append(dict(cid=zh,lang='zh-tw',title='清潔工的翻身之戰'+str(i),cover='',
                                     tags=['劇情','逆襲','隱藏身分','穿書']))
            resources.append(dict(series=str(100+i),revenue=100-i,published='2026-11-30',
                                  codes={'B%03d'%i:cid, 'K%03d'%i:cid},variants=variants))
        with tempfile.TemporaryDirectory() as temp, patch.object(build,'BASE',Path(temp)):
            self.fixture(temp)
            # Never read the production resolver's private ID database from this fixture.
            with patch('features.public_link_ids.pinned_id',return_value='sample_public_id'):
                stats=build.build(resources,['2026-11-30','2026-12-01','2026-12-02'],activate=False)
            snapshot=Path(temp)/'snapshots'/stats['version']
            for lang,words in build.LOCALES.items():
                for arm in 'abc':
                    html=(snapshot/'html'/f'{arm}-{lang}.html').read_text(encoding='utf8')
                    self.assertEqual(html.count('id="quickWatch"'),int(arm=='c'))
                    if arm=='c':
                        self.assertIn('data-i="watch">'+build.ESC(words['watch'])+'</span>',html)
                        self.assertIn('id="quickResult" aria-live="polite" hidden',html)
            page=(snapshot/'html'/'c-en.html').read_text(encoding='utf8')
            config=json.loads(page.split('id="copy">')[1].split('</script>')[0])
            self.assertEqual([c['code'] for c in config['pinned']],['B000'])
            a,b=[json.loads((snapshot/'feed'/'zh-hans'/(str(n)+'.json')).read_text(encoding='utf8')) for n in (1,2)]
            self.assertEqual([x['rank'] for x in a['items']+b['items']],list(range(1,16)))
            self.assertTrue(a['more'])
            self.assertFalse(b['more'])
            self.assertEqual(a['items'][0]['cid'],'ZHdrama0000')
            self.assertEqual(a['items'][0]['tags'],['劇情','逆襲','隱藏身分'])
            self.assertEqual((a['items'][2]['cid'],a['items'][2]['fallback']),('ENdrama0002',True))
            self.assertEqual(folded('清潔工'),folded('清洁工'))
            idx=snapshot/'index.sqlite3'
            for q,k in [('janit','title'),('清洁','title'),('穿书','tag'),('b00','code'),('Ndrama','id')]:
                result=search(idx,q,'zh-hans','suggest',False,1)
                self.assertTrue(result['items'],q)
                self.assertEqual(result['items'][0]['kind'],k)
                self.assertLessEqual(len(result['items']),6)
            matches=search(idx,'穿书','zh-hans','results',True,1)
            more=search(idx,'穿书','zh-hans','results',True,2)
            self.assertEqual(len({r['card']['series'] for r in matches['items']+more['items']}),14)
            code=search(idx,'b000','zh-hans','suggest',False,1)['items'][0]
            self.assertEqual((code['card']['cid'],code['matched_id'],code['value']),('ZHdrama0000','ENdrama0000','B000'))
            codes=search(idx,'000','zh-hans','results',False,1)['items']
            self.assertTrue({'B000','K000'} <= {r['value'] for r in codes if r['kind']=='code'})
            ids=search(idx,'drama0000','zh-hans','results',False,1)['items']
            self.assertEqual({r['matched_id'] for r in ids if r['kind']=='id'}, {'ENdrama0000','ZHdrama0000'})
            self.assertNotIn('revenue',json.dumps(a))
