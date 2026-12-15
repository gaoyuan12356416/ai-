"""Offline regression checks for historical coverage, deduplication and post access."""
import gzip
import shutil
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from features.tt_landing.collect import database, ingest, recover_routes
from features.tt_landing.report import render


def line(second, path, status=200, method='GET'):
    return ('198.51.100.9 - - [02/Dec/2026:10:00:%02d +0000] "%s %s HTTP/2.0" %s 11 "-" "Mobile Safari" "-"\n'
            % (second,method,path,status)).encode()


class BridgeTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.path=self.root/'report.sqlite3'
        self.key=b'k'*32
        self.log=self.root/'access.log'
        self.routes={'AB12':('12','StoryABCDE','frozen','2026-12-02T10:00:02Z')}
        self.admin=dict(user_id='a',role='admin',tenant_key='one')
        self.row=dict(platform='tiktok',tenant='one',owner='author',drama='StoryABCDE',drama_label='Story',
                      channel='tiktok:5',publish_template='tt_promotion:2',link_id='tiktok:post:12',
                      tt_identity=['author','2','tiktok:5','StoryABCDE','material','pub'],
                      publications=[dict(date='2026-12-02')])
        self.catalog=({'frozen':[('12',self.row)]},{'StoryABCDE':{'Story'}},'one')
        self.log.write_bytes(b''.join([
            line(0,'/tt?af_adset_id=profile'),line(1,'/tt-code'),line(1,'/api/public/tt-code/resolve?source=Search&query=AB12'),
            line(3,'/api/public/tt-code/resolve?source=Search&query=AB12'),
            line(4,'/api/public/tt-code/resolve?source=Search&query=NONE',404),
            line(5,'/api/public/tt-code/resolve?source=Featured&query=StoryABCDE'),
            line(6,'/api/public/tt-landing/event?event=result&source=Search&q=AB12&cid=StoryABCDE&mode=code_exact&ui=en&entry=/tt&account=profile',204,'POST'),
            line(7,'/api/public/tt-landing/event?event=continue&source=Search&q=AB12&cid=StoryABCDE&mode=code_exact&ui=en&entry=/tt&account=profile',204,'POST'),
            line(8,'/api/public/tt-landing/event?event=featured_open&source=Featured&q=StoryABCDE&cid=StoryABCDE&mode=generic_fallback',204,'POST')]))
        with closing(database(self.path)) as db:
            ingest(db,self.log,self.key,self.routes)
            with db: db.execute("INSERT INTO instrumentation(start) VALUES ('2026-12-02T10:00:06Z')")

    def view(self,actor=None,**query):
        args=dict(start=['2026-12-02'],end=['2026-12-02'])
        args.update(query)
        return render(actor or self.admin,args,path=self.path,catalog=self.catalog)

    def assign_fixture_visits(self):
        # Give the legacy event fixture real origin assignments so its metrics
        # and publication-scope assertions also exercise the experiment join.
        with closing(database(self.path)) as db, db:
            db.execute("INSERT INTO tt_experiment VALUES ('tt-detail-v1','2026-12-02T10:00:00Z')")
            visit=0
            for file_key,offset,kind in db.execute("SELECT file_key,offset,kind FROM event ORDER BY stamp,offset"):
                if kind=='page':
                    visit+=1
                db.execute('INSERT INTO tt_visit VALUES (?,?,?,?)',
                           (file_key,offset,str(visit)*32,'a' if kind=='page' else ''))

    def test_metrics_and_coverage(self):
        self.assign_fixture_visits()
        result=self.view()
        m=result['total']['metrics']
        self.assertEqual([m[k] for k in ('pv','uv','search','featured','hit','miss','matched','outbound','click_rate')],
                         [2,1,3,1,3,1,1,2,100])
        self.assertEqual((result['total']['history'],result['total']['telemetry']),('partial','partial'))
        self.assertIsNone(self.view(end=['2026-12-01'],start=['2026-12-01'])['total']['metrics']['pv'])
        with closing(database(self.path)) as db:
            with db: db.execute("UPDATE instrumentation SET start='2026-12-03T00:00:00Z'")
        self.assertIsNone(self.view()['total']['metrics']['outbound'])

    def test_scope_and_query(self):
        self.assign_fixture_visits()
        author=dict(self.admin,role='user',user_id='author')
        result=self.view(author,by=['channel'])['rows']
        self.assertEqual([r['key'] for r in result],['tiktok:5'])
        self.assertEqual(result[0]['metrics']['matched'],1)
        self.assertIsNone(result[0]['metrics']['pv'])
        self.assertEqual(self.view(dict(self.admin,tenant_key='foreign'),by=['code'])['rows'],[])
        self.assertEqual(self.view(dict(author,user_id='other'),by=['code'])['rows'],[])
        profile=self.view(cut=['entry_account:profile'])['total']['metrics']
        self.assertEqual((profile['pv'],profile['continued'],profile['search']),(1,1,None))
        self.assertEqual(self.view(term=['material'])['total']['metrics']['matched'],1)
        with patch.dict(self.catalog[0],{'frozen':[('12',self.row),('13',self.row)]}):
            self.assertEqual(self.view(author,by=['channel'])['rows'],[])

    def test_independent_visits_and_edge_replay(self):
        a,b,c,d = ('1'*32,'f'*32,'2'*32,'e'*32)
        def tagged(data,tag,edge='-'):
            return data.rstrip()+(' "'+tag+'" "eo='+edge+'"\n').encode()
        def action(v,k):
            return line(12,'/api/public/tt-landing/event?event='+k+'&visit='+v+'&source=Search&q=AB12&cid=StoryABCDE&mode=code_exact',204,'POST')
        with self.log.open('ab') as log:
            for row in [
                tagged(line(9,'/tt?visit='+b),'tt=a:'+a,'requestA'),
                tagged(line(10,'/tt-code'),'tt=b:'+b,'requestB'),
                tagged(line(10,'/tt'),'tt=a:'+c),
                tagged(line(10,'/tt'),'tt=b:'+d).replace(b'Mobile Safari',b'Preview'),
                tagged(line(11,'/api/public/tt-code/resolve?source=Search&query=AB12'),'visit='+a),
                action(a,'continue'),action(a,'continue'),action(b,'preview'),action(b,'detail'),
                action('d'*32,'continue'),action(d,'continue')]:
                log.write(row)
        with closing(database(self.path)) as db:
            ingest(db,self.log,self.key,self.routes)
            ingest(db,self.log,self.key,self.routes)
            # An edge overwrite of an origin row retains assignment without another PV.
            with db:
                db.execute("UPDATE event SET country='US' WHERE file_key='eo:requestA'")
                db.execute("INSERT INTO tt_experiment VALUES ('tt-detail-v1','2026-12-02T10:00:09Z')")
        result=self.view(by=['variant'])
        ma,mb=[r['metrics'] for r in result['experiment']]
        self.assertEqual((ma['pv'],ma['uv'],ma['search'],ma['outbound'],ma['converted'],ma['visit_rate']),(2,1,1,2,1,50))
        self.assertEqual((mb['pv'],mb['previews'],mb['details'],mb['outbound'],mb['visit_rate']),(1,1,1,0,0))
        self.assertEqual({r['key'] for r in result['rows']},{'a','b'})
        self.assertEqual(result['total']['metrics']['pv'],3)
        self.assertEqual(self.view(cut=['variant:b'])['total']['metrics']['pv'],1)
        self.assertIsNone(self.view(cut=['code:AB12'])['experiment'][0]['metrics']['visit_rate'])
        author=dict(self.admin,role='user',user_id='author')
        private=self.view(author)['experiment'][0]['metrics']
        self.assertIsNone(private['pv'])
        self.assertIsNone(private['converted'])
        self.assertIsNone(private['visit_rate'])
        self.assertEqual(private['continued'],2)
        with closing(database(self.path)) as db:
            with db: db.execute("UPDATE tt_experiment SET start='2026-12-02T10:00:10Z'")
        result=self.view(by=['variant'])
        self.assertEqual(result['experiment_since'],'2026-12-02T10:00:10Z')
        self.assertEqual([x['metrics']['pv'] for x in result['experiment']],[1,1])
        self.assertEqual(result['experiment'][0]['metrics']['outbound'],0)
        self.assertEqual({r['key'] for r in result['rows']},{'a','b'})
        self.assertEqual(result['total']['metrics']['outbound'],0)
        self.assertEqual(result['total']['metrics']['pv'],2)
        self.assertEqual(self.view()['rows'][0]['metrics']['pv'],2)
        self.assertFalse(self.view(end=['2026-12-01'],start=['2026-12-01'])['in_experiment_range'])
        self.assertEqual(self.view(end=['2026-12-01'],start=['2026-12-01'])['rows'],[])
        self.assertEqual([row['key'] for row in self.view(start=['2026-12-01'])['rows']],['2026-12-02'])

    def test_outbound_tags_are_bound_to_destination_and_visit(self):
        token='334513db74999bf565311a89'
        with self.log.open('ab') as log:
            for visit,kind in [('2','continue'),('1','detail'),('1','continue'),('1','continue')]:
                log.write(line(15,'/api/public/tt-landing/event?event='+kind+'&visit='+visit*32+
                               '&source=Search&mode=code_exact&q=ab12&cid=StoryABCDE&tl='+token,204,'POST'))
        with closing(database(self.path)) as db:
            ingest(db,self.log,self.key,self.routes)
            ingest(db,self.log,self.key,self.routes)
            self.assertEqual(db.execute("""SELECT token,kind,visit FROM tt_outbound
                JOIN event USING(file_key,offset) JOIN tt_visit USING(file_key,offset)""").fetchall(),
                             [(token,'continue','1'*32)])

    def test_rotation_and_resume(self):
        compressed=self.root/'access.log-20261203.gz'
        with self.log.open('rb') as src,gzip.open(compressed,'wb') as dst:
            shutil.copyfileobj(src,dst)
        with closing(database(self.path)) as db:
            ingest(db,compressed,self.key,self.routes)
            ingest(db,compressed,self.key,self.routes)
            with self.log.open('ab') as f: f.write(line(9,'/tt-code'))
            ingest(db,self.log,self.key,self.routes)
            ingest(db,self.log,self.key,self.routes)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM event').fetchone()[0],10)
        self.assign_fixture_visits()
        self.assertEqual(self.view()['total']['metrics']['pv'],3)
        self.log.write_bytes(line(10,'/tt'))
        with closing(database(self.path)) as db:
            ingest(db,self.log,self.key,self.routes)
        # A subsequent unassigned opening cannot increase the experiment PV.
        self.assertEqual(self.view()['total']['metrics']['pv'],3)
        with closing(database(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event WHERE kind='page'").fetchone()[0],4)

    def test_abc_is_separate_from_both_ab_periods_and_delayed_clicks_follow_visit(self):
        old,a,b,c,tool=[v*32 for v in '12345']
        with self.log.open('ab') as log:
            for second,arm,visit in [(8,'a','f'*32),(9,'b',old),(10,'abc_a',a),
                                     (11,'abc_b',b),(12,'abc_c',c),(13,'abc_c',tool)]:
                raw=line(second,'/tt-code?variant=abc_c').rstrip()
                if visit==tool: raw=raw.replace(b'Mobile Safari',b'HeadlessChrome')
                log.write(raw+f' "tt={arm}:{visit}" "eo=-"\n'.encode())
            for visit in [old,c,c]:
                log.write(line(14,'/api/public/tt-landing/event?event=continue&visit='+visit,204,'POST'))
        with closing(database(self.path)) as db:
            ingest(db,self.log,self.key,self.routes)
            with db:
                db.executemany("INSERT INTO tt_experiment VALUES (?,?)",
                    [('tt-detail-v1','2026-12-02T10:00:07Z'),('tt-detail-sticky-v1','2026-12-02T10:00:09Z')])
        result=self.view(by=['variant'])
        self.assertEqual(result['abc_since'],'2026-12-02T10:00:10Z')
        self.assertEqual([r['key'] for r in result['experiment']],['abc_a','abc_b','abc_c'])
        self.assertEqual([r['metrics']['pv'] for r in result['experiment']],[1,1,1])
        self.assertEqual([r['metrics']['converted'] for r in result['experiment']],[0,0,1])
        self.assertEqual(result['sticky_experiment'][1]['metrics']['outbound'],1)
        self.assertEqual(result['previous_experiment'][0]['metrics']['pv'],1)
        self.assertEqual(self.view(cut=['variant:abc_c'])['total']['metrics']['outbound'],2)
        self.assertEqual(self.view(cut=['variant:b'])['experiment'],[])
        self.assertEqual(self.view(start=['2026-12-01'],end=['2026-12-01'])['experiment'],[])

    def test_sticky_split_follows_page_time_and_keeps_individual_visits(self):
        before,first,again,other = [c*32 for c in '1234']
        with self.log.open('ab') as log:
            # The same browser returns through the other entry. Each PV has its own visit.
            for second,path,arm,visit in [(9,'/tt','b',before),(10,'/tt','a',first),
                                          (11,'/tt-code','a',again),(12,'/tt','b',other)]:
                log.write(line(second,path).rstrip()+f' "tt={arm}:{visit}" "eo=-"\n'.encode())
            for visit in [before,again,again]:
                log.write(line(13,'/api/public/tt-landing/event?event=continue&visit='+visit,204,'POST'))
        with closing(database(self.path)) as db:
            ingest(db,self.log,self.key,self.routes)
            with db:
                db.executemany("INSERT INTO tt_experiment VALUES (?,?)",
                               [('tt-detail-v1','2026-12-02T10:00:08Z'),
                                ('tt-detail-sticky-v1','2026-12-02T10:00:10Z')])
        result=self.view(by=['variant'])
        self.assertTrue(result['sticky'])
        self.assertEqual(result['experiment_since'],'2026-12-02T10:00:10Z')
        self.assertEqual(result['previous_since'],'2026-12-02T10:00:08Z')
        a,b=[r['metrics'] for r in result['experiment']]
        self.assertEqual((a['pv'],a['uv'],a['converted'],a['visit_rate']),(2,1,1,50))
        self.assertEqual((b['pv'],b['outbound'],b['visit_rate']),(1,0,0))
        old=result['previous_experiment'][1]['metrics']
        self.assertEqual((old['pv'],old['outbound'],old['visit_rate']),(1,1,100))
        self.assertEqual(result['total']['metrics']['pv'],4)
        self.assertEqual({r['key'] for r in result['rows']},{'a','b','random_b'})
        history=self.view(cut=['variant:random_b'])
        self.assertEqual(history['experiment'],[])
        self.assertEqual(history['total']['metrics']['visit_rate'],100)
        self.assertEqual(self.view(cut=['variant:b'])['previous_experiment'],[])
        self.assertEqual(self.view(start=['2026-12-01'],end=['2026-12-01'])['experiment'],[])
        self.assertEqual(self.view(start=['2026-12-03'],end=['2026-12-03'])['previous_experiment'],[])

    def test_deferred_routing(self):
        self.assign_fixture_visits()
        with closing(database(self.path)) as db:
            with db: db.execute("UPDATE event SET route_queue='',route_key=''")
            recover_routes(db,self.routes)
            recover_routes(db,self.routes)
        metrics=self.view()['total']['metrics']
        self.assertEqual((metrics['pv'],metrics['matched']),(2,1))


if __name__=='__main__':
    unittest.main()
