"""Two-stage Shorts selection. One instance per preview or scheduling batch.

Example: source = ShortSource(workflow.source.query_runner, actor=actor)
for item in source.candidates(config, 'en', {'mode':'template'}, profile):
    if free(item) and source.portrait(item): ...
The caller owns reservations, cooldown and the final upload admission check.
"""
from datetime import datetime, timedelta
from fractions import Fraction
from functools import lru_cache
import json
import math
import os
import re
import sqlite3
import subprocess
import time
from urllib.parse import urlsplit

from . import shorts_metrics as metrics
from .drama import DramaMetadataResolver
from .pool_profiles import language as normalize
from .templates import WorkflowError

COS = 'advertising-1306474899.cos.ap-hongkong.myqcloud.com'
SORTS = ('roas','spend') + tuple('x_'+m for m in metrics.SOCIAL)
ID = re.compile(r'[1-9][0-9]{0,18}')
CONTENT = re.compile(r'[A-Za-z0-9_-]{1,128}')
DEFAULT_AD = {'roas':None,'spend':0}
LANGS = {'zh-cn':('zh','cn','zh-hans'), 'zh-tw':('tw','zh-hant','zh-hk'), 'ja':('jp',),
         'ko':('kr',), 'fil':('tl',), 'pt':('br','pt-br','pt-pt'), 'id':('in',),'vi':('vn',)}


def invalid(message):
    raise WorkflowError('invalid_shorts_selection', message)


def launch_window(value):
    text = str(value).strip().replace('～','~')
    if re.fullmatch(r'[0-9]{1,4}', text) and int(text)<=3650:
        return int(text)
    pair = re.fullmatch(r'(-?[0-9]{1,4})\s*~\s*(-?[0-9]{1,4})', text)
    if pair:
        lo,hi = map(int,pair.groups())
        if -3650<=lo<=hi<=3650:
            return f'{lo}~{hi}'
    invalid('剧目上线窗口请填天数或相对区间，例如 -1~0')


def validate_config(config):
    if not isinstance(config,dict):
        invalid('请填写选材规则')
    cfg = dict(config)
    cfg.setdefault('model','income')
    if cfg['model'] not in ('income','rules'):
        invalid('选材方式无效')
    for key,default,low,high in (('metric_window_days',7,1,30),('material_window_days',30,0,3650)):
        value = cfg.setdefault(key,default)
        if type(value)!=int or not low<=value<=high:
            invalid('统计窗口应为 1–30 天，素材入库窗口应为 0–3650 天')
    cfg['drama_launch_window_days'] = launch_window(cfg.get('drama_launch_window_days',30))
    for key in ('drama_rule','material_rule'):
        raw = cfg.get(key,{})
        if not isinstance(raw,dict):
            invalid('请核对剧目和素材筛选条件')
        rule = dict(sort_by=raw.get('sort_by','roas'),sort_direction=raw.get('sort_direction','desc'),
                    effect_channel=raw.get('effect_channel','x'))
        yt = rule['effect_channel']=='youtube'
        if (rule['sort_by'] not in SORTS or rule['sort_direction'] not in ('asc','desc')
                or rule['effect_channel'] not in ('x','facebook','all','youtube')):
            invalid('排序或指标来源无效')
        for field in SORTS + (('duration',) if key=='material_rule' else ()):
            suffix = '_seconds' if field=='duration' else ''
            lo,hi = (field+'_'+bound+suffix for bound in ('min','max'))
            for name in (lo,hi):
                v = raw.get(name)
                if v not in (None,''):
                    limit = 3600 if suffix else 10**15
                    if type(v) not in (int,float) or not 0<=v<=limit or not math.isfinite(v):
                        invalid('筛选范围必须为有效数字，原素材时长上限为 3600 秒')
                    rule[name] = v
            if rule.get(lo,0)>rule.get(hi,math.inf):
                invalid('筛选下限不能大于上限')
            if (field==rule['sort_by'] or lo in rule or hi in rule) and field.startswith('x_'):
                if (yt and field not in ('x_revenue','x_visits')) or (not yt and field=='x_visits'):
                    invalid('该渠道不提供所选指标，YouTube 仅支持归属收入和落地页访问')
        if key=='drama_rule':
            types = raw.get('resource_type_v2',[])
            if not isinstance(types,list) or not all(re.fullmatch('[0-9]{1,4}',str(v)) for v in types):
                invalid('剧目类型无效')
            rule['resource_type_v2'] = list(dict.fromkeys(map(str,types)))
        cfg[key] = rule
    return cfg


def _ids(values, pattern, limit):
    if not isinstance(values,(list,tuple)) or len(values)>limit or any(not pattern.fullmatch(str(v)) for v in values):
        invalid('素材、剧目或资源 ID 无效或数量过多')
    return list(dict.fromkeys(map(str,values)))


