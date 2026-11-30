"""Resolve a publishing workflow once per exact team/short code before summing income."""
REASONS = {
    "MANUAL": "manual", "MANUAL_PUBLISH": "manual",
    "ADS_MATERIAL": "material_pool", "DRAMA_CONTINUE": "drama_pool",
    "PRE_PUBLISH_ADS_MATERIAL": "pre_ads", "PRE_PUBLISH": "pre_publish",
    "X_SHORT_LINK_EPISODE": "x_episode", "X_SHORT_LINK_AD": "x_ad",
    "AI_EDIT_MATERIAL": "ai_edit", "HISTORY_HIT": "historical_hit",
    "FB_RECOVERY_TEST": "fb_recovery", "NURTURE": "nurture",
    "VIOLATION_RECUT": "violation_recut", "X_LONG_VIDEO_PROBE": "x_long_probe",
}
LABELS = {
    "manual": "手动发布", "material_pool": "素材池", "drama_pool": "短剧池",
    "pre_ads": "预发广告素材", "pre_publish": "预发", "x_episode": "X 短链剧集",
    "x_ad": "X 短链广告", "ai_edit": "AI 剪辑素材", "historical_hit": "历史爆款",
    "fb_recovery": "Facebook 恢复测试", "nurture": "养号", "violation_recut": "违规素材重剪",
    "link_material": "自动发布素材（模板未确认）", "link_ranking": "排行榜剧（模板未确认）",
    "link_browser": "外部 API（模板未确认）",
    "x_long_probe": "X 长视频测试", "unknown": "未识别发布模板", "shared": "多模板共用",
}


def reason_case(column):
    return "CASE " + column + " " + " ".join(
        "WHEN '%s' THEN '%s'" % item for item in REASONS.items()
    ) + " ELSE 'unknown' END"


def freeze_link_templates(connection, source):
    # A task's account pool is not a publishing template. Require the SocialKit link
    # namespace and a confirmed success. Repeated use by one workflow stays one row.
    template = reason_case("reason")
    records = source.query("""
        SELECT team_id, MIN(short_code) AS short_code,
               CASE WHEN MIN(template)=MAX(template) THEN MIN(template)
                    WHEN SUM(template='unknown')>0 THEN 'unknown' ELSE 'shared' END AS template
        FROM (SELECT team_id,short_code,""" + template + """ AS template
              FROM socialkit.social_auto_publish_task
              WHERE deleted_at=0 AND item_success>0 AND short_link_mode=1 AND short_code<>'') t
        GROUP BY team_id,BINARY short_code""")
    connection.execute("""CREATE TABLE IF NOT EXISTS link_publish_template (
        team_id INTEGER NOT NULL,short_code TEXT NOT NULL,template TEXT NOT NULL,
        PRIMARY KEY(team_id,short_code)) WITHOUT ROWID""")
    connection.execute("DELETE FROM link_publish_template")
    connection.executemany("INSERT INTO link_publish_template VALUES(?,?,?)",
                           ((r["team_id"], r["short_code"], r["template"]) for r in records))
