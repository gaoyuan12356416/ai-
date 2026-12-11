# TikTok 旧版快捷入口

`navigation.json` 同时提供菜单配置和接口权限。后台通过 `ttAccountSettings`、`ttPostPool`、`ttAutoPublishTemplates`、`ttAutoPublishRuns` 检查旧版接口的访问权限。保留这些记录的模块、启用状态和访问限制。

展示规则由 `static/quick-nav.js` 的 `retiredTtShortcut` 统一处理。它适用于首屏、服务端配置和浏览器缓存。公共样式 `static/ui-topbar.css` 兼容仍使用历史脚本的页面。新增功能沿用自己的菜单键和权限。

修改或发布共享导航时，在待发布版本运行 `node --test tests/quick-nav-tt-retirement.cjs`。设置 `NAV_STATIC_DIR` 可对实际静态目录运行同一组用例，覆盖新增入口、旧缓存、链接别名和权限。
