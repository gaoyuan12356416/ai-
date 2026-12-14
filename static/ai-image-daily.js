(() => {
  'use strict';
  const root = 'https://advertising-1306474899.cos.ap-hongkong.myqcloud.com/codex-artifacts/html/ai-image-daily/';
  const $ = id => document.getElementById(id);
  let auth = {};
  let allowed = false;
  let generation = 0;
  let loadingTimer;
  function hideReport(message) {
    allowed = false;
    clearTimeout(loadingTimer);
    $('reportPanel').hidden = true;
    $('reportFrame').removeAttribute('src');
    $('openReport').removeAttribute('href');
    $('reportMessage').textContent = message;
    $('reportMessage').hidden = false;
  }
  let checkId = 0;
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
  function showReport() {
    if (!allowed) return;
    clearTimeout(loadingTimer);
    void reportDate();
    $('reportPanel').hidden = false;
    $('reportMessage').hidden = false;
    $('reportMessage').textContent = '正在打开日报…';
    $('openReport').href = root + 'index.html';
    $('reportFrame').src = root + 'index.html';
    loadingTimer = setTimeout(() => {
      if (!allowed) return;
      $('reportMessage').hidden = false;
      $('reportMessage').textContent = '日报加载较慢，可点击“刷新”重试，或使用“独立窗口查看”。';
    }, 20000);
  }
  async function initialize() {
    const current = ++generation;
    hideReport('正在核验报表权限…');
    try {
      const response = await fetch('/api/ui/topbar', {credentials:'same-origin',cache:'no-store'});
      if (!response.ok) throw new Error('登录状态读取失败，请刷新重试。');
      const payload = await response.json();
      if (current !== generation) return;
      auth = payload;
      UiTopbar.render({auth,userCard:'#userCard',authButton:'#authButton'});
      await QuickNav.render({container:'#quickNav',auth,activeKey:'aiImageDaily'});
      if (current !== generation) return;
      if (!auth.authenticated) { hideReport('请先使用飞书登录后台，再查看 AI 图片素材日报。'); return; }
      const user = auth.user || {};
      if (!user.is_admin && !user.permissions?.social_analytics) {
        hideReport('暂无数据报表权限，请联系管理员。'); return;
      }
      allowed = true;
      showReport();
    } catch (error) {
      if (current === generation) hideReport(error.message || '日报初始化失败，请刷新重试。');
    }
  }
  $('reportFrame').addEventListener('load', () => {
    if (!allowed || !$('reportFrame').getAttribute('src')) return;
    clearTimeout(loadingTimer);
    $('reportMessage').hidden = true;
  });
  $('latestReport').addEventListener('click', showReport);
  $('refreshPage').addEventListener('click', initialize);
  $('authButton').addEventListener('click', () => {
    ++generation;
    hideReport('正在处理登录状态…');
    void UiTopbar.handleAuthAction({auth});
  });
  void initialize();
})();