def _literals(values):
    # Only identifiers that passed the ASCII allowlist reach SQL.
    if not values or not all(CONTENT.fullmatch(v) for v in values):
        invalid('查询标识无效')
    return ','.join("'"+v+"'" for v in values)


def _bounds(window, now):
    if isinstance(window,int):
        return (max(1,now-86400*window) if window else 1), now
    lo,hi = map(int,window.split('~'))
    return max(1,now-86400*hi), now-86400*lo


def _grade(rule, ad, organic):
    facts = {**ad,**organic}
    for k in SORTS:
        lo,hi = rule.get(k+'_min'),rule.get(k+'_max')
        value = facts.get(k)
        if lo is not None and (value is None or value<lo):
            return None
        if hi is not None and (value is None or value>hi or facts.get('partial_'+k[2:])):
            return None
    n = facts.get(rule['sort_by'])
    return n is None, (n or 0)*(-1 if rule['sort_direction']=='desc' else 1)


def _source_url(raw):
    try:
        u = urlsplit(raw)
        if u.scheme not in ('http','https') or u.netloc!=COS or u.fragment or not u.path.startswith('/'):
            return ''
        return u._replace(scheme='https').geturl()
    except ValueError:
        return ''


@lru_cache(maxsize=4096)
def _portrait(url, bucket):
    # Restricted to the trusted COS bucket and container reader. No shell, file or playlist protocols.
    probe = subprocess.run(['ffprobe','-v','error','-rw_timeout','3000000',
        '-protocol_whitelist','https,tls,tcp','-format_whitelist','mov,matroska,avi,mpeg,mpegts,flv',
        '-select_streams','V:0','-show_entries','stream=width,height,sample_aspect_ratio:stream_tags=rotate:stream_side_data=rotation',
        '-of','json',url], check=True, capture_output=True, timeout=6)
    stream = json.loads(probe.stdout)['streams'][0]
    w,h = int(stream['width']),int(stream['height'])
    ratio = stream.get('sample_aspect_ratio')
    if ratio and ratio not in ('N/A','0:1'):
        w *= Fraction(ratio.replace(':','/'))
    turn = next((s['rotation'] for s in stream.get('side_data_list',()) if 'rotation' in s),
                stream.get('tags',{}).get('rotate',0))
    if round(float(turn)/90)%2:
        w,h = h,w
    return 0<w<=h


