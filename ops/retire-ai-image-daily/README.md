# AI 图片素材日报下线

2026-12-22 停用三产品日报和原 DramaWave 日报入口。保留工作台其他统计、报表权限、素材和入库账本。旧 HTML、脚本、日期接口返回 410。两个静态目录的 navigation.json 各自按条目修改。长缓存页面只更新相关脚本的版本，X 发布记录页面使用新的静态副本，不改原发布文件。

本目录仅对应本次 CPU 部署。先将已核验的本地运行目录归档和两代 COS 报表备份保存在数据盘私有目录，再从 GitHub 获取精确提交。备份记录包含原始对象、元数据、校验和和清单。不要将私有归档或真实环境配置提交到 Git。

1. 在私有部署目录的 src 下执行 `python3 -B ops/retire-ai-image-daily/cutover.py check` 和 `python3 -B ops/retire-ai-image-daily/storage.py check`。
2. 执行 `python3 -B ops/retire-ai-image-daily/cutover.py apply`。只停 ai-image-daily 定时器，撤下其单元，切换只读工作台脚本，测试并平滑重载 Nginx。核对 410、导航、工作台、主 API 和相邻报表。
3. 执行 `python3 -B ops/retire-ai-image-daily/storage.py cleanup`。核对本地归档与实时清单、COS 版本及逐批回执。若外部结果未知，先按原清单只读核对，保留现有回执。
4. 确需恢复时，在同目录执行 `python3 -B ops/retire-ai-image-daily/cutover.py rollback`。只补回缺失的日报文件，保留已发生的业务事实。遇到后续发布修改过的共享文件须按保存的差异合并。原定时器有 Persistent 设置，恢复后可能补触发。恢复旧版本不保证原报表生成故障已经解决。
