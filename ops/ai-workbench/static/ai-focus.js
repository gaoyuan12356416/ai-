(() => {
  "use strict";
  const body = document.body, side = document.querySelector("aside.sidebar"), main = document.querySelector("main.main");
  function button(text, cls) {
    const b = document.createElement("button");
    b.type = "button"; b.className = cls; b.textContent = text; return b;
  }
  if (side && main && !document.getElementById("nav-toggle")) {
    const open = button("☰  后台导航", "ao-menu"), close = button("收起导航", "ao-dismiss");
    const background = button("", "ao-shade");
    background.tabIndex = -1;
    background.setAttribute("aria-hidden", "true");
    if (!side.id) side.id = "aoSidebar";
    open.setAttribute("aria-controls",side.id);
    open.setAttribute("aria-expanded","false");
    const mobile = matchMedia("(max-width:900px)");
    function show(value) {
      body.classList.toggle("ao-open",value);
      open.setAttribute("aria-expanded",String(value));
      main.inert = value;
      (value ? close : open).focus({preventScroll:true});
    }
    open.onclick = () => show(true);
    close.onclick = background.onclick = () => show(false);
    document.addEventListener("keydown", e => { if (e.key === "Escape" && body.classList.contains("ao-open")) show(false); });
    mobile.addEventListener("change", () => { if (!mobile.matches && main.inert) show(false); });
    side.prepend(close); main.prepend(open); body.append(background);
    body.classList.add("ao-drawer");
  }
  const account = document.getElementById("accountRows")?.closest(".table-wrap");
  if (account && body.classList.contains("ao-x")) {
    const metrics = document.querySelector(".operating-summary");
    if (metrics) {
      const fold = document.createElement("details"), label = document.createElement("summary");
      fold.className = "ao-fold"; label.textContent = "查看 API 余额与收入统计更新时间";
      metrics.before(fold); fold.append(label,metrics);
    }
    const bar = document.createElement("div");
    bar.className = "ao-switch";
    const compact = button("账号与发布", ""), full = button("全部列与收入画像", "");
    function setMode(simple) {
      account.classList.toggle("ao-account",simple);
      compact.setAttribute("aria-pressed",String(simple)); full.setAttribute("aria-pressed",String(!simple));
      account.scrollLeft = 0;
    }
    compact.onclick = () => setMode(true);
    full.onclick = () => setMode(false);
    bar.append(compact,full); account.before(bar); setMode(true);
  }
})();
