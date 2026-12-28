# 2026 年 12 月 CPU 后台 Codex 复盘

服务器以北京时间 12 月 31 日 12:40 为唯一触发点。在 systemd 中只启用同名 timer。若错过时点，Persistent 会在定时器恢复时补触发。脚本在 CPU 上读取本机计量、匿名会话计数和剪辑回执，按套餐和重置时间拆开额度，不调用模型，也不修改业务配置、队列和计量账本。

- 前期采用封存的 12 月 25 日 12:33 至 28 日 12:33 快照。后期固定取 28 日 12:34 至 31 日 12:34。区间含起点、不含终点。
- GitHub 版本须同目录树带上 scripts/codex_project_usage.py 和 features/codex_meter.py。CPU 专用根目录为 /mnt/data-disk/cpu-codex-review-20261231，current 指向版本根目录。data 目录保存 before.json、before.sha256 和私聊应用与收件人绑定摘要 destination.sha256。凭据从服务器现有飞书插件读取，不进代码库。
- python3 -B review.py probe 只核验私聊绑定。replay 重新统计前期，rehearse 生成截至当前的样报，两者只写 logs 下的各自目录，不经过发送流程。
- 定时器到点运行 run。state 目录持久化窗口数据、分析、中文卡片和发送回执。相同 UUID 和本地互斥防重复。sent 不再发送。明确拒绝或尚未发起时由 systemd 有限重试。sending 或 unknown 要先只读核对飞书原回执，禁止删状态重发。
- 取消未来触发用 systemctl disable --now cpu-codex-review-20261231.timer。保留已生成的报告和回执。若已在途，让当前执行完成，先核对回执。
