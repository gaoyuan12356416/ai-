# 社媒发布人日报归属

仅在独立日报读取完冻结发布归属和账单后调整个人业绩。原始分组保留在
`shared_report` 中供核对。网页报表、发布记录和已投递的快照保持原样。

当前 release 中 `deploy/social-daily-owners.json` 由服务端保存，权限 0600。
以下为示例，人员均使用同一企业的飞书用户 ID，禁止用姓名补匹配。

```json
{"tenant":"example-tenant","departed_user_ids":["former-user"],"tt_user_id":"verified-user-id"}
```

人员变动时按已核实的名单更新 `departed_user_ids`。账号禁用、通讯录不可见或无发布量
均不能单独证明已离职。离职员工和系统待归属的收入、点击、访问、激活与发布数合并到
独立的待归属栏。付费人数按账单去重，待归属不参与人员排名。

TikTok 2250 站点的待归属账单中，只有来源为 `Featured` 的充值和广告收入归郜远。
既有个人归属保留。搜索和缺失来源的收入仍待归属，发布量及访问等效果维持原始分组。
站点企业与配置不一致或接收人已离职时，对应金额留在待归属。卡片中“其中”金额已计入个人和渠道。

从 GitHub 固定提交叠加至现有独立日报的副本，保留原有采集模块与服务端配置。
运行 `--prepare --date YYYY-MM-DD --state-dir <隔离目录>` 检查完整性，使用
`build_cards` 预览，核对渠道、个人和待归属。原版预采集文件自动失效，已冻结投递仍沿用原回执。
切换 `/opt/youtube-publisher-daily-report/current` 后下次任务加载。回滚时执行部署目录的
`bash rollback.sh`，仅切回旧代码，保留当前账本和历史报表。
