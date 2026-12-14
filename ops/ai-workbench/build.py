"""Generate narrowly scoped changes from the verified nginx and application baseline."""
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
FILES = ['pipeline-monitor', 'ai-image-daily', 'social-analytics', 'fb-auto-publish-template',
         'fb-auto-publish-templates', 'tt-promotion-auto', 'x-account-list', 'screenshots']
SCRIPTS = FILES[:5] + ['pipeline-drain-diagnostics']
LAYOUT = dict(zip(FILES[3:], ['fb-edit','fb-list','tt','x','cover']))


def replace(s, a, b):
    if s.count(a) != 1:
        raise ValueError('unexpected baseline: '+a[:54])
    return s.replace(a,b)


def html(s, name):
    if name == 'pipeline-monitor':
        s = replace(s, '<div id="pmContent" hidden>', '''<div id="pmContent" hidden>
      <div id="aiWorkbench" hidden></div>
      <h2>制作与发布监测</h2>
      <p class="ao-scope">下方展示统一调度记录。新版 TikTok 自动发布独立运行，请在新版页面核对。各来源按自己的时间口径统计。</p>''')
        s = replace(s, '<h1>制作与发布监测</h1>', '<h1>我的工作台</h1>')
        s = replace(s, '查看各渠道任务进度、服务器容量与处理效率。', '常用功能、发布回执与任务进度')
        s = replace(s, '<title>制作与发布监测', '<title>我的工作台 · 制作与发布监测')
    if name == 'ai-image-daily':
        s = replace(s, '<div class="report-toolbar">', '''<div id="aoDate" role="status" class="ao-date">正在核对日报日期…</div>
      <div class="report-toolbar">''')
    if name in LAYOUT:
        s = re.sub(r'<body(\s[^>]*)?>', lambda m: m[0] if 'class=' in m[0] else
                   '<body class="ao-layout ao-'+LAYOUT[name]+'"'+(m[1] or '')+'>',s, count=1)
        if 'ao-layout' not in s:
            s = replace(s, '<body class="', '<body class="ao-layout ao-'+LAYOUT[name]+' ')
        if name != 'tt-promotion-auto':
            s = replace(s,'</body>', '<script src="/ai-focus.js?v=1214b"></script>\n</body>')
    if name != 'social-analytics':
        s = replace(s, '</head>', '<link rel="stylesheet" href="/ai-focus.css?v=1214b">\n</head>')
    if name in ('pipeline-monitor','ai-image-daily','fb-auto-publish-template'):
        s = replace(s, '<script src="/'+name+'.js', '<script src="/ai-workbench.js?v=1214c"></script>\n<script src="/'+name+'.js')
    for js in SCRIPTS:
        s = re.sub(r'(/'+re.escape(js)+r'\.js)(?:\?[^"]*)?"',r'\1?v=1214b"',s)
    if name == 'ai-image-daily':
        s = replace(s, '/ai-image-daily.js?v=1214b', '/ai-image-daily.js?v=1214c')
    return s


