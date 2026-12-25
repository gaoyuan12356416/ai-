# TikTok 频道授权迁移（2026-12-08）

新账号通过 AI 后台授权并核验后自动加入频道管理。旧频道按 TikTok 官方用户名实时核对并复用编号。仅通过 AI 后台接入的账号分配独立数字编号，使用该应用的既有加密授权。

自 2026-12-25 起，手动删除的频道在刷新、授权补录或重新授权后均留在列表外。删除操作在同一事务中移出本租户的频道并将其设为暂停。授权同步跳过列表外且已暂停的频道，列表内仅暂停的频道仍然可见。通过“添加频道”恢复时保留原设置和暂停状态，如需参与新版发布，另行开启参与。

SocialKit 小时同步成功后，附加步骤导出已有频道的公开昵称、用户名与编号到数据盘。频道服务只读这些信息来定位候选，只有旧授权实时返回相同用户名时才绑定旧编号。回退可在部署目录执行 `bash stage/ops/tt-accounts/switch_directory.sh rollback "$PWD"`。保留当前数据库；如独立频道已经进入发布排程，应保留新执行器并向前修复。

入口：`https://ai.yingliangads.com/tt-accounts.html`，新应用“盈量ai后台”。频道管理增加同一入口和“待后台授权”标记。完成 OAuth 后服务通知频道系统，用旧凭据的实时 creator-info 与新应用的官方用户名匹配；昵称及历史回执只用于缩小查找范围。既有频道 ID、目录、暂停状态和发布策略保持不变。

新 access/refresh token 只存入 `/mnt/data-disk/tt-accounts/state/accounts.sqlite3` 的加密字段，账号授权页继续按租户及当前用户隔离。频道管理只能读取授权来源及关联状态。发布服务通过专用内部凭据调用 loopback bridge；不向 GPU、SocialKit 快照或浏览器传递新 token。

`ttp_authorization_route` 固定每项任务的凭据来源。部署前已有任务仍用原通道，新任务在选材时采用该频道的已绑定新应用；旧授权未迁移频道继续原流程。新应用撤权或跨租户转移后不会回退到旧 token。业务账号禁发、暂停、素材去重及原发布回执保护继续生效。新通道只支持公开发布，不擅自修改已有非公开策略。

视频仍由原 GPU 准备，Business Accounts API 使用原不可变 COS 视频地址。`channel_publish_receipts` 在外部提交之前持久化，超时、崩溃或缺失回执均保留未知结果，禁止重发同一任务；获得 share_id 后仅核对该回执。商推标记及评论等设置使用任务中已确认的策略，不覆盖已有频道配置。

部署：CPU `43.166.187.96`，源码从 GitHub exact SHA 解压至 `/mnt/data-disk/tt-authorization-migration/releases/<SHA>/source`，旁边建立 `promotion`、`accounts` 运行时。保留当前组合版本，`pub_native.py` 仅增加适配器调用。执行：

```sh
python3 source/ops/tt-accounts/migrate_channels.py stage <SHA>
python3 source/ops/tt-accounts/migrate_channels.py activate <SHA>
```

切换前备份两个 SQLite 库、静态文件与 systemd drop-in；只短暂停止新 TT 发布计时器并等待其当前任务结束，不终止在途任务。仅重启 `tt-accounts.service`、`tt-promotion.service`，恢复原 TT 依赖调度；主 API、旧 TT 发布服务不重启。manifest 保存版本、文件校验及回滚位置。部署需要验证新应用对正式素材 URL 前缀的所有权，不会发布视频。

回滚命令（在该 release 目录中执行）：

```sh
python3 source/ops/tt-accounts/migrate_channels.py rollback <SHA>
# 如新通道已经产生提交回执，保留其核对能力，只回退 UI：
python3 source/ops/tt-accounts/migrate_channels.py rollback-ui <SHA>
```

回滚不还原数据库、不清除 token 或回执。新通道已有外部提交后禁止恢复完全不认识该回执的旧执行器，应先回退 UI，再修复对应适配器。现场验收只调用授权状态、creator settings 和已存在回执查询，不创建额外帖子。

验证记录：本地授权、频道和发布相关 53 项测试通过。服务器组合版本对旧预览冲突及文案回退规则已有后续变更；本分支旧发布套件中 4 项用例在未改动的线上代码上也出现相同失败，另有异步预览测试清理临时库的竞争。部署保留这些线上模块，使用本次授权迁移、频道设置、回执身份和暂停/删除后发布保护的针对性用例验证实际组合运行时，不把旧测试的预期覆盖回生产。

本次上线运行时为 `ed8f8cd21b321abdca94b61e31a42d10247ba994`，服务器针对性 36 项用例通过。通用 TT 调度检查未覆盖独立的 `tt-promotion-run.timer`，因此部署工具需单独记住并恢复该 timer。上线后已恢复该计时器，并修正应用版本环境变量的覆盖顺序。修正版工具位于 `/mnt/data-disk/tt-authorization-migration/ops/current/migrate_channels.py`；回滚该运行时使用：

```sh
python3 /mnt/data-disk/tt-authorization-migration/ops/current/migrate_channels.py rollback ed8f8cd21b321abdca94b61e31a42d10247ba994 --release /mnt/data-disk/tt-authorization-migration/releases/ed8f8cd21b321abdca94b61e31a42d10247ba994
```
