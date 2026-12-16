"""Verify the optional CQ override at the FB worker's frozen request boundary."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features.fb_gpu import prepare_worker as fb
from features.random_gpu.profiles import SD_PROFILES


class FacebookCQ(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(profile=SD_PROFILES[fb.PROFILE],
            video_encoder='h264_nvenc', compositor_backend='cpu_legacy', ffmpeg='ffmpeg',
            allowed_source_hosts=('example.test',))
        self.raw = dict(job_id='fb-page-'+'1'*48, content_id='c',
            source_url='https://example.test/v.mp4', source_trim_tail_seconds=0,
            video_template='random_overlay', expected_profile=self.config.profile)
        self.inputs = (self.config, Path('s.mp4'), Path('out.mp4'),
            dict(duration=10., has_audio=True),
            dict(rotation_millidegrees=100, scale_bp=10000, tint_opacity_bp=900),
            {k: Path(k) for k in ('border','corners','opacity_video','tint')})

    def test_command(self):
        with patch.dict(os.environ, RANDOM_GPU_ASSET_CACHE_ROOT='/cache'):
            for cq in (None, 23):
                req = fb.validate_request(dict(self.raw, **({'nvenc_cq': cq} if cq else {})), self.config)
                cmd = fb.native_command(*self.inputs, req)
                spec = json.loads(cmd[cmd.index('--spec')+1])
                self.assertEqual(spec['canvas'], [480,854])
                self.assertEqual(spec['audio_bitrate'], 192000)
                if cq:
                    self.assertEqual(req['nvenc_cq'], 23)
                    self.assertEqual(spec['encoder_options'], dict(codec='h264', profile='high',
                        preset='P5', rc='vbr', cq=23, bitrate=0, fps=30, gop=60, idrperiod=60))
                else:
                    self.assertEqual(req, {k:self.raw[k] for k in ('job_id','content_id','source_url','expected_profile')})
                    self.assertIsNone(spec['encoder_options'])
                cmd = fb.build_command(*self.inputs, nvenc_cq=req.get('nvenc_cq',21))
                self.assertEqual(cmd[cmd.index('-cq')+1], str(cq or 21))
                self.assertEqual(cmd[cmd.index('-b:a')+1], '192k')

    def test_invalid_or_unrelated(self):
        for bad in (0, 22, 23.0, '23', True, 25, None):
            with self.assertRaises(fb.PrepareWorkerError):
                fb.validate_request(dict(self.raw, nvenc_cq=bad), self.config)
        self.assertTrue(fb.validate_request(dict(self.raw, page_pool=True),self.config)['page_pool'])
        with self.assertRaises(fb.PrepareWorkerError):
            fb.validate_request(dict(self.raw, nvenc_cq=23, page_pool=True),self.config)
        for profile,encoder in ((fb.PROFILE,'h264_nvenc'),(SD_PROFILES[fb.CPU_PROFILE],'libx264')):
            self.config.profile, self.config.video_encoder = profile, encoder
            old = dict(self.raw, expected_profile=profile)
            self.assertNotIn('nvenc_cq',fb.validate_request(old, self.config))
            with self.assertRaises(fb.PrepareWorkerError):
                fb.validate_request(dict(old,nvenc_cq=23), self.config)
