(function () {
  const TAG_PUBLISH_ITEMS = [
    { key: "xTagAutoPublishTemplates", label: "标签画像自动发布",
      description: "按频道标签收入画像选择剧目和素材", kind: "page",
      href: "/x-tag-auto-publish-templates.html", module: "x_accounts",
      adminOnly: false, enabled: true, order: 25 },
    { key: "xTagMaterialPool", label: "标签画像素材池",
      description: "维护按频道标签画像分配的独立素材池", kind: "page",
      href: "/x-tag-material-pool.html", module: "x_accounts",
      adminOnly: false, enabled: true, order: 26 },
  ];
  const TAG_PAGE_ACTIVE_KEYS = {
    "/x-tag-auto-publish-templates.html": "xTagAutoPublishTemplates",
    "/x-tag-auto-publish-template.html": "xTagAutoPublishTemplates",
    "/x-tag-auto-publish-runs.html": "xTagAutoPublishTemplates",
    "/x-tag-material-pool.html": "xTagMaterialPool",
  };
  const INDEPENDENT_REPORTS = [
    {
      key: "socialkitAnalytics", label: "SocialKit 效果报表", order: 30,
      description: "按平台、产品、账号和剧目查看每日发布与收入",
      kind: "page", href: "/socialkit-analytics.html", module: "socialkit_analytics", enabled: true,
    },
    {
      key: "xMaterialEffects", label: "社媒素材效果", order: 40,
      description: "按数据日期查看 X 和 Facebook 素材浏览、互动与收入",
      kind: "page", href: "/x-material-effects.html", module: "x_material_effects", enabled: true,
    },
  ];
  const RETIRED_X_KEYS = new Set(["xAutoPublishTemplates", "xAutoPublishRuns", "xPostMaterialPool"]);
  const RETIRED_X_PAGES = new Set([
    "/x-auto-publish-templates.html", "/x-auto-publish-template.html",
    "/x-auto-publish-runs.html", "/x-post-material-pool.html",
  ]);
  function retiredXItem(item) {
    if (!item) return false;
    const path = String(item.href || "").split(/[?#]/, 1)[0];
    return RETIRED_X_KEYS.has(item.key) || RETIRED_X_KEYS.has(item.view) || RETIRED_X_PAGES.has(path);
  }
  const BROWSER_GROUP = {
    key: "browser_tools", label: "浏览器管理", order: 18, enabled: true,
    items: [{ key: "browserIdentities", label: "浏览器身份", order: 10, kind: "page",
      href: "/browser-identities.html", module: "browser_identities", enabled: true }]
  };
  const DEFAULT_NAV = [
    BROWSER_GROUP,
    {key:"partner_libraries", label:"合作方剧库", order:16, enabled:true,
     items:[{key:"moboreelsLibrary", label:"Moboreels 短剧库", order:10,
       href:"/moboreels-library.html", module:"moboreels_library", enabled:true},
       {key:"moboreelsRecommendations",label:"Moboreels 推荐剧单",order:20,href:"/moboreels-recommendations.html",module:"moboreels_library",enabled:true},
      {key:"moboreelsMediaAccounts",label:"Moboreels 媒体账号报备",order:30,href:"/moboreels-media-accounts.html",module:"moboreels_library",enabled:true},
      {key:"vividDramaLibrary",label:"掌阅短剧库",order:40,href:"/vividdrama-library.html",module:"vividdrama_library",enabled:true}]},
    {
      key: "pipeline_overview", label: "运行监测", order: 1,
      items: [{ key: "pipelineMonitor", label: "制作与发布监测", order: 1,
        description: "任务进度、服务器容量与制作发布效率", kind: "page",
        href: "/pipeline-monitor.html", enabled: true }],
    },
    {
      key: "video_editing", label: "视频剪辑", order: 15, module: "video_editing",
      items: [{ key: "videoEditing", label: "视频剪辑工作台", order: 10,
        description: "共享视频素材、逐剧剪辑与制作任务", kind: "page",
        href: "/video-editing.html", module: "video_editing", enabled: true },
        { key: "videoEditingAi", label: "AI 智能剪辑", order: 20,
          description: "分析原片、调整剪辑方案并制作成片", kind: "page",
          href: "/video-editing-ai.html", module: "video_editing", enabled: true },
        { key: "clipTemplates", label: "剪辑任务模板", order: 30,
          description: "配置投放素材制作规则，按剧 ID 或资源 ID 发起制作", kind: "page",
          href: "/clip-batches.html#templates", module: "video_editing", enabled: true },
        { key: "clipBatches", label: "制作任务", order: 40,
          description: "查看剪辑进度、审核成片和核对素材入库", kind: "page",
          href: "/clip-batches.html#tasks", module: "video_editing", enabled: true }],
    },
    {
      key: "ad_control",
      label: "AI自动规则调控",
      order: 5,
      module: "ad_control_center",
      items: [
        {
          key: "adControl",
          label: "调控概览",
          description: "查看状态、风险提示和常用入口",
          kind: "page",
          href: "/ad-control.html",
          module: "ad_control_center",
          enabled: true,
          order: 10,
        },
        {
          key: "adControlRules",
          label: "规则组管理",
          description: "创建、编辑、复制、启停规则组",
          kind: "page",
          href: "/ad-control-rules.html",
          module: "ad_control_center",
          enabled: true,
          order: 20,
        },
        {
          key: "adControlPools",
          label: "账户池",
          description: "按产品维护账户池",
          kind: "page",
          href: "/ad-control-account-pools.html",
          module: "ad_control_center",
          enabled: true,
          order: 30,
        },
        {
          key: "adControlBindings",
          label: "绑定关系",
          description: "绑定产品、账户池和规则组",
          kind: "page",
          href: "/ad-control-bindings.html",
          module: "ad_control_center",
          enabled: true,
          order: 40,
        },
        {
          key: "adControlRun",
          label: "运行控制台",
          description: "Preview、dry-run、确认关闭和急停",
          kind: "page",
          href: "/ad-control-run.html",
          module: "ad_control_center",
          enabled: true,
          order: 50,
        },
        {
          key: "adControlTokens",
          label: "Token配置",
          description: "配置产品默认和账户级 token",
          kind: "page",
          href: "/ad-control-tokens.html",
          module: "ad_control_center",
          enabled: true,
          order: 60,
        },
        {
          key: "adControlLogs",
          label: "执行日志",
          description: "查看调控审计和失败原因",
          kind: "page",
          href: "/ad-control-logs.html",
          module: "ad_control_center",
          enabled: true,
          order: 70,
        },
        {
          key: "fbPostAdDelete",
          label: "Meta 剧集广告删除",
          description: "按产品和剧 ID 删除 Creative、Ad、Video",
          kind: "page",
          href: "/fb-post-ad-delete.html",
          module: "ad_control_center",
          enabled: true,
          order: 80,
        },
      ],
    },
    {
      key: "drama",
      label: "短剧任务列表",
      order: 10,
      module: "drama_synthesis",
      items: [
        {
          key: "tasks",
          label: "剧集合成",
          description: "创建、重试、删除、查看结果",
          kind: "page",
          href: "/drama-synthesis.html",
          module: "drama_synthesis",
          enabled: true,
          order: 10,
        },
        {
          key: "screenshots",
          label: "封面图合成",
          description: "批量提交剧 ID，查看图片进度",
          kind: "page",
          href: "/screenshots.html",
          module: "cover_synthesis",
          enabled: true,
          order: 20,
        },
      ],
    },
    {
      key: "ad_material",
      label: "投放素材",
      order: 20,
      module: "ad_material_tasks",
      items: [
        {
          key: "adMaterials",
          label: "投放素材任务",
          description: "创建需求、审核素材并完成上报",
          kind: "page",
          href: "/ad-material-tasks.html",
          module: "ad_material_tasks",
          enabled: true,
          order: 10,
        },
      ],
    },
    {
      key: "ad_material_test",
      label: "投放素材测试",
      order: 21,
      module: "ad_material_test",
      items: [
        {
          key: "adMaterialTest",
          label: "投放素材测试环境",
          description: "独立测试服务，不影响线上任务",
          kind: "page",
          href: "https://ai.yingliangads.com/ad-material-test/#adMaterials",
          module: "ad_material_test",
          enabled: true,
          order: 10,
        },
      ],
    },
    {
      key: "voiceover",
      label: "配音剧素材",
      order: 30,
      module: "voiceover_drama_tasks",
      items: [
        {
          key: "voiceoverTasks",
          label: "配音剧语种任务",
          description: "查询系列素材并批量创建设计师需求",
          kind: "page",
          href: "/voiceover-drama.html",
          module: "voiceover_drama_tasks",
          enabled: true,
          order: 10,
        },
      ],
    },
    {
      key: "tiktok_platform",
      label: "TikTok 社媒",
      order: 35,
      items: [
        {
          key: "ttAccounts",
          label: "TikTok 账号授权",
          description: "登录并管理归属当前后台用户的 TikTok 账号",
          kind: "page",
          href: "/tt-accounts.html",
          module: "tt_accounts",
          adminOnly: false,
          enabled: true,
          order: 1,
        },
        {
          key: "ttManualPublish",
          label: "TikTok 手动发布",
          description: "为本人授权的账号选择素材并手动发布",
          kind: "page",
          href: "/tt-manual-publish.html",
          module: "tt_accounts",
          adminOnly: false,
          enabled: true,
          order: 2,
        },
        {
          key: "ttPromotionChannels",
          label: "频道管理（新版）",
          description: "查看 DramaWave TT 频道收入画像和排期，独立管理频道设置",
          kind: "page",
          href: "/tt-promotion-channels.html",
          module: "tt_promotion_channels",
          adminOnly: false,
          enabled: true,
          order: 5,
        },
        {
          key: "ttPromotionAuto",
          label: "自动发布（新版）",
          description: "按频道收入画像预演、排期并查看发布回执",
          kind: "page",
          href: "/tt-promotion-auto.html",
          module: "tt_promotion_auto",
          adminOnly: false,
          enabled: true,
          order: 6,
        },
      ],
    },
    {
      key: "facebook_platform",
      label: "Facebook 社媒",
      order: 38,
      items: [
        {
          key: "fbAutoPublishTemplates",
          label: "FB Page 自动发布模板",
          description: "按Page池维护视频选材和发布时间模板",
          kind: "page",
          href: "/fb-auto-publish-templates.html?v=20260820-list-only-v2",
          module: "fb_page_posts",
          adminOnly: false,
          enabled: true,
          order: 10,
        },
        {
          key: "fbAutoPublishRuns",
          label: "FB Page 发布记录",
          description: "查看Page冻结、跳过原因和Graph发布结果",
          kind: "page",
          href: "/fb-auto-publish-runs.html",
          module: "fb_page_posts",
          adminOnly: false,
          enabled: true,
          order: 20,
        },
      ],
    },
    {
      key: "x_platform",
      label: "X平台推广",
      order: 40,
      module: "x_accounts",
      items: [
        ...TAG_PUBLISH_ITEMS,
        {
          key: "xAccounts",
          label: "X账号授权",
          description: "授权并管理自己的多个X账号",
          kind: "page",
          href: "/x-accounts.html",
          module: "x_accounts",
          enabled: true,
          order: 10,
        },
        {
          key: "xAccountList",
          label: "X账号列表",
          description: "查看全部X账号及授权状态",
          kind: "page",
          href: "/x-account-list.html",
          module: "x_accounts",
          adminOnly: true,
          enabled: true,
          order: 20,
        },
        {
          key: "xPostDramaPool",
          label: "Post短剧池",
          description: "按频道标签画像分配新剧并顺序续发",
          kind: "page",
          href: "/x-post-drama-pool.html",
          module: "x_accounts",
          adminOnly: false,
          enabled: true,
          order: 40,
        },
        {
          key: "xPostLogs",
          label: "Post发布日志",
          description: "查看每日选材、发布结果和预览链接",
          kind: "page",
          href: "/x-post-logs.html",
          module: "x_accounts",
          adminOnly: true,
          enabled: true,
          order: 50,
        },
      ],
    },
    {
      key: "youtube_platform",
      label: "YouTube 社媒",
      order: 45,
      items: [
        {
          key: "youtubeAutoPublish",
          label: "YouTube 自动发布",
          description: "选择视频素材、审核封面并发布到 YouTube",
          kind: "page",
          href: "/youtube-publish.html",
          module: "youtube_auto_publish",
          enabled: true,
          order: 10,
        },
        {
          key: "youtubeShorts",
          label: "Shorts 自动发布",
          description: "按频道选材、生成追剧码并定时发布短视频",
          kind: "page",
          href: "/youtube-shorts.html",
          module: "youtube_shorts",
          enabled: true,
          order: 15,
        },
        {
          key: "youtubeChannelList",
          label: "YouTube 频道列表",
          description: "查看频道信息并配置共用发布文案模板",
          kind: "page",
          href: "/youtube-channels.html",
          module: "youtube_auto_publish",
          enabled: true,
          order: 20,
        },
      ],
    },
    {
      key: "social_reports",
      label: "数据报表",
      order: 50,
      module: "social_analytics",
      items: [
        {
          key: "socialAnalytics",
          label: "社媒效果分析",
          description: "按人员、渠道和剧目分析发布、点击、安装及付费转化",
          kind: "page",
          href: "/social-analytics.html",
          module: "social_analytics",
          enabled: true,
          order: 10,
        },
      ],
    },
    {
      key: "system",
      label: "设置",
      order: 90,
      adminOnly: true,
      items: [
        {
          key: "settings",
          label: "基础设置",
          description: "产品映射和系统说明",
          kind: "page",
          href: "/settings.html",
          adminOnly: true,
          enabled: true,
          order: 10,
        },
        {
          key: "navigation",
          label: "快速导航栏配置",
          description: "维护后台左侧导航",
          kind: "page",
          href: "/navigation.html",
          adminOnly: true,
          enabled: true,
          order: 15,
        },
        {
          key: "users",
          label: "用户管理",
          description: "查看登录用户和权限",
          kind: "page",
          href: "/users.html",
          adminOnly: true,
          enabled: true,
          order: 20,
        },
        {
          key: "logs",
          label: "操作日志",
          description: "仅管理员可见",
          kind: "page",
          href: "/logs.html",
          adminOnly: true,
          enabled: true,
          order: 30,
        },
      ],
    },
  ];

  const CONFIG_CACHE_KEY = "quickNavConfigCache:v6";
  const CONFIG_CACHE_TTL_MS = 24 * 60 * 60 * 1000;
  const AUTH_CACHE_KEY = "dramaAdminAuthCache";
  let navCache = null;
  let styleInjected = false;
  // Open the current page's group on entry; retain explicit toggles across renders.
  const navStates = new WeakMap();

  function stateFor(root) {
    if (!navStates.has(root)) navStates.set(root, { expanded: new Set() });
    return navStates.get(root);
  }

  function injectStyle() {
    if (styleInjected) return;
    styleInjected = true;
    const style = document.createElement("style");
    style.textContent = `
      .quick-nav-root,
      .nav { display: grid; gap: 10px; }
      .quick-nav-root .nav-group,
      .nav .nav-group {
        display: grid;
        gap: 6px;
        border-radius: 16px;
        padding: 6px;
        background: rgba(255,255,255,.04);
      }
      .quick-nav-root .nav-parent,
      .nav .nav-parent {
        width: 100%;
        min-height: 36px;
        border: 0;
        background: transparent;
        display: flex;
        align-items: center;
        justify-content: space-between;
        color: rgba(237,243,255,.86);
        font: inherit;
        font-weight: 800;
        padding: 10px 12px;
        cursor: pointer;
        border-radius: 12px;
        text-align: left;
      }
      .quick-nav-root .nav-parent:hover,
      .nav .nav-parent:hover { background: rgba(255,255,255,.07); }
      .quick-nav-root .nav-parent::after,
      .nav .nav-parent::after {
        content: "\\203A";
        color: rgba(237,243,255,.62);
        font-size: 20px;
        line-height: 1;
        transition: transform .18s ease;
        transform: rotate(90deg);
      }
      .quick-nav-root .nav-group.collapsed .nav-parent::after,
      .nav .nav-group.collapsed .nav-parent::after { transform: rotate(0deg); }
      .quick-nav-root .nav-children,
      .nav .nav-children { display: grid; gap: 6px; padding-left: 8px; }
      .quick-nav-root .nav-group.collapsed .nav-children,
      .nav .nav-group.collapsed .nav-children { display: none; }
      .quick-nav-root .nav-item,
      .nav .nav-item {
        width: 100%;
        border: 0;
        background: transparent;
        color: inherit;
        text-align: left;
        border-radius: 14px;
        padding: 12px 14px 12px 18px;
        cursor: pointer;
        display: block;
        text-decoration: none;
      }
      .quick-nav-root .nav-item:hover,
      .nav .nav-item:hover,
      .quick-nav-root .nav-item.active,
      .nav .nav-item.active {
        background: linear-gradient(135deg, rgba(47,102,255,.96), rgba(31,72,201,.96));
        box-shadow: 0 12px 24px rgba(23, 50, 131, .28);
        color: #fff;
      }
      .quick-nav-root .nav-item span,
      .nav .nav-item span {
        display: block;
        margin-top: 4px;
        color: rgba(237,243,255,.64);
        font-size: 12px;
        line-height: 1.35;
      }
      .quick-nav-root .nav-item strong,
      .nav .nav-item strong { display: block; font-size: 14px; line-height: 1.25; }
    `;
    document.head.appendChild(style);
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function userCan(auth, moduleKey) {
    if (!moduleKey) return true;
    const user = auth && auth.user;
    if (!user) return false;
    if (user.is_admin) return true;
    return !!(user.permissions && user.permissions[moduleKey]);
  }

  function visibleFor(auth, item) {
    const user = auth && auth.user;
    if (item.enabled === false) return false;
    if (item.adminOnly && !(user && user.is_admin)) return false;
    if (item.module && !userCan(auth, item.module)) return false;
    if (item.requiredModules && !item.requiredModules.every(key => userCan(auth, key))) return false;
    return true;
  }

  function sortItems(items) {
    return (items || []).slice().sort((a, b) => (a.order || 0) - (b.order || 0));
  }

  const INTERNAL_VIEW_HREFS = {
    pipelineMonitor: "/pipeline-monitor.html",
    videoEditing: "/video-editing.html",
    videoEditingAi: "/video-editing-ai.html",
    clipTemplates: "/clip-batches.html#templates",
    clipBatches: "/clip-batches.html#tasks",
    tasks: "/drama-synthesis.html",
    screenshots: "/screenshots.html",
    adMaterials: "/ad-material-tasks.html",
    voiceoverTasks: "/voiceover-drama.html",
    fbAutoPublishTemplates: "/fb-auto-publish-templates.html?v=20260820-list-only-v2",
    fbAutoPublishRuns: "/fb-auto-publish-runs.html",
    ttAccounts: "/tt-accounts.html",
    xAccounts: "/x-accounts.html",
    browserIdentities: "/browser-identities.html",
    xAccountList: "/x-account-list.html",
    xVideoPublish: "/x-video-publish.html",
    xVideoPublishRecords: "/x-video-publish.html?view=records",
    xTagAutoPublishTemplates: "/x-tag-auto-publish-templates.html",
    xTagMaterialPool: "/x-tag-material-pool.html",
    xPostDramaPool: "/x-post-drama-pool.html",
    xPostLogs: "/x-post-logs.html",
    socialAnalytics: "/social-analytics.html",
    socialkitAnalytics: "/socialkit-analytics.html",
    xMaterialEffects: "/x-material-effects.html",
    aiCutEffects: "/x-material-effects.html?view=ai_cuts",
    adControl: "/ad-control.html",
    adControlRules: "/ad-control-rules.html",
    adControlPools: "/ad-control-account-pools.html",
    adControlBindings: "/ad-control-bindings.html",
    adControlRun: "/ad-control-run.html",
    adControlTokens: "/ad-control-tokens.html",
    adControlLogs: "/ad-control-logs.html",
    fbPostAdDelete: "/fb-post-ad-delete.html",
    settings: "/settings.html",
    navigation: "/navigation.html",
    users: "/users.html",
    logs: "/logs.html",
  };

  // These entries still authorize legacy API requests in navigation.json.
  // Apply this rule only when projecting that configuration into sidebar links.
  const RETIRED_SHORTCUTS = new Map([
    ["youtubeAnalytics", "/youtube-analytics.html"],
    ["ttAccountSettings", "/tt-account-settings.html"],
    ["ttPostPool", "/tt-post-pool.html"],
    ["ttAutoPublishTemplates", "/tt-auto-publish-templates.html"],
    ["ttAutoPublishRuns", "/tt-publish-logs.html"],
  ]);
  const retiredShortcutPaths = new Set([
    ...RETIRED_SHORTCUTS.values(),
    "/tt-auto-publish-template.html",
    "/tt-auto-publish-runs.html",
  ]);

  function retiredShortcut(item) {
    if (RETIRED_SHORTCUTS.has(item.key) || RETIRED_SHORTCUTS.has(item.view)) return true;
    const href = navItemHref(item);
    if (!href || href === "#") return false;
    try {
      const target = new URL(href, window.location.href);
      if (target.origin !== window.location.origin) return false;
      if (target.hash && RETIRED_SHORTCUTS.has(target.hash.slice(1))) return true;
      return !href.startsWith("#") && retiredShortcutPaths.has(target.pathname);
    } catch {
      return false;
    }
  }

  function navItemHref(item) {
    const key = item.view || item.key;
    return INTERNAL_VIEW_HREFS[key] || item.href || "#";
  }

  function cloneNav(config) {
    return JSON.parse(JSON.stringify(Array.isArray(config) ? config : []));
  }

  // The source configuration also authorizes API requests. Project its group
  // and item permissions onto individual links when combining sidebar groups.
  function inheritNavAccess(item, group, skipModule = false) {
    if (group.enabled === false) item.enabled = false;
    if (group.adminOnly) item.adminOnly = true;
    if (!skipModule && group.module && group.module !== item.module) {
      item.requiredModules = [...new Set([...(item.requiredModules || []), group.module])];
    }
  }

  function consolidateReportNavigation(groups) {
    const defaults = DEFAULT_NAV.find(group => group.key === "social_reports");
    let reports = groups.find(group => group.key === defaults.key);
    if (!reports) {
      reports = cloneNav([defaults])[0];
      groups.push(reports);
    }
    reports.label = defaults.label;
    if (!Array.isArray(reports.items)) reports.items = [];
    const sourceReports = { ...reports };
    const oldMixedAcl = sourceReports.module && (sourceReports.module !== "social_analytics" ||
      reports.items.some(item => item.module && item.module !== "social_analytics"));
    const oldX = groups.find(group => group.key === "x_platform");
    const oldSocialKit = groups.find(group => group.key === "socialkit_reports");

    // A saved link in the destination takes precedence over a legacy duplicate.
    const sources = [reports, ...groups.filter(group => group !== reports)];
    for (const definition of INDEPENDENT_REPORTS) {
      let saved;
      for (const group of sources) {
        group.items = (group.items || []).filter(item => {
          if (item.key !== definition.key && item.view !== definition.key &&
              String(item.href || "").split(/[?#]/, 1)[0] !== definition.href) return true;
          if (!saved) {
            saved = { ...definition, ...item, key: definition.key, href: definition.href };
            // The dedicated report module is always required, including for old aliases.
            if (saved.module !== definition.module) {
              inheritNavAccess(saved, { module: definition.module });
            }
            inheritNavAccess(saved, group, group.key === "x_platform" && definition.key === "xMaterialEffects");
          }
          return false;
        });
      }
      const entry = saved || { ...definition };
      if (entry.key === "xMaterialEffects" && entry.label === "X 素材效果") entry.label = definition.label;
      if (entry.key === "xMaterialEffects" && ["查看 X 素材累计浏览、互动与收入", "查看 X 和 Facebook 素材累计浏览、互动与收入"].includes(entry.description)) {
        entry.description = definition.description;
      }
      if (!saved && definition.key === "xMaterialEffects" && oldX) inheritNavAccess(entry, oldX, true);
      if (!saved && definition.key === "socialkitAnalytics") {
        if (oldSocialKit) inheritNavAccess(entry, oldSocialKit);
        else if (!oldMixedAcl) inheritNavAccess(entry, sourceReports, true);
      }
      reports.items.push(entry);
    }
    // Existing data reports keep their former group AND item restrictions.
    for (const item of reports.items) {
      if (!INDEPENDENT_REPORTS.some(report => report.key === item.key)) inheritNavAccess(item, sourceReports);
    }
    delete reports.module;
    const analytics = reports.items.find(item => item.key === "socialAnalytics");
    if (analytics) analytics.label = "社媒效果分析";
    // Older releases could create a second group when the main one was absent.
    for (const group of groups) {
      if (!["socialkit_reports", "drama_reports", "moboreels_reports"].includes(group.key)) continue;
      for (const item of group.items || []) {
        if (reports.items.some(existing => existing.key === item.key)) continue;
        inheritNavAccess(item, group);
        reports.items.push(item);
      }
      group.items = [];
    }
    // Two views of the same report, with Mobo financial permission required on the AI tab.
    const effects = reports.items.find(item => item.key === "xMaterialEffects");
    if (effects) {
      reports.items = reports.items.filter(item => item.key !== "aiCutEffects" && item.view !== "aiCutEffects");
      reports.items.push({
        ...effects, key: "aiCutEffects", view: "aiCutEffects", label: "AI 素材社媒效果",
        description: "同期比较 MoboReels 的 AI 剪辑和其他素材", order: Number(effects.order || 40) + 1,
        href: INTERNAL_VIEW_HREFS.aiCutEffects,
        requiredModules: [...new Set([...(effects.requiredModules || []), "moboreels_report"])],
      });
    }
    return reports;
  }

  function normalizeNavConfig(config) {
    if (!Array.isArray(config)) return null;
    const normalized = cloneNav(config);
    if (!normalized.some(g => (g.items || []).some(i => i.key === "browserIdentities"))) {
      const target = normalized.find(g => g.key === BROWSER_GROUP.key);
      if (target) (target.items ||= []).push({...BROWSER_GROUP.items[0]});
      else normalized.push(cloneNav([BROWSER_GROUP])[0]);
    }
    const library = normalized.flatMap(g => g.items || []).find(i => i.key === "vividDramaLibrary");
    if (library?.label === "VividDrama 短剧库") library.label = "掌阅短剧库";
    if (!library) {
      const source = DEFAULT_NAV.find(g => g.key === "partner_libraries");
      let partner = normalized.find(g => g.key === source.key);
      if (!partner) {
        partner = {...source, items: []};
        normalized.push(partner);
      }
      (partner.items ||= []).push({...source.items.find(i => i.key === "vividDramaLibrary")});
    }
    const reports = consolidateReportNavigation(normalized);
    // DRAMA_PAY_RANK_NAV_V1
    if (!normalized.some(g => (g.items || []).some(i => i.key === "dramaPayRank"))) {
      const rankItem = {key:"dramaPayRank", label:"短剧付费 TOP100", kind:"page",
        href:"/drama-pay-rank.html", module:"drama_pay_rank", enabled:true, order:5};
      // In stored navigation this report inherits the data group's original ACL.
      const sourceGroup = config.find(group => group.key === "social_reports");
      if (sourceGroup) inheritNavAccess(rankItem, sourceGroup);
      reports.items.push(rankItem);
    }
    if (!normalized.some(group => (group.items || []).some(item => item.key === "pipelineMonitor"))) {
      normalized.unshift({ key: "pipeline_overview", label: "运行监测", order: 1,
        items: [{ key: "pipelineMonitor", label: "制作与发布监测", order: 1,
          description: "任务进度、服务器容量与制作发布效率", kind: "page",
          href: "/pipeline-monitor.html", enabled: true }] });
    }
    const editorDefault = DEFAULT_NAV.find(group => group.key === "video_editing");
    const missingEditorItems = editorDefault.items.filter(entry => !normalized.some(group =>
      Array.isArray(group?.items) && group.items.some(item => item?.key === entry.key)));
    if (missingEditorItems.length) {
      let editorGroup = normalized.find(group => group?.key === editorDefault.key);
      if (!editorGroup) {
        editorGroup = {...editorDefault, items: []};
        normalized.push(editorGroup);
      }
      if (!Array.isArray(editorGroup.items)) editorGroup.items = [];
      editorGroup.items.push(...missingEditorItems.map(item => ({...item})));
    }
    // Migrate both saved server navigation and cached legacy navigation.
    let assetItem;
    normalized.forEach(group => {
      group.items = (group.items || []).filter(item => {
        if (item.key === "aiImageDaily" || item.view === "aiImageDaily" ||
            String(item.href || "").split(/[?#]/, 1)[0] === "/ai-image-daily.html") return false;
        if (item.key !== "fbPostAdDelete") return true;
        assetItem = item;
        return false;
      });
    });
    let assetGroup = normalized.find(group => group.key === "meta_asset_delete");
    if (!assetGroup) {
      assetGroup = { key: "meta_asset_delete", label: "Meta 广告清理", order: 6, module: "fb_ad_asset_delete", items: [] };
      normalized.push(assetGroup);
    }
    assetGroup.module = "fb_ad_asset_delete";
    assetGroup.items.push(Object.assign({}, assetItem || {}, {
      key: "fbPostAdDelete", label: "Meta 剧集广告删除", kind: "page",
      description: "按产品和剧 ID 删除 Creative、Ad、Video",
      href: "/fb-post-ad-delete.html", module: "fb_ad_asset_delete", order: 10,
      enabled: !assetItem || assetItem.enabled !== false,
    }));
    let tiktokPlatform = normalized.find(group => group && group.key === "tiktok_platform");
    if (!tiktokPlatform) {
      tiktokPlatform = {
        key: "tiktok_platform",
        label: "TikTok 社媒",
        order: 35,
        module: "tt_posts",
        items: [],
      };
      normalized.push(tiktokPlatform);
    }
    if (!Array.isArray(tiktokPlatform.items)) tiktokPlatform.items = [];
    // Each TikTok feature has its own permission; preserve old item gates.
    if (tiktokPlatform.module === "tt_posts") {
      tiktokPlatform.items.forEach(item => { if (!item.module) item.module = "tt_posts"; });
      delete tiktokPlatform.module;
    }
    if (!tiktokPlatform.items.some(item => item && item.key === "ttAccounts")) {
      tiktokPlatform.items.push({
        key: "ttAccounts", label: "TikTok 账号授权", kind: "page",
        description: "登录并管理归属当前后台用户的 TikTok 账号",
        href: "/tt-accounts.html", module: "tt_accounts", order: 1,
        enabled: true, adminOnly: false,
      });
    }
    const xPlatform = normalized.find(group => group && group.key === "x_platform");
    let facebookPlatform = normalized.find(group => group && group.key === "facebook_platform");
    if (!facebookPlatform) {
      facebookPlatform = {
        key: "facebook_platform",
        label: "Facebook 社媒",
        order: 38,
        items: [],
      };
      normalized.push(facebookPlatform);
    }
    if (!Array.isArray(facebookPlatform.items)) facebookPlatform.items = [];
    // FB_VIDEO_PUBLISH_NAVIGATION_V1
    delete facebookPlatform.module;
    const fbVideoItems = [{"key": "fbPageManagement", "label": "Page 管理", "description": "设置 Page 剧语言和发布文案", "kind": "page", "href": "/fb-pages.html", "module": "fb_video_publish", "adminOnly": false, "enabled": true, "order": 30}, {"key": "fbVideoPublish", "label": "视频批量发布", "description": "按剧语言匹配素材与 Page", "kind": "page", "href": "/fb-video-publish.html", "module": "fb_video_publish", "adminOnly": false, "enabled": true, "order": 40}, {"key": "fbVideoPublishRecords", "label": "批量发布记录", "description": "查看批次、冻结文案和发布结果", "kind": "page", "href": "/fb-video-publish-records.html", "module": "fb_video_publish", "adminOnly": false, "enabled": true, "order": 50}];
    fbVideoItems.push({key: "fbPostMaterialPool", label: "FB Post 素材池", description: "按语言分配素材到 Page 组定时发布", kind: "page", href: "/fb-post-material-pool.html", module: "fb_video_publish", adminOnly: false, enabled: true, order: 45});
    fbVideoItems.forEach(item => {
      if (!facebookPlatform.items.some(existing => existing && existing.key === item.key)) facebookPlatform.items.push(item);
    });
    if (!facebookPlatform.items.some(item => item && item.key === "fbAutoPublishTemplates")) {
      facebookPlatform.items.push({
        key: "fbAutoPublishTemplates",
        label: "FB Page 自动发布模板",
        description: "按Page池维护视频选材和发布时间模板",
        kind: "page",
        href: "/fb-auto-publish-templates.html?v=20260820-list-only-v2",
        module: "fb_page_posts",
        adminOnly: false,
        enabled: true,
        order: 10,
      });
    }
    if (!facebookPlatform.items.some(item => item && item.key === "fbAutoPublishRuns")) {
      facebookPlatform.items.push({
        key: "fbAutoPublishRuns",
        label: "FB Page 发布记录",
        description: "查看Page冻结、跳过原因和Graph发布结果",
        kind: "page",
        href: "/fb-auto-publish-runs.html",
        module: "fb_page_posts",
        adminOnly: false,
        enabled: true,
        order: 20,
      });
    }
    if (xPlatform) {
      if (!Array.isArray(xPlatform.items)) xPlatform.items = [];
      TAG_PUBLISH_ITEMS.forEach(item => {
        if (!xPlatform.items.some(existing => existing && existing.key === item.key)) {
          xPlatform.items.push({ ...item });
        }
      });
      [
        { key: "xVideoPublish", label: "手动发布", description: "全部账号选材、配对与定时发布", href: "/x-video-publish.html", order: 23 },
        { key: "xVideoPublishRecords", label: "手动发布记录", description: "查看手动、素材池和 Excel 发布批次", href: "/x-video-publish.html?view=records", order: 24 },
      ].forEach(item => {
        if (!xPlatform.items.some(existing => existing && existing.key === item.key)) {
          xPlatform.items.push({ ...item, kind: "page", module: "x_accounts", adminOnly: false, enabled: true });
        }
      });
      xPlatform.items.forEach(item => {
        if (["xAccountList", "xVideoPublish", "xVideoPublishRecords"].includes(item?.key)) {
          item.module = "x_accounts"; item.adminOnly = false;
        }
      });
      const dramaPoolExists = xPlatform.items.some(item => item && item.key === "xPostDramaPool");
      if (!dramaPoolExists) {
        xPlatform.items.push({
          key: "xPostDramaPool",
          label: "Post短剧池",
          description: "按频道标签画像分配新剧并顺序续发",
          kind: "page",
          href: "/x-post-drama-pool.html",
          module: "x_accounts",
          adminOnly: false,
          enabled: true,
          order: 40,
        });
      }
      const postLogs = xPlatform.items.find(item => item && item.key === "xPostLogs");
      if (postLogs && Number(postLogs.order || 0) <= 40) postLogs.order = 50;
    }
    // Apply after the Meta cleanup migration so legacy saved/cached navigation
    // cannot resurrect retired groups or remove the independent cleanup page.
    const retiredGroups = new Set(["ad_control", "ad_control_v3", "ad_material", "ad_material_test"]);
    const retiredModules = new Set(["ad_control_center", "ad_control_v3", "ad_material_tasks", "ad_material_test"]);
    return normalized
      .filter(group => !retiredGroups.has(group.key) && !retiredModules.has(group.module) &&
        (!["socialkit_reports", "drama_reports", "moboreels_reports"].includes(group.key) || group.items.length))
      .map(group => Object.assign({}, group, {
        items: (group.items || []).filter(item => !retiredModules.has(item.module) && !retiredXItem(item)),
      }));
  }

  function readStoredConfig() {
    try {
      const raw = localStorage.getItem(CONFIG_CACHE_KEY);
      const cached = raw ? JSON.parse(raw) : null;
      if (!cached || !cached.updatedAt || cached.updatedAt + CONFIG_CACHE_TTL_MS <= Date.now()) {
        try { localStorage.removeItem(CONFIG_CACHE_KEY); } catch (storageError) {}
        return null;
      }
      return normalizeNavConfig(cached && cached.items);
    } catch (error) {
      try { localStorage.removeItem(CONFIG_CACHE_KEY); } catch (storageError) {}
      return null;
    }
  }

  function writeStoredConfig(config) {
    try {
      const items = normalizeNavConfig(config);
      if (!items) return;
      localStorage.setItem(CONFIG_CACHE_KEY, JSON.stringify({ items, updatedAt: Date.now() }));
    } catch (error) {}
  }

  function readStoredAuth() {
    try {
      const raw = localStorage.getItem(AUTH_CACHE_KEY);
      const cached = raw ? JSON.parse(raw) : null;
      if (!cached || cached.expiresAt <= Date.now()) return null;
      return cached.auth || null;
    } catch (error) {
      try { localStorage.removeItem(AUTH_CACHE_KEY); } catch (storageError) {}
      return null;
    }
  }

  function writeStoredAuth(auth) {
    if (!(auth && auth.authenticated && auth.user)) {
      try { localStorage.removeItem(AUTH_CACHE_KEY); } catch (error) {}
      return;
    }
    try {
      localStorage.setItem(AUTH_CACHE_KEY, JSON.stringify({
        auth,
        authenticated: true,
        user: auth.user,
        expiresAt: Date.now() + 6 * 60 * 60 * 1000,
      }));
    } catch (error) {}
  }

  function renderOptions(options) {
    const merged = Object.assign({}, options || {});
    if (!merged.auth) merged.auth = readStoredAuth() || {};
    else writeStoredAuth(merged.auth);
    return merged;
  }

  async function loadConfig() {
    if (navCache) return navCache;
    try {
      const response = await fetch("/navigation.json", { cache: "no-store", credentials: "same-origin" });
      if (!response.ok) throw new Error("navigation config request failed");
      const config = normalizeNavConfig(await response.json());
      if (!config) throw new Error("navigation config must be an array");
      navCache = config;
      writeStoredConfig(config);
    } catch (error) {
      navCache = readStoredConfig() || normalizeNavConfig(DEFAULT_NAV);
    }
    return navCache;
  }

  function itemLookup(config) {
    const lookup = Object.create(null);
    for (const group of config || []) {
      for (const item of group.items || []) {
        lookup[item.key] = item;
      }
    }
    return lookup;
  }

  // The source groups also define API permissions. Organize only the links that
  // passed the original group and item checks, including configured extensions.
  const SECTIONS = [
    ["pipeline_overview", "监测与巡检"],
    ["tiktok_platform", "TikTok 社媒"],
    ["facebook_platform", "Facebook 社媒"],
    ["x_platform", "X 社媒"],
    ["youtube_platform", "YouTube 社媒"],
    ["social_reports", "社媒运营报表"],
    ["material_reports", "素材效果报表"],
    ["partner_revenue", "合作方收益"],
    ["partner_libraries", "剧库与选剧"],
    ["production", "剧集与封面合成"],
    ["video_editing", "视频剪辑"],
    ["campaign_assets", "投放素材"],
    ["tools", "运营工具"],
    ["system", "系统设置"],
  ];
  const ITEM_SECTIONS = new Map([
    ["commentWatch", "pipeline_overview"], ["fbAdComments", "pipeline_overview"],
    ["xMaterialEffects", "material_reports"], ["aiCutEffects", "material_reports"],
    ["moboreelsReport", "partner_revenue"], ["netshortReport", "partner_revenue"],
    ["dramaAdCopy", "campaign_assets"],
    ["dramaPayRank", "partner_libraries"], ["moboreelsMediaAccounts", "tools"],
  ]);
  const GROUP_SECTIONS = new Map([
    ["drama", "production"], ["voiceover", "campaign_assets"],
    ["browser_tools", "tools"], ["meta_asset_delete", "tools"],
  ]);

  function sidebarSections(config, auth) {
    const sections = new Map(SECTIONS.map(([key, label]) => [key, {key, label, items: []}]));
    for (const group of sortItems(config)) {
      if (!visibleFor(auth, group)) continue;
      const items = sortItems(group.items).filter(item => visibleFor(auth, item) && !retiredShortcut(item));
      if (!items.length) continue;
      // The global pool inherits the channel list's existing module and visibility.
      const source = items.findIndex(item => item.key === "youtubeChannelList");
      if (source >= 0 && !items.some(item => item.key === "youtubeGlobalPool")) {
        items.splice(source+1,0,{key:"youtubeGlobalPool",kind:"page",label:"全局素材池",
          description:"按频道画像分配并预约发布",href:"/youtube-channels.html?pool=global"});
      }
      for (const item of items) {
        const key = ITEM_SECTIONS.get(item.key) || GROUP_SECTIONS.get(group.key) || group.key;
        if (!sections.has(key)) sections.set(key, {key, label: group.label, items: []});
        let label = item.label;
        if (item.key === "commentWatch" && label === "评论巡检") label = "社媒评论巡检";
        if (item.key === "clipBatches" && label === "制作任务") label = "剪辑制作任务";
        const parent = item.key === "youtubeGlobalPool" ? items[source] : null;
        const permissions = [group, item, parent].filter(Boolean);
        sections.get(key).items.push({
          ...item, label, href: navItemHref(item),
          sourceModules: [...new Set(permissions.flatMap(node => [node.module, ...(node.requiredModules || [])]).filter(Boolean))],
          sourceAdminOnly: permissions.some(node => node.adminOnly),
        });
      }
    }
    // Order across source groups only in the default sidebar, before saved layout overrides.
    sections.get("pipeline_overview").items.sort((a,b) => Number(b.key === "pipelineMonitor") - Number(a.key === "pipelineMonitor"));
    sections.get("campaign_assets").items.sort((a,b) => Number(b.key === "dramaAdCopy") - Number(a.key === "dramaAdCopy"));
    sections.get("tools").items.sort((a,b) => Number(a.key === "fbPostAdDelete") - Number(b.key === "fbPostAdDelete"));
    return [...sections.values()].filter(section => section.items.length);
  }

  // Saved preferences contain presentation and order only. Keep loadConfig()
  // as the feature/ACL catalog used by the separate user permission editor.
  const layoutCache = new Map();
  function layoutOwner(auth) {
    return JSON.stringify([auth.user?.tenant_key, auth.user?.user_id, !!auth.user?.is_admin]);
  }

  function rememberLayout(auth, data) {
    const owner = layoutOwner(auth);
    layoutCache.set(owner, Promise.resolve(data));
    try { sessionStorage.setItem("quickNavLayout:" + owner, JSON.stringify(data)); } catch {}
  }

  async function readLayout(auth) {
    if (!auth?.authenticated || !auth.user) return {layout: null};
    const owner = layoutOwner(auth);
    if (layoutCache.has(owner)) return layoutCache.get(owner);
    const request = (async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 4500);
      try {
        const response = await fetch("/api/ui/navigation-layout", {
          credentials: "same-origin", cache: "no-store", signal: controller.signal,
        });
        if (response.status === 401 || response.status === 403) return {layout: null, signedOut: true};
        if (!response.ok) throw new Error("导航布局暂不可用");
        const data = await response.json();
        if (layoutCache.get(owner) === request) rememberLayout(auth, data);
        return data;
      } catch (error) {
        console.warn("读取导航布局失败", error);
        let cached;
        try { cached = JSON.parse(sessionStorage.getItem("quickNavLayout:" + owner)); } catch {}
        return {layout: cached?.layout || null, warning: cached ? "布局暂未同步，显示上次菜单" : "布局暂未同步，显示默认菜单"};
      } finally {
        clearTimeout(timer);
      }
    })();
    layoutCache.set(owner, request);
    const data = await request;
    if ((data.warning || data.signedOut) && layoutCache.get(owner) === request) layoutCache.delete(owner);
    return data;
  }

  // Merge by stable feature key, never array index or URL. A missing feature
  // retains its saved slot and hidden state without becoming a live link.
  function mergeLayout(catalog, saved) {
    const groups = cloneNav(saved?.groups);
    const assigned = new Set(groups.flatMap(group => group.items.map(item => item.key)));
    const destinations = new Map(groups.map(group => [group.key, group]));
    for (const section of catalog) {
      for (const item of section.items) {
        if (assigned.has(item.key)) continue;
        let group = destinations.get(section.key);
        if (!group) {
          const key = saved ? "group_inbox" : section.key;
          group = destinations.get(key);
          if (!group) {
            group = {key, label: saved ? "新增功能" : section.label, items: []};
            groups.push(group);
            destinations.set(key, group);
          }
        }
        group.items.push({key: item.key});
        assigned.add(item.key);
      }
    }
    return {groups};
  }

  function validCustomLink(href) {
    if (!href || href.length > 4096 || /[\s\u0000-\u001f\u007f\\<>"]/.test(href) || !/^(?:\/(?!\/)|https?:\/\/)/i.test(href)) return false;
    try {
      const url = new URL(href, location.origin);
      if (url.username || url.password || !["http:", "https:"].includes(url.protocol)) return false;
      if (url.origin === location.origin &&
          (RETIRED_X_PAGES.has(url.pathname) || url.pathname === "/ai-image-daily.html")) return false;
      return !retiredShortcut({href});
    } catch { return false; }
  }

  function presentSections(config, auth, layout) {
    // Only this permission-filtered catalog can supply built-in destinations.
    const allowed = sidebarSections(config, auth);
    if (!layout) return allowed;
    const features = new Map(allowed.flatMap(g => g.items.map(item => [item.key, item])));
    const sections = [];
    for (const group of mergeLayout(allowed, layout).groups) {
      if (group.hidden || !visibleFor(auth, group)) continue;
      const items = [];
      for (const entry of group.items) {
        if (entry.hidden || !visibleFor(auth, entry)) continue;
        if (entry.custom) {
          if (validCustomLink(entry.href)) items.push({...entry, kind: "page"});
          continue;
        }
        const item = features.get(entry.key);
        if (!item) continue;
        items.push({...item, label: entry.label ?? item.label, description: entry.description ?? item.description});
      }
      if (items.length) sections.push({...group, items});
    }
    return sections;
  }

  // An editor must never save a partial catalog from a fallback or stale cache.
  async function editorCatalog(auth) {
    if (!auth?.user?.is_admin) throw new Error("需要管理员权限");
    const response = await fetch("/navigation.json", {cache: "no-store", credentials: "same-origin"});
    if (!response.ok) throw new Error("功能清单加载失败，请重试");
    const config = normalizeNavConfig(await response.json());
    if (!config) throw new Error("功能清单格式不正确");
    navCache = config;
    writeStoredConfig(config);
    return sidebarSections(config, auth);
  }

  function preview(container, auth, layout, activeKey) {
    injectStyle();
    container.classList.add("quick-nav-root");
    stateFor(container).requestedKey = activeKey;
    drawNav(container, navCache || [], {auth, onNavigate: () => {}}, {layout});
  }


  function renderItem(item) {
    const name = item.label;
    const description = item.description ? `<span>${escapeHtml(item.description)}</span>` : "";
    return `<a class="nav-item" data-quick-nav-key="${escapeHtml(item.key)}" data-quick-nav-view="${escapeHtml(item.view || "")}" href="${escapeHtml(navItemHref(item))}"><strong>${escapeHtml(name || "")}</strong>${description}</a>`;
  }

  function drawNav(container, config, options, preferences) {
    const state = stateFor(container);
    const sections = presentSections(config, preferences.signedOut ? {} : options.auth || {}, preferences.layout);
    container.innerHTML = sections.map(group => {
      const open = state.expanded.has(group.key);
      const key = escapeHtml(group.key);
      return `<div class="nav-group${open ? "" : " collapsed"}" data-quick-nav-group="${key}">
        <button class="nav-parent" type="button" aria-expanded="${open}" data-quick-nav-toggle="${key}">${escapeHtml(group.label)}</button>
        <div class="nav-children">${group.items.map(renderItem).join("")}</div>
      </div>`;
    }).join("");
    setActive(container, state.requestedKey);
    if (preferences.warning) {
      const notice = document.createElement("small");
      notice.textContent = preferences.warning;
      container.append(notice);
    }
    bindEvents(container, sections, options);
  }

  function setActive(container, activeKey) {
    activeKey = TAG_PAGE_ACTIVE_KEYS[window.location.pathname] || activeKey;
    const root = typeof container === "string" ? document.querySelector(container) : container;
    if (!root) return;
    root.querySelectorAll(".nav-item").forEach(item => {
      const active = item.dataset.quickNavKey === activeKey || (!!activeKey && item.dataset.quickNavView === activeKey);
      item.classList.toggle("active", active);
      if (active) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
    });
    const state = stateFor(root);
    // A page switch may arrive while the saved configuration is still loading.
    state.requestedKey = activeKey;
    const current = root.querySelector(".nav-item.active");
    const group = current?.closest(".nav-group");
    const key = current?.dataset.quickNavKey;
    const groupKey = group?.dataset.quickNavGroup;
    if (group && (key !== state.key || groupKey !== state.group)) {
      state.expanded.add(groupKey);
      group.classList.remove("collapsed");
      group.querySelector(".nav-parent").setAttribute("aria-expanded", "true");
    }
    state.key = key;
    state.group = groupKey;
  }

  function bindEvents(container, config, options) {
    container.onclick = event => {
      const toggle = event.target.closest("[data-quick-nav-toggle]");
      if (toggle && container.contains(toggle)) {
        const key = toggle.dataset.quickNavToggle || "";
        const collapsed = toggle.closest(".nav-group").classList.toggle("collapsed");
        const expanded = stateFor(container).expanded;
        if (collapsed) expanded.delete(key);
        else expanded.add(key);
        toggle.setAttribute("aria-expanded", String(!collapsed));
        return;
      }
      const link = event.target.closest("a.nav-item");
      if (!link || !container.contains(link) || typeof options.onNavigate !== "function") return;
      const items = itemLookup(config);
      const item = items[link.dataset.quickNavKey] || null;
      if (!item) return;
      event.preventDefault();
      options.onNavigate(item, event);
    };
  }

  async function render(options) {
    const container = typeof options.container === "string" ? document.querySelector(options.container) : options.container;
    if (!container) return;
    injectStyle();
    container.classList.add("quick-nav-root");
    const state = stateFor(container);
    state.requestedKey = options.activeKey;
    const request = Symbol();
    state.renderRequest = request;
    const resolved = renderOptions(options);
    const owner = layoutOwner(resolved.auth);
    if (state.owner !== owner) {
      container.replaceChildren();
      state.expanded.clear();
      state.key = state.group = undefined;
      state.owner = owner;
    }
    const [config, preferences] = await Promise.all([loadConfig(), readLayout(resolved.auth)]);
    if (state.renderRequest !== request) return;
    drawNav(container, config, resolved, preferences);
  }

  function clearCache() {
    navCache = null;
    layoutCache.clear();
    try { localStorage.removeItem(CONFIG_CACHE_KEY); } catch (error) {}
  }

  window.QuickNav = {
    render, loadConfig, clearCache, setActive,
    editor: {catalog: editorCatalog, mergeLayout, preview, rememberLayout, validCustomLink},
  };
})();
