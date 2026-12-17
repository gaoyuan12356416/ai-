"""Fixture-only tests: no credentials, generation request, publication or database writes."""
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from features import social_trends as trends
from features.social_trends import refresh
from features.tt_promotion import pub_copy
from features.youtube_auto_publish import shorts_copy as yt
from features.drama_synthesis.youtube import YouTubeHTTPClient

CFG=dict(title_template="{name}",caption_template="【{code}】\n{desc}\n#Shorts",ai_copy="general")
MATERIAL=dict(macro_name="La ciudad sitiada",macro_desc="Hay una ciudad en el ático. Los vikingos la rodean.")
DRAFT=dict(id="shorts",
           question="¿Salvarías la ciudad?",tags=["CiudadSitiada","FantasíaMedieval"],
           keywords=["dramas cortos","ciudad en miniatura","asedio vikingo","reino escondido"])


class Trends(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        for m in (trends, refresh):
            p=patch.object(m,"CACHE",self.root)
            p.start()
            self.addCleanup(p.stop)

    def seed(self,platform,lang,*words):
        refresh.save(platform,lang,platform+"_fixture",time.time(),[(w,100-i) for i,w in enumerate(words)])

    def test_market_and_plot(self):
        self.seed("youtube","ru","зомби апокалипсис","фантастика","мини сериалы")
        self.seed("youtube","es","dramas en español","dramas cortos")
        self.seed("youtube","fr","drama en français","drama en francais","mini série")
        data=trends.select("youtube","ru-RU","Город","Короли зомби")
        self.assertEqual(data["tags"][:2],["ЗомбиАпокалипсис","Фантастика"])
        self.assertNotIn("ЗомбиАпокалипсис",trends.select("youtube","ru","Брак","Любовь")["tags"])
        d=trends.select("youtube","fr","Les princes","quatre princes",["ShortDrama","DramaPendek","ละครสั้น"])
        self.assertEqual(d["tags"],["DramaEnFrançais","MiniSérie","RomanceFantastique"])
        self.assertIn("drama en francais",d["keywords"])
        self.assertEqual(trends.select("youtube","es-MX","La ciudad","vikingos")["tags"][-1],"FantasíaMedieval")

    def test_channels_separate_and_unrelated_topics_excluded(self):
        task={"facts":{"series":"A betrayal, then revenge."},"language":"en","title":"A Secret"}
        for channel,word in (("x","Betrayal"),("fb","Revenge"),("tt","Secret")):
            self.seed(channel,"en","CelebrityGossip","Shorts",word)
            result=trends.adapt(channel,task,["Revenge","Betrayal"])
            self.assertEqual(result["tags"][0],word)
            self.assertNotIn("CelebrityGossip",result["tags"])
            self.assertNotIn("Shorts",result["tags"])

    def test_missing_stale_corrupt_never_cross_market(self):
        self.seed("fb","en","Revenge")
        self.assertEqual(trends.read_feed("x","en")[0],[])
        self.assertEqual(trends.read_feed("fb","fr")[0],[])
        with patch.object(time,"time",return_value=time.time()+90000):
            self.assertEqual(trends.read_feed("fb","en")[1],"expired")
        (self.root/"fb/en.json").write_text("{",encoding="utf8")
        self.assertEqual(trends.select("fb","en","Story","revenge")["source"],"story")

    def test_description_and_actual_snippet(self):
        self.seed("youtube","es","dramas en español","dramas cortos")
        with patch.object(yt,"_draft",return_value=DRAFT):
            meta=yt.generate(CFG,"AB23",MATERIAL,"es")
        text=meta["description"]
        self.assertEqual(meta["source"],"ai")
        self.assertEqual(meta["title"],"【AB23】👈The Key To Full Series Right Here!")
        self.assertTrue(text.startswith("🔍 【AB23】\n\n💬 ¿"))
        self.assertNotIn("ciudad en el ático",text)
        self.assertIn("\n\n💬 ¿",text)
        self.assertIn("③ Ingresa el código AB23.",text)
        self.assertTrue(text.endswith("#DramasEnEspañol #DramasCortos #FantasíaMedieval"))
        self.assertNotIn("#shorts",text.lower())
        self.assertEqual(text.count("AB23"),2)
        self.assertTrue(8<=len(meta["tags"])<=12)
        self.seed("youtube","es","miniseries")
        session=Mock()
        session.post.return_value=Mock(status_code=200,headers={"Location":"https://example.invalid/upload"})
        client=YouTubeHTTPClient(session_factory=lambda:session)
        client.begin_resumable("fake",title=meta["title"],description=text,size=42,tags=meta["tags"])
        snippet=session.post.call_args.kwargs["json"]["snippet"]
        self.assertEqual(snippet["tags"],meta["tags"])
        self.assertEqual(snippet["description"],text)
        client.begin_resumable("fake",title="other",description="other",size=49)
        self.assertNotIn("tags",session.post.call_args.kwargs["json"]["snippet"])

    def test_existing_templates_and_fallback(self):
        with patch.object(yt,"_draft",return_value={"error":"busy"}):
            for mode in ("general","no"):
                meta=yt.generate(dict(CFG,ai_copy=mode),"K9M3",MATERIAL,"es")
                self.assertNotIn("#shorts",meta["description"].lower())
                self.assertIn("\n③ Ingresa el código K9M3.",meta["description"])
                self.assertIn("#FantasíaMedieval",meta["description"])
        for lang in trends.LOCALES:
            text=yt.texts(CFG,"DEMO",MATERIAL,language=lang)
            self.assertEqual(text["title"],"【DEMO】👈The Key To Full Series Right Here!")
            self.assertNotIn(MATERIAL["macro_desc"],text["description"])
            self.assertEqual(text["description"].count("DEMO"),2)
            self.assertNotRegex(text["description"],r"(?i)#shorts(?!\w)")
            self.assertTrue(text["description"].splitlines()[-1].startswith("#"))

    def test_tt_manual_and_receipt_protection(self):
        self.seed("tt","es","Venganza")
        c=sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE TABLE ttp_copy(slot_key,facts,state,caption_body,source,reason,lease)")
        args=({"drama_language":"es"},{"drama_name":"Traición","description":"Su venganza","content_id":"1"},
              {"caption_template":"🔍 【{code}】\n{desc}\n#Shorts"})
        pub_copy.submit(c,"a",*args,"manual #LoMio")
        pub_copy.submit(c,"b",*args,None)
        pub_copy.submit(c,"c",*args,None,adopted={"caption":"approved","source":"ai"})
        got=[r[0] for r in c.execute("select caption_body from ttp_copy order by rowid")]
        self.assertEqual(got[0],"manual #LoMio")
        self.assertEqual(got[2],"approved")
        self.assertIn("【{code}】",got[1])
        self.assertIn("#Venganza",got[1])
        self.assertNotIn("#Shorts",got[1])
        facts=pub_copy.draft_facts("x",*args)
        body="🔍 【{code}】\n👉 perfil\nbusca el código\nprimero\nsegundo\n#Drama #Conflicto"
        actual=pub_copy.localized_caption(facts,body)
        self.assertEqual(actual.splitlines()[:-1],body.splitlines()[:-1])
        self.assertTrue(actual.splitlines()[-1].startswith("#Venganza"))

    def test_trend_extraction(self):
        now=time.time()
        raw='<h3 data-timestamp=%s>today</h3><ol class=trend-card__list><li><a class=trend-link>#Secret</a></li></ol>'%now
        self.assertEqual(refresh.x_data(raw)[2][0][0],"Secret")
        sample='Mexico, read Dec 15, 2026. {"position":3,"url":"https://www.tiktok.com/tag/abc","name":"#abc"}'
        self.assertEqual(refresh.tt_data(sample)[2],[("abc",98)])
        with self.assertRaises(ValueError):
            refresh.tt_data('no updated date')
