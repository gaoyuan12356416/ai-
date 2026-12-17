"""Apply narrow verified edits to the separately deployed X and Mobo readers."""
import argparse
from pathlib import Path
from integrate import once, prepare, install

ROOTS = {'x': '/opt/x-post-automation/current', 'main': '/root/drama_material_service',
         'md': '/opt/moboreels-social-daily-report/current'}
FILES = {'x': ('x_posts/selector', 'x_posts/service', 'x_posts/moboreels',
               'x_video_publish/core', 'x_video_publish/service', 'pipeline_dispatch/x_native'),
         'main': ('x_posts/selector',),
         'md': ('moboreels_daily_report/collector',)}


def catalog(s):
    # Both API and scheduled worker read the very same product + source app.
    # An explicitly requested macro is not itself evidence of the source.
    s = once(s, 'moboreels = moboreels or is_mobo_product(row.get("product"), row.get("source_app_id"))',
             '''mobo_material = is_mobo_product(row.get("product"), row.get("source_app_id"))
        moboreels = moboreels or mobo_material''')
    return once(s, '            "tag": drama["labels"][0],',
                '''            "tag": drama["labels"][0],
            **({"source_provider": "moboreels"} if mobo_material else {}),''')


def core(s):
    s = once(s, 'def ' + 'validate_episode_snapshot(', '''def product_caption(caption, material):
    """Expand a generic link according to trusted catalog evidence, before freezing."""
    if material.get("source_provider") == "moboreels":
        return normalize_caption(caption.replace("{url}", "{{m_url}}"))
    return caption


def validate_episode_snapshot(''')
    s = once(s,'caption = normalize_caption(config["default_copy"] if use_default else supplied_copy)',
             '''caption = normalize_caption(config["default_copy"] if use_default else supplied_copy)
                    caption = product_caption(caption, material)''')
    s = once(s,'"source_kind", "resource_id", "episode_number") if k in material',
             '"source_kind", "resource_id", "episode_number", "source_provider") if k in material')
    return once(s,'                    validate_episode_snapshot(mid, material, row["source_snapshot"])',
             '''                    snapshot = row["source_snapshot"]
                    if (product_caption(row["caption"], material) != row["caption"] or
                            (snapshot.get("source_provider") == "moboreels" and
                             (material.get("source_provider") != "moboreels" or
                              str(snapshot.get("content_id")) != str(material.get("content_id"))))):
                        raise XPostError("x_video_material_changed", "素材推广产品或剧集已变化，请重新预览", 409)
                    validate_episode_snapshot(mid, material, row["source_snapshot"])''')


def batch(s):
    # Resolve overlapping materials normally first. Only proven Mobo sources
    # may share the same resolution across generic and explicit templates.
    s = once(s,'''        if overlap:
            raise PublishingError('material_provider_conflict','同一素材不能在同次批次混用旧剧目宏与 {{m_url}}',409)''',
             '''        if overlap:
            groups[True] = [mid for mid in groups[True] if mid not in overlap]''')
    return once(s,'''                result[key].update(resolved.get(key, {}))
        return result''',
             '''                result[key].update(resolved.get(key, {}))
        for mid in overlap:
            if result['items'].get(mid, {}).get('source_provider') != 'moboreels':
                result['items'].pop(mid, None)
                result['errors'].setdefault(mid, {'code': 'material_provider_conflict',
                    'message': '同一非 Mobo 素材不能混用普通链接和 Mobo 推广链接'})
        return result''')


def queues(s):
    # The v2 trigger binds the task to the reviewed caption. Never rewrite it at insert.
    # A stale, unconfirmed row can simply be previewed again. Legacy v1 templates
    # have no per-material preview, so route the individual queue, never the preset.
    return once(s, '''        requested_delivery_mode = str(
            payload.get("delivery_mode", DIRECT_DELIVERY_MODE) or ""
        ).strip().lower()''',
              '''        if source_type == "material" and payload.get("source_provider") == "moboreels":
            if copy_contract_version == 2:
                from features.x_video_publish.core import product_caption
                if product_caption(result["body_template"], payload) != result["body_template"]:
                    raise XPostError("x_video_material_changed", "Mobo 推广链接需要重新预览", 409)
            else:
                result["body_template"] = _normalize_post_template(
                    result["body_template"].replace("{{url}}", "{{m_url}}"), source_type)
        requested_delivery_mode = str(
            payload.get("delivery_mode", DIRECT_DELIVERY_MODE) or ""
        ).strip().lower()''')


def schedule(s):
    s = once(s, '''The policy is scoped to one frozen template. It never changes the legacy URL
macro, nor treats a Moboreels story ID as an internal drama_info identifier.''',
             '''The trusted X selector resolves the generic URL macro for Mobo materials
before execution. Never interpret a Mobo story as an internal drama_info ID.''')
    return once(s, '''    if not contains_macro(body_template):
        return
    frozen =''',
             '''    # A generic material template may select Mobo later. Preserve its creator
    # when available, without adding a new gate to unrelated schedules.
    if not contains_macro(body_template) and not (
            source_type == "material" and "{{url}}" in str(body_template)
            and (actor or {}).get("tenant_key") and (actor or {}).get("user_id")):
        return
    frozen =''')


