CREATE TABLE ads_ai.tiktok_channel_followers (
    tenant_key VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    channel_id BIGINT UNSIGNED NOT NULL COMMENT 'Channel management ID',
    channel_name VARCHAR(255) NOT NULL,
    username VARCHAR(255) NOT NULL,
    follower_count BIGINT UNSIGNED NULL COMMENT 'Displayed follower count; NULL means unknown',
    is_active TINYINT UNSIGNED NOT NULL DEFAULT 1 COMMENT 'Currently in the channel directory',
    synced_at_utc DATETIME(6) NOT NULL COMMENT 'Last sync while in the directory, UTC',
    PRIMARY KEY (tenant_key, channel_id),
    KEY idx_channel_id (channel_id),
    KEY idx_tenant_active_sync (tenant_key, is_active, synced_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='Current TikTok channel follower counts';
