# 浏览器身份首版部署

## 范围

在现有 AI 后台提供 /browser-identities.html。登录采用现有飞书会话，管理员可在用户管理分配“浏览器身份”权限。员工默认无权，授权后只可管理自己的身份。管理员可旁观或显式接管。云账号、SDK、订单执行器和网络资源都没有接入生产。审批通过停在待开通。不要把已审批视为真实出口。

## 现有 CPU 首装

- 对应 AI 主程序的生产基线为 app.py 的 git blob 28104e449ed6e9b39c27ff8625d7de98af0bc3c5，quick-nav.js 为 67550c2067a60a9c0168d5a554f6fa18f617cf15。仅发布这两处改动和本模块新增文件。生产有分支未包含的业务模块，禁止整目录覆盖。
- 数据盘 /mnt/data-disk/browser-identities 记作 ROOT，权限 0700。将 GitHub 已推送的提交检出到 ROOT/repo。准备 ROOT/venv 下 Python 3.12 和 requirements.txt 的依赖。在 ROOT/client 复制本目录 package.json 和 package-lock.json，执行 npm ci --ignore-scripts --no-audit --no-fund && npm run build。保留 noVNC 许可证，[上游源码](https://github.com/novnc/noVNC/tree/v1.7.0)。
- 在仓库根目录执行 docker build -t ai-browser-node:pilot features/browser_identities/node。镜像采用 Google Chrome Stable。部署前用固定镜像 ID 完成测试。设置 BROWSER_NODE_IMAGE 为该 ID，BROWSER_DOCKER_TEST_ROOT 为独立测试目录后执行 python -m unittest discover -s tests -p 'test_browser*.py'。tests/browser_identity_ui.py 需要 Playwright 和本地 Chromium。tests/browser_loopback.py 仅用于临时隔离测试，模拟登录、代理和出口，禁止部署为服务。
- 使用 bash deploy/browser-identities/install.sh <完整提交> <sha256镜像ID> <本机并发数>。首次安装脚本只适配当前 CPU 主机。API 切换沿用主机自带的任务排空和恢复流程。后台服务仅监听 127.0.0.1 的 18995，Nginx 同源转发 /api/browser/。确认主 API、任务 worker、受影响的 YouTube 调度及浏览器服务运行，未登录访问会话接口应返回 401。
- 回退前正常停止该模块的活动身份，确认所有节点回执。在主机执行 bash /mnt/data-disk/browser-identities/backups/<完整提交>/rollback.sh。若生产文件已变化，应逐项合并回退，保留并行发布。回退保留状态、凭据和已发生的审批。
- 数据位于 ROOT/state。在线备份两个 SQLite 文件要用 SQLite backup 接口，包含 browser.sqlite3 和 profiles/pool.sqlite3。离线备份 Chrome 身份目录时先确认其已停止。密钥 proxy.key 须单独加密备份，和会话、云访问密钥一样限制访问。恢复时保留原节点绑定，禁止两个管理器同时启动同一身份。

## 启用条件和扩展

1. 无出口时能保存草稿。管理员在“出口节点”登记自建代理的国家、协议、IP 和端口。仅登记实际部署且已做好访问控制的端点。私网只在 manager.env 增加经确认的 BROWSER_TRUSTED_PROXY_CIDRS。公网认证代理须用 HTTPS，证书需匹配 IP。代理池可批量导入登记过的端点，默认每个代理名额为 1。点击检测后再绑定。默认通过代理请求 Cloudflare trace，可配置 BROWSER_EGRESS_CHECK_URL 指向可信的 HTTPS JSON 服务，返回 ip 与 country_code。该探测只核验代理出口，真实网页、站点地区判定与登录状态需单独验收。
2. 运行节点使用 ROOT/pool.json 中的 local_capacity。根据现有机器负载和实测调整。多节点配置见 features/browser_identities/pool.py。远程端以同版本镜像和环境启动 python -m features.browser_identities.agent /受保护路径/worker.json。配置项为 host（私网）、port、root（本机独立持久盘）、manager_sha256（管理端叶证书 DER 指纹）、tls（ca、cert、key 文件路径）。只在私网向管理端开放。证书需匹配主机名或 IP。变更配置后择时重启 browser-identities.service 并复核当前节点和原身份位置。暂停分配只影响新增身份。节点离线时保留原有目录和占用，核对原回执再决定恢复。
3. 若获准接入腾讯云，需另行配置专属出口服务器、地域和辅助网卡地址清单、计费参数、最小权限云客户端与执行任务。现有 provision.py 只实现可注入的 EIP 适配器。采购超时必须先查原任务和资源标签，禁止盲重试。仅在完成代理配置、真实出口验证及身份绑定后才能标记开通。
4. 真实验收分阶段开展，首先验证对应国家固定出口、真实账号重新打开与多人操作。再单独测 101 个以上常驻身份和 5 路同时操作、24 小时稳定性。未实测前不承诺单机容量或站点登录有效期。
