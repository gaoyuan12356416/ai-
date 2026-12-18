# MoboReels 推荐剧自动发布

服务器每 5 分钟检查北京时间当天的短剧榜，首次有效榜单提交所有可用资源 ID。日内按模板分别扣除当天已提交和仍在核对的 ID，再整批提交剩余项。次日重新计算，即使榜单和昨天相同也按新榜处理。只读当天榜单，停机期间不补历史日期。

数据来自线上推荐页同一接口，短剧类型为 2，不筛语言和等级。按原顺序对 resource_id 去重，不能用 story_id 或素材 ID 代替。跨页快照变化或映射查询报错时继续核对原回执，下一轮重读。未匹配和剧库未同步的资源等后续检查，非法格式单独记录。原生入口每批上限 200 个。

- Facebook 模板 9「moboreels高热池子」走原生 run-now 的候选池计划。
- X 标签画像模板 9000000000005「mobo手动铺量专用」走原生 Submissions.accept。
- 两边均提交 kind=drama、id_type=resource_id，沿用当前模板版本、用户权限、语言、画像、冷却、选材和发布限制。保留普通定时开关。另一个 AI 剪辑任务提交的素材池不占用本规则的剧目资源 ID。
- 同模板同日手动提交的资源 ID 也计入覆盖。每个模板有自己的提交记录。操作标识包含北京日期、渠道、模板和本批 ID 集合摘要。发起前持久记录，重启或丢失响应后按原标识读取回执。无法确认的写入保持 unknown，仅限制相关 ID。确认未创建计划的开关、版本冲突或 X 本地事务回滚可在下次检查处理。原生已接收、拒绝或执行失败的批次不自动重发。提交成功不保证每个 ID 都能选中素材或最终发帖。

## 检查

在 CPU 服务器的 /opt/mobo-recommend-hit/current 中执行以下命令。preview 读取真实推荐和已有回执，只预演本次增量。status 仅查回执和原生任务状态。定时服务通过 run 执行，无需手动补跑。

```sh
python3 -B watch.py preview
python3 -B watch.py status
systemctl list-timers mobo-recommend-hit.timer
journalctl -u mobo-recommend-hit.service -n 30 --no-pager
```

监控日志中的 missing 是缺少资源映射的剧目，deferred 是尚未在当前机构可见的资源。原生计划号见 receipt，实际批次号见 run。未确认的操作按 /mnt/data-disk/mobo-recommend-hit/state/{fb,x}.sqlite3 中 batches.op 与原生 slot_key 或 operation 核对，不能删除记录后重发。只需暂停后续检查时执行 systemctl disable --now mobo-recommend-hit.timer，恢复时使用 systemctl enable --now mobo-recommend-hit.timer。

## 发布和回滚

从 GitHub 核对准确提交并在数据盘 mobo-recommend-hit/upstream.git 拉取，将目录 tools/mobo_recommend_hit 单独解包到 releases/提交号。执行 python3 -B -m unittest test_watch，分别执行 python3 -B verify_native.py fb 和 python3 -B verify_native.py x 验证隔离队列，完成只读预演及单元校验后首次运行 bash install.sh。备份目录在 /mnt/data-disk/mobo-recommend-hit/backups/提交号。执行该目录中的 bash rollback.sh 可撤回首次安装，保留在途任务、原生回执及本服务记录。不重启发布服务。
