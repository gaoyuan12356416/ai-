# 投放素材批量剪辑

在视频剪辑下选择剪辑任务模板或制作任务。两个入口沿用视频剪辑权限和飞书会话。个人只看本人提交，管理员可管理全部批次。任务列表和详情每 5 秒读取本地进度。

模板选择素材产品、取片剧库、免费集限制、语言、总量或每语言数量、剪辑方式、时长和入库方式。预览支持每行一个剧 ID 或资源 ID 和数量。初始分配先按语种，再在该语种下按剧版本均分，余数按展示顺序分配。可修改或填 0 排除。执行前按锁定的原剧版本复核可用集，不能扩展到未选集。编辑模板或中途停用不改变已提交批次。

批次由 clip-batches.service 管理，状态存放在 /mnt/data-disk/clip-batches/state/batches.sqlite3。原编辑器负责取片、逐集分析和 GPU 渲染。批次使用独立作品归属和入库账本，发起人仍取提交时的登录身份。投放产品用 fine cut，原社媒产品用 dramawave_post。成片完成、人工待审核、正式入库、回执待核对分别计数。仅明确失败允许重试，未知写入按原签名核对。

管理员可看到 daily-mobo 常驻任务，读取原 mobo-ai-cut.timer 和原生产日账本。批次列表显示近七天，历史详情按 daily-YYYYMMDD 读取。北京时间每天 08:25 启动。推荐榜批次按当日账本中的每部剧 2 至 3 条汇总，随榜单更新，未生成目标时显示待确认。旧批次按原目标 50 条及当日已核验的历史入库记录统计。已剪辑、已入库、退回的候选版本与缺少片源的版本分别统计。手动批次按剧目任务汇总阶段，单项进度见详情。调整模板及重试只适用于新建的投放批次。

## 人工审核飞书提醒

`clip-review-notice.service` 独立轮询已提交的成片，每 15 秒检查一次。只私信批次原始提交用户，使用批次中冻结的人工审核设置。一个批次收齐后合并通知。若其他目标仍在制作，最早的待审成片等待 5 分钟后先提醒一次，后续只通知新增成片。已审批、自动入库、未成片和每日推荐任务不参与。

脚本单独安装到 `/opt/clip-review-notice/current/review_notice.py`，复用线上剪辑服务的身份格式和主程序飞书发送函数。启动前可用 `review_notice.Ledger` 为已发送的成片登记原消息 ID。原剪辑表只读，唯一写入的是同库 `review_notice` 表。按 output_id 去重，发送前持久化 operation 和未知状态。明确可重试的拒绝会退避重试，收不到确切回执时只核查原消息及日志，不自动重发。可按 state、error 和 operation 查询，已审核而未通知的记录标记为 withdrawn。回滚仅停用该服务并保留表。

## 安装及恢复

在已核对 GitHub 版本的独立工作树执行。首次安装脚本校验编辑器基线、导航和存储，备份受影响静态文件、在线编辑器 SQLite 和新服务已有账本。安装新服务，检查本地健康后平滑加载 Nginx。旧编辑器、每日制作、发布及主 API 均不切换。

```bash
python3 ops/clip-batches/deploy.py stage "$SHA"
python3 ops/clip-batches/deploy.py install "$SHA"
curl -fsS http://127.0.0.1:18973/local-health
```

回滚前检查新服务正在处理的剪辑和入库。停服务会等待当前步骤完成，GPU 原服务继续处理已提交的任务，协调和核对将在恢复服务后接续。保留业务库和文件，不要恢复旧账本或重建同一批次。

```bash
python3 "$BACKUP/deploy.py" rollback "$BACKUP"
```

局部测试使用 PYTHONPATH=features 运行 unittest 的 tests.test_clip_batches、tests.test_clip_engine、tests.test_clip_sources、tests.test_clip_daily 和 tests.test_ai_video_editing_youtube_material。
