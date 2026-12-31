"""One reusable intro and one complete body. Only the body determines attribution."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from features.moboreels_library import macro_client
from features.publishing_products import DRAMAWAVE_MATERIAL_PRODUCTS, is_mobo_product
from . import VideoEditingError, require
from .catalog import _language, _literal, probe_identity
from .material_source import COUNTRY_FOR_LANGUAGE, PRODUCT_ID, SIMPLE_COPY_LIMIT, _headers
from .projects_v2 import source_stamp
from .recipe import validate_recipe
from .store import encode, identifier, owner
from .uploads import MAX_BYTES, _status

MOBO_ID = 3642
MOBO_LANG = {2:'zh-tw', 3:'en', 4:'es', 5:'pt', 6:'fr', 7:'ru', 8:'it', 9:'ja',
             10:'ar', 11:'id', 12:'th', 13:'vi', 14:'ko', 15:'tl', 16:'de',
             17:'hi', 18:'bn', 21:'ms', 22:'tr'}
COUNTRIES = {**COUNTRY_FOR_LANGUAGE, 'tl':'PH', 'hi':'IN', 'bn':'BD', 'ms':'MY'}
ASSET = re.compile(r'va_[0-9a-f]{32}')


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def drama(service, product, content_id):
    require(isinstance(content_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', content_id),
            'drama_invalid', '请输入正片对应的剧目 ID')
    if product == 'moboreels':
        try:
            story = macro_client.lookup_story(content_id)
        except macro_client.MoboreelsLinkError as exc:
            raise VideoEditingError('story_unavailable', str(exc), 409) from None
        lang = MOBO_LANG.get(int(story.get('lang_id') or 0))
        variant = dict(series_code=content_id, content_id=content_id, title=story.get('story_name') or content_id,
                       country=COUNTRIES.get(lang), language=lang, app_id=str(MOBO_ID))
    else:
        require(product == 'dramawave', 'product_invalid', '请选择正片产品')
        variant = service.catalog.variant('1479', content_id)
    require(re.fullmatch(r'[a-z]{2,3}(-[a-z]{2,6})?', variant.get('language') or '') and
            variant['language'] != 'und' and re.fullmatch('[A-Z]{2}', variant.get('country') or ''),
            'drama_metadata_missing', '正片原剧缺少可用的国家或语言', 409)
    return {**variant, 'product': product, 'target_id': MOBO_ID if product == 'moboreels' else PRODUCT_ID}


def search(service, product, query):
    query = query.strip()
    require(0 < len(query) <= 100, 'query_required', '请输入剧目 ID、资源 ID 或英文剧名')
    if product == 'moboreels':
        return [drama(service, product, query)]
    require(product == 'dramawave', 'product_invalid', '请选择正片产品')
    if re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', query):
        try:
            return [drama(service, product, query)]
        except VideoEditingError as exc:
            if exc.code != 'drama_not_found':
                raise
    resources = service.catalog.resources(query)
    if not resources:
        return []
    codes = ','.join(_literal(row['series_code']) for row in resources)
    rows = service.catalog._variant_rows("app_id=1479 AND series_code IN (" + codes + ")")
    return sorted([{**v, 'product':product, 'target_id':PRODUCT_ID} for v in rows],
                  key=lambda v:(v['series_code'], v['language'] != 'en', v['language'], v['content_id']))


def storage_domains(uploads):
    buckets = json.loads(os.environ.get('COS_LEGACY_BUCKET_DOMAINS') or '{}')
    return {f'{b}.cos.{uploads.region}.myqcloud.com': b for b in [uploads.bucket, *buckets]
            if b and re.fullmatch(r'[a-z0-9-]+-[0-9]{5,}', b)}


def resolve_material(service, material_id):
    require(isinstance(material_id, str) and re.fullmatch('[1-9][0-9]{0,18}', material_id),
            'material_id_invalid', '请输入有效的数字素材 ID')
    catalog = service.material_source._catalog()
    fields = ('name', 'url', 'product', 'data_source_id', 'language')
    columns = ','.join("'"+key+"',"+key for key in fields)
    rows = catalog.query(f"SELECT JSON_OBJECT({columns}) FROM {catalog.database}.ads_custom_source "
                         f"WHERE id={material_id} AND type=2 AND is_delete=0 LIMIT 1")
    require(rows, 'material_not_found', '未找到有效的视频素材，请核对素材 ID', 404)
    row = rows[0]
    product = str(row['product'] or '').strip().casefold()
    if is_mobo_product(product):
        source = 'moboreels'
    else:
        require(product.startswith(('dramawave','[w2a]dramawave')) or product in DRAMAWAVE_MATERIAL_PRODUCTS,
                'product_invalid', '该素材不属于 DramaWave 或 MoboReels，无法确定社媒入库产品', 409)
        source = 'dramawave'
    variant = drama(service, source, str(row['data_source_id'] or '').strip())
    lang = _language(row.get('language'))
    require(not lang or {'fil':'tl'}.get(lang,lang) == variant['language'], 'language_mismatch',
            '素材语言和原剧版本不一致，请核实正片归属', 409)
    url = urlsplit(row.get('url') or '')
    bucket = storage_domains(service.uploads).get(url.hostname)
    key = unquote(url.path[1:])
    require(bucket and url.scheme in ('http','https') and not url.username and not url.password
            and url.port in (None,80,443) and key and '..' not in key.split('/') and '\\' not in key,
            'material_storage_invalid', '该视频不在当前可读的素材存储中，请改用本地上传', 409)
    # Verify unsigned access to the catalog object before using privileged server-side copy.
    identity = probe_identity('https://' + url.hostname + url.path)
    require(identity['size_bytes'] <= MAX_BYTES, 'material_size_invalid', '视频超过 8 GiB', 409)
    return dict(material_id=material_id, name=str(row.get('name') or material_id)[:240],
                variant=variant, identity=dict(identity, bucket=bucket, key=key))


def private_copy(uploads, source):
    """Content-addressed snapshot. Read the destination before reusing a prior copy."""
    uploads.configured()
    require(source['bucket'] in storage_domains(uploads).values(), 'source_forbidden', '原视频存储已变更', 409)
    tag = digest(source)
    key = uploads.prefix + '/social/' + tag + '.mp4'
    client = uploads.client
    target = dict(Bucket=uploads.bucket, Key=key)
    origin = dict(Bucket=source['bucket'], Region=uploads.region, Key=source['key'])
    def head():
        try:
            return _headers(client.head_object(**target))
        except Exception as exc:
            if _status(exc) == 404:
                return None
            raise
    try:
        headers = head()
        if headers is None:
            etag = '"' + source['etag'].strip('"') + '"'
            meta = dict(ACL='private', ContentType='video/mp4', Metadata={'x-cos-meta-ve-source':tag})
            if source['size_bytes'] < SIMPLE_COPY_LIMIT:
                client.copy_object(**target, **meta, CopySource=origin, CopyStatus='Replaced', CopySourceIfMatch=etag)
            else:
                part_size = 1024**3
                session = client.create_multipart_upload(**target, **meta)['UploadId']
                parts = []
                for number, start in enumerate(range(0,source['size_bytes'],part_size),1):
                    end = min(start+part_size,source['size_bytes'])-1
                    result = client.upload_part_copy(**target, UploadId=session, PartNumber=number,
                        CopySource=origin, CopySourceIfMatch=etag, CopySourceRange=f'bytes={start}-{end}')
                    parts.append(dict(PartNumber=number, ETag=result['ETag']))
                client.complete_multipart_upload(**target, UploadId=session, MultipartUpload={'Part':parts})
            headers = head()
        require(headers and int(headers.get('content-length',0)) == source['size_bytes'] and
                headers.get('x-cos-meta-ve-source') == tag and headers.get('etag'),
                'copy_unverified', '剪辑副本尚未通过校验，请稍后重试', 409)
        uploads.verify_private(key)
        return {**source, 'bucket':uploads.bucket, 'key':key, 'etag':headers['etag'].strip('"')}
    except VideoEditingError:
        raise
    except Exception:
        raise VideoEditingError('copy_unavailable', '暂时无法准备视频副本，请稍后核实或改用本地上传', 503) from None


def media_url(uploads, identity):
    return f"https://{uploads.bucket}.cos.{uploads.region}.myqcloud.com/{identity['key']}"


def import_material(service, actor, material_id):
    service.require_intake()
    video = resolve_material(service, material_id)
    sid = 'va_' + digest([owner(actor),video])[:32]
    row = service.store.get('source', sid)
    if not row:
        identity = private_copy(service.uploads, video['identity'])
        data = {'identity':identity, 'url':media_url(service.uploads,identity), 'library_kind':'social_id',
                'series_code':video['variant']['series_code'], 'social_material':video}
        with service.store.transaction() as db:
            if not service.store.get('source', sid, db):
                service.store.insert('source', dict(id=sid, kind='asset', owner=owner(actor),
                    name=video['name'], status='uploaded', data=data), db)
    row = service.enqueue_probe(sid, actor)
    return service.source_dto(row, actor)


def existing_task(store, actor, op, fingerprint, db):
    found = store.row(db.execute('SELECT * FROM ve_task WHERE owner=? AND operation_id=?',
                                 (owner(actor), op)).fetchone())
    if found:
        require(found['data'].get('social_hash') == fingerprint, 'operation_conflict',
                '本次制作内容已变化，请先核实原任务', 409)
    return found


def render(service, actor, body):
    from .service import operation_id
    op = 'social_' + operation_id(body.get('operation_id'))
    fingerprint = digest(body)
    store = service.store
    with closing(store.connect()) as db:
        prior = existing_task(store, actor, op, fingerprint, db)
    if prior:
        return service.task_dto(prior)
    service.require_intake()
    require(set(body) <= {'operation_id','intro_id','body_id','product','content_id','auto_ingest'}
            and type(body.get('auto_ingest')) is bool and
            all(ASSET.fullmatch(str(body.get(k, ''))) for k in ('intro_id', 'body_id')),
            'social_request_invalid', '请选择前贴和正片')
    intro, main = [service.source(body[k], actor, ready=True) for k in ('intro_id','body_id')]
    require(intro['kind']=='asset' and intro['library_kind'] in ('preroll','material')
            and main['kind']=='asset' and main['library_kind'] in ('social_body','social_id')
            and main['owner']==owner(actor), 'social_source_invalid', '请选择可用的前贴和本人导入的正片', 409)
    require(intro['data']['identity'].get('sha256') != main['data']['identity'].get('sha256'),
            'same_video','前贴和正片不能是同一条视频',409)
    video = main['data'].get('social_material')
    if video:
        require(resolve_material(service, video['material_id']) == video, 'material_changed',
                '正片或所属剧目已更新，请重新读取素材 ID', 409)
        variant = video['variant']
    else:
        variant = drama(service, body.get('product'), body.get('content_id'))
    require((variant['product'], variant['content_id']) == (body.get('product'), body.get('content_id')),
            'drama_mismatch', '正片归属已变化，请重新选择', 409)
    sources, clips = [], []
    for role, row in (('intro',intro), ('body',main)):
        data = row['data']
        identity = data['identity']
        if identity['bucket'] != service.uploads.bucket:
            require(identity['key'].startswith(service.uploads.prefix+'/sources/'), 'source_forbidden',
                    '前贴原始存储路径无效', 409)
            identity = private_copy(service.uploads, identity)
        sources.append(dict(source_id=row['id'], kind='asset', url=media_url(service.uploads,identity),
                            identity=identity, **data['metadata']))
        clips.append(dict(id=role, source_id=row['id'], start_ms=0, end_ms=data['metadata']['duration_ms'],
                          fit='contain', mute=False, transition='cut'))
    recipe = validate_recipe(dict(version=1, profile=service.export_profile, sources=sources, clips=clips))
    auto = body['auto_ingest']
    initiator = None
    if auto:
        marker = Path(os.environ.get('VIDEO_EDITING_MATERIAL_SOURCE_DISABLED_FILE','/etc/video-editing/material-source.disabled'))
        require(not marker.exists(),'material_source_intake_disabled','素材入库已暂停，可先选择仅制作',503)
        service.material_source.settings()
        initiator = service.material_source._catalog().initiator(actor.get('email'))
    tid = identifier('ve_')
    output_id = 'vo_' + tid[3:]
    info = dict(intro=intro['name'], body=main['name'], material_id=video['material_id'] if video else '',
                variant=variant, auto_ingest=auto)
    data = dict(social=info, social_hash=fingerprint, social_initiator=initiator,
                series_code=variant['series_code'], drama_title=variant['title'] or variant['content_id'],
                output_id=output_id, stage='queued', progress=0,
                payload=dict(job_id=tid, task_type='video_editing_v1', operation='render',recipe=recipe))
    with store.transaction() as db:
        prior = existing_task(store, actor, op, fingerprint, db)
        if not prior:
            for row in (intro,main):
                current = service.source(row['id'],actor,db,ready=True)
                require(source_stamp(current)==source_stamp(row), 'source_changed', '视频已变化，请刷新重试',409)
            store.insert('task',dict(id=tid, kind='render', owner=owner(actor), operation_id=op,
                                     status='queued', data=data),db)
            store.insert('output',dict(id=output_id, owner=owner(actor), task_id=tid, batch_id='',
                                       status='pending', data={}),db)
    return service.task_dto(prior or service.task(tid,actor))


def intros(service, actor, query, offset, all_materials=False):
    condition = "kind='asset' AND status<>'deleted' AND (status='ready' OR owner=?)"
    if all_materials:
        condition += " AND library_kind='material'"
    else:
        condition += (" AND (library_kind='preroll' OR (library_kind='material' AND "
                      "(name LIKE '%前贴%' OR name LIKE '%前帖%' OR lower(name) LIKE '%sq%')))")
    args = (owner(actor),)
    if query:
        condition += " AND instr(lower(name),lower(?))>0"
        args += (query[:100],)
    rows, total = service.store.list('source',condition,args,48,max(0,offset))
    return {'items':[service.source_dto(r,actor) for r in rows], 'total':total}