def native(s):
    s = once(s,'        short = posts._build_short_url(self.r.POST_SHORT_BASE_URL, log["id"])\n','')
    s = once(s,'''        m_url = resolve_x_url(self.r.POST_DB_PATH, queue, log) if contains_macro(queue.get("body_template")) else None''',
             '''        m_url = resolve_x_url(self.r.POST_DB_PATH, queue, log) if contains_macro(queue.get("body_template")) else None
        short = m_url or posts._build_short_url(self.r.POST_SHORT_BASE_URL, log["id"])''')
    # Keep the internal attribution record and existing storage preflight.
    return once(s, '        posts.write_short_redirect(self.r.POST_PUBLIC_ROOT,',
                '        if not m_url:\n            posts.write_short_redirect(self.r.POST_PUBLIC_ROOT,')


def direct(s):
    s = once(s,'            short_url = _build_short_url(short_base_url, log["id"])\n','')
    s = once(s,'''                    raise XPostError("moboreels_link_unavailable", str(exc), 409) from None
            if queue.get("source_type") == "drama":''',
             '''                    raise XPostError("moboreels_link_unavailable", str(exc), 409) from None
            short_url = m_url or _build_short_url(short_base_url, log["id"])
            if queue.get("source_type") == "drama":''')
    old = '''            write_short_redirect(
                public_root,
                log["id"],
                long_url,
                durable_storage=durable_storage,
            )'''
    if s.count(old)!=2:
        raise ValueError('direct publisher drift')
    return s.replace(old,'''            if not short_url.startswith("https://ai.yingliangads.com/m/"):
                write_short_redirect(public_root, log["id"], long_url, durable_storage=durable_storage)''')


def service(s):
    return direct(queues(s))


def daily(s):
    s = once(s,'def collect_publications(links, day, x_paths=X_DATABASES, fb_path=FB_DATABASE):',
             '''def corrected_x_routes():
    """Only the exact, currently active X alias may prove a historical URL."""
    path = Path('/mnt/data-disk/ai-public-links/state/ids.sqlite3')
    if not path.is_file():
        return {}
    with read_only(path) as db:
        return {('x-queue:' + row['original'], row['value'], row['dp'], row['material']):
                'https://gy.g2flow.com' + row['path'] for row in db.execute(
            "SELECT l.original,m.value,l.dp,l.material,p.path FROM meta m "
            "JOIN links l ON l.identity=substr(m.key,6) JOIN paths p USING(identity) "
            "WHERE m.key GLOB 'mobo:2116:*' AND l.site='2116'")}


def collect_publications(links, day, x_paths=X_DATABASES, fb_path=FB_DATABASE):''')
    return once(s, '''    pending = [r for r in links if r.get('purpose') == 'post'
               and (utc_day(r.get('created_at')) or day) <= day]
    facts, issues, seen = [], set(), {}''',
             '''    facts, issues, seen = [], set(), {}
    try:
        routes = corrected_x_routes()
    except (sqlite3.Error, OSError):
        routes = {}
        issues.add('X 历史 Mobo 短链映射读取失败')
    pending = []
    for r in links:
        if r.get('purpose') != 'post':
            continue
        alias = routes.get(tuple(str(r.get(k)) for k in
            ('task_id','short_url','story_id','material_id'))) if r.get('platform') == 'x' else None
        if alias:
            # Native receipt still enforces the exact publication date, account,
            # material, post ID and URL. Never count correction time as a new post.
            pending.append(dict(r, short_url=alias))
        elif (utc_day(r.get('created_at')) or day) <= day:
            pending.append(r)''')


TRANSFORMS = {'x_posts/selector': catalog, 'x_posts/service': service,
              'pipeline_dispatch/x_native': native,
              'x_posts/moboreels': schedule, 'x_video_publish/core': core,
              'x_video_publish/service': batch, 'moboreels_daily_report/collector': daily}


def changes(tag,root):
    for name in FILES[tag]:
        rel='features/'+name+'.py'
        data=TRANSFORMS[name]((root/rel).read_text(encoding='utf-8'))
        compile(data,rel,'exec')
        yield rel,data.encode()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['prepare','activate','rollback'])
    parser.add_argument('folder',type=Path)
    parser.add_argument('tags',choices=list(ROOTS),nargs='+')
    args=parser.parse_args()
    for tag in args.tags:
        root=Path(ROOTS[tag]).resolve()
        if args.mode=='prepare':
            if (args.folder/tag/'manifest.json').exists():
                raise FileExistsError(tag)
            prepare(args.folder,tag,root,changes)
        else:
            install(args.folder,tag,root,args.mode=='rollback')
