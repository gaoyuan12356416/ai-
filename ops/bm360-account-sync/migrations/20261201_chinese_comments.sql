ALTER TABLE ads_ai.facebook_bm_360_accounts
    MODIFY COLUMN account_id VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'Meta广告账户ID，不含act_前缀',
    MODIFY COLUMN account_name VARCHAR(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'Meta广告账户当前名称',
    MODIFY COLUMN bm_id VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '当前同步范围的BM ID，包含共享到该BM的账户',
    MODIFY COLUMN account_status INT NOT NULL COMMENT '账户状态（Meta原始枚举）：1=正常启用；2=已禁用；3=账单未结清；7=待风控审核；8=待结算；9=宽限期；100=待关闭；101=已关闭；201=任意活跃状态（ANY_ACTIVE）；202=任意关闭状态（ANY_CLOSED）。其他值保留Meta原始状态码',
    MODIFY COLUMN created_at DATETIME(6) NOT NULL COMMENT '记录首次入表时间（UTC）；后续同步保留，并非Meta账户创建时间',
    MODIFY COLUMN updated_at DATETIME(6) NOT NULL COMMENT '记录最近一次完整成功同步时间（UTC）',
    COMMENT='360-Mobimagic自有及共享广告账户快照，每30分钟同步一次',
    ALGORITHM=INPLACE,
    LOCK=NONE;
