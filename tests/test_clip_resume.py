import time
import unittest
from unittest.mock import MagicMock, patch

import requests

from ai_video_editing import catalog_imports as ci


class ResumeTest(unittest.TestCase):
    def read(self, tag='"v1"', status=206, content_range='bytes 3-5/6', original='"v1"'):
        def broken(*args):
            yield b'abc'
            raise requests.ConnectionError("interrupted")
        first = MagicMock(headers={'ETag':original})
        first.iter_content.side_effect = broken
        next_part = MagicMock(headers={'ETag':tag,'Content-Range':content_range},status_code=status)
        next_part.iter_content.return_value = [b'def']
        self.http = MagicMock()
        self.http.get.return_value = next_part
        with patch.object(ci,'safe_url',return_value='https://example.invalid/test'):
            return b''.join(ci.resumable_chunks(self.http,first,'url',6,time.monotonic()))

    def test_resume_exact_offset(self):
        self.assertEqual(b'abcdef',self.read())
        self.assertEqual(self.http.get.call_args.kwargs['headers']['If-Range'],'"v1"')
        self.assertEqual(self.http.get.call_args.kwargs['headers']['Range'],'bytes=3-')

    def test_no_splicing_different_versions(self):
        for bad in (dict(tag='"v2"'),dict(status=200),dict(content_range='bytes 2-5/6')):
            with self.assertRaises(ci.Fault):
                self.read(**bad)
        with self.assertRaises(requests.ConnectionError):
            self.read(original='W/"v1"')
        self.http.get.assert_not_called()
