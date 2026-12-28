import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.pipeline_dispatch.worker import editor_has_priority


class PriorityTest(unittest.TestCase):
    def test_marker_by_itself_never_blocks(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'active'
            with patch.dict(os.environ, AI_VIDEO_EDITING_PRIORITY_FILE=str(path)):
                self.assertFalse(editor_has_priority({'backend':'gpu'}, 'prepare'))
                path.touch()
                self.assertFalse(editor_has_priority({'backend':'gpu'}, 'prepare'))

    @unittest.skipUnless(os.name == 'posix', 'production uses POSIX record locks')
    def test_only_local_gpu_prepare_yields_and_exit_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / 'active')
            code = ("import fcntl,sys; f=open(sys.argv[1],'w'); fcntl.lockf(f,fcntl.LOCK_EX); "
                    "print('locked',flush=True); sys.stdin.readline()")
            with patch.dict(os.environ, AI_VIDEO_EDITING_PRIORITY_FILE=path):
                with subprocess.Popen([sys.executable,'-c',code,path],stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE,text=True) as child:
                    try:
                        self.assertEqual(child.stdout.readline().strip(),'locked')
                        self.assertTrue(editor_has_priority({'backend':'gpu'},'prepare'))
                        self.assertFalse(editor_has_priority({'backend':'gpu'},'publish'))
                        self.assertFalse(editor_has_priority({'backend':'cpu'},'prepare'))
                    finally:
                        child.stdin.close()
                self.assertFalse(editor_has_priority({'backend':'gpu'},'prepare'))
