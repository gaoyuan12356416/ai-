import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from features.tt_promotion.supply import COS, UNSUPPORTED, video_rows, select_catalog, release_language


@dataclass(frozen=True)
class Input:
    media_url: str = ''
    language: str = 'pt-br'


class SupplyTests(unittest.TestCase):
    def test_owned_bucket_only(self):
        good = 'http://' + COS + '/custom/a%20b/video.mp4'
        rows = [Input(good)] + [Input(url) for url in (
            good.replace(COS,COS+'.example'), good.replace(COS,'u@'+COS), good.replace(COS,COS+':80'),
            good.replace('custom','other'),good+'?sig=1',good+'#fragment',good+'\\foo',good+' unsafe',
            good.replace('http:','https:'),'http://[','http://other.example/a.mp4')]
        after = list(video_rows(rows, {}))
        self.assertEqual(after[0].media_url,'https:' + good[5:])
        self.assertEqual(rows[0].media_url,good)
        self.assertEqual(rows[1:],after[1:])

    def test_unsupported_origin_skips_only_one(self):
        ok = Input('https://socialkit-cdn.yingliang.tech/v')
        rejected = {}
        self.assertEqual(list(video_rows([Input('https://'+UNSUPPORTED+'/v'),ok],rejected)),[ok])
        self.assertEqual(rejected,dict(material_gpu_origin_unsupported=1))

    def test_language_exact_before_catalog_fallback(self):
        from features.tt_auto_posts.selector import NoEligibleMaterial
        calls = []
        def resolve(req):
            calls.append(req.language)
            if req.language!='pt':
                raise NoEligibleMaterial({})
            return req.language
        req = Input()
        self.assertEqual(select_catalog(lambda r:r.language,req),'pt-br')
        self.assertEqual(select_catalog(resolve,req),'pt')
        self.assertEqual(calls,['pt-br','pt'])
        self.assertEqual(req.language,'pt-br')
        with self.assertRaises(NoEligibleMaterial):
            select_catalog(resolve,Input(language='pt-pt'))
        self.assertEqual(calls[-1],'pt-pt')
        with self.assertRaisesRegex(ValueError,'db'):
            select_catalog(lambda r: (_ for _ in ()).throw(ValueError('db')),req)

    def test_freeze_identity(self):
        for code in ('de','pt-br'):
            task=SimpleNamespace(drama_language=code,selection={'material':{'language':'pt'},'drama':{'language':'en'}})
            self.assertEqual(release_language(task),code)
            task.selection['drama']['language']='pt'
            self.assertEqual(release_language(task),'pt' if code=='pt-br' else code)


if __name__ == '__main__':
    unittest.main()
