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

代码分支为 codex/public-short-links-20261217。首批账本和静态候选由 2fcb9f96 生成。4d1ec673 含统计适配和服务，8c949fea 含两端页面。213edd31 含 Nginx 变更，b9620433 含有权限的反查。b1739414 增加长 ID 的储存别名及历史账单日期兼容。独立服务使用 b1739414。每次升级先验证 GitHub 版本、数据盘挂载与可用空间。历史快照、原始文件和 id 数据库永久保留，禁止用旧快照覆盖在线映射。不要在生产重新执行初始化 seed。使用 SQLite 在线备份 API 保护映射，校验备份后再切换。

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
# 单独回退反查和镜像进程到上一个保留脱敏的版本
ln -s "$B/releases/b9620433a1338ae47d19ca7e7ce1b049cb24d51b" "$B/.prior-link-release"
mv -T "$B/.prior-link-release" "$B/current"
systemctl restart ai-public-links
nginx -t
curl -fsS http://127.0.0.1:18968/health
~~~

reports-v1 下按 wh、day、main、fb、tt、yt 保存源文件、候选和校验清单。完整历史基线可用 integrate.py rollback 加目录和对应标签恢复。涉及兼容读取时须保留当前 ID 映射的读取能力。edge-v1 保存独立 Nginx 原件。web-v1 保存前端原件及之前的快照标识。audit 存放不可公开的迁移清单、初始备份和历史剧集异常记录。没有改动发帖队列或平台回执。
