# YouTube 全局素材池按语言统计

全局池 GET 支持可选的 `language` 与 `published_period=all|7d`。省略语言表示全部语言，空值表示未设语种。按调度的语言规则合并素材，并保留已保存参与频道的零库存语言。

`counts` 和 `language_counts` 覆盖整池，`filtered_count` 是当前状态与语言的明细总数，每页 50 条。近 7 天只筛选已发布标签和对应的统计列，使用北京时间今天及前 6 天的后台公开确认时间。全部标签保留全部历史，含已移除和重新入池后已解决的记录。

在数据盘独立目录的 `source` 下检出 GitHub 提交。先运行 `python3 ops/youtube-global-language-20261222/deploy.py check` 核对基线，再运行同一脚本的 `apply`。仅通过现有 systemd 平滑切换主 API，保留 YouTube 发布进程，核对 X 和 YouTube 调度及两份静态资源。

回退时在同一提交的 `source` 目录运行 `python3 ops/youtube-global-language-20261222/deploy.py rollback`，检查上级目录 `backup/manifest.json` 与调度回执。只恢复本次改动的代码和静态资源，保留当前队列、任务、发布回执和设置。
