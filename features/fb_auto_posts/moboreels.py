"""Freeze Moboreels promotion receipts before any auto FB media preparation/write."""
import dataclasses
import json
from features.fb_video_publish import moboreels

def intent(config, material, template):
    raw = dataclasses.asdict(material) if dataclasses.is_dataclass(material) else dict(material)
    raw = json.loads(json.dumps(raw, ensure_ascii=False, default=str))
    return {"creator":{"user_id":str(template.get("created_by") or ""),"name":str(template.get("created_name") or ""),"tenant_key":""},
            "message_template":str(config["message_template"]),"material":raw}

def ensure_link(store, task):
    if not json.loads(task.get("moboreels_json") or "{}") and not moboreels.contains(task.get("message_text")):
        return task
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM fb_auto_task WHERE id=?",(task["id"],)).fetchone()
        if not row:
            raise moboreels.MoboreelsFBError("任务已不存在")
        current = dict(row)
    frozen = json.loads(current.get("moboreels_json") or "{}")
    if not frozen:
        if moboreels.contains(current.get("message_text")):
            raise moboreels.MoboreelsFBError("任务缺少Moboreels创建者快照，未调用平台")
        return current
    if frozen.get("link"):
        link = moboreels.validate(frozen["link"],current["content_id"])
        if current.get("short_url") != link["short_url"] or current.get("long_url") != link["target_url"]:
            raise moboreels.MoboreelsFBError("任务短链与冻结推广回执不一致")
        return current
    material = moboreels.enrich(frozen["material"])
    if str(material.get("material_id")) != str(current["material_id"]) or str(material.get("content_id")) != str(current["content_id"]):
        raise moboreels.MoboreelsFBError("任务素材与冻结Moboreels身份不一致")
    link = moboreels.resolve(frozen["creator"],material,page_id=current["page_id"],task_id="fb:auto:"+str(current["id"]))
    message = moboreels.render_auto(frozen["message_template"],material,link["short_url"])
    if len(message)>5000:
        raise moboreels.MoboreelsFBError("Moboreels宏展开后的文案超过5000字符，未调用平台")
    frozen.update(material=material,link=link)
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM fb_auto_task WHERE id=?",(current["id"],)).fetchone()
        if not row or row["status"] not in ("planned","preparing","ready","running") or row["moboreels_json"] != current["moboreels_json"]:
            raise moboreels.MoboreelsFBError("任务在推广请求期间已改变，已保留回执且未调用平台")
        if current.get("lease_owner") and (row["lease_owner"] != current["lease_owner"] or row["lease_expires_at_utc"] != current["lease_expires_at_utc"]):
            raise moboreels.MoboreelsFBError("任务租约已改变，未调用平台")
        conn.execute("UPDATE fb_auto_task SET moboreels_json=?,message_text=?,short_url=?,long_url=? WHERE id=?",(json.dumps(frozen,ensure_ascii=False),message,link["short_url"],link["target_url"],current["id"]))
        if row["status"] == "running":
            from features.story_copy.bridge import fb_final
            linked = conn.execute("SELECT * FROM fb_auto_task WHERE id=?", (current["id"],)).fetchone()
            fb_final(conn, "fa", linked)
        conn.commit()
        return dict(conn.execute("SELECT * FROM fb_auto_task WHERE id=?",(current["id"],)).fetchone())


def validate_rules(config):
    from .repositories import RepositoryError
    hit = config.get('hit_drama_publish') or {}
    mobo_hit = hit.get('catalog') == 'moboreels' and bool(hit.get('content_ids'))
    if config.get("drama_rule", {}).get("resource_type_v2"):
        raise RepositoryError("moboreels_rules_unsupported", "Moboreels分类不支持旧剧目类型筛选，请清空剧目类型", 409)
    if (hit and not mobo_hit) or config.get("feedback_selection", {}).get("enabled"):
        raise RepositoryError("moboreels_rules_unsupported", "Moboreels暂不支持旧Post效果或爆剧规则，请关闭该选材规则", 409)
    if "{{url}}" in str(config.get("message_template") or ""):
        raise RepositoryError("moboreels_mixed_url", "Moboreels文案不可混用{{url}}，请仅使用{{m_url}}", 409)


