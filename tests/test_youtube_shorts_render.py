"""Local media only. There is no publisher, Google client or routing dependency."""
from pathlib import Path
import os
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from features.youtube_auto_publish import shorts_render as renderer


class TestShortsContract(unittest.TestCase):
    def test_labels_and_languages(self):
        self.assertEqual(renderer._language('ZH_Hant'), 'zh-tw')
        self.assertEqual(renderer._language('ko-KR'), 'ko')
        self.assertEqual(renderer._language('jp'), 'ja')
        self.assertEqual(renderer._language('../es'), 'en')
        for lang in renderer.LANGUAGES:
            with renderer.Image.open(renderer.ASSETS / (lang+'.png')) as img:
                self.assertEqual(img.size, (600, 560))
                for n in range(5):
                    self.assertTrue(img.crop((0,n*112,600,(n+1)*112)).getbbox())

    def test_channel_guide_is_selected_by_exact_identity(self):
        # Same language on two channels must never cross-promote the first one.
        channel = 'UCWHFGxdz9Da5xLxyFpY6O4A'
        for key, expected in [(channel, f'guide-v2-{channel}.mp4'),
                              (channel[:-1]+'B', 'guide-v2.mp4'), ('', 'guide-v2.mp4'),
                              ('../'+channel, 'guide-v2.mp4')]:
            with self.subTest(key=key), TemporaryDirectory() as tmp:
                probe = (dict(width=720, height=1280), dict(index=0), None, 10)
                with patch.object(renderer, '_probe', return_value=probe), \
                        patch.object(renderer, '_labels'), patch.object(renderer, '_verify'), \
                        patch.object(renderer, '_run') as encode, patch.object(renderer.os, 'replace'):
                    renderer.render(Path(tmp)/'in.mp4', Path(tmp)/'out.mp4', code='DEMO',
                                    language='es', channel_id=key)
                command = encode.call_args.args[0]
                inputs = [command[n+1] for n, flag in enumerate(command) if flag == '-i']
                self.assertEqual(Path(inputs[1]), renderer.ASSETS / expected)
                self.assertTrue(Path(inputs[1]).is_file())

    def test_invalid_job_stops_before_media(self):
        for value in ('ABC', 'abc4', '@234', 'ABCDE', ''):
            with self.assertRaises(ValueError):
                renderer.render(Path('source'), Path('output'), code=value, language='en')

    def test_render_guard_rejects_audio_or_container_overrun(self):
        video = dict(codec_name='h264', nb_frames='5394')
        audio = dict(codec_name='aac', duration='179.8')
        meta = dict(width=720, height=1280, duration_ms=179800)
        with patch.object(renderer, '_probe', return_value=(meta,video,audio,renderer.Fraction('179.8'))):
            renderer._verify(None,5100,None)
            audio['duration'] = '180.000001'
            with self.assertRaises(ValueError):
                renderer._verify(None,5100,None)
            audio['duration'] = '179.8'
            meta['duration_ms'] = 180001
            with self.assertRaises(ValueError):
                renderer._verify(None,5100,None)

    def test_cancelled_lease_is_propagated(self):
        with self.assertRaisesRegex(RuntimeError,'lost lease'):
            renderer.render(Path('a'),Path('b'), code='ABC1', language='en',
                            heartbeat=lambda: self.fail_lease())

    def fail_lease(self):
        raise RuntimeError('lost lease')


@unittest.skipUnless(os.getenv('SHORTS_MEDIA_TEST') and shutil.which('ffmpeg'), 'optional offline FFmpeg test')
class TestShortsMedia(unittest.TestCase):
    def test_local_render(self):
        with TemporaryDirectory() as tmp:
            source, target = Path(tmp)/'in.mp4', Path(tmp)/'out.mp4'
            for shape, seconds, desired in [('256x256', 3, 12800), ('180x320', 173, 179800), ('320x180', 2, None)]:
                with self.subTest(size=shape):
                    subprocess.run(['ffmpeg','-y','-v','error','-f','lavfi','-i',
                                    f'color=s={shape}:r=24:d={seconds}','-an','-c:v','libx264',str(source)],check=True)
                    if desired is None:
                        with self.assertRaisesRegex(ValueError, 'portrait'):
                            renderer.render(source, target, code='A7BC',language='ar')
                        continue
                    renderer.render(source,target,code='A7BC',language='zh-tw')
                    meta = renderer.probe(target)
                    self.assertEqual((meta['width'],meta['height']), (720,1280))
                    self.assertAlmostEqual(meta['duration_ms'],desired,delta=35)
                    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(target),'-f','null','-'],check=True)


if __name__ == '__main__':
    unittest.main()
