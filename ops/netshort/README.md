# NetShort CPS v4.5

在 AI 后台「剧库与选剧」打开 NetShort 短剧库，在「数据报表」打开 NetShort 收益报表。两个入口分别使用 netshort_library 和 netshort_report 权限。管理员可在用户管理中分别授予。普通用户只能查看本人建链记录及有唯一归属的订单和链接收益，管理员可查全局及按日总额。不会修改 Mobo 账本、发送社媒帖子或自动创建推广链接。

| 上游接口（公共前缀 /cps/open/v1/） | 后台用途 |
| --- | --- |
| POST oauth2/token | 使用 client_credentials 换票，令牌只存在服务进程中 |
| GET shortPlay/list | 上架和下架两次全语种游标查询，完整后更新剧库 |
| GET shortPlay/info | 在线详情、语种和分集封面 |
| GET shortPlay/playUrl | 按需取付费点前的分集播放地址 |
| POST material/list | 按剧目、语种读取视频、海报和封面 |
| POST monitorLink/create | 短剧或 App 推广，社媒与 DSP 的授权渠道，保存链接及回执 |
| POST order/list | 支付日期范围最多 31 天，状态 2 和 3，按订单号更新，列表按创建日期筛选 |
| POST order/adSummary | 按日汇总，最多 30 天 |
| POST order/adDetail | 日期及链接或日期、链接和 campaign 两种独立视图，最多 30 天 |

## 开通

