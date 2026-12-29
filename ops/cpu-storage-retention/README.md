# CPU 数据盘每日清理

只在指定 UUID 的 /mnt/data-disk 上运行。使用服务器本地时间，每天 02:30 启动。保留最近 14 × 24 小时，过期判定采用严格小于。机器停机错过时不在白天补跑。

* 只识别带 backup、before 或 prior 标记且实际占用至少 350 MiB 的 SQLite 旧副本。检查表、列和同一业务库的初始样本，先保留更新且通过 quick_check 的副本。文件身份改变时旧校验失效。未能识别、旁有日志、存在链接或有进程使用的文件不删。新备份在实际运行时按需校验，预览只采用已校验副本。
* Mobo 只清理同步账本确认完成、处理和核验数量相符的历史快照，保留最新完整成功批次和压缩归档。账本有未合并写入时本轮暂跳过。
* DramaWave 的 Meta 和 TikTok 设备报表分别保留完整成功批次和归档。当前、未结束、有复用引用、待通知、采集中或未初始化刷新台账的相关数据均受保护。仅匹配缓存格式。保留通知、清单、刷新台账、分区版本和报表状态。已结束的失败或部分成功批次先另存完整归档。
* 归档读回目录并验证 gzip 校验后再原子替换。各项目独立处理，异常记录在日志。不会停止采集、发消息、改队列或对业务库执行写入。重复启动使用互斥锁。

## 运维

运行 python3 -B -m unittest -v 可在临时目录内测试实际清理。发布时从 GitHub 指定提交提取本目录到 /mnt/data-disk/storage-maintenance/daily/releases 下的独立版本，首次安装前记录原有单元和链接状态。新建仅 root 可读的 state、state/logs、state/recovery。seed.py 可从首次人工清理记录导入仍有效的校验结果，未导入的副本会按需重新核验。

默认 python3 -B retention.py 只读预览。指定 --preview-at 及带时区的 ISO 时间可试算将来的候选。仅服务使用 --apply。state/latest.json 含实际移除字节和磁盘前后可用量，state/logs 保存每次执行明细，日志不记录数据库行值。state 下的 tgz 是保留的回滚副本，recovery 下是已结束异常批次的完整归档。

检查 systemctl list-timers cpu-storage-retention.timer 及 journalctl -u cpu-storage-retention.service。仅暂停后续运行可用 systemctl disable --now cpu-storage-retention.timer。首次安装可回退到原来无此单元的状态，运行 bash /mnt/data-disk/storage-maintenance/daily/current/rollback.sh。该操作保留日志和归档。恢复数据先解压到独立目录核验，再按项目执行，不覆盖线上账本或新回执。
