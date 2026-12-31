"""One-off, local cache warmup for the current template's missing metadata.

Run as x-post-daily. stdin is a JSON array of [id, original URL, language]
from the scoped read-only source lookup. Never expose or store media URLs.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import pwd
import sys
from time import monotonic
from urllib.parse import urlsplit


def main():
    if pwd.getpwuid(os.getuid()).pw_name != "x-post-daily":
        raise SystemExit("run as the X worker")
    sys.path.insert(0, '/opt/x-tag-publisher/current')
    from features.material_duration import lookup, probe_once
    from features.x_posts.selector import normalize_material_url
    from features.x_posts.source_duration import probe_source_metadata_duration

    def measure(row):
        mid, url, language = row
        origin = urlsplit(url)
        if (origin.hostname != 'advertising-1306474899.cos.ap-hongkong.myqcloud.com'
                or origin.query or not origin.path.startswith('/custom/')):
            return [language, mid, 'skip', None]
        measured = probe_once(mid, url, lambda src: probe_source_metadata_duration(
            normalize_material_url(src), deadline=monotonic()+8))
        seconds = lookup(mid, url)
        return [language, mid, 'cached' if seconds else 'unsaved' if measured else 'miss', seconds]

    with ThreadPoolExecutor(max_workers=2) as workers:
        for result in workers.map(measure, json.load(sys.stdin)):
            print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
