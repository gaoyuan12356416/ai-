import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from features.fb_page_portrait.runtime import shared
shared()

from features.fb_profile_rules import KNOWN_AUDIENCES, extend, normalized, enrich
from features.fb_profile_rules.free_reels import resolve, sync, records, discover, recent_missing
from features.fb_page_assignment.selector import _profile
from features.fb_page_assignment_v2.selection import decide, eligible_pages
from features.fb_page_assignment_v2.snapshot import topics


class ProfileRulesTests(unittest.TestCase):
    def test_all_authoritative_audiences_can_match_and_unknown_cannot(self):
        self.assertEqual(len(KNOWN_AUDIENCES), 7)
        for audience in KNOWN_AUDIENCES:
            profile = dict(status='ready', audiences=[dict(key=audience, share_bp=10000,
                children=[dict(key='revenge', share_bp=10000)])])
            lanes = eligible_pages([['1','en',0,0,1,0,1,'']], {'1':_profile(profile)})
            got = decide(['A'], {'A':dict(audience=audience,language='en',themes=['revenge'])}, lanes)
            self.assertEqual(got[0]['page_id'], '1')
        profile['audiences'][0]['key'] = '__unknown__'
        self.assertEqual(_profile(profile)['kind'], 'unprofiled')

    def test_exact_multilingual_mapping_preserves_unknown_and_existing_rules(self):
        aliases, themes = extend({'vendetta':'original'}, {'original':'revenge'})
        self.assertEqual(aliases['vendetta'], 'original')
        samples = [('tr',['Doğaüstü','Erkek Odaklı Harem','Dört Kişilik Aşk Karmaşası'],
                    {'fantasy','sweet_romance','marital'}),
                   ('fr',['Vengeance','Doux et romantique'],{'revenge','sweet_romance'}),
                   ('ru',['Скрытая сила','Миллиардер'],{'revenge','ceo_wealth'}),
                   ('it',['Vendetta','Crescita Femminile'],{'revenge','growth'}),
                   ('pl',['Czarodziejka','Samotna matka'],{'fantasy','family'}),
                   ('zh-TW',['血脈覺醒','商戰'],{'fantasy','ceo_wealth'})]
        for lang,labels,expected in samples:
            got=topics([dict(language=lang,series_code='s',labels=labels)], aliases, themes)
            self.assertEqual(set(got[lang.lower()]),expected)
        self.assertEqual(topics([dict(language='en',labels=['mysterious new label','Vengeance!!!'])],aliases,themes),{'en':[]})
        source=json.loads(Path('features/fb_profile_rules/theme_aliases.json').read_text(encoding='utf-8'))
        seen={}
        for theme, labels in source['themes'].items():
            for label in labels:
                self.assertIn(seen.setdefault(normalized(label),theme),(theme,))

    def test_freereels_exact_product_conflicts_and_language(self):
        row=dict(id='A',app_id='com.freereels.app',language=['pt'],audience_labels=['女性'])
        data=dict(code=200,data=dict(list=[row,{**row,'app_id':'com.dramawave.app','audience_labels':['男性']}]))
        got=resolve('A',data)
        self.assertEqual((got['app_id'],got['audience'],got['languages']),(979,'female',['pt-br']))
        with self.assertRaises(ValueError):resolve('a',data)
        with self.assertRaises(ValueError):resolve('A',dict(code=200,data=dict(list=[data['data']['list'][1]])))
        conflict=resolve('A',dict(code=200,data=dict(list=[row,{**row,'audience_labels':['男性']}])) )
        self.assertEqual(conflict['status'],'conflict')
        from features.drama_audience.store import direction
        self.assertEqual(direction(got,'pt-br')['key'],'female')
        self.assertEqual(direction(got,'en')['key'],'__unknown__')

    def test_one_upstream_failure_preserves_other_records_and_prior_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'records.sqlite3'
            def fetch(cid):
                if cid=='bad':raise TimeoutError()
                return resolve(cid,dict(code=200,data=dict(list=[dict(id=cid,app_id='com.freereels.app',
                                      language=['en'],audience_labels=['合家欢'])])))
            got=sync(['good','bad'],db,fetcher=fetch)
            self.assertEqual((got['stored'],got['failed']),(1,1))
            self.assertEqual(records(value=db)['good']['audience'],'family_all')
            self.assertEqual(sync(['good'],db,fetcher=lambda _:self.fail('fresh cache refetched'))['attempted'],0)

    def test_writer_and_selector_themes_agree_without_changing_shared_taxonomy(self):
        from features.x_tag_revenue.taxonomy import classify, TAG_THEME
        from features.x_tag_revenue.tags import ALIASES
        raw=['Doğaüstü','Küçük Düşürme','Unreviewed Label']
        original=classify(raw)
        result=enrich(original)
        self.assertEqual(original['themes'],['__unknown__'])
        self.assertEqual(set(result['themes']),{'fantasy','revenge'})
        self.assertEqual(len(result['unmapped_labels']),1)
        self.assertIn('Unreviewed Label',result['raw_labels'])
        a,t=extend(ALIASES,TAG_THEME)
        self.assertEqual(set(topics([dict(language='tr',labels=raw)],a,t)['tr']),set(result['themes']))

    def test_incremental_discovery_preserves_case_and_priority_without_full_scan(self):
        class Reader:
            def __init__(self):self.calls=[]
            def query(self,queries,**kwargs):
                sql=queries[0];self.calls.append(sql)
                if 'id,\'content_id\'' not in sql:return [{'id':50}]
                if 'id>50' in sql:return [{'id':51,'content_id':'Ab'}]
                if 'id<51' in sql:return [{'id':49,'content_id':'ab'}]
                return []
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'cache.sqlite3';reader=Reader()
            result=discover(reader,db,priority=['needed'])
            self.assertEqual(result,{'needed':100,'Ab':10,'ab':0})
            self.assertTrue(all('app_id=979' in sql for sql in reader.calls))
            self.assertEqual(discover(reader,db,priority=['next'])['next'],100)
            self.assertNotIn('id<0',reader.calls[-1])

    def test_requested_missing_titles_are_prioritized_without_queue_replay(self):
        class Reader:
            def query(self,queries,**kwargs):
                self.sql=queries[0]
                return [{'content_id':'OlderRequestedTitle'},{'content_id':'olderrequestedtitle'}]
        reader=Reader()
        self.assertEqual(recent_missing(reader),{'OlderRequestedTitle','olderrequestedtitle'})
        self.assertIn('pool_group_id=25',reader.sql)
        self.assertTrue(reader.sql.startswith('SELECT '))


if __name__=='__main__':unittest.main()
