# 剪辑师与运营组统计

入口在「素材效果报表」下。沿用后台飞书登录。管理页中的 `editor_insights` 权限允许查询所有剪辑师和运营组以及导出 Excel，只有管理员能维护生效日期。HTTP 进程不读取昆仑和飞书凭据。

## 计算与覆盖

- `ads_custom_source` 的短剧素材按主键和创建时间计入制作，保留未投放及历史素材。对应剧目的资源 ID 优先按产品和 Content ID 匹配，跨产品回退只接受唯一的资源 ID。标签搜索使用素材标签和素材文本标签。
- 统一投放口径读 `ads_custom_source_insight`，覆盖 0、1、3、6、9 五个平台。按素材累计全部投放产品的美元消耗。跑量严格大于 1000，爆款严格大于 10000。制作期之前缺少投放历史且无法判断时显示待核实。另有可选的当期超千列，按所选投放范围计算。这是根据原页样本推定的「优质素材」对照值。
- 旧版新增和再营销分别读 `ads_custom_source_type_insight` 的数据类型 1 和 2。单独回填，两种均已完成的日期才对外开放。页面提示实际覆盖范围。旧口径不会参与累计消耗。
- FB 违规取 `ads_facebook_violations` 的素材事件，以事件主键去重，按记录创建日统计。优先用直接关联的素材，其次用自动创建记录的原素材和来源素材。排除无法关联到短剧素材的事件和广告组、账户、系列、主页问题。投放类型、广告类型和优化师的事件筛选通过同日同投放产品和素材的投放记录核对。未含 Facebook 时标记不适用。
- 明细只展开六种原始分类，其他分类计入总行。无素材 ID 的投放保留可归属金额，不产生虚构的素材数。D0 ROAS 用总收入除以总花费。跨组查询的全表消耗素材数重新去重。
- 初版对应关系以 1970-01-01 表示历史起始，此后按飞书变更日或管理员修正日切换。修正追加到本地 SQLite，保留旧版本供核对。同步读取失败时沿用最近版本。生产和投放分别按创建日与投放日取归属。

## 运行

在 CPU 服务器的 `/mnt/data-disk/editor-insights` 目录维护。版本目录从 GitHub 已推送的确定提交解包。首次安装需要隔离目录 `packages` 下的 DuckDB 1.4.3、XlsxWriter 3.2.9，系统 Python 3.9 和 requests。只读 SQL 复用现有排队程序，飞书复用服务端配置。私有目录 `staging/wiki` 仅放映射表节点标识。无需提供凭据给浏览器。

首次按顺序执行 `deploy.py prepare`、`source.py`、`catalog.py`、`snapshot.py`、`deploy.py check` 和 `deploy.py install`。初始采集可按已完成的主键窗口续跑。安装以当前站点文件为基线，分别备份菜单、权限注册、静态页面、反代与服务，仅切换主 API 和独立报表进程。主 API 按服务器现行上传排空和发布审计流程切换。

- 每小时第 5 分钟重新读取新增素材及近期投放。短剧素材分类另按 `ads_custom_source.updated_at` 增量同步，使用 `pu(product, updated_at)` 索引，遍历来源中的所有产品及空值。首次覆盖最初导入以来的修改，以后从上次成功版本的截止秒往前重读一小时，按修改时间和 ID 分页。以素材 ID 覆盖变化的分类，包括清空分类，重建各月预汇总和 FB 事件的分类。原有分批轮询保留，用于核对其他字段和未更新修改时间的写入。
- 投放明细覆盖最近三日、新增记录涉及的历史日期和轮换旧日期。遇到 MySQL 3024 超时，单独重试该日期一次。每日汇总的消耗及收入与投放明细对账通过后，才把数据版本和分类截止时间原子写入 `data/current.json`。失败时保留上次成功版，下一轮补抓。查询、导出按数据和分组双版本读取。保留至少五版，过期须重新查询。
- `data/current.json` 的 `categorySync` 记录增量窗口（Unix 秒，含 start、不含 until）、读到的不同 ID 数 scanned、修正数 patched 和需要补齐的迟到记录数 late。patched 是增量对本地素材目录的修正数，常规头尾读取已同步的分类不重复计入。运行 `python3 -B ops/editor-insights/test_categories.py` 可独立核验同秒翻页、重叠、清空、重跑和历史分类。升级旧版使用新发布目录下 `deploy_categories.py apply`，核验用 `verify`，回退用 `rollback`。仅切换小时任务，原定时器、网页、授权和分组记录均保留。
- 仅报表异常时运行 `systemctl status editor-insights.service` 和 `journalctl -u editor-insights-refresh.service -n 40`。核对 `data/current.json`、`data/status.json`、`data/teams.json` 和 `data/split/range.json`。修复数据源后可用 `systemctl start --no-block editor-insights-refresh.service` 提前刷新。旧口径回填由 `editor-insights-archive.service` 单独执行。
- 从版本目录运行 `python3 -B ops/editor-insights/test_report.py` 验证临时样例，运行 `benchmark.py` 验证实际查询和导出，均须将服务器 packages 加入 PYTHONPATH。日志保留耗时和行数，不记录会话或筛选文本。
- 发布后执行同一目录 `python3 -B ops/editor-insights/deploy.py verify`。回退用同一版本的 `deploy.py rollback`。回退前核对文件指纹，后续有并行修改时只反向合并本次调整。保留数据目录、分组历史、用户授权及业务记录。