按 [NetShort CPS 门户操作手册](https://jcnchr0bwmpq.feishu.cn/docx/RFoGdNAlXoANvTxBqoic3WZOnaf) 在商务提供的「短剧分销系统」登录。首次注册需要运营发放的邀请码，等待运营审核并开通渠道。已经有账号时先查看已有应用及其授权，无需重新注册。

1. 从「工作台 → 公告中心 → API 文档」核对正式域名与接口版本。门户地址和 API 域名分开使用。
2. 在「开放应用 → 应用管理」确认应用、渠道号和所需权限，覆盖短剧、素材、建链、订单和广告收益。使用实际服务出口配置敏感接口 IP 白名单。密钥仅创建时完整展示一次，直接保存至受保护的配置，避免出现在聊天、日志或仓库中。不要为获取已有应用密钥而擅自轮换。
3. 先验证鉴权、短剧和素材，再核对订单和广告的业务返回码与金额可见性。真实建链会产生推广记录，需使用已确认的渠道和剧目。门户和 API 按 UTC+0 统计，报表默认最近七个 UTC 自然日，分成以结算单为准。

生产机器在数据盘保存分环境和应用的 SQLite 数据与同步状态。仅在服务器的 /etc/default/netshort-cps 配置 config.example 列出的变量，root 持有，模式 0600。应用域名必须使用 HTTPS，渠道号逗号分隔。测试域名只用于测试凭据，不推断正式域名。配置好后仅重启 netshort-cps.service。没有应用配置时不请求上游，缺渠道时仅不能建链。订单和广告权限及出口 IP 白名单依供应方配置。配置后启动时同步，以后每小时同步全量目录和近期报表，每 UTC 日首轮拉取最近 30 个自然日，日内回查 3 天。日期按上游返回保留，无时区转换。更早退款或迟到订单可按原支付日期手动补拉。

同步失败保留前一份已完成的快照。金额无权限保留空值。订单税后金额不代表佣金，日汇总、按链接和按活动三种广告口径不可相加。未提供安装、去重付费人数、可搜推广口令或分成接口。素材及播放地址只按需展示，不自动下载、剪辑或发布。

## 选剧、素材与效果分析

### 官网英文榜单

在「短剧目录」点击 [趋势榜](https://ai.yingliangads.com/netshort-library.html#catalog/trending)、[推荐榜](https://ai.yingliangads.com/netshort-library.html#catalog/recommended) 或 [新剧榜](https://ai.yingliangads.com/netshort-library.html#catalog/new)。按钮显示已上架数与官网总数。榜单筛选保留官网名次，可叠加关键词、标签、语种、上架状态和上新时间。复制 ID / 编号和 CSV 依照当前筛选，CSV 附三个榜单的名次。点击剧目编号可离开榜单查看同剧其他语言。仅有报表权限的用户无权读取榜单。

榜单取自 netshort.com 英文公开页的 JSON-LD ItemList，按对应榜单 URL、position 和详情链接的原始短剧 ID 校验，不使用 CPS 的 rank，也不推算播放量。短剧 ID 以文本与 en_US 剧库匹配，未提供 CPS 资源的条目保留在「暂未入库」，不开放推广。剧库更新后重新查询即可匹配。

复用 netshort-cps 的每小时调度，每 UTC 日首轮（北京时间 08 时后）同步，重启补齐当天尚未尝试的榜单。SQLite 的 toplist_snapshots 按榜单与 UTC 日期记录每次结果。先检查 robots.txt，只读公开页面，串行请求间隔至少 30 秒。日常共 4 次请求，不读取详情页，不携带 CPS 凭据或浏览器登录态。页面查询、导出及手动同步 CPS 剧库不触发官网请求。

失败继续显示各榜最近成功的数据、原更新时间和失败原因，当天不反复重试。如有已获授权的专用备用出口，可在服务环境中设置 NETSHORT_TOPLIST_PROXY（仅支持 IP 授权的 HTTP CONNECT）。普通 403 等待 60 秒，整轮最多额外请求一次，默认未配置。遇到访问验证、限流或 Retry-After 不换出口，尊重网站冷却时间。排查时查看 journalctl -u netshort-cps 中的 NetShort toplist 记录和页面更新时间。长期被拒绝时请供应商开放服务出口或提供正式榜单数据源。

### 剧库操作

- 剧库默认按来源上架时间降序，支持近 24 小时、近 7 天、标签和同编号多语种。未标时区的来源上架时间按北京时钟筛选，统计日仍为 UTC+0。复制和导出覆盖所有匹配页，甲方剧目编号与内部资源 ID 分开使用。
- 免费集和素材支持预览、选择和批量复制。仅允许当前用户在 15 分钟内通过本人获取的下载标识下载已上架剧目的官方素材，服务端不接受外部传入的下载 URL。未对接自定义素材库产品时不代用 Mobo 的产品。
- 官方素材可按勾选结果浏览上一条和下一条。支持选择文件夹的浏览器可以将选中的官方素材逐个保存到独立子目录，过程中保留进度、取消和失败项提示。其他浏览器仍可单条下载。免费分集只提供预览和地址，不参加批量保存。
- 同一账号、相同推广参数优先返回成功、待核对或在途的原回执。不同渠道、子媒体、子账号或备注可分别建链。建链人来自当前登录身份。
- 效果分析入口为 `/netshort-library.html#effects`。选一至三个维度分组，普通账号只统计本人可归属的链接。订单按创建日、广告按收益日，税后金额不代表佣金。广告只汇总链接明细，退款按状态计数，不估算退款金额。支持按退款完成时间查询本地记录。
- 有数据时展示每日趋势与分组前十，计算覆盖相同权限和筛选范围下的所有页。仅展示有记录的日期，金额缺失不进排名，实收为零的金额保留。按订单数排名时只显示有对应订单的分组。
- 首次安装后的本次升级仅替换独立服务版本和两处 NetShort 静态文件。执行对应 GitHub 版本内的 `python3 -B ops/netshort/upgrade.py check`，确认基线后运行 `install`。回退用同一路径的 `rollback`，不动配置与业务库。

## 维护

仅从 GitHub 指定版本提取 features/__init__.py、features/netshort、static/netshort-library.*、ops/netshort 和相关测试到 /mnt/data-disk/netshort/releases/版本号。部署脚本对两个现有目录分别增加导航入口，保持原权限和用户自定义布局。首次上线前执行 python3 -B ops/netshort/rehearse.py 和 python3 -B ops/netshort/deploy.py check。使用同一脚本的 install、verify 和 rollback 操作。首次安装和回滚主 API 权限时，由原有服务排空机制和调度检查工具保护在途任务。备份目录为 /mnt/data-disk/netshort/deployments/版本号，回滚遇到更新版本修改同一文件时须按差异回退。保留凭据、账本、授权和部署记录。

建链以当前登录用户、租户及 requestId 去重，供应商没有幂等键。已提交结果未知时只查原回执。服务启动把上次中断的请求标为待核对，不重发。管理员核实供应商原始成功回执后，使用正式服务账号执行 python3 -B -m features.netshort.reconcile 目标数据库路径，从标准输入传入 JSON。传 tenantKey、userId、requestId、evidence（核验凭据编号）、payload（原请求，建议提供）和 result（原始返回的 data）。操作只在本地关联回执，不重发建链请求。

## 验证

- python3 -B -m unittest discover -s tests -p 'test_netshort*.py'
- node tests/netshort_ui.cjs（需 Playwright 和 Chrome）
- node ops/netshort/test_menu.cjs 当前quick-nav.js路径 待上线导航JSON路径
- node ops/navigation-editor/test_sidebar.cjs
