# AI 后台公开短链与归因

自 2026-12-17 起，发布账本的 long_url、原始跳转文件及其校验值保留作内部证据。对外检查要读取公网响应。业务参数只有 af_c_id 和 af_dp。TT 与 YouTube 搜索、推荐和剧码出口还使用匿名的 -tl2- 或 -yl2- 实验标记。C 版 OneLink 只附加站点、协议路由、深链等技术字段。真实文案、账号、发布人、素材、模板和入口追踪参数不能从原长链回填到公开 URL。供应商 /m/ 保留独立分成路由。

## 维护

生产目录为 /mnt/data-disk/ai-public-links。current 由 GitHub 提交的 ops/public_links 目录导出。ai-public-links.service 在 127.0.0.1:18968 校验并改写两个公开搜码响应，新短链首次访问可以同步生成。静态文件由 Nginx 直接返回。服务每分钟补齐新增的不可变文件。变更原始跳转格式时需要同步验证 canonical 和域名路径。不得在缺失时回退原始 HTML。

state/ids.sqlite3 存放不可复用的公开 ID、来源证据及路径绑定。初始重号全组换号，后续已分配 ID 保持不变，新碰撞才分配 32 位随机十六进制 ID。公用入口不建立虚假任务。下游先按真实来源完成结算替换，再映射回旧归因键，保留 Facebook 的来源核对、TikTok 的历史组合键、X 的账号校验和 YouTube 的唯一 32 字符存储别名。新发布版本应保留各运行副本的适配，特别是独立日报、数仓、FB 效果采集和两个落地实验。

登录后台后可用 GET /api/social-analytics/short-link?af_c_id=公开ID 反查已进报表的任务。沿用社媒报表模块与导航权限、租户、个人数据范围。返回 404 表示没有唯一可见记录，不能推断链接没有发布。目录每次切换后要重建行指针索引，短时间内可能返回 503。私有数据库、导出及真实 ID 不纳入 Git。

## 验证

在 CPU 数据盘的最新已验证工具目录下运行。check_receipts 只供人工检查指定 UTC 日的只读数据，三个来源单列，不相加。没有新回执时显示 pending。verify 校验原件、公开镜像、SHA 和唯一性。并发新增会用与线上请求相同的方式补齐。

~~~sh
cd /mnt/data-disk/ai-public-links/tools
python3 -B test_links.py
python3 -B migrate.py verify
python3 -B check_receipts.py 2026-12-17
systemctl is-active ai-public-links nginx yt-landing tt-resource-discovery
~~~

## 2026-12-17 发布和回滚

代码分支为 codex/public-short-links-20261217。首批账本和静态候选由 2fcb9f96 生成。4d1ec673 含统计适配和服务，8c949fea 含两端页面。213edd31 含 Nginx 变更，b9620433 含有权限的反查。b1739414 增加长 ID 的储存别名及历史账单日期兼容。该版本之后的 X 专项更新及回滚见下文。每次升级先验证 GitHub 版本、数据盘挂载与可用空间。历史快照、原始文件和 id 数据库永久保留，禁止用旧快照覆盖在线映射。不要在生产重新执行初始化 seed。使用 SQLite 在线备份 API 保护映射，校验备份后再切换。

下列命令只在需要时按影响范围选用。静态入口和两端页面的完全回退会重新暴露旧归因字段，优先保留已验证的脱敏版本。生产落地页早于后续独立发布时，先比较当前目录和清单，避免覆盖新版本。恢复旧页面要与对应公开解析器同步。回滚页面不回滚归因读取兼容，已送出的公开 ID 仍可能带回延迟账单。

~~~sh
B=/mnt/data-disk/ai-public-links
cd "$B/releases/b1739414733f1e203e7e84df4a6e427d230150d3"
# 单独回退本次的日报日期修复
python3 -B integrate.py rollback "$B/reports-v2" day
# 旧域名与短网址，按需选择 gy 或 legacy
python3 -B edge.py rollback "$B/edge-v1" gy legacy
# TT 页面和公开解析器
python3 -B web.py rollback "$B/web-v1" tt
flock -w 60 /mnt/data-disk/tt-resource-discovery/build.lock python3 -B web.py flip "$B/web-v1" "$(cat "$B/web-v1/previous")"
python3 -B edge.py rollback "$B/edge-v1" tt
# YouTube 页面和公开解析器
python3 -B web.py rollback "$B/web-v1" yt
python3 -B edge.py rollback "$B/edge-v1" yt
systemctl restart yt-landing
# 仅在没有任何 Mobo 路由时可用此早期版本
[ "$(python3 -B -c 'from links import connect; print(connect().execute("SELECT COUNT(*) FROM meta WHERE key GLOB ?",("mobo:*",)).fetchone()[0])')" = 0 ] || exit 1
ln -s "$B/releases/b9620433a1338ae47d19ca7e7ce1b049cb24d51b" "$B/.prior-link-release"
mv -T "$B/.prior-link-release" "$B/current"
systemctl restart ai-public-links
nginx -t
curl -fsS http://127.0.0.1:18968/health
~~~

