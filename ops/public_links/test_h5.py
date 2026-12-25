from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,main,mock
import html
import links
import project_h5
from test_links import sample

class Variants(TestCase):
    def test_frozen_ids_and_mobo(self):
        with TemporaryDirectory() as d:
            work=Path(d)
            path=work/'ids.sqlite3'
            with closing(links.connect(path,True)) as con, \
                  mock.patch.object(links,'PUBLIC',work), \
                  mock.patch.object(project_h5,'PUBLIC',work), \
                  mock.patch.object(project_h5,'DB',path), \
                  mock.patch.object(links,'write_public',side_effect=self.write):
                keys=[]
                for n,(site,key,p) in enumerate([('2310','101','/s2l/fb/101.html'),('2116','101','/s/9'),('2250','40001','/s2l/tt/40001.html'),('2284','youtube-long-'+'9'*32,'/s2l/youtube/45.html'),('2116','888','/s/8')]):
                    r=sample(site,key)[0]
                    if n==4:
                        con.execute("INSERT INTO meta VALUES (?,?)",('mobo:'+r.identity,'https://ai.yingliangads.com/m/exampleM'))
                        con.commit()
                    with mock.patch.object(links,'read_original',return_value=(r,'frozen')):
                        body=links.materialize(con,p,want_h5=True)
                        orig=links.materialize(con,p)
                    self.assertEqual(orig,(work/p[1:]).read_bytes())
                    if n==4:
                        self.assertEqual(body,orig)
                        self.assertFalse((work/'alt'/p[1:]).exists())
                        continue
                    public=links.lookup(con,r.identity)['public']
                    keys.append(public)
                    if n!=1:self.assertEqual(public,key)
                    self.assertEqual(body,(work/'alt'/p[1:]).read_bytes())
                    target='https://popsreel.com/series/'+r.dp+'/1?pixel_id=1180537561309413&c=gyshemei&af_c_id='+public
                    self.assertEqual(body,links.wrapper(target))
                    self.assertEqual(body.count(html.escape(target).encode()),3)
                self.assertEqual(len(set(keys)),4)
                self.assertTrue(project_h5.project(verify=True))
                self.assertTrue(project_h5.project(after=4))
                self.assertEqual(5,con.execute('SELECT count(*) FROM paths').fetchone()[0])

    @staticmethod
    def write(p,body):
        dest=links.PUBLIC/p[1:]
        dest.parent.mkdir(parents=True,exist_ok=True)
        if dest.exists():assert dest.read_bytes()==body
        dest.write_bytes(body)

if __name__=='__main__':main()
