CREATE TABLE IF NOT EXISTS ads_ai.facebook_bm_360_accounts (
    account_id VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'Meta account_id without act_ prefix',
    account_name VARCHAR(255) NOT NULL COMMENT 'Current Meta advertising account name',
    bm_id VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'Containing BM, including accounts shared to this BM',
    account_status INT NOT NULL COMMENT 'Raw Meta advertising account status code; no status filtering',
    created_at DATETIME(6) NOT NULL COMMENT 'First insertion into this snapshot table, UTC',
    updated_at DATETIME(6) NOT NULL COMMENT 'Last complete successful sync, UTC',
    PRIMARY KEY (bm_id, account_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='360-Mobimagic owned and client ad accounts; refreshed every 30 minutes';
