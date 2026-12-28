# SocialKite 的 Mobo 接口

CPU 自有业务服务，使用已登记的出口和机构账户。仅由已获授权的 SocialKite 后端使用。网关通过现有 ProviderClient 新建上游请求，调用方不能指定主机、签名、机构、项目或请求头。独立进程监听 127.0.0.1:8875，不使用内部调度令牌。分集接口只返回供应方提供的地址，不下载或托管素材。

入口为 HTTPS POST /api/mobo/v1/ 加接口名，Authorization 为 Bearer 加专用密钥，Content-Type 为 application/json。Nginx 每 IP 每秒 3 次、突发 8、全网关并发 8，超限返回 HTTP 429。签名端相邻调用间隔至少 0.4 秒。日志只记动作、状态、耗时、请求 ID 和复用标志。

- getlist、getepislist 只返回剧目与分集字段。
- recommend 读取 Mobo 推荐剧单。请求示例为 `{"project_type":2,"query_date":"2026-12-28","page_index":1,"page_size":10}`。省略 query_date 时取北京时间当天，传入时用 YYYY-MM-DD。按页返回 data.total 和 data.list，保留上游排序和可为空的推荐字段。用 story_id 调 getlist 确认上架状态，配合 lang_id 调 getepislist。
- addplatformaccount 按平台和主页去重。getcodeinfo 按原始达人 ID 和剧目去重，每个发布链接应有固定独立的达人 ID。同一 ID 在网关内按机构和 SocialKite 命名空间映射，订单恢复客户原标识。成功复用、进行中 202、未知 409。注册明确拒绝为 422，需先核对原因。
- getorder 按口令和上游 real_star_user_id 双重匹配。getadlist 只认唯一成功口令。上游数据先过滤后分页，最多缓存 60 秒已过滤的报表。查询不完整时报 502。无本方口令时直接返回空集。启动时只读提取已有机构报备、口令的摘要供冲突检查，服务进程不读内部业务库。启动后其他系统新增报备仍需双方按主页协调。
- 根目录下用 PYTHONPATH=. python3 -B ops/mobo_socialkite/test_gateway.py 离线验收。使用 git archive 仅导出本目录和 features/__init__.py、features/moboreels_library/{__init__,provider,db,media_sources}.py。发布目录写入 VERSION 后用 bash ops/mobo_socialkite/install.sh 首次安装。回滚使用相同版本的 rollback.sh，保留数据和凭据。密钥保存在 root 专属配置，不进 Git。

## 失联回执

在 CPU 以管理员身份用原 reqid 和供应方对账。先核对对应的只读回执与 operations.sqlite3。没有结论就保留 unknown。恢复命令不会调用供应方或直接重发，也不修改主系统账本。

```bash
cd /mnt/data-disk/mobo-socialkite/current
export PYTHONPATH=$PWD GATEWAY_DATA=/mnt/data-disk/mobo-socialkite/state
export MOBOREELS_INSTITUTION_USER_ID="$(sed -n 's/^MOBOREELS_INSTITUTION_USER_ID=//p' /etc/moboreels-library.env | tr -d " '\"")"
# 只选符合核对结果的一条。receipt 文件必须是供应方原始成功 JSON（code、data）。
runuser -u mobo-socialkite --preserve-environment -- python3 -B ops/mobo_socialkite/admin.py resolve --reqid "$ID" --operator "$OP" --evidence "$REF" --receipt "$RECEIPT_PATH"
runuser -u mobo-socialkite --preserve-environment -- python3 -B ops/mobo_socialkite/admin.py resolve --reqid "$ID" --operator "$OP" --evidence "$REF" --confirmed-not-created
```

保留原请求、操作人和依据。只有确认未创建后才可由客户端重新发起原业务请求。
