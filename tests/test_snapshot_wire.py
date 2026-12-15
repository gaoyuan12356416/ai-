import gzip
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch
import zlib

from features.gpu_offload.reader import accept_snapshot, warm_snapshot
from features.gpu_offload import snapshot_wire as wire


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root/'source'
        db = sqlite3.connect(self.source)
        db.executescript("CREATE TABLE catalog(k); CREATE TABLE effects(k); CREATE TABLE titles(k);")
        db.execute('INSERT INTO effects VALUES(zeroblob(?))',(3*wire.CHUNK,))
        db.commit()
        db.close()
        self.sha = wire.sha_file(self.source)
        self.manifest = json.dumps(dict(version='version_1', database='snapshots/version_1.sqlite3')).encode()
        self.head = struct.pack('!I', len(self.manifest))+self.manifest
        self.pointer = self.root/'current.json'
        self.pointer.write_bytes(b'previous')

    def install(self, body, codec='gzip', digest=None):
        stream = self.head+body
        return accept_snapshot(self.root, io.BytesIO(stream),len(stream),digest or self.sha,codec)

    def test_gzip_and_idempotent_plain(self):
        with wire.pack(self.source,self.root) as (stream,size,digest):
            data = stream.read()
            self.assertEqual(size,len(data))
            self.assertEqual(digest,self.sha)
        self.assertEqual(self.install(data)['version'],'version_1')
        self.assertEqual(wire.sha_file(self.root/'snapshots/version_1.sqlite3'),self.sha)
        self.assertEqual(self.install(self.source.read_bytes(),'identity')['bytes'],self.source.stat().st_size)

    def test_broken_frames_retain_current(self):
        data = gzip.compress(self.source.read_bytes())
        for content in (data[:-1],data+b'junk',data+data,b'bad'):
            with self.assertRaises((ValueError,zlib.error)):
                self.install(content)
        with self.assertRaises(ValueError):
            self.install(data, digest='a'*64)
        with self.assertRaises(ValueError):
            self.install(data,'unsupported')
        self.assertEqual(self.pointer.read_bytes(),b'previous')
        self.assertEqual(list((self.root/'snapshots').iterdir()),[])

    def test_limits_and_database_validation(self):
        with patch.object(wire,'MAX_RAW',32), self.assertRaises(ValueError):
            self.install(gzip.compress(b'b'*33))
        with patch.object(wire,'MAX_WIRE',30):
            with self.assertRaises(ValueError), wire.pack(self.source,self.root):
                self.fail()
        with self.assertRaises(sqlite3.Error):
            self.install(gzip.compress(b'bad sqlite'), digest=hashlib.sha256(b'bad sqlite').hexdigest())
        self.assertEqual(self.pointer.read_bytes(),b'previous')

    def test_corruption_after_transfer_is_detected_before_publication(self):
        def corrupt(path):
            self.assertTrue(path.name.startswith('.incoming-'))
            with path.open('ab') as output:
                output.write(b'unexpected')
            return wire.sha_file(path)

        with patch('features.gpu_offload.reader.sha_file', side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, 'snapshot_checksum_mismatch'):
                self.install(gzip.compress(self.source.read_bytes()))
        self.assertEqual(self.pointer.read_bytes(), b'previous')
        self.assertFalse(list((self.root/'snapshots').iterdir()))

    def test_incomplete_database_keeps_last_verified_copy(self):
        with sqlite3.connect(self.source) as db:
            db.execute('DROP TABLE titles')
        db.close()
        with self.assertRaises(sqlite3.Error):
            self.install(gzip.compress(self.source.read_bytes()), digest=wire.sha_file(self.source))
        self.assertEqual(self.pointer.read_bytes(), b'previous')
        self.assertFalse(list((self.root/'snapshots').iterdir()))

    def test_warmup_pins_one_version_and_yields_to_new_upload(self):
        self.install(gzip.compress(self.source.read_bytes()))
        changed = threading.Event()
        with patch('features.gpu_offload.reader.period_index') as index:
            warm_snapshot(self.root, changed)
            self.assertEqual(index.call_count, 2)
            first, second = (call.args for call in index.call_args_list)
            self.assertIs(first[1], second[1])
            self.assertEqual(first[1][0]['version'], 'version_1')
            self.assertLess(first[3], second[3])
            index.reset_mock()
            index.side_effect = lambda *_: changed.set()
            warm_snapshot(self.root, changed)
            self.assertEqual(index.call_count, 1)
