"use strict";
const byId = (id) => document.getElementById(id);
const base = document.body.dataset.base;
const visibility = {
  PUBLIC_TO_EVERYONE: "所有人",
  MUTUAL_FOLLOW_FRIENDS: "互关好友",
  FOLLOWER_OF_CREATOR: "关注者",
  SELF_ONLY: "仅自己",
};
const states = {
  INITIALIZING: "正在初始化",
  INIT_UNCONFIRMED: "初始化结果待核对",
  INIT_REJECTED: "TikTok 已拒绝初始化",
  UPLOAD_BLOCKED: "已初始化，上传未开始",
  UPLOADING: "上传中",
  PROCESSING: "TikTok 处理中",
  PROCESSING_UPLOAD: "TikTok 正在接收",
  PROCESSING_DOWNLOAD: "TikTok 正在处理",
  PUBLISH_COMPLETE: "TikTok 已确认发布",
  TRANSFER_UNCONFIRMED: "分片接收结果待核对",
  FAILED: "TikTok 已报告失败",
};
const accountRows = new Map();
let me = {},
  objectURL = "",
  busy = false,
  epoch = 0,
  poll = 0;
function message(s) {
  byId("notice").textContent = s;
}
function guard(fn) {
  return async (e) => {
    try {
      await fn(e);
    } catch (err) {
      message(err.message);
    }
  };
}
async function api(path, body) {
  const opt =
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Studio-Request": "1",
          },
          body: JSON.stringify(body),
        };
  const res = await fetch(base + "api/" + path, opt);
  const result = await res.json();
  if (!res.ok) throw Error(result.message || "请求失败");
  return result;
}
function element(tag, text, css) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (css) el.className = css;
  return el;
}
function checkbox(parent, label) {
  const wrap = element("label", "", "check"),
    input = element("input");
  input.type = "checkbox";
  wrap.append(input, document.createTextNode(label));
  parent.append(wrap);
  return input;
}
function button(parent, text, run) {
  const b = element("button", text);
  b.type = "button";
  b.onclick = guard(run);
  parent.append(b);
  return b;
}
function file() {
  return byId("files").files[Number(byId("material").value)] || null;
}
function chosen() {
  return Array.from(accountRows.values()).filter((row) => row.pick.checked);
}
function updated() {
  byId("consent").checked = false;
  validate();
}
function validate() {
  const rows = chosen(),
    duration = byId("preview").duration;
  const ok = rows.every(
    (r) =>
      r.info &&
      r.privacy.value &&
      !r.privacy.selectedOptions[0].disabled &&
      duration <= r.info.max_video_post_duration_sec &&
      (!r.commercial.checked || r.own.checked || r.branded.checked),
  );
  byId("brandPolicy").hidden = !rows.some((r) => r.branded?.checked);
  byId("send").disabled =
    busy ||
    !me.name ||
    !rows.length ||
    !file() ||
    !Number.isFinite(duration) ||
    duration <= 0 ||
    !ok ||
    !byId("consent").checked;
  byId("send").textContent = rows.length
    ? "发布到所选的 " + rows.length + " 个账号"
    : "发布到所选账号";
}
function displayFile() {
  const video = byId("preview"),
    f = file();
  video.removeAttribute("src");
  video.load();
  if (objectURL) URL.revokeObjectURL(objectURL);
  objectURL = "";
  video.hidden = !f;
  byId("mediaInfo").textContent = f
    ? "正在读取视频时长…"
    : "选好的视频可以在本机预览。";
  if (f) {
    objectURL = URL.createObjectURL(f);
    video.src = objectURL;
  }
  updated();
}
byId("files").onchange = () => {
  const files = Array.from(byId("files").files);
  byId("material").replaceChildren(
    ...(files.length
      ? files.map((f, i) => new Option(f.name, String(i)))
      : [new Option("请选择视频", "")]),
  );
  displayFile();
};
byId("material").onchange = displayFile;
byId("preview").onloadedmetadata = () => {
  const seconds = byId("preview").duration;
  byId("mediaInfo").textContent = Number.isFinite(seconds)
    ? "视频时长 " +
      Math.floor(seconds / 60) +
      " 分 " +
      (seconds % 60).toFixed(1) +
      " 秒"
    : "无法读取视频时长。";
  validate();
};
byId("preview").onerror = () => {
  if (file())
    byId("mediaInfo").textContent =
      "浏览器无法预览此素材，请选择可播放的视频。";
  validate();
};
byId("auth").onsubmit = guard(async (e) => {
  e.preventDefault();
  const mode = e.submitter?.value || "login";
  await api("auth/" + mode, {
    name: byId("name").value,
    password: byId("password").value,
    terms: byId("terms").checked,
  });
  byId("password").value = "";
  location.assign(base);
});
byId("logout").onclick = guard(async () => {
  await api("auth/logout", {});
  location.assign(base);
});
byId("connect").onclick = guard(async () => {
  const r = await api("connect", {});
  location.assign(r.url);
});
byId("saveCaption").onclick = guard(async () => {
  await api("captions", { text: byId("caption").value });
  await captions();
  message("已保存到你的文案库。");
});
byId("library").onchange = () => {
  byId("caption").value = byId("library").value;
  updated();
};
byId("caption").oninput = updated;
byId("consent").onchange = validate;
async function captions() {
  const rows = await api("captions");
  byId("library").replaceChildren(
    new Option("自行填写文案", ""),
    ...rows.map((x) => new Option(x.text, x.text)),
  );
}
async function loadSettings(r) {
  const ticket = ++r.ticket;
  r.info = null;
  r.options.replaceChildren();
  updated();
  if (!r.pick.checked) return;
  r.options.textContent = "正在向 TikTok 读取账号设置…";
  try {
    const data = await api("accounts/" + r.id + "/info");
    if (r.ticket !== ticket || !r.pick.checked) return;
    r.info = data;
    r.label.textContent =
      data.creator_nickname + " (@" + data.creator_username + ")";
    r.options.replaceChildren(
      element(
        "p",
        "本账号最长可发 " + data.max_video_post_duration_sec + " 秒。",
      ),
    );
    const visLabel = element("label", "谁可以观看"),
      select = element("select");
    visLabel.append(select);
    r.options.append(visLabel);
    r.privacy = select;
    select.add(new Option("请选择观看范围", ""));
    for (const value of data.privacy_level_options) {
      const option = new Option(visibility[value] || value, value);
      option.disabled = me.private_only && value !== "SELF_ONLY";
      select.add(option);
    }
    select.value = "";
    for (const [key, label] of [
      ["comment", "允许评论"],
      ["duet", "允许合拍"],
      ["stitch", "允许拼接"],
    ]) {
      r[key] = checkbox(r.options, label);
      r[key].disabled = data[key + "_disabled"];
    }
    r.aigc = checkbox(r.options, "标记为 AI 生成内容");
    r.commercial = checkbox(r.options, "此内容推广品牌、商品或服务");
    const disclosures = element("div");
    r.options.append(disclosures);
    disclosures.hidden = true;
    r.own = checkbox(disclosures, "自己的品牌");
    r.branded = checkbox(disclosures, "第三方品牌合作");
    const notice = element("p");
    disclosures.append(notice);
    function disclosuresChanged() {
      if (!r.commercial.checked) {
        r.own.checked = false;
        r.branded.checked = false;
      }
      disclosures.hidden = !r.commercial.checked;
      const commercialPrivacy = ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS"];
      r.branded.disabled = Boolean(
        select.value && !commercialPrivacy.includes(select.value),
      );
      Array.from(select.options).forEach((o) => {
        if (o.value)
          o.disabled =
            (me.private_only && o.value !== "SELF_ONLY") ||
            (r.branded.checked && !commercialPrivacy.includes(o.value));
      });
      notice.textContent = r.branded.checked
        ? "视频将标记为「付费合作」。"
        : r.own.checked
          ? "视频将标记为「推广内容」。"
          : "请注明推广对象。第三方品牌合作只支持公开或互关好友可见。";
      updated();
    }
    r.options.onchange = disclosuresChanged;
    disclosuresChanged();
  } catch (err) {
    if (r.ticket === ticket) {
      r.info = null;
      r.options.textContent = err.message;
      updated();
    }
  }
}
async function accounts() {
  accountRows.clear();
  const list = byId("accountList");
  list.replaceChildren();
  const linked = await api("accounts");
  if (!linked.length) list.append(element("p", "尚未连接账号。"));
  for (const a of linked) {
    const panel = element("div", "", "account"),
      top = element("div", "", "title");
    panel.append(top);
    const label = element("strong", a.label);
    top.append(label);
    button(top, "解除授权", async () => {
      if (
        confirm("解除 " + label.textContent + " 对本工作台的 TikTok 授权？")
      ) {
        await api("accounts/" + a.id + "/unlink", {});
        await accounts();
        updated();
      }
    });
    const pick = checkbox(panel, "选择此账号并读取发布设置"),
      options = element("div", "", "options");
    options.hidden = true;
    panel.append(options);
    list.append(panel);
    const row = { id: a.id, pick, label, options, ticket: 0, info: null };
    accountRows.set(a.id, row);
    pick.onchange = guard(async () => {
      options.hidden = !pick.checked;
      await loadSettings(row);
    });
  }
}
function mime(f) {
  const type = f.type.toLowerCase();
  if (["video/mp4", "video/webm", "video/quicktime"].includes(type))
    return type;
  return (
    { mov: "video/quicktime", mp4: "video/mp4", webm: "video/webm" }[
      f.name.split(".").pop().toLowerCase()
    ] || ""
  );
}
async function sendOne(job, f, duration, caption) {
  const r = job.row,
    body = {
      size: f.size,
      duration,
      mime: mime(f),
      caption,
      intent: job.intent,
      consent: true,
      privacy: r.privacy.value,
      username: r.info.creator_username,
    };
  for (const k of [
    "comment",
    "duet",
    "stitch",
    "commercial",
    "own",
    "branded",
    "aigc",
  ])
    body[k] = r[k].checked;
  const init = await api("accounts/" + r.id + "/posts", body);
  if (init.reused) throw Error("相同操作已有记录，请刷新查看。");
  for (let start = 0; start < f.size; ) {
    const end = f.size - start < 2 * init.chunk ? f.size : start + init.chunk;
    byId("progress").textContent =
      "@" +
      body.username +
      " 正在上传 " +
      Math.floor((100 * start) / f.size) +
      "%";
    const resp = await fetch(base + "api/posts/" + init.id + "/chunk", {
      method: "PUT",
      headers: {
        "X-Studio-Request": "1",
        "Content-Type": body.mime,
        "Content-Range": "bytes " + start + "-" + (end - 1) + "/" + f.size,
      },
      body: f.slice(start, end),
    });
    const data = await resp.json();
    if (!resp.ok) throw Error(data.message || "分片上传失败");
    if (data.offset !== end) throw Error("分片回执待核对");
    start = end;
  }
}
byId("send").onclick = guard(async () => {
  if (byId("send").disabled || busy) return;
  const rows = chosen(),
    f = file(),
    duration = byId("preview").duration,
    caption = byId("caption").value;
  if (
    !confirm(
      "发送「" +
        f.name +
        "」至以下账号？\n" +
        rows
          .map(
            (r) =>
              "@" +
              r.info.creator_username +
              " · " +
              r.privacy.selectedOptions[0].text,
          )
          .join("\n"),
    )
  )
    return;
  busy = true;
  const main = byId("compose");
  [main, byId("identity"), byId("accounts"), byId("publish")].forEach(
    (el) => (el.inert = true),
  );
  const jobs = rows.map((row) => ({ row, intent: crypto.randomUUID() }));
  validate();
  try {
    for (const j of jobs) await sendOne(j, f, duration, caption);
    byId("progress").textContent =
      "上传完成。TikTok 处理可能需要几分钟，可在下方查看进度。";
  } catch (err) {
    byId("progress").textContent =
      "已停止本次提交。" + err.message + " 请先核对发布记录。";
  } finally {
    busy = false;
    [main, byId("identity"), byId("accounts"), byId("publish")].forEach(
      (el) => (el.inert = false),
    );
    updated();
    await accounts();
    await historyRows(true);
  }
});
async function historyRows(track) {
  const seq = ++epoch;
  clearTimeout(poll);
  const rows = await api("posts"),
    hist = byId("history");
  if (seq !== epoch) return;
  hist.replaceChildren();
  if (!rows.length) hist.append(element("p", "尚无发布记录。"));
  let pending = false;
  for (const r of rows) {
    const line = element("div", "", "historyRow"),
      state = element("strong", states[r.status] || r.status);
    line.append(
      document.createTextNode(
        new Date(r.created * 1000).toLocaleString() +
          " · @" +
          r.username +
          " · " +
          (visibility[r.privacy] || r.privacy) +
          " · ",
      ),
      state,
    );
    hist.append(line);
    if (
      ![
        "PUBLISH_COMPLETE",
        "FAILED",
        "INIT_UNCONFIRMED",
        "INIT_REJECTED",
        "INITIALIZING",
      ].includes(r.status)
    ) {
      const refresh = async () => {
        const s = await api("posts/" + r.id + "/status");
        state.textContent =
          (states[s.status] || s.status) + (s.reason ? " · " + s.reason : "");
        return s.status;
      };
      button(line, "查询 TikTok 回执", refresh);
      if (track && Date.now() / 1000 - r.created < 3600) {
        try {
          const s = await refresh();
          pending = pending || !["PUBLISH_COMPLETE", "FAILED"].includes(s);
        } catch (e) {
          state.textContent = e.message;
        }
      }
    }
  }
  if (track && pending && seq === epoch)
    poll = setTimeout(() => guard(() => historyRows(true))(), 20000);
}
byId("refresh").onclick = guard(() => historyRows(true));
async function start() {
  const notice = new URL(location.href).searchParams.get("notice");
  if (notice) {
    message(notice);
    history.replaceState(null, "", base);
  }
  me = await api("me");
  const signed = Boolean(me.name);
  byId("auth").hidden = signed;
  byId("logout").hidden = !signed;
  if (signed) byId("identityText").textContent = "已登录 · " + me.name;
  byId("saveCaption").disabled = !signed;
  byId("refresh").disabled = !signed;
  byId("connect").disabled = !signed || !me.ready;
  byId("connection").textContent = !me.ready
    ? "TikTok 授权暂未开放。当前可在工作台预览本地视频、注册并保存文案。"
    : !signed
      ? "登录工作台后可连接自己的 TikTok 账号。"
      : me.private_only
        ? "当前 API 仅支持私密账号发布「仅自己」可见的内容。请为每个账号自行选择。"
        : "选择账号后，工作台会读取该账号当前可用的设置。";
  if (signed) {
    await Promise.all([accounts(), captions(), historyRows(true)]);
  } else byId("history").textContent = "登录后可查看自己的记录。";
}
guard(start)();
