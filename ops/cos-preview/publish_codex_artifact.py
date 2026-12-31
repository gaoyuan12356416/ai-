#!/usr/bin/env python3
"""Publish Codex-generated artifacts to COS.

All requester-facing deliverables, including HTML reports and file artifacts,
are uploaded to COS and the COS URL is returned. Secrets are read from an env
file and are never printed.
"""
import argparse
import importlib.util
import json
import mimetypes
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_ENV_FILE = Path('/root/codex_test/company_missing_info_email.env')
DEFAULT_FILE_COS_PREFIX = 'codex-artifacts/files'
DEFAULT_HTML_COS_PREFIX = 'codex-artifacts/html'
FILE_EXTENSIONS = {
    '.csv', '.tsv', '.xlsx', '.xls', '.docx', '.doc', '.pdf', '.zip', '.json',
    '.jsonl', '.txt', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.pptx', '.ppt'
}
HTML_EXTENSIONS = {'.html', '.htm'}


def prepare_urllib3_six_compat():
    """Work around this host's broken urllib3 vendored-six symlink without changing global packages."""
    try:
        import six
    except Exception:
        return
    import types
    packages = types.ModuleType('urllib3.packages')
    packages.__path__ = ['/usr/lib/python3.6/site-packages/urllib3/packages']
    sys.modules.setdefault('urllib3.packages', packages)
    sys.modules.setdefault('urllib3.packages.six', six)
    sys.modules.setdefault('urllib3.packages.six.moves', six.moves)
    aliases = {
        'http_client': six.moves.http_client,
        'urllib': six.moves.urllib,
        'urllib.parse': six.moves.urllib.parse,
        'urllib.request': six.moves.urllib.request,
        'urllib.error': six.moves.urllib.error,
        'queue': six.moves.queue,
    }
    for name, mod in aliases.items():
        sys.modules.setdefault('urllib3.packages.six.moves.' + name, mod)


def sanitize_slug(value):
    value = (value or '').strip().lower()
    value = re.sub(r'[^a-z0-9._-]+', '-', value)
    value = re.sub(r'-+', '-', value).strip('-._')
    return value or 'artifact'


def load_env(path):
    env = dict(os.environ)
    p = Path(path)
    if p.exists():
        for raw in p.read_text(encoding='utf-8').splitlines():
            line = raw.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in env:
                env[key] = value
    return env


def cos_env(env_file):
    env = load_env(env_file)
    required = ['COS_SECRET_ID', 'COS_SECRET_KEY', 'COS_BUCKET', 'COS_REGION', 'COS_DOMAIN']
    missing = [k for k in required if not env.get(k)]
    if missing:
        raise SystemExit('missing COS env keys: ' + ','.join(missing))
    return env


def browser_tools():
    # In production the publisher and editor use byte-identical copies of this module.
    path = Path(__file__).resolve().with_name('cos_browser.py')
    if not path.is_file():
        path = path.parents[2] / 'features' / 'ai_video_editing' / 'cos_browser.py'
    spec = importlib.util.spec_from_file_location('cos_browser', str(path))
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    return tools


def cos_url(env, key):
    host = browser_tools().public_host(env['COS_BUCKET'], env['COS_REGION'], env['COS_DOMAIN'])
    return 'https://{}/{}'.format(host, key)


def preview_url(env, key, expires=604800):
    """Sign an existing private object for browser viewing. Never change its ACL."""
    if expires <= 0:
        raise ValueError('COS preview expiry must be positive')
    tools = browser_tools()
    prepare_urllib3_six_compat()
    viewer = tools.preview_client(env['COS_BUCKET'], env['COS_REGION'], env['COS_SECRET_ID'],
                                  env['COS_SECRET_KEY'], env.get('COS_TOKEN'))
    return tools.read_url(None if viewer is not None else cos_client(env), viewer,
                          env['COS_BUCKET'], key, expires=expires,
                          content_type=mimetypes.guess_type(key)[0])


def cos_client(env):
    prepare_urllib3_six_compat()
    try:
        from qcloud_cos import CosConfig, CosS3Client
    except Exception as exc:
        raise SystemExit('qcloud_cos import failed: {}'.format(exc))
    return CosS3Client(CosConfig(
        Region=env['COS_REGION'],
        SecretId=env['COS_SECRET_ID'],
        SecretKey=env['COS_SECRET_KEY'],
    ))


def upload_one(client, env, local_path, key):
    content_type = mimetypes.guess_type(str(local_path))[0] or 'application/octet-stream'
    client.upload_file(
        Bucket=env['COS_BUCKET'],
        LocalFilePath=str(local_path),
        Key=key,
        EnableMD5=False,
        ContentType=content_type,
    )


def dated_slug(base):
    return sanitize_slug(base) + '-' + time.strftime('%Y%m%d_%H%M%S')