def candidate_snapshot(repo, config):
    """Reuse the authorized material boundary, never unrelated ad metric IDs."""
    from decimal import Decimal
    from .repositories import CandidateSnapshot, MaterialCandidate, RepositoryError, _https
    validate_rules(config)
    from .mobo_paid_metrics import priority
    from features.moboreels_hit import LANGUAGES, MOBO_PRODUCTS, classify_story
    from features.moboreels_upcoming import language_key
    paid_batch = priority(config)
    institution = moboreels.institution_id()
    rule=config["material_rule"]
    from features.material_products import SOCIAL_MOBO, selected
    products=selected(config)
    language=str(config["language"])
    review = config.get('_mobo_reviews', {}).get(language)
    if review is not None:
        # A numeric story ID alone cannot attach another product's video to a Mobo link.
        products = tuple(p for p in products if p.casefold() in MOBO_PRODUCTS)
        if not products:
            return CandidateSnapshot((), (), ())
    # Frozen legacy m_url runs retain their previous catalog scope.
    filter_products="material_products" in config
    product_sql=(" AND s.product IN ("+",".join("%s" for _ in products)+")") if filter_products else ""
    product_params=products if filter_products else ()
    hit = config.get('hit_drama_publish') or {}
    # Start from the scoped social catalog even when no shelf window is set.
    # PRIMARY forces a global source-ID scan (millions of unrelated rows).
    source_index = 'idx_source_type_source_id'
    target_sql, target_params = '', ()
    from features import moboreels_launch_time as launch
    window = config.get('drama_launch_window_days', 0)
    filter_time = bool(window and (not hit or hit.get('candidate_pool')) and review is None)
    if hit or review is not None:
        from features.hit_drama_target import content_ids
        target_ids = tuple(content_ids(hit, language)) if hit else tuple(review.ready)
        if hit.get('candidate_pool'):
            from features.publish_candidate_pool import allowed_content
            target_ids = tuple(allowed_content(hit['candidate_pool'], language, 'moboreels'))
            if review is not None:
                target_ids = tuple(cid for cid in target_ids if cid in review.ready)
        if not target_ids:
            return CandidateSnapshot((), (), ())
        # Give the source index an explicit ID range as well as scoping the provider catalog.
        source_index = 'idx_source_type_source_id'
        slots = ','.join('%s' for _ in target_ids)
        target_sql = f' AND s.data_source_id IN ({slots}) AND d.story_id IN ({slots})'
        target_params = target_ids + target_ids
    now_epoch = int(repo.now_fn().timestamp())
    if filter_time:
        source_index = 'idx_source_type_source_id'
        time_sql, time_params = launch.window_sql(window, now_epoch)
        target_sql += time_sql
        target_params += time_params
    language_ids={"zh-tw":2,"en":3,"es":4,"pt":5,"fr":6,"ru":7,"it":8,"ja":9,"ar":10,"id":11,"th":12,"vi":13,"ko":14,"tl":15,"de":16,"hi":17,"bn":18,"ms":21,"tr":22}
    source_language_sql="LOWER(TRIM(s.language))=%s"
    language_params=[language]
    if review is not None or paid_batch or (SOCIAL_MOBO in products and {p.casefold() for p in products} <= MOBO_PRODUCTS):
        key = language_key(language)
        aliases = sorted({code for code in (language,key,'jp','ja','pt','pt-br','tl','fil','zh-tw','zh-hant')
                          if language_key(code) == key})
        ids = tuple(i for i,code in {**LANGUAGES,23:'pl'}.items() if language_key(code) == key)
        if not ids:
            return CandidateSnapshot((), (), ())
        marks = ','.join('%s' for _ in aliases)
        source_language_sql = f"LOWER(REPLACE(TRIM(s.language),'_','-')) IN ({marks})"
        language_params = aliases
        target_sql += ' AND d.lang_id IN (' + ','.join('%s' for _ in ids) + ')'
        target_params += ids
    if any(p.casefold()=="dramawavesource" for p in products):
        source_product_sql="LOWER(s.product)='dramawavesource' AND " if filter_products else ""
        source_language_sql="("+source_language_sql+" OR ("+source_product_sql+"TRIM(COALESCE(s.language,''))='' AND d.lang_id=%s))"
        language_params.append(language_ids.get(language,-1))
    if hit.get("material_ids") is not None:
        target_sql += " AND s.id IN (" + ",".join("%s" for _ in hit["material_ids"]) + ")"
        target_params += tuple(hit["material_ids"])
    page_size,cursor,page_count=1000,0,0
    limit=max(1,min(int(config.get("_candidate_limit",getattr(repo,"candidate_limit",5000))),getattr(repo,"candidate_limit",5000)))
    deadline=repo.monotonic_fn()+repo.catalog_deadline_seconds
    from features.social_material_effects.selection import facebook_rules
    social = facebook_rules(config,language,'moboreels',now=repo.now_fn())
    candidates=[]
    drama_population=set()
    provider_labels = {}
    profile_columns = ',d.channel_text,d.c_name' if paid_batch and config.get('_profile_selection') else ''
    while True:
        if repo.monotonic_fn()>=deadline or page_count>=repo.catalog_max_pages:
            raise RepositoryError("moboreels_catalog_incomplete", "Moboreels素材目录扫描未完成，未创建发布任务", 409)
        rows=repo.mysql.select(f"""
          SELECT CAST(s.id AS CHAR) material_id,TRIM(s.data_source_id) content_id,
                 s.url media_url,COALESCE(s.name,'') material_name,COALESCE(s.tag_name,'') material_tag,
                 LOWER(TRIM(s.language)) language,s.video_duration,d.story_name drama_name,d.introduce drama_description,
                 d.source_publish_time{profile_columns}
            FROM `{repo.mysql.schema}`.ads_custom_source s FORCE INDEX({source_index})
            JOIN `ads_ai`.cdreader_koc_drama d ON d.story_id=s.data_source_id AND d.institution_user_id=%s AND d.project_type=2 AND d.is_show=1
           WHERE s.data_source=%s{product_sql}{target_sql} AND s.type=2 AND s.is_delete=0
             AND {source_language_sql} AND ((s.video_duration>=%s AND s.video_duration<=%s)
                  OR s.video_duration IS NULL OR s.video_duration=0)
             AND s.id>%s
           ORDER BY s.id LIMIT %s
        """,(institution,int(config["material_data_source"]),*product_params,*target_params,*language_params,rule["duration_min_seconds"],rule["duration_max_seconds"],cursor,page_size))
        page_count+=1
        from .repositories import with_measured_durations
        rows = with_measured_durations(repo, rows, hit)
        for row in rows:
            mid=str(row.get("material_id") or "")
            if not mid.isdigit() or int(mid)<=cursor:
                raise RepositoryError("moboreels_catalog_ambiguous", "Moboreels素材目录存在重复或无效身份", 409)
            cursor=int(mid)
            if filter_time and not launch.matches(row.get('source_publish_time'), window, now_epoch):
                continue
            if review is not None and launch.parse(row.get('source_publish_time')) != review.ready.get(str(row['content_id']), {}).get('at'):
                continue
            url=_https(row.get("media_url"))
            duration=Decimal(str(row.get("video_duration") or 0))
            if not url or not duration.is_finite() or duration<=0 or not Decimal(str(rule["duration_min_seconds"]))<=duration<=Decimal(str(rule["duration_max_seconds"])):
                continue
            cid = str(row['content_id'])
            if profile_columns and cid not in provider_labels:
                provider_labels[cid] = {'story_id': cid, 'c_name': row.get('c_name'), 'channel_text': row.get('channel_text')}
            if social.matches('drama',cid):
                drama_population.add(cid)
            if not social.matches('drama',cid) or not social.matches('material',cid,mid):
                continue
            values=dict(social_effect=social.audit(cid,mid),material_id=mid,content_id=str(row["content_id"]),media_url=url,
                material_name=str(row.get("material_name") or ""),drama_name=str(row.get("drama_name") or ""),
                language=language,duration_seconds=duration,material_spend=None,material_roas=None,
                drama_spend=None,drama_roas=None,resource_type_v2="moboreels",
                drama_description=str(row.get("drama_description") or ""),material_tag=str(row.get("material_tag") or ""),
                deploy_time=(int(review.ready[str(row["content_id"])]["at"]) if review is not None
                             else launch.parse(row.get('source_publish_time')) if filter_time else 0))
            candidates.append(MaterialCandidate(**{key:value for key,value in values.items() if key in MaterialCandidate.__dataclass_fields__}))
        if len(rows)<page_size:
            break
    from .mobo_paid_metrics import enrich, rank, requested
    dates = ()
    if requested(config):
        dates, candidates = enrich(repo, config, candidates, config.get('_social_now') or repo.now_fn(), institution)
        candidates = rank(candidates, config, social)
    else:
        for level in ('material','drama'):
            if social.sorts(level):
                candidates.sort(key=lambda item:social.rank(level,item.content_id,item.material_id))
    from .drama_limit import PagePercentiles, shared_limit
    ranks = None
    if social.percent_active and config.get('_drama_depths'):
        ranks = PagePercentiles(social, drama_population, ((m.content_id, m.material_id) for m in candidates))
    else:
        candidates = social.filter_candidates(candidates, drama_population)
    if paid_batch:
        # All of these rows have already been fetched and ranked. A global
        # top-N here can hide the only eligible drama for a Page portrait.
        lang = language_key(language)
        labels = {(cid, lang): classify_story(provider_labels[cid], lang)
                  for cid in {item.content_id for item in candidates} if cid in provider_labels}
        return CandidateSnapshot(tuple(candidates), (), dates, labels, page_percentiles=ranks)
    # A submitted drama pool needs its eligible edits until Page cooldowns are known.
    if ranks is None and not config.get('_balance_drama_pool'):
        from .strategy import diverse_candidates
        candidates = diverse_candidates(candidates, shared_limit(config, language, limit, 0), limit)
    return CandidateSnapshot(tuple(candidates), (), dates, page_percentiles=ranks)
