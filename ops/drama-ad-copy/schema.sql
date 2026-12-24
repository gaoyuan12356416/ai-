CREATE TABLE IF NOT EXISTS `ads_ai`.`drama_ad_copy` (
    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '文案记录自增主键',
    `product_id` INT NOT NULL DEFAULT 1479 COMMENT '产品 ID，1479 代表 DramaWave',
    `content_id` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '短剧内容 ID，区分大小写，每个 ID 对应一种语言',
    `platform` VARCHAR(8) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '投放平台，fb 代表 Facebook，tt 代表 TikTok',
    `source` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'manual' COMMENT '文案来源，ai 为自动生成，ai_reviewed 为精修稿，manual 为人工补稿，其他来源使用各自的代号',
    `title` VARCHAR(255) NOT NULL COMMENT '广告标题，与本行正文配套使用',
    `body` VARCHAR(1000) NOT NULL COMMENT '广告正文，与本行标题配套使用',
    `slot_no` SMALLINT UNSIGNED NULL DEFAULT NULL COMMENT '同一产品、剧目和平台下的自动生成序号，取值 1 至 500，外部补稿留空',
    `copy_id` VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '接口返回的文案标识，外部补稿留空时由接口根据记录主键生成',
    `enabled` TINYINT NOT NULL DEFAULT 1 COMMENT '启用状态，1 为启用，0 为停用',
    `in_pool` TINYINT NOT NULL DEFAULT 1 COMMENT '当前是否在文案池内，1 为在池，0 为已移出，由系统维护',
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '文案记录创建时间',
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '文案记录最后更新时间，用于增量同步',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_copy_slot` (`product_id`, `content_id`, `platform`, `slot_no`),
    KEY `idx_copy_updated` (`product_id`, `updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='短剧投放文案库（FB、TT），每行保存一对广告标题和正文';
