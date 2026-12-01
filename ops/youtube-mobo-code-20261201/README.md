# YouTube Mobo 口令宏

新增 `{{m_code}}`：标题、描述、首评、默认描述和频道模板均支持。提交时沿用当前登录用户和所选剧目的 Mobo 推广回执，将 `koc_code` 冻结到发布任务；与 `{{m_url}}` 共用一次解析，仅口令也按 Mobo 处理。预览不创建推广，历史任务和回执不变。

基于线上 `service.py`、`templates.py` 和静态页面制作，保留线上封面错误显示、素材定期刷新和当前资源版本。其他平台的宏契约不变。

验证：`python -m unittest discover -s tests -p test_moboreels_youtube.py -v`、`python -m unittest discover -s tests -p test_youtube_regular_workflow.py -v`、`node tests/test_moboreels_youtube_ui.js`，两个改动 JS 的 `node --check` 和 `git diff --check`。

部署：先 push 本分支，在 CPU 43.166.187.96 的 `/mnt/data-disk/youtube-mobo-code-20261201/source` 从 GitHub 获取精确提交。执行 `python3 ops/youtube-mobo-code-20261201/deploy.py apply --folder /mnt/data-disk/youtube-mobo-code-20261201/backup`。脚本备份并校验 10 个目标，仅更新主 API 两个 Python 文件及主目录、Nginx 目录的四个静态文件，通过现有平滑切换重启主 API，并核对 X/YouTube 调度依赖。发布 worker 使用已冻结文案，无需重启；不改数据库、不发布测试视频。

代码回滚：`python3 /mnt/data-disk/youtube-mobo-code-20261201/source/ops/youtube-mobo-code-20261201/deploy.py rollback --folder /mnt/data-disk/youtube-mobo-code-20261201/backup`。保留当前任务、口令、短链、凭据、数据库和所有平台回执。检测到后续代码变更时先合并，不覆盖其他发布。