reports-v1 下按 wh、day、main、fb、tt、yt 保存源文件、候选和校验清单。完整历史基线可用 integrate.py rollback 加目录和对应标签恢复。涉及兼容读取时须保留当前 ID 映射的读取能力。edge-v1 保存独立 Nginx 原件。web-v1 保存前端原件及之前的快照标识。audit 存放不可公开的迁移清单、初始备份和历史剧集异常记录。没有改动发帖队列或平台回执。

## 2026-12-17 X 的 Mobo 纠错

线上短链进程升级到 0d4ea0f3。新生成与日报的补丁为 678fb010，独立验证用例为 1652c059。原始发布回执、私有长链和旧 ID 均不改动。公开镜像根据已核实的 X 任务指向现有 Mobo 服务，每条任务对应独立的推广回执。meta 中的 mobo:2116: 记录是对这些历史任务生效的路由。重新生成文件和全量校验均读取此映射。不要在仍有 Mobo 路由时切回不支持路由的短链进程。

当时核对了 17,146 条帖文中出现普通短网址的记录。27 条手动发布使用个人文案的 {url}，20 条来自 MoboShort，7 条来自 Moboreels。普通链接生成曾经忽略选材阶段识别出的产品。核对产品必须读素材库和应用标识。剧集 ID 的位数、素材标签、文案或已存在的其他推广都不足以证明归属。

历史清单和脚本的 prepare 输入来源为本次只读盘点和按素材 ID 查到的 id、product、story、removed。原始数据与备份仅存于 CPU 私有目录。issue 只对本次范围使用原任务创建推广，已有回执按任务读取。若发现未知结果，先从原始推广服务和账本核对，不清除请求标记。脚本没有发帖操作。apply 更新公开文件及其摘要。回放日报按原日期、账号、任务、素材、发布回执和精确短网址核对，不增加当天发布量。

新发布由后台素材查询与 X 执行选择器给出相同产品标识。手动、Excel、个人素材池在预览时将普通链接转为 {{m_url}}，旧模板在入队时解析。未放链接的模板保持原样。Mobo 的实际短链直接写入新发布日志，执行时不分配备用 DramaWave 短网址。原归因快照按旧协议保留在内部。X 标签自动发布原先已使用 Mobo 宏，本次未切换该服务。

以下命令可分别验证路由、实际文件和离线预览。运行离线用例时使用已备份的隔离副本。

~~~sh
B=/mnt/data-disk/ai-public-links
D="$B/tools"
R="$B/audit/x-mobo-20261217/routing-678fb010"
cd "$D"
python3 -B x_mobo.py verify
python3 -B migrate.py verify
(cd "$R/test-x" && python3 -B "$D/exercise_x.py")
~~~

需要回滚时，只选受影响的部分。x_routing 按目录与文件 SHA 核对并恢复，不覆盖后续修改。切换前核实在用服务的 pipeline_service_drain.py 停止保护仍有效。X 调度以当次快照为准，不使用历史快照覆盖当前设置。保留原队列、所有推广回执、映射和账单。

~~~sh
# X 发布服务，按当前状态保护调度
H=/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py
python3 -B "$H" run --lane x --audit-dir "$R/rollback-$(date +%s)" -- \
  bash -ec 'python3 -B "$1/x_routing.py" rollback "$2" x && systemctl restart x-post-automation' _ "$D" "$R"
# 后台素材查询
python3 -B "$D/x_routing.py" rollback "$R" main && bash /root/drama_material_service/scripts/safe_restart_drama_api.sh
# 日报读取逻辑，保留正确的历史路由时也应保留此兼容处理
python3 -B "$D/x_routing.py" rollback "$R" md
# 只有供应商路由确认异常且必须恢复原跳转时使用。这会让 27 条重新跳到错误产品。
python3 -B "$D/x_mobo.py" rollback
# 恢复正确的 Mobo 路由，复用所有已取得的推广回执
python3 -B "$D/x_mobo.py" apply && python3 -B "$D/x_mobo.py" verify
~~~
