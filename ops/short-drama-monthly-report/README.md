# 短剧素材月报

维护 CPU `43.166.187.96` 上现有月报脚本。生产入口为
`/root/codex_test/run_short_drama_monthly_report.sh`，每月 2 日北京时间
10:30 生成上一个自然月的素材和运营统计，沿用已有收件人、COS 路径和口径。

## 2026-12-01：素材 CSV 增加两列

原九列之后追加：

- `资源id`：统计来源 `ads_custom_source_insight.resource_id`，对应
  `kunlunads_dev.ads_custom_source.id`。缺少有效资源 ID 的原有汇总行留空；
  内部 `unknown:...` 分组键不充当资源 ID。
- `素材上传时间`：该资源记录的 `ads_custom_source.created_at`，按北京时间
  格式化为 `YYYY-MM-DD HH:MM:SS`。不存在素材记录或时间为空时留空。

资源 ID 保持文本。保留全部原有行、前九列、消耗降序、产品范围、违规判定、
运营汇总、报告月份及 UTF-8 BOM 编码。新增列后，违规行数仍读取原第九列。

本次将现有独立脚本纳入版本管理，同时移除源码中的数据库密码。
密码按顺序读取 `SHORT_DRAMA_REPORT_MYSQL_PASSWORD`、`MYSQL_PWD`，或者
现有 `/root/drama_material_service/.env` 的 `ADMIN_MAPPING_MYSQL_PASSWORD`。
通过子进程 `MYSQL_PWD` 传递，继续使用只读端口 63350 和既有 SQL Gate。
不提交真实凭据。

## 验证与部署

编译检查本目录 Python 文件。使用 11 月真实素材样本核对资源 ID 与上传时间，
将同一批样本分别交给原版和新版生成器，在隔离输出目录拦截 COS 上传及消息发送，
逐单元格比较原九列，并比较运营 CSV、产品合计及违规行数。额外覆盖未知资源、
素材元数据缺失和空时间，确保这些行继续保留。

先提交并推送 GitHub，再在 CPU 获取确切提交。部署前备份原脚本并记录 SHA-256，
只原子替换 `/root/codex_test/generate_april_short_drama_csvs.py`。定时入口不变，
无需重启任何服务。部署记录及备份存入数据盘
`/mnt/data-disk/short-drama-monthly-columns-20261201/`。

回滚：从该目录的 `backup/generate_april_short_drama_csvs.py` 原子恢复生产脚本，
核对备份散列并执行编译检查。保留所有已生成 CSV、COS 文件和发送事实；
不改 crontab，不重新发送历史月报。
