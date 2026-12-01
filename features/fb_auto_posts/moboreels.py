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
    from decimal import Decimal
    for rule in (config.get("drama_rule", {}), config.get("material_rule", {})):
        for metric in ("spend", "roas"):
            low, high=rule.get(metric+"_min"),rule.get(metric+"_max")
            if (low is not None and Decimal(str(low))>0) or high is not None:
                raise RepositoryError("moboreels_metrics_unsupported", "Moboreels暂不支持Dramawave消耗或ROAS筛选，请清空这些筛选", 409)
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
    institution = moboreels.institution_id()
    rule=config["material_rule"]
    from features.material_products import selected
    products=selected(config)
    language=str(config["language"])
    review = config.get('_mobo_reviews', {}).get(language)
    if review is not None:
        from features.moboreels_hit import MOBO_PRODUCTS
        # A numeric story ID alone cannot attach another product's video to a Mobo link.
        products = tuple(p for p in products if p.casefold() in MOBO_PRODUCTS)
        if not products:
            return CandidateSnapshot((), (), ())
    # Frozen legacy m_url runs retain their previous catalog scope.
    filter_products="material_products" in config
    product_sql=(" AND s.product IN ("+",".join("%s" for _ in products)+")") if filter_products else ""
    product_params=products if filter_products else ()
    hit = config.get('hit_drama_publish') or {}
    source_index = 'PRIMARY'
    target_sql, target_params = '', ()
    launch_join, launch_params, published_at = '', (), '0'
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
    if config.get('drama_launch_window_days') and (not hit or hit.get('candidate_pool')) and review is None:
        from features.drama_launch_window import bounds, is_range
        from features.moboreels_hit import MOBO_APP_ID

        window = config['drama_launch_window_days']
        lower, upper = bounds(window, int(repo.now_fn().timestamp()))
        lower_op = '>=' if is_range(window) else '>'
        source_index = 'idx_source_type_source_id'
        # Mobo package rows can repeat a story. Use its unambiguous first
        # publication epoch without duplicating materials or guessing a timezone.
        launch_join = f"""
            JOIN (SELECT content_id, MIN(published_at) AS published_at
                    FROM `{repo.mysql.schema}`.ads_drama_info
                   WHERE app_id=%s AND published_at>0
                   GROUP BY content_id
                  HAVING MIN(published_at)=MAX(published_at)
                     AND MIN(published_at){lower_op}%s AND MIN(published_at)<=%s
                 ) launch ON launch.content_id=s.data_source_id"""
        launch_params = (MOBO_APP_ID, lower, upper)
        published_at = 'launch.published_at'
    language_ids={"zh-tw":2,"en":3,"es":4,"pt":5,"fr":6,"ru":7,"it":8,"ja":9,"ar":10,"id":11,"th":12,"vi":13,"ko":14,"tl":15,"de":16,"hi":17,"bn":18,"ms":21,"tr":22}
    source_language_sql="LOWER(TRIM(s.language))=%s"
    language_params=[language]
    if review is not None:
        from features.moboreels_upcoming import language_key
        from features.moboreels_hit import LANGUAGES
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
    while True:
        if repo.monotonic_fn()>=deadline or page_count>=repo.catalog_max_pages:
            raise RepositoryError("moboreels_catalog_incomplete", "Moboreels素材目录扫描未完成，未创建发布任务", 409)
        rows=repo.mysql.select(f"""
          SELECT CAST(s.id AS CHAR) material_id,TRIM(s.data_source_id) content_id,
                 s.url media_url,COALESCE(s.name,'') material_name,COALESCE(s.tag_name,'') material_tag,
                 LOWER(TRIM(s.language)) language,s.video_duration,d.story_name drama_name,d.introduce drama_description,
                 {published_at} AS published_at
            FROM `{repo.mysql.schema}`.ads_custom_source s FORCE INDEX({source_index})
            JOIN `ads_ai`.cdreader_koc_drama d ON d.story_id=s.data_source_id AND d.institution_user_id=%s AND d.project_type=2 AND d.is_show=1
            {launch_join}
           WHERE s.data_source=%s{product_sql}{target_sql} AND s.type=2 AND s.is_delete=0
             AND {source_language_sql} AND s.video_duration>=%s AND s.video_duration<=%s
             AND s.id>%s
           ORDER BY s.id LIMIT %s
        """,(institution,*launch_params,int(config["material_data_source"]),*product_params,*target_params,*language_params,rule["duration_min_seconds"],rule["duration_max_seconds"],cursor,page_size))
        page_count+=1
        for row in rows:
            mid=str(row.get("material_id") or "")
            if not mid.isdigit() or int(mid)<=cursor:
                raise RepositoryError("moboreels_catalog_ambiguous", "Moboreels素材目录存在重复或无效身份", 409)
            cursor=int(mid)
            url=_https(row.get("media_url"))
            duration=Decimal(str(row.get("video_duration") or 0))
            if not url or not duration.is_finite() or not Decimal(str(rule["duration_min_seconds"]))<=duration<=Decimal(str(rule["duration_max_seconds"])):
                continue
            cid = str(row['content_id'])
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
                             else int(row.get("published_at") or 0)))
            candidates.append(MaterialCandidate(**{key:value for key,value in values.items() if key in MaterialCandidate.__dataclass_fields__}))
        if len(rows)<page_size:
            break
    for level in ('material','drama'):
        if social.sorts(level):
            candidates.sort(key=lambda item:social.rank(level,item.content_id,item.material_id))
    candidates = social.filter_candidates(candidates, drama_population)
    return CandidateSnapshot(tuple(candidates[:limit]),(),())