class ShortSource:
    def __init__(self, query_runner, actor=None, *, db_path=None):
        self.query = query_runner
        self.actor = actor or {}
        self.db_path = db_path or os.environ.get('DRAMA_JOB_DB_PATH',metrics.MAIN)
        self.cache = {}
        self.metadata = DramaMetadataResolver(query_runner)
        self.started = int(time.time())

    @staticmethod
    def portrait(candidate):
        url = _source_url(candidate.get('source_url') or candidate.get('url') or '')
        if not url:
            return False
        try:
            return _portrait(url, int(time.time())//900)
        except (OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError,IndexError,ZeroDivisionError):
            return False

    def _rows(self, sql):
        if sql not in self.cache:
            try:
                self.cache[sql] = [json.loads(bytes.fromhex(row[0]).decode()) for row in self.query(sql)]
            except WorkflowError:
                raise
            except Exception:
                raise WorkflowError('shorts_catalog_unavailable','选材数据读取失败，请稍后重试',503) from None
        return self.cache[sql]

    def _describe(self, candidate, review=False):
        # Use the same localized metadata and ambiguity check as the publishing worker.
        key = ('story',candidate['content_id'],candidate['language'])
        if key not in self.cache:
            data = dict(content_id=candidate['content_id'],language=candidate['language'],app_id='1479')
            self.metadata([data])
            self.cache[key] = data
        row = self.cache[key]
        if row['drama_status'] != 'matched' or (review and row.get('drama_cover_status')!='available'):
            return False
        candidate.update(drama_name=row['macro_name'], description=row['macro_desc'])
        return True

    def _effects(self, cfg, lang, stamp):
        today = datetime.fromtimestamp(stamp,metrics.BJ).date()
        dates = ((today-timedelta(days=cfg['metric_window_days'])).isoformat(), (today-timedelta(days=1)).isoformat())
        try:
            if dates not in self.cache:
                self.cache[dates] = metrics.advertising(*dates)
            ad = self.cache[dates]
            result = []
            for i, level in enumerate(('drama','material')):
                rule = cfg[level+'_rule']
                need = any(k.startswith('x_') for k in rule) or rule['sort_by'].startswith('x_')
                source = rule['effect_channel']
                if not need:
                    social = {}
                elif source=='youtube':
                    key = (source,dates)
                    if key not in self.cache:
                        self.cache[key] = metrics.youtube(*dates,self.actor,self.db_path)
                    social = self.cache[key]
                else:
                    key = (source,dates,lang,level)
                    if key not in self.cache:
                        self.cache[key] = metrics.social(source,lang,*dates,level)
                    social = self.cache[key]
                result.append((ad[i],social))
            return result
        except WorkflowError:
            raise
        except (OSError,sqlite3.Error,KeyError,ValueError,ImportError):
            raise WorkflowError('shorts_metrics_unavailable','投放或社媒指标不可用，请稍后重试',503) from None

    def _catalog(self, window, lang, stamp, content, resource, ids):
        low,high = _bounds(window, stamp)
        scope = ''
        if ids:
            scope = ' AND i.content_id IN (SELECT s.data_source_id FROM kunlunads_dev.ads_custom_source s WHERE s.id IN ('+','.join(ids)+'))'
        elif content or resource:
            clauses = []
            if content:
                clauses.append('i.content_id IN ('+_literals(content)+')')
            if resource:
                clauses.append('i.series_code IN ('+_literals(resource)+')')
            scope = ' AND ('+' OR '.join(clauses)+')'
        # A single 30-day catalog serves every language of a batch. Bound unrestricted history by language.
        if high-low>60*86400 and not scope:
            scope = ' AND i.language IN ('+_literals([lang,*LANGS.get(lang,())])+')'
        sql = f"""SELECT DISTINCT HEX(JSON_OBJECT('content_id',i.content_id,'series_code',i.series_code,
            'language',i.language,'drama_name',i.name,'type',i.resource_type_v2,'deploy_time',i.deploy_time))
            FROM kunlunads_dev.ads_drama_info i WHERE i.release_status=1 AND i.app_id=1479
            AND i.deploy_time BETWEEN {low} AND {high}{scope}"""
        excluded = self._rows("""SELECT HEX(JSON_OBJECT('type',type,'id',content_id))
            FROM ads_setting.ads_facebook_post_blacklist WHERE is_delete=0""")
        banned = {(int(r['type']), str(r['id'])) for r in excluded}
        unique, conflicts = {}, set()
        for row in self._rows(sql):
            cid,series = row['content_id'],str(row['series_code'] or '')
            if not cid or not CONTENT.fullmatch(cid) or normalize(row['language'])!=lang:
                continue
            if (content or resource) and cid not in content and series not in resource:
                continue
            if (0,series) in banned or (1,cid) in banned:
                continue
            if cid in unique and any(row[k]!=unique[cid][k] for k in ('series_code','type','drama_name')):
                conflicts.add(cid)
            if cid not in unique or int(row['deploy_time'])>int(unique[cid]['deploy_time']):
                unique[cid] = row
        return {cid:row for cid,row in unique.items() if cid not in conflicts}

    def _score_profile(self, lang, rows, profile):
        weights = {(a['key'],t['key']): t.get('channel_share_bp') or a['share_bp']*t['share_bp']/10000
                   for a in (profile or {}).get('audiences',[]) if a.get('matchable')
                   for t in a.get('children',[]) if t.get('matchable')}
        if not weights:
            return {}
        if 'tags' not in self.cache:
            try:
                with metrics.reader(self.db_path) as db:
                    self.cache['tags'] = {(cid,normalize(code)):json.loads(body) for cid,code,body in db.execute(
                        'SELECT content_id,language,body FROM youtube_pool_classification')}
            except (sqlite3.Error,ValueError):
                self.cache['tags'] = {}
        tags = self.cache['tags']
        # For new dramas use the same taxonomy as the YouTube pool, even without a prior publication.
        missing = [cid for cid in rows if (cid,lang) not in tags]
        if missing:
            try:
                from features.x_tag_revenue.taxonomy import classification_index
                from features.x_tag_revenue.core import language as tag_language
                for offset in range(0,len(missing),100):
                    batch = missing[offset:offset+100]
                    source = self._rows("""SELECT DISTINCT HEX(JSON_OBJECT('content_id',content_id,'app_id',app_id,
                        'language',language,'series_code',series_code,'labels',labels))
                        FROM kunlunads_dev.ads_drama_resource FORCE INDEX(content_id)
                        WHERE app_id=1479 AND content_id IN ("""+_literals(batch)+')')
                    index = classification_index(source,[],batch)
                    for cid in batch:
                        tags[cid,lang] = index.get((cid,tag_language(lang)),{})
            except (ImportError,WorkflowError,ValueError,OSError):
                pass  # Missing optional classifications preserve the order chosen by the template.
        return {cid:sum(weights.get((tag.get('audience'),t),0) for t in tag.get('themes',()))
                for cid in rows for tag in [tags.get((cid,lang),{})]}

    def _materials(self, cfg, stamp, cids, ids):
        r = cfg['material_rule']
        cutoff = stamp-cfg['material_window_days']*86400
        where = ' AND s.created_at>=FROM_UNIXTIME(%d)'%cutoff if cfg['material_window_days'] else ''
        idx = 'PRIMARY' if ids else 'idx_source_type_source_id'
        if ids:
            where += ' AND s.id IN ('+','.join(ids)+')'
        return self._rows(f"""SELECT HEX(JSON_OBJECT('material_id',CAST(s.id AS CHAR),'content_id',s.data_source_id,
            'language',s.language,'material_name',s.name,'product',s.product,'source_url',s.url,
            'source_duration_seconds',s.video_duration)) FROM kunlunads_dev.ads_custom_source s FORCE INDEX({idx})
            WHERE s.type=2 AND s.data_source=6 AND s.is_delete=0 AND s.data_source_id IN ({_literals(cids)})
            AND s.product IN ('Dramawave','Drama-社媒专用素材') AND s.video_duration>0
            AND s.video_duration BETWEEN {r.get('duration_min_seconds',0)} AND {r.get('duration_max_seconds',3600)}{where}""")

    def candidates(self, config, language, options, profile=None, now=None):
        cfg = validate_config(config)
        lang = normalize(language)
        if not re.fullmatch('[a-z0-9-]{1,32}',lang):
            invalid('频道缺少有效语种')
        stamp = int(now.timestamp() if isinstance(now,datetime) else now or self.started)
        mode = options.get('mode','template')
        ids,content,resource = [],[],[]
        if mode=='drama':
            content = _ids(options.get('content_ids',[]),CONTENT,1000)
            resource = _ids(options.get('resource_ids',[]),CONTENT,1000)
            if not content and not resource:
                invalid('请指定剧目或资源 ID')
        elif mode=='material':
            ids = _ids([options.get('material_id')],ID,1)
        elif mode in ('pool','serial'):
            values = options.get('material_ids',[])
            # Inventory grows across many imports. Keep each indexed lookup bounded and in order.
            if mode=='pool' and isinstance(values,list) and len(values)>500:
                for offset in range(0,len(values),500):
                    yield from self.candidates(cfg,lang,dict(options,material_ids=values[offset:offset+500]),profile,stamp)
                return
            ids = _ids(values,ID,500)
            if not ids:
                return
            if mode=='serial':
                content = _ids([options.get('content_id')],CONTENT,1)
        elif mode!='template':
            invalid('选材方式无效')
        catalog = self._catalog(cfg['drama_launch_window_days'],lang,stamp,content,resource,ids)
        if not catalog:
            return
        (ad_d,soc_d),(ad_m,soc_m) = self._effects(cfg,lang,stamp)
        drule,mrule = cfg['drama_rule'],cfg['material_rule']
        grades = {}
        for cid,row in catalog.items():
            if drule['resource_type_v2'] and str(row['type']) not in drule['resource_type_v2']:
                continue
            grade = _grade(drule,ad_d.get(cid,DEFAULT_AD),soc_d.get(cid,{}))
            if grade is not None:
                grades[cid] = (*grade,-int(row['deploy_time']),cid)
        score = self._score_profile(lang,grades,profile) if cfg['model']=='income' and mode!='pool' else {}
        ranked = sorted(grades,key=lambda cid:(-score.get(cid,0),*grades[cid]))
        order = {cid:i for i,cid in enumerate(ranked)}
        specified = {mid:i for i,mid in enumerate(ids)}
        size = len(ranked) if ids else 8
        for offset in range(0,len(ranked),size or 1):
            batch = ranked[offset:offset+size]
            found = []
            for m in self._materials(cfg,stamp,batch,ids):
                cid,mid = m['content_id'],str(m['material_id'])
                if cid not in batch or normalize(m['language'])!=lang or (ids and mid not in specified):
                    continue
                url = _source_url(m['source_url'] or '')
                if not url or not ID.fullmatch(mid):
                    continue
                ad,social = ad_m.get((cid,mid),DEFAULT_AD),soc_m.get((cid,mid),{})
                grade = _grade(mrule,ad,social)
                if grade is None:
                    continue
                key = (specified[mid],) if ids else (order[cid],*grade,-int(mid))
                found.append((key,dict(m,source_url=url,material_id=mid,
                    drama_name=catalog[cid]['drama_name'],series_code=catalog[cid]['series_code'],
                    deploy_time=int(catalog[cid]['deploy_time']),profile_score=score.get(cid,0),
                    drama_metrics={**ad_d.get(cid,DEFAULT_AD),**soc_d.get(cid,{})},material_metrics={**ad,**social})))
            for _,candidate in sorted(found,key=lambda pair:pair[0]):
                if self._describe(candidate,cfg.get('cover_mode')=='review'):
                    candidate['language'] = lang
                    yield candidate
