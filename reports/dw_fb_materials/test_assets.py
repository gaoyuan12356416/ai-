"""Offline regression checks for report correlation, transfer and group scope."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from access import active_actor,authorize
from assets import AssetError,selection,owner
from preview import direct,preview,PreviewError
from test_report import sessions,snapshot
from transfer import transfer


class Assets(unittest.TestCase):
    def test_reference(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            snapshot(root)
            req=dict(mid=1,ad='120255220968520001',video='55500031025002')
            self.assertEqual(selection(req,root)[6],'CID1')
            for wrong in [dict(mid=2),dict(ad='120255220968520002'),dict(video=''),dict(video='1')]:
                self.assertRaises(AssetError,selection,dict(req,**wrong),root)
            with closing(sqlite3.connect(root/'report.sqlite')) as db:
                db.execute("INSERT INTO lookup VALUES('ad','123456789',1,?)",
                           (json.dumps(['123456789','12345','67890','552221']),))
                db.commit()
            self.assertEqual(selection(dict(mid=1,ad='123456789',video='67890'),root)[2],'123456789')

    def test_group_and_identity(self):
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/'auth'
            group=sessions(db)
            perms=dict(membership=lambda:group,tenants=lambda:{'org'})
            actor={}
            self.assertEqual(authorize('sid=member',db,actor=actor,cookie_name='sid',**perms),200)
            self.assertEqual(actor,dict(user_id='1',tenant_key='org'))
            self.assertNotEqual(owner(actor),owner(dict(actor,tenant_key='elsewhere')))
            self.assertNotEqual(owner(actor),owner(dict(actor,user_id='2')))
            self.assertTrue(active_actor(dict(actor,user_id=1),dbpath=db,**perms))
            group.clear()
            self.assertFalse(active_actor(dict(actor,user_id=1),dbpath=db,**perms))
            self.assertEqual(authorize('sid=member',db,cookie_name='sid',**perms),403)

    def test_player_scope(self):
        self.assertFalse(direct('https://bad.fbcdn.net@evil.invalid/v.mp4'))
        self.assertFalse(direct('https://foo.fbcdn.net/v.mp4?bytestart=5'))
        player=dict(adID='12345',videoID='67890',isPlayable=True,playbackDuration=1000,
                    videoURIHD='https://img.fbcdn.net/test.mp4',videoURISD='https://img.fbcdn.net/low.mp4')
        def get(url,**kwargs):
            if 'graph.facebook' in url:
                return Mock(status_code=200,json=lambda:{'data':[{'body':'<iframe src="https://www.facebook.com/ads/api/preview_iframe.php"></iframe>'}]})
            return Mock(status_code=200,content=json.dumps(dict(videoMediaData=[dict(player,adID='45678'),player])).encode())
        with patch('preview.requests.get',get):
            self.assertEqual([p[1] for p in preview('12345','67890','unused')],['HD','SD'])
            self.assertRaises(PreviewError,list,preview('12345','98765','unused'))
            self.assertRaises(PreviewError,list,preview('54321','','unused'))

    def test_sd_retry(self):
        variants=[('12345','HD','first',1),('12345','SD','second',1)]
        with patch('transfer.Reader'), patch('transfer.preview',return_value=variants), \
                patch('transfer.upload',side_effect=[PreviewError('failed'),('key',)]) as call:
            result=transfer(dict(ad_id='11122',expected_video='12345'),lambda:None)
            self.assertEqual(result,('12345','SD','key'))
            self.assertEqual(call.call_count,2)
