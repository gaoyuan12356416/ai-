"""Local media only. There is no publisher, Google client or routing dependency."""
from pathlib import Path
import io
import array
import os
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from features.youtube_auto_publish import shorts_render as renderer
from features.youtube_auto_publish import shorts_profile as profiles


CHANNEL = 'UC' + 'a'*22


def image(color, size=(96, 96)):
    stream = io.BytesIO()
    renderer.Image.new('RGB', size, color).save(stream, format='PNG')
    return stream.getvalue()


def profile():
    return profiles.ChannelProfile(CHANNEL, 'True Stories', '@stories', image('red'), image('navy', (512, 288)))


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

    def test_no_permission_to_render_generic_or_wrong_channel(self):
        for key, data in [(CHANNEL,None),('',profile()),('UC'+'b'*22,profile()),('../'+CHANNEL,profile())]:
            with self.subTest(key=key), TemporaryDirectory() as tmp:
                probe = (dict(width=720, height=1280), dict(index=0), None, 10)
                with patch.object(renderer, '_probe', return_value=probe), patch.object(renderer, '_run') as encode:
                    with self.assertRaises(profiles.ProfileError):
                        renderer.render(Path(tmp)/'in.mp4', Path(tmp)/'out.mp4', code='DEMO',
                                        language='es', channel_id=key, profile=data)
                    encode.assert_not_called()

    def test_both_layers_use_correct_portrait_and_optional_banner(self):
        feed, home = profiles.cards(CHANNEL, profile())
        self.assertEqual(feed.getpixel((112,304)), (255,0,0,255))
        self.assertEqual(feed.getpixel((565,373)), (255,0,0,255))
        self.assertEqual(home.getpixel((114,236)), (255,0,0,255))
        self.assertEqual(home.getpixel((331,60)), (0,0,128,255))
        cid='UC'+'b'*22
        for name in ('Velora Drama Stories', 'ละครฮิต', '一刻追劇', '몰입극장', 'A'*98, '🎬Moon'):
            second = profiles.ChannelProfile(cid, name, '@actual', image('blue'))
            feed, home = profiles.cards(cid, second)
            self.assertEqual(feed.getpixel((112,304)), (0,0,255,255))
            self.assertEqual(home.getpixel((331,100)), (0,0,255,255))
            self.assertEqual(home.getpixel((100,60))[-1], 0)
            self.assertLessEqual(home.getbbox()[3], 347)

    def test_corrupt_content_cannot_become_generic(self):
        for avatar, banner, error in ((b'error', b'', 'avatar'), (image('blue'), b'error', 'banner')):
            data = profiles.ChannelProfile(CHANNEL, 'ABC', '@test', avatar, banner)
            with self.assertRaisesRegex(profiles.ProfileError, error):
                profiles.cards(CHANNEL, data)

    def test_download_rejects_identity_or_url_changes_before_network(self):
        with patch.object(profiles.requests.Session, 'get') as get:
            for url in ('https://yt3.ggpht.com.evil.test/a', 'http://yt3.ggpht.com/a',
                        'https://yt3.ggpht.com@evil.test/a', 'file:///test', 'https://yt3.ggpht.com/../a'):
                with self.assertRaises(profiles.ProfileError):
                    profiles.load_profile(CHANNEL,dict(id=CHANNEL,name='Show',avatar=url,banner=''))
            with self.assertRaisesRegex(profiles.ProfileError,'identity'):
                profiles.load_profile(CHANNEL,dict(id='UC'+'b'*22,name='Show',avatar='https://yt3.ggpht.com/a',banner=''))
            get.assert_not_called()

    def test_no_banner_only_if_omitted_by_channel(self):
        data = dict(id=CHANNEL,name='Show',handle='@abc',avatar='https://yt3.ggpht.com/ytc/a=s800',banner='')
        with patch.object(profiles.requests.Session, 'get') as get:
            get.return_value.__enter__.return_value = result = Mock(status_code=200,headers={})
            result.iter_content.return_value = [image('green')]
            self.assertEqual(profiles.load_profile(CHANNEL,data).banner, b'')
            self.assertEqual(get.call_count, 1)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            data['banner'] = 'https://yt3.googleusercontent.com/b'
            result.status_code=302
            with self.assertRaisesRegex(profiles.ProfileError, 'avatar'):
                profiles.load_profile(CHANNEL,data)
            result.status_code=200
            result.headers = {'Content-Length':str(profiles.MAX_IMAGE+1)}
            with self.assertRaisesRegex(profiles.ProfileError, 'avatar'):
                profiles.load_profile(CHANNEL,data)
            result.headers = {}
            get.return_value.__enter__.side_effect = [result,Mock(status_code=404)]
            with self.assertRaisesRegex(profiles.ProfileError, 'banner'):
                profiles.load_profile(CHANNEL,data)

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
    def test_gap_stays_in_place_and_guide_music_fades(self):
        # Three seconds of noise with a one-second PTS gap in a four-second story.
        with TemporaryDirectory() as tmp:
            src, dst = Path(tmp)/'with-gap.mp4', Path(tmp)/'rendered.mp4'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=s=180x320:r=30:d=4',
                            '-f','lavfi','-i','anoisesrc=d=3:r=48000:a=0.2:seed=3',
                            '-af',r'asetpts=PTS+gte(T\,1)/TB','-c:a','aac','-c:v','libx264',str(src)],check=True)
            renderer.render(src,dst,code='A7BC',language='fr',channel_id=CHANNEL,profile=profile())
            pcm = array.array('h',subprocess.check_output(
                ['ffmpeg','-v','error','-i',str(dst),'-vn','-ac','1','-ar','16000','-f','s16le','-']))
            def peak(start,end):
                return max(map(abs,pcm[round(start*16000):round(end*16000)]))
            self.assertGreater(peak(.25,.75),1000)
            self.assertLess(peak(1.2,1.8),30)
            self.assertGreater(peak(3.6,3.9),1000)
            self.assertGreater(peak(4.2,4.6),1000)
            self.assertGreater(peak(11.6,12.3),1000)
            self.assertLess(peak(13.6,13.8),30)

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
                    renderer.render(source,target,code='A7BC',language='zh-tw',channel_id=CHANNEL,profile=profile())
                    meta = renderer.probe(target)
                    self.assertEqual((meta['width'],meta['height']), (720,1280))
                    self.assertAlmostEqual(meta['duration_ms'],desired,delta=35)
                    decoded = subprocess.check_output(['ffmpeg','-v','error','-i',str(target),
                        '-vn','-ac','1','-ar','8000','-f','s16le','-'])
                    samples = array.array('h',decoded)
                    cut = round((desired/1000 - 9.8)*8000)
                    self.assertLess(max(map(abs,samples[:cut])),30)
                    self.assertGreater(max(map(abs,samples[cut+1600:cut+4800])),1000)
                    self.assertLess(max(map(abs,samples[-1600:])),30)
                    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(target),'-f','null','-'],check=True)


if __name__ == '__main__':
    unittest.main()
