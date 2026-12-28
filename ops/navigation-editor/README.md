# 全员导航管理

管理员打开 [导航管理](https://ai.yingliangads.com/navigation.html) 调整分组、排序、名称、显示范围与自建链接。预览和历史版本都先进入草稿。点击「保存并生效」后其他页面刷新生效。隐藏入口不会收回功能权限，权限仍在用户管理中维护。隐藏了管理入口也可通过上面的地址返回。

## 新功能和后续发布

- 原有功能目录 `/navigation.json` 和 `static/quick-nav.js` 提供内置地址、权限、默认分组。保留原来的功能 key，改名、换地址、临时下架再恢复都不要另造 key 或复用已下架的 key。确需更换 key 时应在目录合并前兼容原 key 并验证已有布局。自建链接保留 `custom_` 前缀。
- `QuickNav.editor.mergeLayout` 按 key 合并。已保存的分组、排序、隐藏和改名优先。沿用旧的原组及入口授权。未配置的新功能追加到默认组末尾，组已不存在时进入「新增功能」。未注册入口的保存位置继续保留。不要在页面脚本里再按默认值追加或重排。
- 保留四个渠道的独立默认分组、原圆角卡片和当前组自动展开。2026 年 12 月 25 日已恢复「运营工具 → 浏览器身份」（指纹浏览器），继续沿用 `browserIdentities`、`browser_identities` 权限和 `/browser-identities.html`。所有页面共用 `quick-nav.js`，修改脚本应同步更新其在活动页面的缓存版本。上线前比对实际 Nginx 与主服务两份文件，保留并行改动。检查首页、独立剧集合成页和 `/navigation.html` 的实际路由。
- 服务器端独立保存全员布局，`/mnt/data-disk/navigation-editor/data/layout.sqlite3` 属于运营数据。发布和回滚保留现有数据库、版本记录和原有权限。禁止随代码预置数据库或用默认菜单重写它。不要用旧的整表保存接口写布局。

## 2026-12-28 侧栏分组

默认侧栏在「剧库与选剧」之前显示「社媒运营报表」「素材效果报表」「合作方收益」，之后显示「剧集与封面合成」「视频剪辑」「投放素材」。「AI 文案库」和「配音剧语种任务」在「投放素材」内。这里只改权限过滤后的显示分组，用户管理仍读原功能目录，已保存的全员布局仍优先。

本次静态发布在独立发布目录内使用 GitHub 提交中的 `src/ops/navigation-editor` 和 `src/static`。另将 `gaoyuan12356416/dramawave-ad-copy-api` 提交 `216bcd819827bd8b24732b3a7d21f48de114f4c0` 的文案库页面提取到 `copy/library/static/index.html`。按顺序执行 `python3 -B src/ops/navigation-editor/release_sidebar.py check`、`apply`、`verify`，回退时用同一脚本的 `rollback`。脚本记录 `sidebar.json` 和 `before/`，只更新导航脚本和活动页面引用，不重启服务或写入布局数据库。

## 接口与验证

`navigation-editor.service` 只监听 127.0.0.1 的 19087 端口，通过原主服务 `/api/ui/topbar` 核实用户。登录用户读取 `/api/ui/navigation-layout`。管理员使用 `/api/admin/navigation-layout` 和 `?version=N`。写入带基础版本，冲突返回 409。版本 0 代表当下系统默认值，历史预览按当前功能目录和权限合并。版本历史列出最近 20 次保存。

在仓库根目录运行下列离线测试。另在独立测试库核验保存、重新打开、冲突和历史版本恢复，避免往线上写入测试菜单。

```sh
node ops/navigation-editor/test_sidebar.cjs
python3 -B -m unittest discover -s ops/navigation-editor -p test_layout_server.py
```

## 本次初装和回退

`deploy.py` 是本次从旧入口切换到独立编辑器的安装脚本。先从推送到 GitHub 的指定提交提取代码到发布目录的 `src`。在该发布目录执行下列操作。首次切换使用 `check` 和 `apply`，发布后可用 `verify`，仅需回退时才运行最后一条。

```sh
python3 -B src/ops/navigation-editor/deploy.py check
python3 -B src/ops/navigation-editor/deploy.py apply
python3 -B src/ops/navigation-editor/deploy.py verify
# 仅回退本次初装时运行
python3 -B src/ops/navigation-editor/deploy.py rollback
```

安装记录保存在发布目录的 `navigation-changes.json` 和 `before/`。如后续发布已改动同一文件，回退会中止，需以最新文件为基础单独撤销本次差异。回退后独立布局服务停用，保存记录仍在磁盘，旧侧栏不会应用这些记录。主 API 和发布任务无需重启。
