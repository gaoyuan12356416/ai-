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
      {key:"vividDramaLibrary",label:"VividDrama 短剧库",order:40,href:"/vividdrama-library.html",module:"vividdrama_library",enabled:true}]},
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
  const expandedGroups = new Set();
  const activeKeys = new WeakMap();

  function injectStyle() {
    if (styleInjected) return;
    styleInjected = true;
    const style = document.createElement("style");
    style.textContent = `
      .quick-nav-root {
        display: grid; align-content: start; grid-template-columns: minmax(0,1fr);
        gap: 5px; color: #edf3ff; min-width: 0;
      }
      .quick-nav-root *, .quick-nav-root *::after { box-sizing: border-box; }
      .quick-nav-root [hidden] { display: none !important; }
      .quick-nav-root .qn-search {
        position: relative; display: flex; align-items: center; margin: 0 0 9px;
        color: #acbfdc;
      }
      .quick-nav-root .qn-search svg { position: absolute; left: 12px; pointer-events: none; }
      .quick-nav-root .qn-search input {
        display: block; width: 100%; min-width: 0; height: 38px; margin: 0;
        border-radius: 9px; border: 1px solid rgba(192,211,249,.21);
        padding: 6px 10px 6px 37px; font: inherit; font-size: 14px;
        color-scheme: dark; background: rgba(0,10,32,.18); color: #fff;
      }
      .quick-nav-root .qn-search input::placeholder { color: #acbfdc; }
      .quick-nav-root :is(button,a,input):focus-visible {
        outline: 2px solid #91bcff; outline-offset: -2px;
      }
      .quick-nav-root .nav-group {
        display: grid; grid-template-columns: minmax(0,1fr); gap: 0;
        border-radius: 11px; padding: 0; background: rgba(255,255,255,.055);
      }
      .quick-nav-root .nav-group.collapsed { background: transparent; }
      .quick-nav-root .nav-group.qn-divider { margin-top: 14px; position: relative; }
      .quick-nav-root .qn-divider::before {
        content: ""; position: absolute; top: -10px; left: 8px; right: 8px;
        height: 1px; background: rgba(188,209,243,.15);
      }
      .quick-nav-root .nav-parent {
        width: 100%; min-height: 44px; border: 0; background: transparent;
        display: flex; align-items: center; justify-content: start; gap: 11px;
        color: #e5edfc; font: inherit; font-size: 15px; font-weight: 600;
        padding: 9px 12px; cursor: pointer; border-radius: 10px; text-align: left;
      }
      .quick-nav-root .nav-parent svg { flex: none; color: #a1b9dd; }
      .quick-nav-root .nav-parent:hover, .quick-nav-root .nav-item:hover {
        background: rgba(187,209,255,.1); color: #fff;
      }
      .quick-nav-root .nav-group:has(.nav-item.active) .nav-parent svg { color: #83b5ff; }
      .quick-nav-root .collapsed:has(.nav-item.active) .nav-parent {
        background: rgba(73,135,255,.18); color: #fff;
      }
      .quick-nav-root .nav-parent::after {
        content: ""; width: 7px; height: 7px; margin: 0 4px 3px auto;
        border-right: 1.7px solid #a9bcda; border-bottom: 1.7px solid #a9bcda;
        transform: rotate(45deg); transition: transform .15s ease;
      }
      .quick-nav-root .nav-group.collapsed .nav-parent::after { transform: rotate(-45deg); margin-bottom: 0; }
      .quick-nav-root .nav-children { display: grid; gap: 2px; padding: 0 6px 6px; }
      .quick-nav-root .nav-group.collapsed .nav-children { display: none; }
      .quick-nav-root .nav-item {
        display: flex; align-items: center; gap: 10px; min-height: 36px;
        width: 100%; padding: 8px 8px 8px 13px; color: #ccdaf0; text-decoration: none;
        background: transparent; cursor: pointer; text-align: left; border-radius: 7px;
      }
      .quick-nav-root .nav-item::before {
        content: ""; width: 4px; height: 4px; border-radius: 50%; flex: none;
        background: #8199bc;
      }
      .quick-nav-root .nav-item.active { background: #285fd5; color: white; }
      .quick-nav-root .nav-item.active::before { background: #fff; }
      .quick-nav-root .nav-item strong { font-size: 14px; line-height: 1.4; font-weight: 500; overflow-wrap: anywhere; }
      .quick-nav-root .nav-item.active strong { font-weight: 600; }
      .quick-nav-root .qn-platforms {
        display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 4px;
        margin: 0 3px 6px;
      }
      .quick-nav-root .qn-platforms button {
        padding: 7px 2px; border: 1px solid transparent; border-radius: 7px;
        background: rgba(0,12,38,.28); color: #c9d7f0; cursor: pointer;
        font: inherit; font-size: 13px; font-weight: 600; text-align: center;
      }
      .quick-nav-root .qn-platforms button:hover { background: rgba(170,200,255,.14); }
      .quick-nav-root .qn-platforms button[aria-pressed="true"] {
        background: #28477b; color: #fff; border-color: #699fff;
      }
      .quick-nav-root .qn-platform { display: grid; gap: 2px; }
      .quick-nav-root .qn-caption, .quick-nav-root .qn-empty {
        font-size: 13px; color: #abc4ea; padding: 6px 12px;
      }
      .quick-nav-root .qn-caption { display: none; font-weight: 600; }
      .quick-nav-root .nav-children > .qn-platform:only-child .qn-caption,
      .quick-nav-root.qn-filtering .qn-caption { display: block; }
      .quick-nav-root.qn-filtering .nav-group .nav-children { display: grid; }
      .quick-nav-root.qn-filtering .nav-parent { opacity: 1; cursor: default; background: none; }
      .quick-nav-root.qn-filtering .nav-parent::after, .quick-nav-root.qn-filtering .qn-platforms { display: none; }
      @media (pointer: coarse) {
        .quick-nav-root .nav-item, .quick-nav-root .qn-platforms button { min-height: 43px; }
      }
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
    if (!normalized.some(g => (g.items || []).some(i => i.key === "vividDramaLibrary"))) {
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
    const lookup = {};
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
    ["pipeline_overview", "监测与巡检", "M3 12h4l3-8 4 16 3-8h4"],
    ["publishing", "社媒发布", "M21 3 3 10l8 3 3 8 7-18ZM11 13 21 3"],
    ["social_reports", "数据报表", "M4 4v16h17M9 15v-4m5 4V5m5 10V8"],
    ["partner_libraries", "剧库与选剧", "M3 5h14v14H3zM21 6v12M9 9l4 3-4 3z"],
    ["production", "素材制作", "M3 5h18v14H3zM3 10h18M9 5l-3 5m9-5-3 5m9-5-3 5"],
    ["tools", "运营工具", "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 17h6m-3-3v6"],
    ["system", "系统设置", "M4 7h3m4 0h9M4 17h9m4 0h3M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0m6 10a2 2 0 1 0 4 0 2 2 0 1 0-4 0"],
  ];
  const PLATFORMS = new Map([
    ["tiktok_platform", ["TikTok", "TT"]],
    ["facebook_platform", ["Facebook", "FB"]],
    ["x_platform", ["X"]],
    ["youtube_platform", ["YouTube", "YT"]],
  ]);
  const ITEM_SECTIONS = new Map([
    ["commentWatch", "pipeline_overview"], ["fbAdComments", "pipeline_overview"],
    ["dramaPayRank", "partner_libraries"], ["moboreelsMediaAccounts", "tools"],
  ]);
  const GROUP_SECTIONS = new Map([
    ["drama", "production"], ["voiceover", "production"], ["video_editing", "production"],
    ["browser_tools", "tools"], ["meta_asset_delete", "tools"],
  ]);

  function sidebarSections(config, auth) {
    const sections = new Map(SECTIONS.map(([key, label, icon]) =>
      [key, {key, label, icon, items: [], platforms: []}]));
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
      const platform = PLATFORMS.get(group.key);
      if (platform) {
        sections.get("publishing").platforms.push({key: group.key, label: platform[0], items, aliases: [group.label, ...platform]});
        continue;
      }
      for (const item of items) {
        const key = ITEM_SECTIONS.get(item.key) || GROUP_SECTIONS.get(group.key) || group.key;
        if (!sections.has(key)) sections.set(key, {key, label: group.label, items: [], platforms: []});
        sections.get(key).items.push({...item, sourceLabel: group.label});
      }
    }
    // Keep monitoring and browser access ahead of occasional cleanup tasks.
    sections.get("pipeline_overview").items.sort((a,b) => Number(b.key === "pipelineMonitor") - Number(a.key === "pipelineMonitor"));
    const toolOrder = new Map([["browserIdentities", -1], ["fbPostAdDelete", 1]]);
    sections.get("tools").items.sort((a,b) => (toolOrder.get(a.key) || 0) - (toolOrder.get(b.key) || 0));
    return [...sections.values()].filter(section => section.items.length || section.platforms.length);
  }

  function navIcon(path) {
    return `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
  }

  function renderItem(item, section, platform) {
    let name = item.label;
    if (item.key === "commentWatch" && name === "评论巡检") name = "社媒评论巡检";
    if (item.key === "clipBatches" && name === "制作任务") name = "剪辑制作任务";
    const aliases = [section.label, item.sourceLabel, ...(platform?.aliases || [])].join(" ");
    // Keep the description searchable from both the sidebar and the workbench.
    const description = item.description ? `<span hidden>${escapeHtml(item.description)}</span>` : "";
    return `<a class="nav-item" data-quick-nav-key="${escapeHtml(item.key)}" data-quick-nav-view="${escapeHtml(item.view)}"
      data-qn-aliases="${escapeHtml(aliases)}" href="${escapeHtml(navItemHref(item))}" title="${escapeHtml(item.description || name)}">
      <strong>${escapeHtml(name)}</strong>${description}</a>`;
  }

  function renderPlatforms(section) {
    const { platforms } = section;
    if (!platforms.length) return "";
    const buttons = platforms.map(p =>
      `<button type="button" data-qn-switch="${p.key}">${p.label}</button>`).join("");
    const panels = platforms.map(p => `<div class="qn-platform" data-qn-platform="${p.key}">
        <div class="qn-caption">${p.label}</div>${p.items.map(item => renderItem(item, section, p)).join("")}
      </div>`).join("");
    return (platforms.length > 1 ? `<div class="qn-platforms" role="group" aria-label="选择平台">${buttons}</div>` : "") + panels;
  }

  function buildNavHtml(config, options) {
    const groups = sidebarSections(config, options.auth || {});
    const divider = groups.find(group => group.key === "tools" || group.key === "system");
    return groups.map(group => {
      const open = expandedGroups.has(group.key);
      const key = escapeHtml(group.key);
      const icon = group.icon || "M4 6h16M4 12h16M4 18h16";
      return `<div class="nav-group${open ? "" : " collapsed"}${group === divider ? " qn-divider" : ""}" data-quick-nav-group="${key}">
        <button class="nav-parent" type="button" aria-expanded="${open}" data-quick-nav-toggle="${key}">${navIcon(icon)}${escapeHtml(group.label)}</button>
        <div class="nav-children">${renderPlatforms(group)}${group.items.map(item => renderItem(item, group)).join("")}</div>
      </div>`;
    }).join("");
  }

  function showPlatform(root, key) {
    const panels = [...root.querySelectorAll("[data-qn-platform]")];
    if (!panels.length) return;
    if (!panels.some(panel => panel.dataset.qnPlatform === key)) key = panels[0].dataset.qnPlatform;
    root.dataset.qnSelected = key;
    panels.forEach(panel => { panel.hidden = panel.dataset.qnPlatform !== key; });
    root.querySelectorAll("[data-qn-switch]").forEach(button => {
      button.setAttribute("aria-pressed", String(button.dataset.qnSwitch === key));
    });
  }

  function filterNav(root) {
    const words = root.querySelector(".qn-search input").value.trim().toLowerCase()
      .replace(/^(tiktok|facebook|youtube|tt|fb|yt|x)(?=[\u4e00-\u9fff])/, "$1 ")
      .split(/\s+/).filter(Boolean);
    const filtering = words.length > 0;
    root.classList.toggle("qn-filtering", filtering);
    root.querySelectorAll(".nav-item").forEach(link => {
      const text = (link.dataset.qnAliases + " " + link.textContent).toLowerCase();
      link.hidden = !words.every(word => text.includes(word));
    });
    root.querySelectorAll("[data-qn-platform]").forEach(panel => {
      panel.hidden = filtering ? !panel.querySelector(".nav-item:not([hidden])") : panel.dataset.qnPlatform !== root.dataset.qnSelected;
    });
    root.querySelectorAll(".nav-group").forEach(group => {
      group.hidden = filtering && !group.querySelector(".nav-item:not([hidden])");
      const button = group.querySelector(".nav-parent");
      button.disabled = filtering;
      button.setAttribute("aria-expanded", String(filtering || !group.classList.contains("collapsed")));
    });
    root.querySelector(".qn-empty").hidden = !!root.querySelector(".nav-item:not([hidden])");
  }

  function drawNav(container, config, options) {
    let search = container.querySelector(".qn-search input");
    if (!search) {
      container.innerHTML = `<label class="qn-search">${navIcon("M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6")}
        <input type="search" placeholder="搜索功能或平台" aria-label="搜索功能或平台" autocomplete="off"></label>
        <div class="qn-empty" role="status" hidden>没有匹配的功能</div>`;
      search = container.querySelector(".qn-search input");
      search.oninput = () => filterNav(container);
      search.onkeydown = event => {
        if (event.key === "Enter" && !event.isComposing && search.value.trim()) {
          event.preventDefault();
          container.querySelector(".nav-item:not([hidden])")?.click();
        }
      };
    }
    container.querySelectorAll(".nav-group").forEach(group => group.remove());
    container.insertAdjacentHTML("beforeend", buildNavHtml(config, options));
    setActive(container, options.activeKey);
    bindEvents(container, config, options);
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
    const current = root.querySelector(".nav-item.active");
    const activeGroup = current?.closest(".nav-group");
    const previous = activeKeys.get(root);
    const platform = current?.closest("[data-qn-platform]")?.dataset.qnPlatform;
    showPlatform(root, previous?.key === activeKey ? root.dataset.qnSelected : platform || root.dataset.qnSelected);
    if (activeGroup) {
      const groupKey = activeGroup.dataset.quickNavGroup;
      if (!previous || previous.key !== activeKey || previous.group !== groupKey) {
        expandedGroups.add(groupKey);
        activeGroup.classList.remove("collapsed");
      }
      activeKeys.set(root, { key: activeKey, group: groupKey });
    } else {
      activeKeys.delete(root);
    }
    if (root.querySelector(".qn-search input")) filterNav(root);
  }

  function bindEvents(container, config, options) {
    container.onclick = event => {
      const selector = event.target.closest("[data-qn-switch]");
      if (selector) {
        showPlatform(container, selector.dataset.qnSwitch);
        return;
      }
      const toggle = event.target.closest("[data-quick-nav-toggle]");
      if (toggle && container.contains(toggle)) {
        const key = toggle.dataset.quickNavToggle || "";
        const collapsed = toggle.closest(".nav-group").classList.toggle("collapsed");
        if (collapsed) expandedGroups.delete(key);
        else expandedGroups.add(key);
        toggle.setAttribute("aria-expanded", String(!collapsed));
        return;
      }
      const link = event.target.closest("a.nav-item");
      if (!link || !container.contains(link)) return;
      const search = container.querySelector(".qn-search input");
      if (search.value && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
        search.value = "";
        filterNav(container);
      }
      if (typeof options.onNavigate !== "function") return;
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
    const initialOptions = renderOptions(options);
    const initialConfig = navCache || readStoredConfig() || normalizeNavConfig(DEFAULT_NAV);
    drawNav(container, initialConfig, initialOptions);
    const config = await loadConfig();
    const finalOptions = renderOptions(options);
    drawNav(container, config, finalOptions);
  }

  function clearCache() {
    navCache = null;
    try { localStorage.removeItem(CONFIG_CACHE_KEY); } catch (error) {}
  }

  window.QuickNav = { render, loadConfig, clearCache, setActive };
})();
