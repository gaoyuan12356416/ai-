# DramaWave 投放文案库

业务表为 `ads_ai.drama_ad_copy`，一行对应一对标题和正文。一个 `content_id` 对应一种语言，区分大小写。用 `product_id + content_id + platform` 查询，保留 `id` 用作行标识。

```sql
SELECT id, content_id, platform, source, title, body, copy_id, updated_at
FROM ads_ai.drama_ad_copy
WHERE product_id = 1479 AND content_id = ? AND platform = ?
  AND enabled = 1 AND in_pool = 1
ORDER BY id DESC
LIMIT 500
```

## 补稿

有写权限的服务可以使用参数化 SQL。下例的五个参数依次是剧目 ID、平台、来源、标题、正文。平台填 `fb` 或 `tt`。每条记录都要同时提供同一情节的两段文案。请使用 UTF-8 和已本地化的内容。来源字段可填 `manual` 或上游系统的固定英文代号，最长 64 个 ASCII 字符。

```sql
INSERT INTO ads_ai.drama_ad_copy
    (product_id, content_id, platform, source, title, body)
VALUES (1479, ?, ?, ?, ?, ?)
```

- 当前生成服务用 `ai`，与历史精修清单逐对相符的稿件用 `ai_reviewed`。外部补稿请保留 `slot_no` 为 NULL，不写入生成服务使用的 1 到 500 号位置。外部来源不需要写语言、剧名、消耗或目标库存。
- 外部稿的 `copy_id` 可留空，接口会按行 ID 给出稳定标识。若需更换内容和分开统计，停用旧稿并新增一行。表中 `enabled=0` 表示停用，`in_pool` 由生成服务维护。更新请按目标主键和产品定位，保留数据库自动维护的时间戳。
- 只使用启用且在库、符合平台长度和文本校验的文案。标题上限 40，FB 正文 125，TT 正文 90。TT 的宽字符按 2 计。相同标题和正文只参与一次抽取。每端可用上限 500 对，外部稿优先入选，超过上限的外部稿取最新的 500 对。随机时各入选文案等概率，允许重复使用。
- 业务库按后台任务同步。新写入后等待数据库复制、后台刷新和香港拉取，通常需几十秒。新增的未知 ID 先从剧库查资料。数据库不可用时，香港接口仍可使用已经同步的文案。
- 取稿请求参数不变。命中成稿时原 `source` 字段仍是 `ai`，`copy_source` 是表内实际来源。模板和默认文案分别标为 `template` 与 `default`，不进成稿表。

## 维护

建表语句位于同目录 schema.sql，部署时单独执行。不要把 DDL 放进定时任务。CPU 生成库仍保留消耗、生成轮换和原始出稿进度。drama-ad-copy-business.timer 周期性把变化的成稿按剧和平台写到业务库，再从只读副本取回各个来源的可用稿。取稿进程只读香港本地快照。

`python3 -B -m features.drama_ad_copy.business_pool audit` 用于迁移时逐对核对。运营手动编辑、停用或超过上限后，和生成原稿有差异是正常情况。诊断时核对实际启用的业务表记录。提交结果未知的写入在 copy_pending 待核对，不自动清除。回退先停止新的同步调度，等当前批次结束，再运行 business_pool rollback。保留业务表、现有生成账本和所有文案。
