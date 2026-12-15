"""In-memory MP4 transfer from the authorized ad preview to a private COS object."""
import hashlib
import json
import logging
import math
import re
import secrets
import subprocess
import time
from urllib.parse import quote

import requests
from assets import AssetError, KEY, config
from facebook import Reader
from preview import PreviewError, StopBatch, media_size, preview

ORIGIN = 'https://ads-ai-1306474899.cos.ap-hongkong.myqcloud.com/'
PART = 8*1024*1024


def storage():
    from qcloud_cos import CosConfig, CosS3Client
    for logger in ('qcloud_cos','urllib3','requests'):
        logging.getLogger(logger).setLevel(logging.CRITICAL)
    e = config()
    client = CosS3Client(CosConfig(Region=e['COS_REGION'], SecretId=e['COS_SECRET_ID'],
                                   SecretKey=e['COS_SECRET_KEY'], Scheme='https', Timeout=45))
    return client,e['COS_BUCKET']


def signed(key, ttl=300):
    if not KEY.fullmatch(key):
        raise ValueError('invalid COS key')
    client,bucket = storage()
    return client.get_presigned_download_url(Bucket=bucket,Key=key,Expired=ttl)


def verify(key,length,sha,expected,heartbeat):
    # Do not put any signed URL in the process list, filesystem, DB or logs.
    with requests.get(ORIGIN+key,headers={'Range':'bytes=0-1'},stream=True,
                      timeout=(5,15),allow_redirects=False) as public:
        if public.status_code!=403:
            raise RuntimeError('anonymous COS access not denied')
    with requests.get(signed(key,600),stream=True,timeout=(6,35),allow_redirects=False) as src:
        if src.status_code!=200 or int(src.headers.get('Content-Length',0))!=length:
            raise ValueError('incomplete object')
        check = hashlib.sha256()
        args = ['ffprobe','-v','error','-protocol_whitelist','pipe','-f','mov',
                '-show_entries','stream=codec_type,width,height:format=duration','-of','json','pipe:0']
        with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as probe:
            try:
                for chunk in src.iter_content(512*1024):
                    heartbeat()
                    check.update(chunk)
                    if not probe.stdin.closed:
                        try:
                            probe.stdin.write(chunk)
                        except BrokenPipeError:
                            probe.stdin.close()
                if not probe.stdin.closed:
                    probe.stdin.close()
                probe.wait(timeout=30)
                data = json.load(probe.stdout)
            finally:
                if probe.poll() is None:
                    probe.kill()
        if check.hexdigest()!=sha or probe.returncode:
            raise ValueError('corrupt media')
    seconds = float(data.get('format',{}).get('duration') or 0)
    video = next((s for s in data.get('streams',[]) if s['codec_type']=='video'),{})
    audio = any(s['codec_type']=='audio' for s in data.get('streams',[]))
    if (not video.get('width') or not video.get('height') or not math.isfinite(seconds)
            or seconds<=0 or (expected>0 and abs(seconds-expected)>2)):
        raise ValueError('invalid video')
    return video['width'],video['height'],seconds,int(audio)


def upload(url,seconds,heartbeat):
    length = media_size(url)
    if length>PART*10000:
        raise ValueError('outside COS multipart limit')
    client,bucket = storage()
    key = 'private/dw-fb-materials/'+secrets.token_hex(16)+'.mp4'
    target = dict(Bucket=bucket,Key=key)
    session = client.create_multipart_upload(**target,ACL='private',ContentType='video/mp4',
                                              CacheControl='private, no-store')
    upload_id = session['UploadId']
    parts,digest,pos = [],hashlib.sha256(),0
    completed = False
    try:
        for attempt in range(3):
            heartbeat()
            headers={'Accept-Encoding':'identity'}
            if pos:
                headers['Range']='bytes=%s-' % pos
            try:
                with requests.get(url,headers=headers,stream=True,allow_redirects=False,timeout=(8,40)) as src:
                    if src.status_code==429:
                        raise StopBatch('quota')
                    if (src.status_code!=(206 if pos else 200) or
                            int(src.headers.get('Content-Length',0))!=length-pos or
                            (pos and src.headers.get('Content-Range')!='bytes %s-%s/%s'%(pos,length-1,length))):
                        raise PreviewError('media changed')
                    for part in src.iter_content(PART):
                        if len(part)!=min(PART,length-pos) or not part:
                            raise ValueError('truncated part')
                        heartbeat()
                        n = len(parts)+1
                        receipt = client.upload_part(**target,UploadId=upload_id,PartNumber=n,Body=part,EnableMD5=True)
                        parts.append(dict(PartNumber=n,ETag=receipt['ETag']))
                        digest.update(part)
                        pos += len(part)
            except requests.RequestException:
                if attempt==2:
                    raise
                time.sleep(attempt+1)
            if pos==length:
                break
        if pos!=length:
            raise ValueError('truncated object')
        heartbeat()
        client.complete_multipart_upload(**target,UploadId=upload_id,MultipartUpload={'Part':parts})
        completed = True
        tracks = verify(key,length,digest.hexdigest(),seconds,heartbeat)
        return key,digest.hexdigest(),length,*tracks
    except Exception:
        if completed:
            client.delete_object(**target)
        else:
            client.abort_multipart_upload(**target,UploadId=upload_id)
        raise


def transfer(row,heartbeat):
    reader = Reader()
    reader.login()
    error = None
    for vid,quality,url,seconds in preview(row['ad_id'],row['expected_video'],reader.token):
        try:
            return vid,quality,*upload(url,seconds,heartbeat)
        except StopBatch:
            raise
        except (PreviewError,requests.RequestException,ValueError) as exc:
            error = exc
    raise error or PreviewError('no media')


def download(handler,row):
    length = int(row['size_bytes'])
    headers = {}
    request = handler.headers.get('Range','')
    if request:
        if not re.fullmatch(r'bytes=(?:[0-9]{1,14}-[0-9]{0,14}|-[0-9]{1,14})',request):
            raise AssetError('请求范围无效',416)
        headers['Range']=request
    name = re.sub(r'[/\\:*?"<>|\x00-\x1f\x7f]','_',row['name']).strip(' .')
    name = re.sub(r'(?i)\.mp4$','',name)[:78]+'-'+row['quality']+'.mp4'
    with requests.get(signed(row['cos_key']),headers=headers,timeout=(5,32),stream=True,allow_redirects=False) as r:
        if r.status_code==416:
            raise AssetError('请求范围无效',416)
        if (r.status_code!=(206 if request else 200) or
                (not request and int(r.headers.get('Content-Length','0'))!=length)):
            raise AssetError('视频暂不可用，请重试',502)
        handler.send_response(r.status_code)
        handler.send_header('Content-Type','video/mp4')
        handler.send_header('X-Accel-Buffering','no')
        handler.send_header('Cache-Control','private, no-store')
        handler.send_header('Vary','Cookie')
        handler.send_header('X-Content-Type-Options','nosniff')
        handler.send_header('Cross-Origin-Resource-Policy','same-origin')
        handler.send_header('Accept-Ranges','bytes')
        handler.send_header('Content-Length',r.headers['Content-Length'])
        if request:
            handler.send_header('Content-Range',r.headers['Content-Range'])
        handler.send_header('Content-Disposition',"attachment; filename=\"fb-%s.mp4\"; filename*=UTF-8''%s"
                            %(row['asset_id'],quote(name,safe='')))
        handler.end_headers()
        if handler.command!='HEAD':
            try:
                for chunk in r.iter_content(256*1024):
                    handler.wfile.write(chunk)
            except (requests.RequestException,OSError):
                handler.close_connection=True
