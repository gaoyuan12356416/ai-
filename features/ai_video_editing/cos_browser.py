"""Browser GET/HEAD signatures. Leave worker, storage and explicit download URLs alone."""
from urllib.parse import quote

# Only this COS origin has this verified HTTPS binding. Never infer a hostname from an object key.
BROWSER_HOSTS = {('ads-ai-1306474899', 'ap-hongkong'): 'ads-ai.yingliang.tech'}


def public_host(bucket, region, configured):
    origin = '{}.cos.{}.myqcloud.com'.format(bucket, region)
    host = configured.strip().strip('/')
    if host.lower() == origin:
        return BROWSER_HOSTS.get((bucket, region), host)
    return host


def preview_client(bucket, region, secret_id, secret_key, token=None):
    """Use a distinct SDK client. Host is covered by the signature, including for byte ranges."""
    domain = BROWSER_HOSTS.get((bucket, region))
    if not domain:
        return None
    from qcloud_cos import CosConfig, CosS3Client
    return CosS3Client(CosConfig(Region=region, SecretId=secret_id, SecretKey=secret_key,
                                 Token=token, Scheme='https', Domain=domain, SignHost=True))


def read_url(client, viewer, bucket, key, *, method='GET', download=False, name='',
             expires=3600, content_type=None):
    if method not in ('GET', 'HEAD'):
        raise ValueError('Expected a browser or storage read')
    params = {}
    if download:
        params['response-content-disposition'] = "attachment; filename*=UTF-8''" + quote(name, safe='')
    elif viewer is not None:
        client = viewer
        params['response-content-disposition'] = 'inline'
        if content_type:
            params['response-content-type'] = content_type
    return client.get_presigned_url(Bucket=bucket, Key=key, Method=method, Expired=expires, Params=params)