def publish_file(args):
    src = Path(args.path).resolve()
    if not src.exists() or not src.is_file():
        raise SystemExit('file mode requires an existing file: {}'.format(src))
    if src.suffix.lower() not in FILE_EXTENSIONS and not args.allow_any_extension:
        raise SystemExit('refuse unknown file extension {}; pass --allow-any-extension if intentional'.format(src.suffix))
    env = cos_env(args.env_file)
    prefix = (args.prefix or env.get('CODEX_ARTIFACT_COS_PREFIX') or DEFAULT_FILE_COS_PREFIX).strip().strip('/')
    name = dated_slug(args.slug or src.stem) + src.suffix.lower()
    key = '/'.join(part for part in [prefix, time.strftime('%Y%m%d'), name] if part)
    if not args.dry_run:
        upload_one(cos_client(env), env, src, key)
    return {
        'type': 'file',
        'source': str(src),
        'cos_key': key,
        'url': cos_url(env, key),
        'dry_run': bool(args.dry_run),
    }


def iter_html_uploads(src, root_key):
    if src.is_file():
        yield src, root_key + '/index.html'
        return
    for child in sorted(src.rglob('*')):
        if child.is_file():
            rel = str(child.relative_to(src)).replace('\\', '/')
            yield child, root_key + '/' + rel


def choose_html_url_key(src, root_key, uploads):
    if src.is_file():
        return root_key + '/index.html'
    index_key = root_key + '/index.html'
    keys = [key for _, key in uploads]
    if index_key in keys:
        return index_key
    html_keys = [key for key in keys if Path(key).suffix.lower() in HTML_EXTENSIONS]
    if html_keys:
        return html_keys[0]
    return keys[0] if keys else index_key


def publish_html(args):
    src = Path(args.path).resolve()
    if not src.exists():
        raise SystemExit('source does not exist: {}'.format(src))
    if src.is_file() and src.suffix.lower() not in HTML_EXTENSIONS:
        raise SystemExit('html mode requires an .html file or a directory containing html assets')
    env = cos_env(args.env_file)
    prefix = (args.prefix or env.get('CODEX_ARTIFACT_HTML_COS_PREFIX') or DEFAULT_HTML_COS_PREFIX).strip().strip('/')
    folder = sanitize_slug(args.slug or (src.parent.name if src.is_file() else src.name))
    if not args.fixed:
        folder = dated_slug(folder)
    date_part = '' if args.fixed else time.strftime('%Y%m%d')
    root_key = '/'.join(part for part in [prefix, date_part, folder] if part)
    uploads = list(iter_html_uploads(src, root_key))
    if not uploads:
        raise SystemExit('no files to upload from {}'.format(src))
    url_key = choose_html_url_key(src, root_key, uploads)
    if not args.dry_run:
        client = cos_client(env)
        for local_path, key in uploads:
            upload_one(client, env, local_path, key)
    return {
        'type': 'html',
        'source': str(src),
        'cos_prefix': root_key,
        'uploaded_files': len(uploads),
        'url': cos_url(env, url_key),
        'dry_run': bool(args.dry_run),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description='Publish artifacts or sign browser preview links for existing COS objects.')
    sub = parser.add_subparsers(dest='kind')

    view_p = sub.add_parser('preview', help='Sign a browser URL for an existing COS object without modifying it')
    view_p.add_argument('key', help='Object key in the configured bucket, without a host or signature')
    view_p.add_argument('--env-file', default='/root/drama_material_service/.env', help='Existing object bucket (default: AI editor)')
    view_p.add_argument('--expires', type=int, default=604800, help='Lifetime in seconds, defaults to seven days')

    html_p = sub.add_parser('html', help='Upload an HTML report/page or static directory to COS')
    html_p.add_argument('path')
    html_p.add_argument('--slug', default='')
    html_p.add_argument('--prefix', default='')
    html_p.add_argument('--env-file', default=str(DEFAULT_ENV_FILE))
    html_p.add_argument('--dry-run', action='store_true')
    html_p.add_argument('--fixed', action='store_true', help='Use a stable COS folder for this slug instead of adding date/time')

    file_p = sub.add_parser('file', help='Upload a file artifact to COS and return its URL')
    file_p.add_argument('path')
    file_p.add_argument('--slug', default='')
    file_p.add_argument('--prefix', default='')
    file_p.add_argument('--env-file', default=str(DEFAULT_ENV_FILE))
    file_p.add_argument('--allow-any-extension', action='store_true')
    file_p.add_argument('--dry-run', action='store_true')

    args = parser.parse_args(argv)
    if args.kind == 'preview':
        if not args.key or '://' in args.key or args.expires <= 0:
            parser.error('preview needs a COS object key and a positive expiry in seconds')
        env = cos_env(args.env_file)
        result = {'type': 'preview', 'cos_key': args.key, 'expires': args.expires,
                  'url': preview_url(env, args.key, args.expires)}
    elif args.kind == 'html':
        result = publish_html(args)
    elif args.kind == 'file':
        result = publish_file(args)
    else:
        parser.print_help()
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
