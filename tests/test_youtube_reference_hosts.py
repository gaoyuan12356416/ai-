import unittest

from features.youtube_auto_publish.reference import normalize_reference_url


class ReferenceHostsTests(unittest.TestCase):
    def test_current_drama_cover_host(self):
        path = '/vt/prod/cover/1017ec74ecab6af24a544285a19fab7f.jpg'
        self.assertEqual(normalize_reference_url('https://static-v10.mydramawave.com' + path),
                         'https://static-v10.mydramawave.com' + path)
        self.assertEqual(normalize_reference_url('http://static-v10.mydramawave.com' + path),
                         'https://static-v10.mydramawave.com' + path)

    def test_new_host_keeps_existing_url_boundaries(self):
        for value in ('https://static-v10.mydramawave.com.evil.example/a.jpg',
                      'https://static-v10.mydramawave.com@127.0.0.1/a.jpg',
                      'https://user@static-v10.mydramawave.com/a.jpg',
                      'https://static-v10.mydramawave.com:8443/a.jpg'):
            with self.subTest(value=value):
                self.assertEqual(normalize_reference_url(value), '')


if __name__ == '__main__':
    unittest.main()
