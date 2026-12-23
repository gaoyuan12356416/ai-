CREATE TABLE IF NOT EXISTS `ads_ai`.`drama_ad_copy` (
    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    `product_id` INT NOT NULL DEFAULT 1479,
    `content_id` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    `platform` VARCHAR(8) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    `source` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'manual',
    `title` VARCHAR(255) NOT NULL,
    `body` VARCHAR(1000) NOT NULL,
    `slot_no` SMALLINT UNSIGNED NULL DEFAULT NULL COMMENT 'NULL external, 1..500 generated',
    `copy_id` VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL,
    `enabled` TINYINT NOT NULL DEFAULT 1 COMMENT 'Operator control',
    `in_pool` TINYINT NOT NULL DEFAULT 1 COMMENT 'Current inventory',
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_copy_slot` (`product_id`, `content_id`, `platform`, `slot_no`),
    KEY `idx_copy_updated` (`product_id`, `updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
