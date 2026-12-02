# 短剧素材月报

维护 CPU `43.166.187.96` 上现有月报脚本。生产入口为
`/root/codex_test/run_short_drama_monthly_report.sh`，每月 2 日北京时间
10:30 生成上一个自然月的素材和运营统计，沿用已有收件人、COS 路径和口径。

## 素材 CSV 字段（2026-12-02 修正）

原九列之后追加：

- `资源id`：素材对应的剧目 ID，即 `kunlunads_dev.ads_custom_source.data_source_id`。
  例如素材 `7999229` 对应剧目 `XPjULsuqVL`。完整保留字母、数字及前导零，
  不使用素材自身的 `ads_custom_source.id`，也不使用分集资源行的 32 位主键。
  无素材记录、剧目 ID 为空或为 `0` 时留空；内部 `unknown:...` 分组键不充当剧目 ID。
- `素材上传时间`：该资源记录的 `ads_custom_source.created_at`，按北京时间
  格式化为 `YYYY-MM-DD HH:MM:SS`。不存在素材记录或时间为空时留空。

资源 ID 保持文本。素材聚合、元数据查找和违规判定仍使用原素材 ID。
保留全部原有行、前九列、消耗降序、产品范围、违规判定、
运营汇总、报告月份及 UTF-8 BOM 编码。新增列后，违规行数仍读取原第九列。

2026-12-01 将现有独立脚本纳入版本管理，同时移除源码中的数据库密码。
密码按顺序读取 `SHORT_DRAMA_REPORT_MYSQL_PASSWORD`、`MYSQL_PWD`，或者
现有 `/root/drama_material_service/.env` 的 `ADMIN_MAPPING_MYSQL_PASSWORD`。
通过子进程 `MYSQL_PWD` 传递，继续使用只读端口 63350 和既有 SQL Gate。
不提交真实凭据。

## 验证与部署

编译检查本目录 Python 文件。使用 11 月真实素材样本核对剧目 ID 与上传时间，
将同一批样本分别交给原版和新版生成器，在隔离输出目录拦截 COS 上传及消息发送，
逐单元格比较除资源 ID 外的十列，并比较运营 CSV、产品合计及违规行数。
额外覆盖字母数字剧目 ID、数字开头的剧目 ID、前导零、未知素材、
素材元数据缺失和空剧目 ID，确保这些行继续保留且不回填素材 ID。

先提交并推送 GitHub，再在 CPU 获取确切提交。部署前备份原脚本并记录 SHA-256，
只原子替换 `/root/codex_test/generate_april_short_drama_csvs.py`。定时入口不变，
无需重启任何服务。部署记录及备份存入数据盘
`/mnt/data-disk/short-drama-monthly-drama-resource-20261202/`。

回滚：从该目录的 `backup/generate_april_short_drama_csvs.py` 原子恢复生产脚本，
核对备份散列并执行编译检查。保留所有已生成 CSV、COS 文件和发送事实；
不改 crontab，不重新发送历史月报。校正已生成报表时，先备份原文件，
只按其中素材 ID 替换 `资源id` 一列，并逐行验证其他列及行序完全一致；
不重新采集历史消耗或重算运营统计。