def script(s, name):
    if name == 'pipeline-monitor':
        s = replace(s, 'Promise.resolve(QuickNav.render(', 'const navReady = Promise.resolve(QuickNav.render(')
        s = replace(s, '$("pmGate").hidden = true;', '''navReady.then(() => window.AiWorkbench?.mount(auth));
      if (auth.user?.is_admin) window.dispatchEvent(new Event("pm-admin-ready"));
      $("pmGate").hidden = true;''')
    elif name == 'pipeline-drain-diagnostics':
        s = replace(s,'  let panel;', '  let panel, blocked = false, busy = false, timer;')
        s = replace(s,'  async function refresh() {\n    try {','''  async function refresh() {
    if (blocked || busy || document.hidden) return;
    clearTimeout(timer);
    busy = true;
    try {''')
        s = replace(s,'if (response.status === 401 || response.status === 403) return;',
                    'if (response.status === 401 || response.status === 403) { blocked = true; panel?.remove(); return; }')
        s = replace(s,'finally { window.setTimeout(refresh, 15000); }','''finally {
      busy = false;
      if (!blocked && !document.hidden) timer = window.setTimeout(refresh, 15000);
    }''')
        s = replace(s,'\n  refresh();\n', '''
  window.addEventListener("pm-admin-ready", () => {
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) clearTimeout(timer);
      else refresh();
    });
    refresh();
  }, {once:true});
''')
    elif name == 'ai-image-daily':
        s = replace(s,"  function showReport() {",'''  let checkId = 0;
  async function reportDate() {
    const seq = ++checkId, el = $("aoDate");
    el.textContent = "正在核对日报日期…";
    el.className = "ao-date";
    try {
      const data = await window.AiWorkbench.get("report-date");
      if (seq !== checkId || !allowed) return;
      if (window.AiWorkbench.stale(data) || !data.date) throw new Error();
      el.classList.toggle("warning", data.lag > 0);
      el.textContent = "已发布数据日 " + data.date + " · 应到 " + data.expected +
        (data.lag ? " · 落后 " + data.lag + " 天" : " · 已覆盖应到日") +
        (data.publishedBj ? " · 北京时间 " + data.publishedBj + " 发布" : "");
    } catch (err) {
      if (seq !== checkId || !allowed) return;
      if ([401,403].includes(err.status)) { hideReport("登录或报表权限已变化，请刷新。"); return; }
      el.classList.add("warning");
      el.textContent = "暂时无法确认更新时间，请核对报表内的数据日期。";
    }
  }
  function showReport() {''')
        s = replace(s,"    $('reportPanel').hidden = false;", "    void reportDate();\n    $('reportPanel').hidden = false;")
        s = s.replace("正在打开最新日报…","正在打开日报…")
    elif name == 'social-analytics':
        s = replace(s,'  function clearReport() {', '''  let shownQuery = "", retained = false;
  function clearReport() {
    shownQuery = ""; retained = false;''')
        s = replace(s,'const usable = allowed && !!report && !busy && !dirty;',
                    'const usable = allowed && !!report && !busy && !dirty && !retained;')
        s = replace(s,'if (!report || !allowed || busy || dirty || exporting) return;',
                    'if (!report || !allowed || busy || dirty || exporting || retained) return;')
        s = replace(s, "    clearReport(); message('正在查询报表，请稍候…');", '''    const keep = !!report && allowed && shownQuery === query.toString() && !initial;
    if (keep) {
      updateControls();
      message("正在更新，当前显示上次成功结果…");
    } else {
      clearReport(); message("正在查询报表，请稍候…");
    }''')
        s = replace(s,'report = validateReport(result); busy = false;', '''report = validateReport(result); busy = false;
      retained = false; shownQuery = query.toString();''')
        s = replace(s, "      else { clearReport(); message(error.message || '数据读取失败，请重试。','error'); }",
                    '''      else if (keep && report && !dirty) {
        retained = true;
        message("更新失败，保留相同筛选下的上次结果。导出已暂停，请点击刷新重试。", "error");
      } else { clearReport(); message(error.message || "数据读取失败，请重试。","error"); }''')
    elif name == 'fb-auto-publish-template':
        s = replace(s, '    onReady: async () => {','    onReady: async auth => {')
        s = replace(s,'          hydrateTemplate(item);','''          hydrateTemplate(item);
          if (auth.user?.is_admin) void window.AiWorkbench?.preview(templateId, ui.templateVersion(item));''')
        s = replace(s,'      window.location.href = "/fb-auto-publish-templates.html";',
                    '      unsaved = false;\n      window.location.href = "/fb-auto-publish-templates.html";')
        s = replace(s,'  function bindEvents() {','''  let unsaved = false;
  function bindEvents() {
    const form = ui.byId("templateForm");
    for (const event of ["input","change"]) form.addEventListener(event, e => {
      if (state.templateReady && !e.target.closest(".ao-preview")) unsaved = true;
    });
    window.addEventListener("beforeunload", event => {
      if (unsaved) { event.preventDefault(); event.returnValue = ""; }
    });''')
        s = replace(s, 'ui.byId("resetForm").addEventListener("click", () => window.location.reload());','''ui.byId("resetForm").addEventListener("click", () => {
      if (unsaved && !window.confirm("放弃这次未保存的编辑，恢复已保存的模板？")) return;
      unsaved = false;
      window.location.reload();
    });''')
    elif name == 'fb-auto-publish-templates':
        start = s.index("      '<button class=\"button small danger\" type=\"button\" data-action=\"delete\"")
        end = s.index('      "</div></td>",',start)
        lines = s[start:end].splitlines()
        if len(lines) != 5 or '记录' not in lines[-1]:
            raise ValueError('FB actions changed')
        s = s[:start] + '\n'.join([lines[-1],lines[1],
            '''      '<details class="ao-more"><summary>更多操作</summary><div>',''',
            *lines[2:4],lines[0],'''      '</div></details>',''','']) + s[end:]
    return s


def build(base, out):
    out.mkdir(exist_ok=True,parents=True)
    records = {}
    for name in [p.name for p in (HERE/'static').iterdir() if p.is_file()] + [
            key+'.html' for key in FILES] + [key+'.js' for key in SCRIPTS]:
        old = base/name
        custom = HERE/'static'/name
        if custom.exists():
            content = custom.read_bytes()
            before = None
        else:
            before = sha256(old.read_bytes()).hexdigest()
            fn = html if name.endswith('.html') else script
            content = fn(old.read_text(encoding='utf8'),old.stem).encode()
        (out/name).write_bytes(content)
        records[name] = [before, sha256(content).hexdigest()]
    return records


if __name__ == '__main__':
    result = build(Path(sys.argv[1]),Path(sys.argv[2]))
    print(json.dumps(result,sort_keys=True,indent=2))
