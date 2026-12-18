# VividDrama 短剧库

在 AI 后台「合作方剧库」进入 VividDrama 短剧库。管理员在用户管理中单独分配 vividdrama_library。目录和获取片源的接口均校验飞书会话、模块和导航权限。授权不改变现有 OSS 对象的访问策略。目录固定为 3620，按实际集号统计，同剧不同语种或音轨分开选择。

## 使用

在电脑版 Chrome 或 Edge 中粘贴剧 ID 或搜索剧名。勾选多部剧后统一加入每部前 N 集或全部集数，也可在右侧点集号预览、指定范围、点选多集。切换搜索保留清单。选一次目标目录，按剧分文件夹，沿用 file_name。重名项单独处理，可改选目录。

保持当前页面打开。在下载中心可暂停、继续、取消和重试。浏览器直连源站，分段需要支持 Range 的响应、文件大小和可用的强 ETag。跨域时不能假定浏览器可读 Content-Range。校验响应状态、分段长度、版本和最终大小。没有可靠分段条件时使用整文件流。刷新或关闭页面会中断，尚未完成的文件可能留下空占位文件。没有自动覆盖。

## 验证和发布

- 在仓库运行 python -m unittest discover -s tests -p test_vividdrama_library.py。
- 在有 FFmpeg 和 Python Playwright 的测试机运行 python tests/vividdrama_browser.py --channel chrome。Edge 使用 msedge。测试使用临时无声视频和隔离的浏览器私有文件系统代替目录选择弹窗，校验并发、分段、断网、重试、取消、同名保护和文件摘要，不访问业务媒体。
- 从 GitHub 在数据盘的独立发布目录检出指定提交到 source 子目录。运行 python3 -B ops/vividdrama-3620/deploy.py check 验证线上基线，apply 备份并切换，rollback 仅还原受影响文件。沿用主 API 排空和调度保护。备份在 source 同级的 backup 中。遇到后续变更先对照 manifest 合并，保留现有用户和业务数据。
- 首次接入时运行 python3 -B ops/vividdrama-3620/route.py apply 安装独立 Nginx 转发并平滑重载。公网未登录的目录和片源请求均应返回 401。回滚时先从路由检出目录运行同一脚本的 rollback，再在主程序检出目录回退代码。
- 已上线剧库升级首段探测时，使用 static_update.py apply 更新两个静态目录的剧库脚本和页面。需要兼容已缓存旧版侧栏的入口时，运行 menu.py apply 向现有两份导航配置追加本剧库，保持其他项不变。两个脚本均支持 rollback，全量回滚时先还原菜单和前端补丁，再回退 Nginx 与主程序。
