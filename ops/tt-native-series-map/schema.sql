CREATE TABLE `ads_ai`.`tiktok_native_series_mapping` (
  sheet_row INT UNSIGNED NOT NULL COMMENT '飞书原行号，从2开始。按行镜像，排序后行号对应的剧可变',
  internal_resource_id VARCHAR(191) DEFAULT NULL COMMENT 'A列 内部资源id，按文本保留，未填为NULL',
  series_key VARCHAR(191) DEFAULT NULL COMMENT 'B列 内部剧Series_key，区分大小写，同剧可有多账号或多语种',
  internal_title MEDIUMTEXT COMMENT 'C列 内部剧名',
  tiktok_handle VARCHAR(191) DEFAULT NULL COMMENT 'D列 TikTok号，保留原表填写的账号名',
  tt_series_id VARCHAR(191) DEFAULT NULL COMMENT 'E列 TT剧ID，去首尾空白的文本，用于关联，禁止转浮点数',
  tt_title MEDIUMTEXT COMMENT 'F列 TT剧名，TikTok展示名称',
  language VARCHAR(64) DEFAULT NULL COMMENT 'G列 语种，沿用原表代码',
  tt_account VARCHAR(191) DEFAULT NULL COMMENT 'H列 tt账号，独立于D列，不推断补值',
  upload_date DATE DEFAULT NULL COMMENT 'I列 上传日期，空白或无法解析时为NULL，原值见raw_values',
  status VARCHAR(191) DEFAULT NULL COMMENT 'J列 状态，保留飞书填写的发布状态',
  remark MEDIUMTEXT COMMENT 'K列 备注，保留原文、空格和换行',
  raw_values JSON NOT NULL COMMENT '飞书A至K列原始显示值，按原列顺序组成数组，含未清洗的TT剧ID',
  source_revision BIGINT UNSIGNED NOT NULL COMMENT '最近一次读到该行的飞书工作簿版本号',
  is_active TINYINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '1=当前非空行，0=原行已清空或移除。与发布状态无关',
  synced_at DATETIME(6) NOT NULL COMMENT '最近一次读到该行的同步时间，北京时间',
  PRIMARY KEY (sheet_row),
  KEY idx_tt_series (tt_series_id),
  KEY idx_series_key (series_key),
  KEY idx_handle (tiktok_handle),
  KEY idx_active_language (is_active, language)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
COMMENT='飞书《TT端原生剧ID对照表》剧ID对照表(0vWjTq)每10分钟单向同步，查当前数据用is_active=1，按行保留多账号、多语种及备注';
