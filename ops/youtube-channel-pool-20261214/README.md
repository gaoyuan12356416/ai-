# YouTube 频道素材池

在频道列表点击「素材池」，保存北京时间后添加素材，确认顺序并启用。计划初始关闭。启用后会自动生成未来 24 小时内的封面任务，按素材入池人归属和通知。生成任务前检查入池人的当前发布权限。审核、重做、手动换图、改约和取消沿用原 YouTube 任务页。暂停会释放尚未提交的准备占位，已创建任务不会被撤回。已过时点不自动补发。已公开但首评未成功仍按已公开处理。

频道按租户和真实频道 ID 隔离。接口以 /api/youtube-auto-publish/channels/{local_id}/pool 为前缀。GET 支持 state 和 page。POST settings、enable、pause、items/preview、items、move、remove 都要提交 channel_id 和 expected_version。确认入池使用预检返回的 preview_id，15 分钟有效，已提交的操作可用原 ID 查询式重试。已发布复用还需要显式列出 confirm_reuse_ids。频道列表附带 pool 摘要。任务创建和绑定在同一数据库事务，进程意外退出时复用原预约、操作标识和模板。保留现有视频上传与审核服务。

## 验证

在仓库根目录运行以下检查，测试仅使用隔离数据。

```sh
python -m unittest discover -s tests -p 'test*youtube*.py'
node --check static/youtube-channels.js
node --check static/youtube-channel-pool.js
python tests/youtube_pool_browser_fixture.py
# 在另一个终端使用新会话操作本机模拟数据
playwright-cli open http://127.0.0.1:18743/youtube-channels.html --browser chrome
playwright-cli run-code --filename tests/youtube_pool_browser.js
```

## 部署与回滚

在 CPU 数据盘独立目录的 source 下检出已推送提交。使用 python3 ops/youtube-channel-pool-20261214/deploy.py check 核对线上版本。使用相同脚本的 apply 安装，将备份和调度快照放在 source 的同级 backup。按既有服务保护流程重启主 API 和 YouTube 自动发布 worker，核对 X 和 YouTube 调度快照、原来停用的任务、线上静态资源和 API。保留旧版 X 自动发布计时器的下线状态。

需要回滚时使用该次检出的同一脚本执行 rollback。脚本只回退本次代码，保留素材池、任务和所有平台回执，不覆盖后续发布版本。若已启用计划，先在频道页暂停计划；已生成的任务仍可在原任务页管理。
