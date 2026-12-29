# 飞书 TT 端原生剧 ID 对照表

按北京时间每小时的第 04、14、24、34、44、54 分钟同步 0vWjTq 页的 A 至 K 列。只读飞书，跳过整行空白，保留尚未填完的行、重复剧 ID 和原备注。第三方发布状态取自 J 列。

```sql
SELECT sheet_row, internal_resource_id, series_key, internal_title, tiktok_handle,
       tt_series_id, tt_title, language, tt_account, upload_date, status, remark, synced_at
FROM ads_ai.tiktok_native_series_mapping
WHERE is_active = 1 ORDER BY sheet_row;
```

按原行号镜像，行号会随飞书排序改变。清空行或缩表后，未复用的旧行号标为失效。这个表只提供当前映射，不保存每次改动的历史版本。关联剧目使用文本字段 tt_series_id 或区分大小写的 series_key。保留 raw_values 中的 11 个原始显示值，E 列清理首尾空白，I 列转日期。无法解析的日期、超长的短字段保留原值，类型化字段置空，日志记录具体格号。

## 运行和回退

部署时单独执行一次 schema.sql。/etc/tt-native-series-map.json 仅 root 可读，字段为 spreadsheet、app_id、app_secret、db_user、db_password。代码和系统服务不包含凭据。定时任务连接固定的 ads_ai 写端，只更新此表。核对数据使用只读端口 63350。

在 /mnt/data-disk/tt-native-series-map/current 执行 `python3 -B sync_sheet.py` 只读预览，`systemctl start tt-native-series-map.service` 执行一次同步。读到不同版本、表头错位或缺页时不写入。每轮写入同一个事务，失败时查看 `journalctl -u tt-native-series-map.service -n 10`。用 `systemctl list-timers tt-native-series-map.timer --all` 查看下次执行时间。

首次部署的运行回退命令为 `systemctl disable --now tt-native-series-map.timer`。等待本次同步完成。保留表和已落库数据。仅在撤销安装时移走本次新增的服务、定时器、配置和 current 链接并执行 `systemctl daemon-reload`。
