"use strict";
window.ANSHE_EMBEDDED = location.pathname === '/workspace/library/';
if (window.ANSHE_EMBEDDED) document.body.classList.add('embedded');
const $ = (s) => document.querySelector(s),
  esc = (s) =>
    String(s ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
const state = {
  token: "",
  privatePasswordLogin: false,
  user: null,
  status: null,
  docs: [],
  selected: new Set(),
  page: "files",
  blob: null,
  poll: null,
  preview: null,
};
const names = {
  superadmin: "超级管理员",
  department_admin: "部门管理员",
  employee: "员工",
  customer: "客户",
  internal: "内部私有资料库",
  commercial: "对外法规商用库",
  draft: "待审核",
  approved: "已启用",
  retired: "已下架",
  queued: "排队中",
  running: "处理中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已停止",
  interrupted: "中断",
  partial: "部分失败",
  preview: "仅预览",
  download: "预览及下载",
  qa: "仅AI问答",
  deny: "禁止访问",
  public_regulation: "公开法规标准",
  unknown: "待核验",
  current: "现行",
  upcoming: "尚未实施",
  repealed: "已废止",
  superseded: "已被替代",
  revised: "已修订",
  pending: "待支付", voided: "已取消", timed_out: "超时已取消", review: "待核账", rejected: "已退回",
  paid: "已支付",
  expired: "已到期",
};
const routes = {
  evaluation: [
    "检索评测",
    "用人工标注的相关资料测试 Precision、Recall 和 MRR；不调用写作模型。",
    "search",
  ],
  overview: [
    "运行概况",
    "查看当前实例的真实使用统计与依赖状态。",
    "layout-dashboard",
  ],
  files: [
    "资料管理",
    "上传、审核、分类和授权；原文件与历史版本独立加密保存。",
    "folder-open",
  ],
  knowledge: [
    "法规更新",
    "订阅政府公开来源，查看检查结果、快照与待审核修订。",
    "book-open",
  ],
  qa: [
    "知识问答",
    "仅使用当前账号有权使用的资料，通过独立内网模型生成有来源的回答。",
    "sparkles",
  ],
  jobs: ["任务中心", "查看项目与知识库的任务进度、处理结果和失败原因。", "clock-3"],
  security: ["安全与隔离中心", "存储边界、授权规则与访问审计", "shield-check"],
  users: [
    "账号与权限",
    "管理本实例账号；文件权限在资料管理中按选择批量设置。",
    "shield-check",
  ],
  billing: [
    "套餐与订阅",
    "独立商业实例按套餐计费，到账通知验签后开通或续期。",
    "sliders-horizontal",
  ],
  audit: [
    "审计记录",
    "检索、预览、下载与管理操作的审计记录，完整留存，不自动清理。",
    "file-text",
  ],
  messages: ["公告与留言", "查看系统公告、提交问题与回复。", "circle-check"],
  settings: [
    "账号设置",
    "修改登录密码、验证找回密码的邮箱，管理 API 凭据和企业席位。",
    "sliders-horizontal",
  ],
};
function message(text, error = false) {
  const e = $("#global-message");
  e.hidden = false;
  e.textContent = text;
  e.classList.toggle("error", error);
  if (!error)
    setTimeout(() => {
      if (e.textContent === text) e.hidden = true;
    }, 8000);
}
const libraryLabel = (source) => ({project:"项目资料",internal:"企业内部资料", public:"公开法规"}[source] || "");
function videoPosition(locator) {
  const m = /^video\[(\d+(?:\.\d+)?)s(?:-(\d+(?:\.\d+)?)s)?\]\/(asr|frame-ocr|subtitle)/.exec(locator || "");
  if (!m) return null;
  const clock = value => [Math.floor(value / 60), Math.floor(value % 60)].map(x => String(x).padStart(2, "0")).join(":");
  return {kind:m[3], seconds:Number(m[1]), page: Math.floor(Number(m[1]))+1, start: clock(m[1]), label: clock(m[1]) + (m[2] ? "–" + clock(m[2]) : "") +
    " · " + ({"asr":"语音转写", "frame-ocr":"画面文字", "subtitle":"独立字幕"})[m[3]]};
}
const videoName = name => /\.(mp4|mov|mkv|avi|webm|m4v)$/i.test(name || "");
const projectVideos = new Map();
const videoKey = (project,file) => "project-"+project.id+"-"+file.id;
async function loadProjects() {
  if (!window.ANSHE_EMBEDDED) return [];
  const {projects}=await api("/api/platform/project-center");
  projectVideos.clear();
  for(const p of projects) for(const f of p.files) if (f.video && f.active) {
    const id=videoKey(p,f);
    projectVideos.set(id,{id,name:f.name,permission:"download",current_revision:1});
  }
  return projects;
}
function videoJobLink(row) {
  if (row.kind !== "upload" || row.state !== "completed") return "";
  try {
    const r = JSON.parse(row.progress);
    return r.video ? action("video-detail", "视频解析明细", r.id + ":" + r.revision) : "";
  } catch { return ""; }
}

function renderVideoGuide(panel, did, data) {
  const v = data.video || {};
  const rows = data.blocks.map((b,index) => ({...b, index, at:videoPosition(b.locator)})).filter(b => b.at);
  const frames = new Set(rows.filter(r => r.at.kind === "frame-ocr").map(r => r.at.seconds));
  const inferred=!v.frame_times && Number.isInteger(v.frames) && v.frames>0 && v.frames<=1000 && v.interval>0;
  const times=inferred ? Array.from({length:v.frames},(_,i)=>Number((i*v.interval).toFixed(1))) : v.frame_times;
  for (const time of times || []) {
    if (!frames.has(time)) rows.push({at:videoPosition(`video[${time}s]/frame-ocr`), text:""});
  }
  rows.sort((a,b) => a.at.seconds - b.at.seconds);
  const count = kind => rows.filter(r => r.text && r.at.kind === kind).length;
  const subs = v.subtitle_tracks === 0 ? "无独立字幕轨，画面内字幕请看「画面文字」。"
    : v.subtitle_tracks && !v.subtitles ? "有字幕轨，未提取到文本字幕。" : "";
  panel.innerHTML = `<div class="guide-title">视频解析明细</div>
    <p>${v.frames == null ? "旧版本未记录抽帧数" : `约每 ${Number(v.interval).toFixed(1)} 秒抽帧，共 ${Number(v.frames)} 张`}</p>
    <small>画面文字 ${count("frame-ocr")} 帧 · 独立字幕 ${count("subtitle")} 段 · 语音转写 ${count("asr")} 段</small>
    <small>${subs}${inferred?"旧视频的采样时间按记录的抽帧间隔估算。":""}点击时间定位原画面，可从此处播放核对。</small>
    <select aria-label="解析类型">
      <option value="text">全部可检索文字</option>
      <option value="frame-ocr">画面文字（含画面内字幕）</option>
      <option value="subtitle">独立字幕</option>
      <option value="asr">语音转写</option>
      ${times ? '<option value="frames">全部抽帧（含无文字画面）</option>' : ""}
    </select>
    <input type="search" aria-label="在视频内查找" placeholder="在视频内查找文字">
    ${projectVideos.has(did) && !v.frame_ocr_version && v.duration ?
      '<small>旧版抽帧较稀。搜索时自动补查当前画面，补查结果仅本次可见。</small>' +
      action("upgrade-frames", "补识别项目视频字幕", did.split("-")[1]) : ""}
    <small>中文词组支持同音查找，三个字起可提示一处错字。候选请回看原视频。</small>
    <small role="status"></small><small class="sound-status"></small><div class="video-rows"></div>`;
  const filter = panel.querySelector("select"), search = panel.querySelector("input");
  const list = panel.querySelector(".video-rows");
  const normalize = value => value.normalize("NFKC").toLowerCase().replace(/\s+/gu, "");
  const checked = new Map();
  let timer, pending, matchTimer, matchRequest, matchTerm;
  let tags = new Map();
  const extra = panel.querySelector(".sound-status");
  function findCandidates(term) {
    if (matchTerm === term) return;
    matchTerm = term;
    tags.clear();
    clearTimeout(matchTimer);
    matchRequest?.abort();
    extra.textContent = "";
    if (!/^[\u3400-\u9fff]{2,24}$/u.test(term)) return;
    extra.textContent = "正在查找同音和近似片段…";
    matchTimer = setTimeout(async () => {
      if (!list.isConnected || !previewOpen()) return;
      const request = matchRequest = new AbortController();
      try {
        const result = await api(`/api/video-match?id=${encodeURIComponent(did)}`,
          {query:term,revision:data.revision},false,request.signal);
        if (request.signal.aborted || !list.isConnected) return;
        tags = new Map(result.matches);
        extra.textContent = "";
        draw();
      } catch (error) {
        if (request.signal.aborted || !list.isConnected) return;
        if ([401,402,403].includes(error.status)) modal("预览已关闭",empty("请重新核对权限",error.message));
        else extra.textContent = "近似查找未完成，当前仅显示文字匹配。";
      }
    }, 320);
  }
  const status = panel.querySelector('[role="status"]');
  function draw() {
    clearTimeout(timer);
    const term = normalize(search.value);
    findCandidates(term);
    const rank = row => ({"同音候选":1, "近似候选":2})[tags.get(row.index)] || 0;
    const matched = rows.filter(({at,text,index}) => (filter.value === "frames" ? at.kind === "frame-ocr" :
      text && (filter.value === "text" || at.kind === filter.value)) && (normalize(text).includes(term) || tags.has(index)));
    matched.sort((a,b) => rank(a) - rank(b));
    const current = state.preview;
    const checkFrame = term && current?.did === did && !current.play &&
      ["text","frame-ocr","frames"].includes(filter.value) &&
      !matched.some(row => !rank(row) && row.at.kind === "frame-ocr" && row.at.seconds === current.page - 1);
    status.textContent = matched.length ? `共 ${matched.length} 条` :
      filter.value === "subtitle" && v.subtitle_tracks === 0 ? "原视频没有独立字幕轨" : "已识别文字中没有匹配的片段";
    if (checkFrame && !checked.has(current.page)) {
      status.textContent = (matched.length ? `找到 ${matched.length} 条，` : "") + "正在补查当前画面…";
      if (pending !== current) timer = setTimeout(async () => {
        if (!previewOpen() || state.preview !== current || !list.isConnected) return;
        const signal = previewRequest.signal;
        pending = current;
        try {
          const result = await api(`/api/frame-text?id=${encodeURIComponent(did)}&page=${current.page}&revision=${current.revision}`, undefined, false, signal);
          if (signal.aborted || state.preview !== current || !list.isConnected) return;
          if (result.revision !== current.revision) throw Error("资料版本已变化，请重新打开。");
          checked.set(current.page, result.text);
          const seconds = current.page - 1;
          if (result.text && !rows.some(r => r.at.kind === "frame-ocr" && r.at.seconds === seconds && normalize(r.text) === normalize(result.text))) {
            rows.push({at:videoPosition(`video[${seconds}s]/frame-ocr`), text:result.text, live:true});
            rows.sort((a,b) => a.at.seconds - b.at.seconds);
          }
          draw();
        } catch (error) {
          if (signal.aborted || state.preview !== current || !list.isConnected) return;
          if ([401,402,403].includes(error.status)) modal("预览已关闭",empty("请重新核对权限",error.message));
          else status.textContent = "当前画面补查失败，请重试。" + error.message;
        } finally {
          if (pending === current) pending = null;
        }
      }, 300);
    }
    list.replaceChildren();
    let n = 0;
    function more() {
      list.querySelector(".video-more")?.remove();
      for (const {at,text,live,index} of matched.slice(n,n+60)) {
        list.insertAdjacentHTML("beforeend", `<article>${action("match-preview", at.label + (live ? " · 本次补识别" : tags.has(index) ? " · " + tags.get(index) : ""), did + ":" + at.page)}
          ${text ? `<p>${esc(text)}</p>` : "<small>未识别到文字</small>"}</article>`);
        n++;
      }
      if (n < matched.length) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "video-more";
        button.textContent = "显示更多片段";
        button.onclick = more;
        list.append(button);
      }
    }
    more();
  }
  panel.refreshFrame = filter.onchange = search.oninput = draw;
  draw();
}
function videoJump(source) {
  const at = videoPosition(source.locator);
  if (!at) return "";
  if(source.projectVideo) return action("match-preview","查看 "+at.start+" 画面",source.projectVideo+":"+at.page);
  const [id, revision] = String(source.id).split(":");
  const doc = state.docs.find(d => d.id === id && Number(d.current_revision) === Number(revision));
  return doc ? " " + action("match-preview", "查看 " + at.start + " 画面", id + ":" + at.page) : "";
}
const citationLabel = (source) =>
  [libraryLabel(source.library), source.source, videoPosition(source.locator)?.label || source.locator, source.video_match,
    ...(source.clauses || [])].filter(Boolean).join(" · ");
const answerParagraph = (paragraph, sources) => {
  if (typeof paragraph === "string") return esc(paragraph);
  const numbers = [...new Set(paragraph.evidence_ids || [])]
    .map((id) => sources.findIndex((source) => source.id === id) + 1)
    .filter(Boolean);
  return esc(paragraph.text) + numbers.map(number =>
    `<small class="qa-citation">[${number}] ${esc(citationLabel(sources[number-1]))}</small>`).join("");
};
const isInternal = () => state.status.realm === "internal";
const scopeText = () => isInternal()
  ? "内部账号可检索有权使用的内部资料与本库已收录的公开法规。"
  : "订阅账号仅可检索公开法规。";
async function api(path, data, blob = false, signal) {
  if (window.ANSHE_EMBEDDED) {
    const video = /^\/api\/(preview-status|page|frame-text|video-match|video|preview)\?id=project-([a-f0-9]{24})-([a-f0-9]{16})(?:&|$)/.exec(path);
    if (video) path = `/api/platform/project-file/${video[2]}/${video[3]}/${video[1]}?${path.split("?")[1]}`;
    else if (!/^\/api\/(?:platform\/(?:security-center|project-center)$|projects\/[a-f0-9]{24}(?:\/(?:knowledge-qa|qa-status|cancel|rag-test|analyze))?$|settings$)/.test(path))
      path = '/workspace/library' + path;
  }
  const r = await fetch(path, {
    signal,
    method: data === undefined ? "GET" : "POST",
    headers: {
      ...(state.token ? { Authorization: "Bearer " + state.token } : {}),
      ...(data === undefined ? {} : { "Content-Type": data instanceof Blob ? "application/octet-stream" : "application/json" }),
    },
    body: data instanceof Blob ? data : data === undefined ? undefined : JSON.stringify(data),
    cache: "no-store",
  });
  if (!r.ok) {
    let v;
    try {
      v = await r.json();
    } catch {
      v = { error: "服务不可用，请刷新或查看服务日志" };
    }
    const error = Error(v.error || "请求未完成");
    error.status = r.status;
    if (r.status === 402 && v.code === "subscription_required") {
      error.subscriptionRequired = true;
      if (window.ANSHE_EMBEDDED) {
        window.parent.postMessage({type: "anshe-subscription-required",
          download: path.startsWith("/api/download")}, location.origin);
      } else {
        modal(error.message, '<p>关闭后可继续浏览和检索。开通后请重新执行刚才的操作。</p><div id="subscription-plans"></div>');
        await views.billing($("#subscription-plans"));
      }
    }
    throw error;
  }
  return blob ? { blob: await r.blob(), headers: r.headers } : r.json();
}
const label = (text, control, full = false) =>
  `<label${full ? ' class="full"' : ""}>${esc(text)}${control}</label>`;
const input = (name, type = "text", value = "", extra = "") =>
  `<input name="${name}" type="${type}" value="${esc(value)}" ${extra}>`;
const select = (name, items, value = "") =>
  `<select name="${name}">${items.map(([k, v]) => `<option value="${esc(k)}"${String(k) === String(value) ? " selected" : ""}>${esc(v)}</option>`).join("")}</select>`;
const status = (s) =>
  `<span class="status ${s === "approved" || s === "completed" || s === "paid" ? "good" : ["draft", "failed", "partial", "interrupted", "pending"].includes(s) ? "warn" : ""}">${esc(names[s] || s)}</span>`;
const date = (t) =>
  t
    ? new Date(t * 1000).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })
    : "长期有效";
function empty(title, text) {
  return `<div class="empty"><strong>${esc(title)}</strong>${esc(text)}</div>`;
}
function categoryLabel(category, all) {
  const labels = [],
    seen = new Set();
  while (category && !seen.has(category.id)) {
    seen.add(category.id);
    labels.unshift(category.name);
    category = all.find((c) => c.id === category.parent_id);
  }
  return labels.join(" / ");
}
function table(headers, rows) {
  return rows.length
    ? `<div class="table-wrap" tabindex="0" role="region" aria-label="可左右滚动的数据表"><table><thead><tr>${headers.map((h) => `<th scope="col">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
    : empty("暂无记录", "添加资料或执行操作后，记录会显示在这里。");
}
function action(name, text, id = "", cls = "") {
  return `<button type="button" data-action="${name}" data-id="${esc(id)}" class="${cls}">${esc(text)}</button>`;
}
function mountRegulationSearch(el) {
  el.insertAdjacentHTML("afterbegin", `<section class="panel regulation-search">
    <h2>搜索法规与标准</h2>
    <form role="search" aria-label="搜索法规与标准">
      <input type="search" aria-label="法规名称、编号或关键词" aria-describedby="regulation-privacy"
        name="query" placeholder="输入法规名称、标准编号或关键词，如有限空间" maxlength="160" required autocomplete="off">
      <button type="submit" class="primary" value="local">查本库</button>
      <button type="submit" value="online">联网搜索政府网站</button>
    </form>
    <p class="hint" id="regulation-privacy">回车只查本库和来源目录。联网会将输入的关键词发送到国务院政策文件库和可用的 Yahoo、DuckDuckGo 搜索服务，请只填公开信息。</p>
    <div id="regulation-matches" aria-live="polite" hidden></div>
  </section>`);
  const form = el.querySelector(".regulation-search form");
  const target = form.parentElement.querySelector("#regulation-matches");
  const field = form.elements.namedItem("query");
  let request;
  function resetSearch() {
    request?.abort();
    request = null;
    target.replaceChildren();
    target.hidden = true;
    target.removeAttribute("aria-busy");
    state.regulationMatches = [];
    for (const b of form.querySelectorAll("button")) b.disabled = false;
  }
  resetSearch();
  field.oninput = resetSearch;
  form.onsubmit = async (event) => {
    event.preventDefault();
    const query = field.value.trim();
    const online = event.submitter?.value === "online";
    if (request) return;
    if (!query) { field.focus(); return; }
    const controller = request = new AbortController();
    for (const b of form.querySelectorAll("button")) b.disabled = true;
    target.hidden = false;
    target.setAttribute("aria-busy", "true");
    target.textContent = online ? "正在查找政府网站及本库资料…" : "正在查询本库…";
    try {
      const data = await api("/api/regulation-search", {query, online}, false, controller.signal);
      if (!form.isConnected || request !== controller) return;
      state.regulationMatches = data.results;
      const origins = {library:"本库已审核", directory:"官方目录", government:"国务院政策文件库", web:"政府网站"};
      const link = (url, title) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(title)} ↗</a>`;
      const rows = data.results.map((item, i) => {
        const name = item.url ? link(item.url, item.name) : esc(item.name);
        const host = item.url ? " · " + new URL(item.url).hostname : "";
        const preview = item.document_id ? action("preview-regulation", "预览", item.document_id) : "";
        const feed = item.url ? action("subscribe-candidate", item.subscribed ? "检查更新" : "加入并检查", "result-" + i) : "";
        return `<li><div><span class="hint">${esc(origins[item.origin] + host)}</span>
          ${item.origin === "library" || item.validity_status !== "unknown" ? status(item.validity_status) : ""}
          <strong>${name}</strong>${item.summary ? `<p>${esc(item.summary)}</p>` : ""}</div>
          <div class="actions">${preview}${feed}</div><span class="candidate-feedback" role="status"></span></li>`;
      }).join("");
      target.innerHTML = `<h3>${esc(query)} · ${data.results.length} 条</h3>
        <p class="hint">已检索 ${esc(data.providers.join("、"))}</p>
        ${data.warnings.map(w => `<p>${esc(w)}</p>`).join("")}
        ${data.online ? `<div class="regulation-links">
          ${data.search_links.map(s => link(s.url, "在" + s.name + "中查看")).join("")}
          ${link("https://www.baidu.com/s?wd=" + encodeURIComponent(query + " site:gov.cn"), "用百度查政府网站")}
        </div>` : ""}
        ${data.online ? '<p class="hint">联网结果仅供核对。加入后会检查原页，新增和修订的内容须审核后才能用于问答。</p>' : ""}
        ${rows ? `<ul class="regulation-results" aria-label="法规搜索结果" tabindex="0">${rows}</ul>` : `<p>未找到匹配项。可缩短关键词${online ? "，或直接查看政府原站" : "，或点击联网搜索政府网站"}。</p>`}`;
    } catch (error) {
      if (request === controller) target.textContent = "搜索未完成，请重试。" + error.message;
    } finally {
      if (request === controller) {
        request = null;
        target.removeAttribute("aria-busy");
        for (const b of form.querySelectorAll("button")) b.disabled = false;
      }
    }
  };
}
function modal(title, html) {
  if (previewRequest) releasePreview();
  $("#detail-title").textContent = title;
  $("#detail-content").innerHTML = html;
  if (!$("#detail").open) $("#detail").showModal();
}
function form(title, fields, save, submit = "保存") {
  modal(
    title,
    `<form id="detail-form"><div class="form-grid">${fields}</div><div class="form-actions"><button class="primary">${submit}</button>${action("close", "取消")}</div></form>`,
  );
  $("#detail-form").onsubmit = async (e) => {
    e.preventDefault();
    const b = e.submitter;
    b.disabled = true;
    try {
      await save(new FormData(e.target));
      $("#detail").close();
      if (state.token || (window.ANSHE_EMBEDDED && state.user)) {
        await render();
        message("已保存");
      }
    } catch (err) {
      const error = e.target.querySelector("[data-form-error]");
      if (error) {
        error.textContent = err.message;
        error.scrollIntoView({block: "nearest"});
      } else message(err.message, true);
    } finally {
      b.disabled = false;
    }
  };
}
async function connect() {
  state.user = await api("/api/me");
  state.status = await api("/api/status");
  $("#login-view").hidden = true;
  $("#app").hidden = false;
  $("#account-name").textContent = state.user.name;
  $("#account-role").textContent = names[state.user.role];
  $("#realm-label").textContent = names[state.status.realm];
  const superadmin = state.user.role === "superadmin",
    admin = superadmin || state.user.role === "department_admin";
  let nav = ["files", "qa", "jobs", "messages", "settings"];
  if (admin)
    nav = [
      "files",
      "qa",
      "jobs",
      "users",
      ...(superadmin ? ["knowledge", "evaluation", "overview", "audit", ...(window.ANSHE_EMBEDDED ? ["security"] : [])] : []),
      "messages",
      "settings",
    ];
  if (state.status.realm === "commercial")
    nav.splice(nav.indexOf("messages"), 0, "billing");
  if (state.status.billing_only) nav = ["billing", "settings"];
  $("nav").innerHTML = nav
    .map(
      (k) =>
        `<a href="#${k}" data-page="${k}"><img src="${window.ANSHE_EMBEDDED ? '/workspace/library' : ''}/assets/ui-icons/${routes[k][2]}.svg" alt="">${k === "settings" && state.privatePasswordLogin ? "账号设置 · 邮箱改密" : routes[k][0]}</a>`,
    )
    .join("");
  state.page = nav.includes(location.hash.slice(1)) ? location.hash.slice(1) : nav[0];
  await render();
}
async function render() {
  const target = $("#content");
  clearTimeout(state.poll);
  const r = routes[state.page];
  $("#page-title").textContent = r[0];
  $("#page-description").textContent = state.page === "settings" && state.privatePasswordLogin
    ? "在这里修改登录密码、绑定邮箱。绑定后可用邮箱验证码修改或找回密码。"
    : r[1];
  for (const a of $("nav").children)
    a.setAttribute(
      "aria-current",
      a.dataset.page === state.page ? "page" : "false",
    );
  target.innerHTML = '<p class="loading">正在读取当前实例…</p>';
  try {
    await views[state.page](target);
  } catch (e) {
    target.innerHTML = empty("本次读取未完成", e.message);
    message(e.message, true);
  }
}
const views = {
  async evaluation(el) {
    const docs = await api("/api/documents");
    el.innerHTML = `<form id="evaluation-form" class="panel"><h2>单题检索评测</h2><div class="form-grid">${label("评测问题", input("query", "text", "", "required"), true)}${label("返回文件数量 K", input("k", "number", 5, 'min="1" max="20" required'))}<div class="full"><h3>人工确认的全部相关资料</h3><p class="hint">先阅读原件判断相关性，再勾选。未标完整会低估或高估检索效果。</p>${docs.map((d) => `<label class="actions"><input type="checkbox" name="relevant_documents" value="${d.id}">${esc(d.name)}</label>`).join("")}</div></div><div class="form-actions"><button class="primary">运行检索评测</button></div></form><div id="evaluation-result"></div>`;
    $("#evaluation-form").onsubmit = async (e) => {
      e.preventDefault();
      const f = new FormData(e.target),
        b = e.submitter;
      b.disabled = true;
      try {
        const r = await api("/api/evaluate", {
          k: Number(f.get("k")),
          cases: [
            {
              query: f.get("query"),
              relevant_documents: f.getAll("relevant_documents"),
            },
          ],
        });
        $("#evaluation-result").innerHTML =
          `<section class="panel"><h2>当前题目结果</h2><p>Precision@${r.k}：${(r.precision_at_k * 100).toFixed(1)}% · Recall@${r.k}：${(r.recall_at_k * 100).toFixed(1)}% · MRR：${r.mrr.toFixed(3)}</p><p class="hint">${esc(r.limitation)}</p>${table(
            ["返回文件", "命中位置"],
            r.rows[0].returned.map(
              (d) =>
                `<tr><td>${esc(d.name)}</td><td>${esc(d.locator)}</td></tr>`,
            ),
          )}</section>`;
      } catch (err) {
        message(err.message, true);
      } finally {
        b.disabled = false;
      }
    };
  },
  async security(el) {
    const s = await api("/api/platform/security-center");
    if(state.page!=="security")return;
    const counts = x => x == null ? "暂不可读" : x.toLocaleString("zh-CN");
    const test = s.tests;
    const scopes = {public_regulation:"公共法规",internal:"企业内部资料"};
    const modes = {preview:"仅预览",download:"预览与下载",qa:"仅问答",deny:"禁止访问"};
    const rows = s.storage.map(node=>{
      const internal = node.realm==="internal";
      const checks = [["database_ready","资料数据库"],["index_directory_ready","向量索引目录"],
        ["originals_directory_ready","加密原件目录"],["key_file_ready","存储密钥文件"]];
      return `<article class="domain-card ${internal?"private":"public"}">
        <div class="domain-entry">${internal?"内部员工":"订阅账号"} <span>↓</span> 身份认证与权限校验</div>
        <h3>${internal?"内部私有库":"对外商用库"}</h3>
        <p>${internal?"授权内部资料 · 本域公共法规":"仅本域公共法规"}
          ${node.measured_at ? `<br>只读汇总 · ${esc(date(node.measured_at))}` : ""}</p>
        <div class="domain-totals"><div>在库文档<strong>${counts(node.documents)}</strong>
          <small>已审核 ${counts(node.approved)} · 公共法规 ${counts(node.public)}</small></div>
          <div>已存向量点<strong>${counts(node.vectors)}</strong><small>${counts(node.collections)} 个索引集合</small></div></div>
        <ul>${checks.map(([k,v])=>`<li>${v}<b class="${node[k]?'ready':'missing'}">${node[k]?"就绪":"待检查"}</b></li>`).join("")}</ul>
        </article>`;
    });
    el.innerHTML = `<section class="panel security-view">
      <div class="toolbar"><h2>隔离拓扑</h2><span>${s.mode==="local"?"本机联合调试":"独立部署"} · ${esc(date(s.timestamp))}</span><button id="refresh-security">刷新统计</button></div>
      <div class="domain-map">${rows.join('<div class="domain-divider">禁止跨库检索</div>')}</div>
      <p class="hint">${s.mode==="internal" ? (rows.length===2 ? "商用服务单向提供文档与索引计数及存储状态，每分钟更新。内部服务无法通过此处读取商用原文或索引。" : "暂未收到近 3 分钟内的有效商用库汇总，请检查计数任务。") : rows.length===1 ? "当前只展示本域，另一域的统计不可见。" : "仅内部主管理员在本机联合模式可查看两域汇总。"}文档按当前版本计，排除回收站与个人项目。向量按磁盘上的 Qdrant 点计，按需生成，不同授权范围及历史缓存可能重复。</p></section>
      <section class="panel"><h2>数据白名单与权限策略</h2>
      <p>当前域允许入库的分类　<strong>${s.allowed.map(k=>scopes[k]).join("、")}</strong></p>
      <p>法规联网采集仅允许 HTTPS 的 *.gov.cn 政府站点。商用入库须通过服务端来源校验，个人项目不自动共享。</p>
      <p>主管理员管理本域，部门管理员仅管理本部门。普通员工按已审核文件的显式授权访问，未授权默认拒绝。订阅账号仅访问本域公开资料及自己的项目，问答与导出需要有效订阅。</p>
      <h3>本域文件授权条数</h3><div class="grant-counts">${Object.entries(modes).map(([mode,title])=>`<span>${title} <b>${s.grants[mode]||0}</b></span>`).join("")}</div></section>
      <section class="panel"><h2>越权与访问拦截记录</h2><p class="hint">本域最近 50 条拒绝记录，包括权限不足、登录失败、订阅限制与限流。按编号可在审计记录中核对。</p>
      ${s.events.length ? table(["编号","时间","账号","拦截事项","接口类别"],s.events.map(e=>`<tr><td>${e.id}</td><td>${esc(date(e.at))}</td><td>${esc(e.account)}</td><td>${esc(({denied:"访问被拒绝",login_denied:"登录失败",rate_limit:"访问限流",subscription_required:"需要订阅",project_view:"项目查看",project_change:"项目操作",report_export:"报告导出",project_qa:"项目问答"})[e.action]||e.action)}</td><td>${esc(e.endpoint||"—")}</td></tr>`)) : "<p>目前没有拒绝记录。</p>"}</section>
      <section class="panel"><h2>安全测试结果</h2>${test ? `<p>${esc(test.date)} · 本机自动化回归快照</p>
      ${table(["检查范围","通过","失败或异常","跳过"],test.groups.map(g=>`<tr><td>${esc(g.name)}</td><td>${g.passed}</td><td>${g.failed}</td><td>${g.skipped}</td></tr>`))}` : "<p>当前版本未提供测试记录。</p>"}
      <p class="hint">仅反映记录日期的测试环境。生产部署和第三方渗透测试仍需单独验收。</p></section>`;
    $("#refresh-security").onclick=render;
  },
  async overview(el) {
    const [stats, info] = await Promise.all([
      api("/api/statistics"),
      api("/api/status"),
    ]);
    const billing = info.realm === "commercial" ? `<section class="panel"><h2>商用订单与付费账号</h2>${table(
      ["指标", "数量或金额"],
      [
        ["客户账号总数", stats.customer_accounts],
        ["累计付费账号", stats.paid_customers],
        ["有效付费账号", stats.active_customers],
        ["已到期付费账号", stats.expired_customers],
        ["已支付订单", stats.paid_orders],
        ["续费订单", stats.renewal_orders],
        ["已确认订单金额", `¥${(stats.paid_amount_cents / 100).toFixed(2)}`],
      ].map(([label, value]) => `<tr><td>${label}</td><td>${esc(value)}</td></tr>`),
    )}<p class="hint">付费账号按已确认支付的订单去重。续费包含同一账号首单之后已支付的订单。有效账号须在有效期内且未禁用。可在套餐与订阅中核对订单与支付时间。</p></section>` : "";
    el.innerHTML = `<dl class="counter-list">${[
      ["documents", "资料"],
      ["accounts", "账号"],
      ["requests", "已鉴权请求"],
      ["api_requests", "API 密钥调用"],
      ["active_today", "今日活跃账号"],
      ["active_accounts", "累计活跃账号"],
      ["search_requests", "全文及智能检索请求"],
      ["ask_requests", "提问请求"],
      ["compose_requests", "编写请求"],
      ["questions", "问答与编写检索"],
      ["answers", "已返回结果"],
      ["text_answers", "含正文"],
      ["missing_answers", "仅缺口提示"],
      ["blocked_answers", "已拦截回答"],
      ["downloads", "原件下载调用"],
      ["denied", "拒绝访问"],
    ]
      .map(([k, v]) => `<div><dt>${v}</dt><dd>${esc(stats[k])}</dd></div>`)
      .join("")}</dl><p class="hint">仅统计当前库。API 密钥调用包含在已鉴权请求中，历史请求日志未区分凭据类型。活跃账号按已鉴权请求去重，今日按北京时间计算。一次编写可检索多份文件并返回多节结果。已返回结果含历史记录，正文与缺口仅统计新日志。</p>${billing}<section class="panel"><h2>本地处理能力</h2>${table(
      ["适配器", "状态"],
      Object.entries(info.capabilities).map(
        ([k, v]) =>
          `<tr><td>${esc({ office: "Office 整体转换环境", office_writer: "Word 预览 · Writer", office_calc: "Excel 预览 · Calc", office_impress: "PPT 预览 · Impress", cad_dwg: "DWG转换", cad_dxf: "DXF解析", video: "视频帧和字幕", asr: "本地语音识别", pdf: "PDF原件预览", images: "图片预览", ocr: "离线OCR模型" }[k] || k)}</td><td>${status(v ? "completed" : "failed")}</td></tr>`,
      ),
    )}<p class="hint">缺失依赖会阻止相应格式处理，不会伪报解析成功。模型：${info.local_model_configured ? "已配置独立内网服务" : "未配置，请由管理员设置启动环境"}。</p></section><section class="panel"><h2>隔离与留存</h2><p>${esc(info.storage)}</p><p class="hint">当前页面只连接${esc(names[info.realm])}。另一个库需在另一实例独立登录。审计最早记录：${esc(date(stats.audit_oldest))}；日志不自动删除，生产环境需配置备份与磁盘告警。</p></section>`;
  },
  async files(el) {
    const admin = ["superadmin", "department_admin"].includes(state.user.role);
    const [docs, categories] = await Promise.all([
      api("/api/documents"),
      api("/api/categories"),
    ]);
    state.docs = docs;
    state.categories = categories;
    state.selected = new Set(
      [...state.selected].filter((id) => docs.some((d) => d.id === id)),
    );
    const rules=docs.filter(d=>d.classification==="public_regulation");
    const waiting=rules.filter(d=>d.status==="draft").length;
    const current=rules.filter(d=>d.status==="approved"&&d.validity_status==="current").length;
    const review=admin&&waiting?`<div class="batch" role="region" aria-label="待审法规">
      <span>公开法规 · ${waiting} 份待审 · ${current} 份已启用并标记现行</span>
      <button type="button" id="review-rules" aria-pressed="false">只看待审法规</button>
      <small>先在知识加工中核对来源、版本与效力，再勾选审核。预案只使用已启用的现行法规。</small></div>`:"";
    let reviewing=false;
    el.innerHTML = `<p class="scope-note">${esc(scopeText())}</p>${review}<div class="toolbar">${label("文件名称", '<input id="file-filter" type="search" placeholder="搜索文件名">')}${label("分类", select("category-filter", [["", "全部分类"], ...categories.map((c) => [c.id, categoryLabel(c, categories)])]))}${label(
      "状态",
      select("status-filter", [
        ["", "全部状态"],
        ["draft", "待审核"],
        ["approved", "已启用"],
        ["retired", "已下架"],
      ]),
    )}${docs.some(d => d.classification === "public_regulation") ? label("法规效力", select("validity-filter", [
      ["", "全部资料"], ...["current","unknown","upcoming","expired","repealed","revised","superseded"].map(k => [k, names[k]])
    ])) : ""}${admin ? action("upload", "上传资料", "", "primary") + (state.user.role === "superadmin" ? action("category", "新增分类") + action("categories","管理分类") : "") + action("trash", "回收站") : ""}</div>${admin ? `<div class="batch"><span id="selected-count">已选择 ${state.selected.size} 份</span>${action("approve", "审核启用")}${action("retire", "下架")}${action("batch-category", "移至分类")}${action("grant", "设置权限")}${action("batch-update", "批量更新")}${state.user.role === "superadmin" ? action("export-files", "导出所选原件") : ""}${action("delete", "移入回收站", "", "danger")}</div>` : ""}<div id="documents-table"></div>`;
    const draw = () => {
      const query = $("#file-filter").value.toLowerCase(),
        cat = $("[name=category-filter]").value,
        st = $("[name=status-filter]").value,
        validity = $("[name=validity-filter]")?.value;
      const filtered = docs.filter(
        (d) =>
          (!reviewing || d.classification==="public_regulation") &&
          d.name.toLowerCase().includes(query) &&
          (!cat || d.category_id === cat) &&
          (!st || d.status === st) &&
          (!validity || d.validity_status === validity),
      );
      $("#documents-table").innerHTML = table(
        [
          ...(admin ? ["选择"] : []),
          "资料名称",
          "归属 / 分类",
          "修订 / 状态",
          "操作",
        ],
        filtered.map(
          (d) =>
            `<tr>${admin ? `<td><input type="checkbox" data-select="${d.id}" aria-label="选择${esc(d.name)}"${state.selected.has(d.id) ? " checked" : ""}></td>` : ""}<td class="filename">${action("preview", d.name, d.id, "preview-name")}${d.parse_status === "original_only" ? "<small>原件已归档，暂无可检索文本</small>" : ""}</td><td>${esc(d.department || "未指定部门")}<small>${esc(categories.find((c) => c.id === d.category_id)?.name || "未分类")}</small></td><td>v${esc(d.current_revision)} ${status(d.status)}${d.validity_status ? status(d.validity_status) : ""}</td><td><div class="actions">${action("preview", "预览", d.id)}${d.permission === "download" && videoName(d.name) ? action("video-detail", "视频解析明细", d.id) : ""}${d.permission === "download" ? action("history", "版本历史", d.id) + action("interpretation", "知识加工", d.id) : ""}${d.permission === "download" || d.download_requires_subscription ? action("download", "下载", d.id) : ""}${admin ? action("update", "上传新版", d.id) : ""}</div></td></tr>`,
        ),
      );
    };
    const focus=$("#review-rules");
    if(focus)focus.onclick=()=>{
      reviewing=!reviewing;
      focus.setAttribute("aria-pressed",String(reviewing));
      focus.textContent=reviewing?"返回全部资料":"只看待审法规";
      $("#file-filter").value="";
      $("[name=category-filter]").value="";
      $("[name=validity-filter]").value="";
      $("[name=status-filter]").value=reviewing?"draft":"";
      $("[name=status-filter]").disabled=reviewing;
      state.selected.clear();
      $("#selected-count").textContent="已选择 0 份";
      draw();
    };
    $("#file-filter").oninput = draw;
    $("[name=category-filter]").onchange = draw;
    $("[name=status-filter]").onchange = draw;
    $("[name=validity-filter]")?.addEventListener("change", draw);
    draw();
  },
  async qa(el) {
    const [categories,projects,docs,settings]=await Promise.all([
      api("/api/categories"),loadProjects(),api("/api/documents"),
      window.ANSHE_EMBEDDED ? api("/api/settings").catch(()=>({})) : {}
    ]);
    const scopes=isInternal()?[["","本域全部授权知识"],["internal","内部知识库"],["public_regulation","公共知识库 · 法规"]]:[["public_regulation","公共知识库 · 法规"]];
    if(state.page!=="qa")return;
    const pid=new URLSearchParams(location.search).get("project_id");
    if(window.ANSHE_EMBEDDED) scopes.push(["project","当前项目资料"]);
    const advanced = `<details class="full search-options"><summary>高级筛选与全文检索</summary><div class="form-grid">
      ${label("文件名包含", input("filename", "search", "", 'maxlength="200"'))}
      ${label("文件后缀", input("extension", "text", "", 'placeholder="例如 pdf、docx、mp4" maxlength="12"'))}
      ${isInternal() ? label("所属部门", input("department", "text", "", 'maxlength="120"')) : ""}
      ${label("法规行业", select("industry", [["", "不限"], ...["工贸","危化","矿山","交通","建筑","通用安全"].map(i => [i, i])]))}
      ${label("法规状态", select("validity", [["","全部可检索资料"],["current","现行"],["unknown","待核验"]]))}
      ${label("仅检索资料时的匹配方式", select("match", [["hybrid","智能检索"],["phrase","全文 · 完整短语"],["all","全文 · 同一片段包含所有词"]]))}
      </div><p class="hint">分类包含子分类。全文多词用空格分隔。生成回答时保留筛选条件，使用智能检索。已废止或未生效资料可在资料管理中查阅。</p></details>`;
    el.innerHTML = `<form id="question-form" class="panel"><p class="scope-note">${esc(scopeText())}</p><div class="form-grid">${label("检索范围", select("classification", scopes))}${label("所属项目",select("project",projects.length?projects.map(p=>[p.id,p.name]):[["","请先在报告编制中新建项目"]],pid))}${label("项目问答模型",select("model",[["","自动选择私有模型"]]))}${label(
      "任务",
      select("task", [
        ["ask", "回答问题"],
        ["summary_joint", "多文档综合总结"],
        ["plan_joint", "多文档应急预案 · 按章编写"],
        ["summary", "资料总结 · 逐份"],
        ["interpret", "条款解读"],
        ["plan", "应急预案片段 · 逐份"],
      ]),
    )}${label("分类范围", select("category_id", [["", "全部有权使用的资料"], ...categories.map((c) => [c.id, categoryLabel(c, categories)])]))}${advanced}${label("问题或编写要求", '<textarea name="query" rows="4" maxlength="1000" placeholder="请输入问题或总结主题。视频可问「视频第 20 秒附近说了什么？」" required></textarea>', true)}<details class="full" id="compose-picker"><summary>指定多份资料</summary><p class="scope-note" id="compose-note" hidden></p><p class="hint">仅预览资料不参与问答或编写。仅问答资料由系统自动检索，不提供原文。</p><div id="compose-docs"></div></details></div><div class="form-actions"><button class="primary">生成有依据的回答</button><button type="submit" name="search-only">仅检索资料</button></div><p class="hint">仅检索相关证据片段；当前服务不使用外部云模型。缺少事实会明确提示。</p></form><div id="answer"></div>`;
    state.docs = docs;
    const form=$("#question-form");
    const scope=form.elements.classification;
    const project=form.elements.project;
    const model=form.elements.model;
    const note=form.querySelector(".scope-note"), detail=form.lastElementChild;
    const hint=detail.textContent;
    const joint=()=>scope.value!=="project" && ["summary_joint","plan_joint"].includes(form.elements.task.value);
    const submitLabel=()=>joint()?"开始综合编写":scope.value==="project"||form.elements.task.value==="ask"?"生成有依据的回答":"开始编写";
    const picker=$("#compose-picker"), composeNote=$("#compose-note");
    const updateCount=()=>{
      const n=picker.querySelectorAll("input:checked").length;
      picker.querySelector("summary").textContent=n?"指定资料 · 已选 "+n+" 份":"指定多份资料";
    };
    picker.onchange=updateCount;
    const sync=()=>{
      const selected=new Set(new FormData(form).getAll("document-id"));
      const personal=scope.value==="project";
      const combined=joint(), plan=form.elements.task.value==="plan_joint";
      form.querySelector("button.primary").textContent=submitLabel();
      if(combined)picker.open=true;
      composeNote.hidden=!combined;
      composeNote.textContent=`请选择 2—20 份已启用且可复用的资料。每份计一次问答检索，${plan?"按九章生成预案，仅采用已确认现行的法规":"按三节总结主题、事实及差异"}。可在任务中心查看已完成部分。`;
      for(const field of [project,model])field.closest("label").hidden=!personal;
      for(const node of [form.elements.task.closest("label"),form.elements.category_id.closest("label"),...form.querySelectorAll("details")])
        node.hidden=personal;
      note.textContent=personal?"仅使用所选项目已读取的事实资料，不查询共享库。":scopeText();
      detail.textContent=personal?"问答仅使用本机或内网模型。仅检索资料不调用问答模型。":hint;
      form.elements.query.maxLength=personal?500:1000;
      $("#answer").replaceChildren();
      const options=docs.filter(d=>!personal&&(!scope.value||d.classification===scope.value));
      $("#compose-docs").innerHTML=options.map(d=>{
        const reason=!combined?"":d.status!=="approved"?"尚未启用":d.permission!=="download"&&!d.download_requires_subscription?"无复用权限":
          plan&&d.classification==="public_regulation"&&d.validity_status!=="current"?"需确认现行有效":"";
        return `<label class="actions"><input type="checkbox" name="document-id" value="${esc(d.id)}" ${reason?"disabled":selected.has(d.id)?"checked":""}>${esc(d.name)} ${reason?`<small>${reason}</small>`:""}</label>`;
      }).join("")||'<p class="hint">此范围内暂无可指定资料。</p>';
      updateCount();
    };
    scope.onchange=project.onchange=form.elements.task.onchange=sync;
    sync();
    if(window.ANSHE_EMBEDDED){
      for(const m of (settings.models||[]).filter(m=>m.private_qa))model.add(new Option([m.name,m.model,m.base_url].filter(Boolean).join(" · "),m.id));
      if(settings.models?.some(m=>m.private_qa&&m.id===settings.default_model_id)) model.value=settings.default_model_id;
    }
    form.onsubmit = async (e) => {
      e.preventDefault();
      const answerElement = $("#answer");
      const f = new FormData(e.target),
        task = scope.value==="project" ? "ask" : f.get("task"),
        ids = f.getAll("document-id");
      const b = e.submitter;
      const searchOnly = b.name === "search-only";
      if (!searchOnly && joint() && (ids.length<2 || ids.length>20)) {
        picker.open=true;
        answerElement.innerHTML=empty("请选择 2—20 份资料","仅已启用且可复用的资料能用于综合编写。");
        picker.scrollIntoView({block:"nearest"});
        return;
      }
      const filters = {ids, match: searchOnly ? f.get("match") : "hybrid"};
      for (const key of ["category_id", "classification", "department", "filename", "industry", "extension", "validity"]) {
        const value = f.get(key)?.trim();
        if (value) filters[key] = value;
      }
      const previous = Array.from(answerElement.childNodes);
      const controls=[...form.querySelectorAll("button:enabled,select:enabled")];
      controls.forEach(c=>c.disabled=true);
      if (!searchOnly) b.textContent = "正在检索并生成…";
      answerElement.innerHTML = '<p class="loading">正在处理请求…</p>';
      try {
        let data;
        if(scope.value==="project"){
          const p=projects.find(p=>p.id===project.value);
          if(!p)throw Error("请先创建项目并读取资料");
          const base="/api/projects/"+p.id;
          const question=f.get("query").trim();
          const key=s=>{
            const file=p.files.find(file=>file.video&&file.active&&file.sha256===s.sha256);
            return file?videoKey(p,file):"";
          };
          if(searchOnly){
            const r=await api(base+"/rag-test",{scope:"project",operation:"search",query:question,limit:10});
            answerElement.innerHTML=r.results.length?table(["项目资料","位置","内容"],r.results.map(s=>{
              const time=videoPosition(s.locator);
              return `<tr><td>${esc(s.source)}</td><td>${esc(time?.label||s.locator)} ${esc(s.video_match)}
                ${time&&key(s)?action("match-preview","视频解析明细",key(s)+":"+time.page):""}</td><td>${esc(s.text)}</td></tr>`;
            })):empty("未找到相关项目资料","请核对项目及资料读取状态。");
            return;
          }
          await api(base+"/knowledge-qa",{scope:"project",question,model_id:model.value||undefined});
          answerElement.innerHTML='<section class="panel"><p></p>'+action("stop-project-qa","停止本次回答",p.id)+'</section>';
          while(answerElement.isConnected){
            await new Promise(resolve=>setTimeout(resolve,1000));
            const r=await api(base+"/qa-status");
            if(r.busy && r.current_operation==="knowledge-qa"){
              answerElement.querySelector("p").textContent=r.message||"正在生成项目回答…";
              continue;
            }
            if(r.qa_result?.scope!=="project" || r.qa_result.question!==question)throw Error(r.error||r.message||"任务已停止");
            data=r.qa_result;
            data.sources=data.sources.map(s=>({...s,library:"project",projectVideo:key(s)}));
            data.validity_warnings??=[];
            break;
          }
          if(!data)return;
        } else if (searchOnly) {
          const result = await api("/api/search", {query: f.get("query"), filters});
          if (!result.results.length) {
            answerElement.innerHTML = empty("未找到可展示的资料", "可放宽筛选条件或切换检索方式。仅问答资料请通过生成回答使用。");
            return;
          }
          answerElement.innerHTML = `<section class="panel"><h2>检索结果</h2>${table(
            ["资料来源","所属库","位置","操作"], result.results.map(s => {
              const second = /^video\[(\d+(?:\.\d+)?)s/.exec(s.locator || "")?.[1];
              const page = second ? Math.floor(Number(second)) + 1 : /page\[(\d+)\]/i.exec(s.locator || "")?.[1] || "1";
              return `<tr><td>${esc(s.source)}</td><td>${esc(libraryLabel(s.library))}</td><td>${esc(videoPosition(s.locator)?.label || s.locator)} ${esc(s.video_match)}${s.text && state.docs.some(d => d.id === s.document_id && d.permission === "download") ? `<br><small>${esc(s.text.slice(0,120))}${s.text.length > 120 ? "…" : ""}</small>` : ""}${s.source_heading ? `<br><small>${esc(s.source_heading)}</small>` : ""}</td><td>${action("match-preview", "预览", s.document_id + ":" + page)}</td></tr>`;
            })
          )}</section>`;
          return;
        }
        if(!data) data = await api(task === "ask" ? "/api/ask" : "/api/compose", {
          query: f.get("query"),
          task,
          async: task === "ask" || ids.length > 0,
          filters,
        });
        if (data.state === "queued" && task === "ask") {
          data = await waitAnswer(data.id);
        } else if (data.state === "queued") {
          state.jobScope="";
          state.page = "jobs";
          location.hash = "jobs";
          await render();
          message(joint()?"综合编写已提交，完成一节即暂存，可查看或停止。":"已按资料拆分提交；每份处理后保存，可在任务中查看或停止。");
          return;
        }
        answerElement.innerHTML = `<section class="panel answer"><h2>知识助手</h2><p class="hint">AI 生成内容仅供参考，请核验引用原文、版本和适用范围。</p>${data.paragraphs.map((p) => `<p>${answerParagraph(p, data.sources)}</p>`).join("")}${data.missing.length ? `<h3>资料不足或待确认</h3><ul>${data.missing.map((x) => `<li>${esc(typeof x === "string" ? x : x.text || JSON.stringify(x))}</li>`).join("")}</ul>` : ""}<details><summary>来源详情 · ${data.sources.length} 条</summary>${data.sources.map((s, index) => `<p class="sources">[${index + 1}] ${esc(citationLabel(s))}${videoJump(s)}</p>`).join("")}</details>${data.validity_warnings.map((w) => `<p class="hint">${esc(w)}</p>`).join("")}</section>`;
      } catch (err) {
        if (err.subscriptionRequired) answerElement.replaceChildren(...previous);
        else answerElement.innerHTML = empty("本次未生成", err.message);
      } finally {
        controls.forEach(c=>c.disabled=false);
        b.textContent = searchOnly ? "仅检索资料" : submitLabel();
      }
    };
  },
  async jobs(el) {
    const [library,projects] = await Promise.all([api("/api/jobs"),loadProjects()]);
    let more=library.length===100;
    while(more && library.length<(state.jobLimit||100)){
      const next=await api("/api/jobs?offset="+library.length);
      library.push(...next);
      more=next.length===100;
    }
    if(state.page!=="jobs")return;
    const labels={"upload-file":"项目上传","template-upload":"模板上传",share:"纳入内部知识库",analyze:"项目解析",generate:"报告生成",assembly:"组装总稿",preflight:"资料预检",
      "knowledge-qa":"项目问答","structured-extract":"结构化提取",upload:"资料解析入库",feed:"官方来源检查",answer:"知识问答",compose:"知识编写"};
    const rows=library.map(r=>({...r,scope:"library",name:"共享知识库",description:progressText(r.progress),
      buttons:["queued","running"].includes(r.state)?action("cancel-job","停止",r.id)+
        (r.kind==="compose"&&r.state==="running"?action("job-result","查看进度",r.id):""):
        ["compose","answer"].includes(r.kind)?action("job-result","查看已完成结果",r.id):videoJobLink(r)}));
    for(const p of projects) {
      const project={scope:p.id,name:p.name,buttons:action("open-project","打开项目",p.id)};
      for(const t of p.tasks) rows.push({...project,...t,description:t.progress,
        buttons:t.state==="running" && !["share","upload-file","template-upload"].includes(t.kind)?action("stop-project","停止",p.id):project.buttons});
      for(const f of p.files) rows.push({...project,kind:"项目上传",state:"completed",created:f.uploaded,
        description:f.name+" · "+(!f.active?"暂不使用":f.read_status||"待读取"),
        buttons:f.active && f.video && f.read_status?.includes("抽帧") ?
          action("match-preview","视频解析明细",videoKey(p,f)+":1")+project.buttons:project.buttons});
    }
    rows.sort((a,b)=>b.created-a.created);
    el.innerHTML=`<div class="toolbar">${label("所属项目",select("job-project",[["","全部任务"],["library","共享知识库"],...projects.map(p=>[p.id,p.name])],state.jobScope))}
      <button id="reload-jobs">刷新任务</button></div><div id="job-rows"></div>${more?'<button id="more-jobs">加载更早的知识库任务</button>':""}`;
    if(more)$("#more-jobs").onclick=()=>{state.jobLimit=library.length+100;render();};
    const filter=$('[name="job-project"]');
    const draw=()=>{
      state.jobScope=filter.value;
      if(more)$("#more-jobs").hidden=!!filter.value&&filter.value!=="library";
      const visible=rows.filter(r=>!filter.value||r.scope===filter.value);
      $("#job-rows").innerHTML=visible.length?table(["所属项目","任务","状态","处理说明","提交时间","操作"],
        visible.map(r=>`<tr><td>${esc(r.name)}</td><td>${esc(labels[r.kind]||r.kind)}</td><td>${status(r.state)}</td><td class="filename">${esc(r.description)}</td><td>${r.created?esc(date(r.created)):"—"}</td><td>${r.buttons}</td></tr>`)):
        empty("暂无任务","上传资料或开始编写后，任务会出现在这里。");
    };
    filter.onchange=draw;
    $("#reload-jobs").onclick=render;
    draw();
    const url=new URL(location.href);
    if(url.searchParams.has("video")){
      const did="project-"+url.searchParams.get("project_id")+"-"+url.searchParams.get("video");
      url.searchParams.delete("video");
      history.replaceState(null,"",url);
      if(projectVideos.has(did)) await showPreview(did);
    }
    if (rows.some(r=>["queued","running"].includes(r.state)))
      state.poll=setTimeout(()=>{if(state.page==="jobs")render();},5000);
  },
  async knowledge(el) {
    const feeds = await api("/api/feeds");
    const recommendations = await api("/api/feed-recommendations");
    state.recommendations = recommendations;
    const projectId = new URLSearchParams(location.search).get("project_id");
    const projectTopics = window.ANSHE_EMBEDDED && projectId
      ? await fetch("/api/knowledge/recommendations?project_id=" + encodeURIComponent(projectId))
          .then((r) => r.ok ? r.json() : null).catch(() => null)
      : null;
    const suggestions = await api("/api/regulation-topics");
    const topics = projectTopics?.topics || suggestions.topics;
    state.regulationTopics = [...topics, ...suggestions.updates];
    el.innerHTML = `<div class="toolbar">${action("new-feed", "添加官方订阅源", "", "primary")}${action("updates", "更新日志")}<p class="hint">启用后每日检查；失败一小时后重试。新内容和修订均需审核。</p></div>${table(
      ["名称 / 官方页面", "类型", "最近检查", "状态 / 下次检查", "操作"],
      feeds.map(
        (f) =>
          `<tr><td class="filename">${esc(f.name)}<small><a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer">打开政府来源</a></small></td><td>${({listing: "法规发布目录", standard_catalog: "标准目录", document: "单份法规"})[f.kind] || "官方来源"}</td><td>${f.last_checked ? esc(date(f.last_checked)) : "尚未检查"}</td><td>${f.error ? esc(f.error) : f.enabled ? "已启用" : "已停用"}<small>${f.next_check ? esc(date(f.next_check)) : "等待首次调度"}</small></td><td><div class="actions">${action("check-feed", "立即检查", f.id)}${action("snapshots", "结果 / 快照", f.id)}${action("edit-feed", "编辑", f.id)}</div></td></tr>`,
      ),
    )}<details class="panel"><summary>查看全部官方来源与推荐目录</summary>${recommendations.map((r, i) => `<p>${esc(r.name)} · <a href="${esc(r.url)}" target="_blank" rel="noopener noreferrer">政府原页</a> ${action("add-recommended-feed", "添加每日检查", i)}</p>`).join("")}<h2>适合建立的公开知识</h2><p>按业务选择安全生产法律、工贸重大事故隐患标准、危险化学品和有限空间规章，以及项目适用的地方文件。国家标准平台可能只公开目录或受版权限制，不能将目录摘要当作标准全文。</p><p class="hint">添加完整政府目录 URL 可发现新法规；每轮最多检查20个相关链接，未能取得全文时保留失败原因。来源白名单固定为 HTTPS 政府域名。</p></details>`;
    if (window.ANSHE_EMBEDDED) {
      const options = (items, offset) => items.map((topic, index) =>
        `<option value="${offset + index}">${esc(topic.title)}</option>`).join("");
      el.insertAdjacentHTML("afterbegin", `<section class="panel regulation-discovery"><h2>法规更新与补充推荐</h2>
        <div class="regulation-picker">
          <label>推荐主题或库内法规<select id="regulation-topic" aria-describedby="regulation-topic-reason">
            <optgroup label="补充法规">${options(topics, 0)}</optgroup>
            ${suggestions.updates.length ? `<optgroup label="检查库内法规更新">${options(suggestions.updates, topics.length)}</optgroup>` : ""}
          </select></label>
          ${action("discover-regulation", "查找官方文件", "", "primary")}
        </div>
        <p id="regulation-topic-reason" class="hint">${esc(state.regulationTopics[0]?.reason || "")}</p>
        <div id="regulation-candidates" aria-live="polite" hidden></div></section>`);
      const picker = $("#regulation-topic");
      picker.onchange = () => {
        $("#regulation-topic-reason").textContent = state.regulationTopics[Number(picker.value)]?.reason || "";
        $("#regulation-candidates").replaceChildren();
        $("#regulation-candidates").hidden = true;
        const search = el.querySelector('[data-action="discover-regulation"]');
        search.disabled = false;
      };
    }
    state.feeds = feeds;
    mountRegulationSearch(el);
  },
  async users(el) {
    const users = state.users = await api("/api/users");
    const phase = u => u.archived_at ? "已归档" : u.offboarded_at ? "已离职回收" : u.disabled ? "已停用" :
      u.expires < 0 ? "免费版" : u.expires && u.expires * 1000 <= Date.now() ? "已到期" : "正常";
    const controls = u => {
      if (u.archived_at) return "保留项目与审计记录";
      if (u.offboarded_at) return action("archive-employee","归档",u.id) + action("toggle-user","恢复为空账号",u.id);
      const other = u.id !== state.user.id;
      return [
        other ? action("toggle-user",u.disabled ? "恢复" : "停用",u.id) : "",
        action("reset-password","设置登录",u.id),
        action("expire-user","调整期限",u.id),
        other && state.user.role === "superadmin" ? action("role","角色",u.id) : "",
        other && isInternal() && u.role !== "superadmin" ? action("offboard","离职回收",u.id,"danger") : ""
      ].join("");
    };
    const options = ["未归档",...new Set(users.map(phase)),"全部账号"];
    el.innerHTML = `<div class="toolbar">${action("new-user",isInternal() ? "创建内部账号" : "创建订阅账号","","primary")}
      <label>账号状态<select id="account-phase">${options.map(x=>`<option>${x}</option>`).join("")}</select></label>
      <label>查找账号<input id="account-keyword" type="search" placeholder="姓名、登录名或部门"></label></div>
      <p class="hint">停用后可恢复。${isInternal() ? "离职回收会撤销凭据和授权。归档后只保留记录，不能再启用。" : "免费账号可编制报告，付费功能需开通订阅。"}</p><div id="account-results"></div>`;
    const filter = $("#account-phase"), keyword = $("#account-keyword");
    if (options.includes(state.accountPhase)) filter.value = state.accountPhase;
    function paint() {
      state.accountPhase = filter.value;
      const rows = users.filter(u => (filter.value === "全部账号" || (filter.value === "未归档" ? !u.archived_at : phase(u) === filter.value))
        && [u.name,u.username,u.department].some(v=>v?.toLowerCase().includes(keyword.value.trim().toLowerCase())));
      $("#account-results").innerHTML = `<p>共 ${rows.length} 个账号</p>` + table(
        ["名称 / 登录名","角色 / 部门","有效期","状态","操作"],
        rows.map(u=>`<tr><td>${esc(u.name)}<small>${esc(u.username || "未设置登录名")}</small></td>
          <td>${esc(names[u.role])}<small>${esc(u.department)}</small></td><td>${u.expires<0 ? "—" : esc(date(u.expires))}</td>
          <td><span class="status ${u.disabled ? "warn" : "good"}">${phase(u)}</span>
          ${u.offboarded_at ? `<small>回收 ${date(u.offboarded_at)}</small>` : ""}${u.archived_at ? `<small>归档 ${date(u.archived_at)}</small>` : ""}</td>
          <td><div class="actions">${controls(u)}</div></td></tr>`));
    }
    filter.onchange = keyword.oninput = paint;
    paint();
  },
  async audit(el) {
    const labels = {
      request:"接口请求", api_request:"密钥调用", denied:"拒绝访问", invalid_request:"无效请求", failure:"操作失败",
      login:"账号登录", platform_login:"工作台登录", login_denied:"登录失败", logout:"退出登录", owner_setup:"首次设置",
      login_rate_limit:"登录限流", rate_limit:"请求限流", original_rate_limit:"原件访问限流", account_update:"修改账号",
      employee_archive:"离职归档", employee_offboard:"离职回收", password_reset:"设置密码", user_create:"创建账号",
      recovery_change_send:"发送邮箱改密验证码", recovery_change:"通过邮箱修改密码",
      qq_sender_configure:"设置 QQ 发件邮箱", qq_sender_remove:"停用 QQ 发件邮箱",
      recovery_bind_send:"发送邮箱绑定验证码", recovery_bind:"验证并绑定邮箱",
      recovery_reset_send:"发送找回密码验证码", recovery_reset:"通过邮箱重设密码", recovery_unavailable:"邮箱验证服务不可用",
      role_change:"调整角色", grant:"文件授权", batch_grant:"批量授权", view_grants:"查看授权", customer_register:"客户注册",
      customer_register_denied:"注册被拒绝",api_key_create:"创建密钥", api_key_revoke:"撤销密钥",
      ingest:"资料入库",approve:"审核通过",preview:"预览", preview_original:"原件预览",preview_video:"视频预览",
      download:"下载原件", files_export:"批量导出",history:"查看历史", rollback:"回滚版本",version_compare:"对比版本",
      video_frame_text:"查看视频文字",view_catalog:"查看目录",view_metadata:"查看元数据", search:"检索资料",
      qa_retrieve:"问答检索", qa_answer:"知识问答", reading_guide:"条款解读", retrieval_evaluation:"检索评测",
      audit_export:"导出审计", project_view:"查看项目", project_change:"更新项目", report_export:"导出报告",
      job_submit:"提交任务",job_cancel:"请求取消任务",job_cancelled:"任务已取消",job_completed:"任务完成",job_failed:"任务失败",job_result:"查看任务结果",
      plan_save:"保存套餐",order_create:"创建订单",transfer_submit:"提交付款说明",transfer_reject:"退回核账",payment_confirmed:"确认付款",subscription_required:"需开通订阅",
      regulation_search:"搜索法规与标准",feed_save:"保存法规来源",feed_check:"检查法规更新",feed_fallback:"使用备用法规来源",official_repeal:"标记废止",snapshot_read:"读取快照",view_regulation_updates:"查看法规更新",
      encrypted_backup:"加密备份",encrypted_restore:"恢复备份",category_save:"保存分类",category_delete:"删除分类",message_create:"提交留言",message_reply:"回复留言",
      model_config:"配置模型",notice_publish:"发布公告",organization_create:"创建组织",organization_member_create:"添加组织成员",
      account_enable:"恢复账号",account_disable:"停用账号"
    };
    const filters = new URLSearchParams({view:"page"});
    const pages = [""];
    async function loadPage() {
      filters.set("before", pages.at(-1));
      const data = await api("/api/audit?" + filters);
      if (!el.querySelector("#audit-filter")) {
        el.innerHTML = `<form id="audit-filter" class="toolbar">
          <label>账号<select name="actor"><option value="">全部账号</option>${data.actors.map(a=>`<option value="${esc(a.actor)}">${esc(a.account === "anonymous" ? "未登录" : [a.name,a.account].filter(Boolean).join(" · "))}</option>`).join("")}</select></label>
          <label>操作<select name="action"><option value="">全部操作</option>${data.actions.map(a=>`<option value="${esc(a)}">${esc(labels[a] || a)}</option>`).join("")}</select></label>
          <label>开始日期<input type="date" name="start"></label><label>结束日期<input type="date" name="end"></label>
          <button class="primary" type="submit">筛选</button><button type="reset">重置</button></form>
          <div class="toolbar">${action("export-audit","导出全部审计 CSV") + action("verify-audit","校验日志完整性")}</div>
          <p class="hint">按北京时间筛选，包含结束日。导出包含本域全部记录。文件名按当前目录显示，展开可查看原始标识。</p><div id="audit-list"></div>`;
        const form = $("#audit-filter");
        form.onsubmit = event => {
          event.preventDefault();
          const values = new FormData(form);
          if (values.get("end") && values.get("start") > values.get("end")) return message("结束日期不能早于开始日期");
          for (const [k,v] of values) filters.set(k,v);
          pages.splice(1);
          loadPage().catch(e=>message(e.message));
        };
        form.onreset = () => setTimeout(()=>form.requestSubmit(),0);
      }
      const rows = data.rows;
      $("#audit-list").innerHTML = table(["北京时间","账号","操作","文件或对象","结果","IP / 浏览器"],rows.map(r=>{
        const target = r.files.join("、") || r.subject;
        return `<tr><td>${date(r.at)}</td><td>${esc(r.account==="anonymous"?"未登录":r.account)}</td>
          <td>${esc(labels[r.action]||r.action)}</td><td class="filename">${target ? `<details><summary>${esc(target)}</summary>${esc(r.target)}</details>` : esc(r.target)}</td>
          <td>${esc(({ok:"成功",denied:"已拦截",failed:"失败"})[r.outcome]||r.outcome)}</td><td>${esc(r.ip)}<small>${esc(r.device)}</small></td></tr>`;
      })) + `<div class="toolbar"><button id="audit-prev" ${pages.length===1?"disabled":""}>上一页</button>第 ${pages.length} 页 · ${rows.length} 条<button id="audit-next" ${data.more?"":"disabled"}>下一页</button></div>`;
      $("#audit-prev").onclick = () => { pages.pop(); loadPage().catch(e=>message(e.message)); };
      $("#audit-next").onclick = () => { pages.push(rows.at(-1).id); loadPage().catch(e=>message(e.message)); };
    }
    await loadPage();
  },
  async billing(el) {
    const [plans, orders, sub] = await Promise.all([
      api("/api/plans"),
      api("/api/orders"),
      api("/api/subscription"),
    ]);
    state.plans = plans;
    state.orders = orders;
    for (const o of orders) o.deadline = Date.now() + (o.expires-o.server_time)*1000;
    const admin = state.user.role === "superadmin";
    const member = Boolean(state.user.parent_id);
    const activeSubscription = Boolean(sub && !state.status.free_tier);
    const name = plans.find((p) => p.id === sub?.plan_id)?.name || sub?.plan_id;
    const price = (cents) => cents > 0 ? `¥${(cents / 100).toFixed(2)}` : "未定价";
    const summary = state.status.free_tier
      ? (sub ? "订阅已到期。" : "") + "当前为免费版，可编写和预览报告、检索公开资料。开通后可导出成果、下载授权原件和使用 AI 知识问答。"
      : sub
      ? `${member ? "企业主账号套餐" : "订阅套餐"}：${esc(name)}，到期：${esc(date(sub.expires))}`
      : admin ? "在此管理上架套餐和客户订单。" : "管理员授权期限：" + esc(date(state.user.expires));
    const refresh = state.status.billing_only || state.status.free_tier ? action("refresh-subscription", "刷新开通状态") : "";
    el.innerHTML = `<section class="panel"><h2>订阅状态</h2><p>${summary}</p><p class="hint">${state.status.payments_configured ? "付款确认后开通。可用方式 · " + state.status.payment_channels.map(ch => paymentNames()[ch]).join(" / ") : "当前为测试模式，创建订单不会扣款。需要试用请联系管理员开通。"}${member ? " 购买和续费由企业主账号办理。" : ""}</p>${refresh}</section><div class="toolbar">${admin ? action("new-plan", "新增套餐", "", "primary") : ""}</div>${!admin && !plans.length ? empty("暂无上架套餐", "请联系管理员了解开通方式。") : table(
      ["套餐", "月付 / 年付", "权限额度", "操作"],
      plans.map((p) => {
        const buying = admin ? action("edit-plan", "编辑", p.id) : member ? "" :
          activeSubscription && p.id !== sub.plan_id ? "<small>当前套餐到期后可切换</small>" :
          (p.price_cents > 0 ? action("buy-month", activeSubscription ? "按月续订" : "按月购买", p.id) : "") +
          (p.annual_price_cents > 0 ? action("buy-year", activeSubscription ? "按年续订" : "按年购买", p.id) : "");
        return `<tr><td>${esc(p.name)}${admin ? `<small>${p.active ? "已上架" : "已下架"}</small>` : ""}</td><td>${price(p.price_cents)} / ${price(p.annual_price_cents)}</td><td>每日问答 ${esc(p.entitlements.daily_questions ?? 0)} 次 / 下载 ${esc(p.entitlements.daily_downloads ?? 0)} 次<small>席位 ${esc(p.entitlements.seats ?? 1)}</small></td><td><div class="actions">${buying}</div></td></tr>`;
      }),
    )}<section class="panel"><h2>订单记录</h2>${table(
      ["订单", "金额", "渠道", "状态", "创建时间", "支付时间", "操作"],
      orders.map(
        (o) =>
          `<tr><td>${esc(o.id)}${admin ? `<small>账号 ${esc(o.user_id)}</small>` : ""}</td><td>¥${(o.amount_cents / 100).toFixed(2)}</td><td>${paymentNames()[o.channel] || "—"}</td><td>${status(o.status)}</td><td>${esc(date(o.created))}</td><td>${o.paid_at ? esc(date(o.paid_at)) : "—"}</td><td>${orderAction(o,admin)}</td></tr>`,
      ),
    )}</section>`;
  },
  async messages(el) {
    const [notices, messages] = await Promise.all([
      api("/api/notices"),
      api("/api/messages"),
    ]);
    state.messages = messages;
    el.innerHTML = `<div class="toolbar">${action("message", "提交留言", "", "primary")}${state.user.role === "superadmin" ? action("notice", "发布公告") : ""}</div><section class="panel"><h2>系统公告</h2>${notices.length ? notices.map((n) => `<article class="notice-item"><h3>${esc(n.title)}</h3><small>${esc(date(n.created))}</small><p>${esc(n.content)}</p></article>`).join("") : empty("暂无公告", "管理员发布的公告会出现在这里。")}</section><section class="panel"><h2>留言与反馈</h2>${messages.length ? messages.map((m) => `<article class="notice-item"><p>${esc(m.content)}</p><small>${esc(date(m.created))}</small>${m.reply ? `<p>管理员回复：${esc(m.reply)}</p>` : ""}${state.user.role === "superadmin" ? action("reply-message", "回复", m.id) : ""}</article>`).join("") : empty("暂无留言", "可提交使用问题，管理员将在此回复。")}</section>`;
  },
  async settings(el) {
    const account = state.user;
    const recovery = api("/api/recovery/info").catch(() => null);
    const sender = account.role === "superadmin" ? api("/api/recovery/sender").catch(() => null) : null;
    const keys = state.status.billing_only ? [] : await api("/api/api-keys").catch(() => null);
    if (state.page !== "settings" || account !== state.user) return;
    el.innerHTML = `<section id="account-security" class="panel">
        <h2>登录与找回密码</h2>
        <div class="account-setting"><div><strong>登录密码</strong>
          <p class="hint">${account.username ? "登录名 · " + esc(account.username) : "首次连接后，请设置登录名和密码。"}</p></div>
          ${action("self-password", account.username ? "修改密码" : "设置登录名和密码", "", "primary")}</div>
        <div class="account-setting"><div><strong>验证邮箱</strong>
          <p class="hint" id="recovery-info" role="status">正在读取绑定状态…</p></div>
          <span id="email-action" class="account-actions"></span></div>
        ${sender ? '<div class="account-setting" id="sender-settings"><div><strong>验证码发件邮箱</strong><p class="hint" role="status">正在读取发信配置…</p></div><span class="account-actions"></span></div>' : ""}
      </section>${state.user.role === "superadmin" ? `<section class="panel"><h2>独立内网模型</h2><p>仅允许本机或固定内网 IP，不继承报告 Demo 的云模型配置。</p><div class="form-actions">${action("local-model", "配置本地或公司模型")}</div></section>` : ""}<section class="panel"><h2>API 凭据</h2><p>API 密钥只在创建时显示一次。请按需授权并设置到期时间。</p>${window.ANSHE_EMBEDDED && state.user.role === "customer" ? `<p>客户 API 根地址 <code>${esc(location.origin)}/commercial/v1</code></p>
        <details><summary>调用示例与订阅限制</summary>
          <p>使用上面的根地址，追加 <code>/api/me</code> 查看账号，或对 <code>/api/search</code> 提交检索词。仅能查询本账号获授权的公开资料，问答和原件下载需要有效订阅。密钥过期或撤销后，请在这里重新创建。</p>
          <pre>curl "${esc(location.origin)}/commercial/v1/api/me" -H "Authorization: Bearer $ANSHE_API_KEY"</pre>
        </details>` : ""}<div class="form-actions">${action("new-key", "创建 API 密钥")}</div></section>${keys === null ? empty("暂时无法读取 API 凭据", "请稍后刷新。") : table(
      ["用途", "范围", "到期时间", "状态", "操作"],
      keys.map(
        (k) =>
          `<tr><td>${esc(k.label)}</td><td>${esc(k.scopes)}</td><td>${esc(date(k.expires))}</td><td>${k.disabled ? "已撤销" : "有效"}</td><td>${k.disabled ? "" : action("revoke-key", "撤销", k.id)}</td></tr>`,
      ),
    )}${state.status.realm === "commercial" ? `<section class="panel"><h2>企业多账号</h2><div class="form-actions">${action("new-org", "创建企业空间")}${action("member", "添加成员")}</div><div id="organizations"></div></section>` : ""}`;
    if (state.status.billing_only) el.replaceChildren($("#account-security"));
    const info = $("#recovery-info");
    recovery.then(result => {
      if (!info.isConnected || account !== state.user) return;
      if (!result) {
        info.textContent = "暂时无法读取绑定状态。你仍可修改密码。";
        return;
      }
      const {configured, email_masked, has_password} = result;
      $("#account-security [data-action=self-password]").textContent =
        has_password ? "修改密码" : "设置登录名和密码";
      const note = email_masked ? "已验证 " + email_masked + "。" : "尚未绑定。";
      if (!configured) info.textContent = note + (sender ? "暂时无法发送验证码，请查看下方的发件邮箱状态。" : "暂时无法发送验证码，请联系管理员。");
      else if (!has_password) info.textContent = "请先设置登录名和密码，重新登录后再绑定邮箱。";
      else {
        info.textContent = note + (email_masked ? "可用验证码修改或找回密码。" : "绑定后可用验证码修改或找回密码。");
        $("#email-action").innerHTML = (email_masked ? action("email-password", "用邮箱验证码改密", email_masked, "primary") : "") +
          action("bind-email", email_masked ? "更换邮箱" : "绑定邮箱", email_masked);
      }
    });
    if (sender) Promise.all([sender, recovery]).then(([config, accountInfo]) => {
      if (!info.isConnected || account !== state.user) return;
      const notice = $("#sender-settings .hint");
      const buttons = $("#sender-settings .account-actions");
      if (!config) notice.textContent = "发信设置暂时不可用，请刷新重试。";
      else if (config.mode === "shared") notice.textContent = "订阅账号已使用共用发件邮箱，由企业内部主管理员统一维护，无需另行设置。";
      else if (config.mode === "shared_unavailable") notice.textContent = "共用发件邮箱暂不可用，请联系企业内部主管理员检查发信设置。";
      else if (config.mode === "environment") notice.textContent = "由服务器配置发信。如需变更，请联系部署管理员。";
      else if (!accountInfo?.has_password) notice.textContent = "先设置主管理员登录密码，重新登录后即可设置发信。";
      else if (!window.isSecureContext) notice.textContent = "请使用 HTTPS 或本机工作台设置发信。";
      else {
        const enabled = config.mode === "qq";
        const scope = config.publishes_shared ? "publish" : config.fallback_shared ? "fallback" : "single";
        buttons.dataset.senderScope = scope;
        notice.textContent = config.mode === "error" ? "暂时无法读取发信配置，请核对服务器设置。" :
          (enabled ? config.masked + " 已启用。" : "尚未启用。") + qqSenderScope(scope);
        buttons.innerHTML = action("qq-sender", enabled ? "更换发件邮箱" : "设置 QQ 发件邮箱", enabled ? "replace" : "configure") +
          (enabled ? action("qq-sender", "停用", "remove") : "");
      }
    });
    if ($("#organizations")) {
      const target = $("#organizations");
      try {
        state.organizations = await api("/api/organizations");
        target.innerHTML = state.organizations
          .map((o) => `<p>${esc(o.name)} · ${o.seats} 个成员席位</p>`)
          .join("");
      } catch {
        target.textContent = "暂时无法读取企业成员信息。";
      }
    }
  },
};
function selected() {
  const ids = [...state.selected];
  if (!ids.length) throw Error("请先勾选需要操作的资料");
  return ids;
}
async function upload(existing) {
  const batch = Array.isArray(existing),
    single = existing && !batch ? existing : null;
  const old = single ? await api("/api/metadata?id=" + single.id) : {};
  const submitted = new Set();
  const video = file => /\.(mp4|mov|mkv|avi|webm|m4v)$/i.test(file.name);
  form(
    batch ? "批量更新所选文件" : single ? "上传新修订" : "上传资料",
    label(
      "选择文件",
      `<input name="files" type="file" ${single ? "" : "multiple"} required>`,
      true,
    ) +
      (isInternal() ? '<p class="hint full">内部资料可混选视频和文档。视频逐个提交，每个最大 512 MB、最长 2 小时，支持 MP4、MOV、MKV、AVI、WebM、M4V。</p>' : "") +
      '<p class="hint full">每批最多 10 份，非视频资料合计不超过 200 MB。关闭窗口将停止后续提交，已入队任务可在任务中心查看。</p>' +
      '<p class="full" role="status" id="upload-progress" hidden></p><p class="full verification-error" role="alert" data-form-error></p>' +
      (batch
        ? '<p class="hint full">选择与所选资料同名的新版文件；重名资料请单独更新。</p>'
        : label(
            "部门",
            input(
              "department",
              "text",
              single?.department || state.user.department || "",
            ),
          ) +
          label(
            "资料类别",
            select(
              "classification",
              state.status.realm === "commercial"
                ? [["public_regulation", "公开法规标准"]]
                : [
                    ["internal", "公司内部资料"],
                    ["public_regulation", "公开法规标准"],
                  ],
              single?.classification,
            ),
          ) +
          label(
            "公开法规的官方来源",
            input(
              "source_url",
              "url",
              old.source_url || "",
              'placeholder="https://www.mem.gov.cn/..."',
            ),
            true,
          )),
    async (f) => {
      const files = f.getAll("files");
      if (!files.length || files.length>10 || files.some(file=>!file.size))
        throw Error("每批请选择 1—10 份非空资料");
      if (new Set(files.map(file=>file.name)).size!==files.length)
        throw Error("同名文件请分批提交");
      if (files.filter(file=>!video(file)).reduce((n,file)=>n+file.size,0)>200_000_000)
        throw Error("非视频资料每批合计不能超过 200 MB");
      const entries=files.map(file=>{
        const matches=batch?existing.filter(d=>d.name===file.name):[single];
        if(matches.length!==1)throw Error(file.name+" 未能唯一对应到所选资料，请单独更新");
        const doc=matches[0], department=doc?.department??f.get("department");
        const classification=doc?.classification??f.get("classification");
        if(video(file)){
          if(!isInternal()||classification!=="internal")throw Error("视频仅可上传到内部资料");
          if(file.size>512_000_000)throw Error(file.name+" 超过视频上限 512 MB");
        }
        return {file, id:doc?.id, department, classification,
          key:JSON.stringify([doc?.id,file.name,file.size,file.lastModified])};
      });
      const pending=entries.filter(e=>!submitted.has(e.key));
      const dialog=$("#detail"), picker=$("#detail-form [name=files]"), progress=$("#upload-progress");
      const controller=new AbortController(), stop=()=>controller.abort();
      dialog.addEventListener("close",stop,{once:true});
      progress.hidden=false;
      picker.disabled=true;
      $("#detail-form [data-form-error]").textContent="";
      const show=name=>{
        const done=entries.filter(e=>submitted.has(e.key)).length;
        progress.textContent=`已提交 ${done}/${entries.length} 份 · ${name}`;
      };
      try {
        const jobs=await api("/api/jobs",undefined,false,controller.signal);
        if(jobs.filter(j=>j.user_id===state.user.id&&["queued","running"].includes(j.state)).length+pending.length>10)
          throw Error("当前队列剩余位置不足，请等前一批任务完成后再提交");
        const payload=async ({file,id,department,classification})=>{
          show("读取 "+file.name);
          const content=await new Promise((resolve,reject)=>{
            const reader=new FileReader();
            reader.onload=()=>resolve(String(reader.result).split(",")[1]);
            reader.onerror=()=>reject(Error(file.name+" 读取失败"));
            reader.readAsDataURL(file);
          });
          return {id,name:file.name,department,classification,content_base64:content,
            metadata:{source_url:f.get("source_url")||old.source_url||""}};
        };
        const normal=pending.filter(e=>!video(e.file));
        if(batch && normal.length){
          const payloads=[];
          for(const entry of normal){
            controller.signal.throwIfAborted();
            payloads.push(await payload(entry));
          }
          show("批量更新 "+normal.length+" 份文档");
          await api("/api/bulk-update",{files:payloads},false,controller.signal);
          for(const e of normal)submitted.add(e.key);
        }
        for(const e of pending){
          if(submitted.has(e.key))continue;
          controller.signal.throwIfAborted();
          if(video(e.file)){
            const params=new URLSearchParams({name:e.file.name,department:e.department});
            if(e.id)params.set("id",e.id);
            show(`上传 ${e.file.name}（${(e.file.size/1e6).toFixed(1)} MB）`);
            await api("/api/upload-video?"+params,e.file,false,controller.signal);
          }else{
            const data=await payload(e);
            show("上传 "+e.file.name);
            await api("/api/upload",data,false,controller.signal);
          }
          submitted.add(e.key);
        }
      }catch(err){
        show("提交暂停");
        throw Error(err.message+"。请核对任务中心。留在本窗口重试将跳过已确认提交的文件。");
      }finally{
        picker.disabled=false;
        dialog.removeEventListener("close",stop);
      }
      state.jobScope="";
      state.page = "jobs";
      location.hash = "jobs";
    },
    "提交本地解析任务",
  );
}
let previewRequest, permissionCheck, watermarkClock;
function releasePreview() {
  clearTimeout(permissionCheck);
  clearInterval(watermarkClock);
  previewRequest?.abort();
  previewRequest = null;
  state.preview = null;
  $("#detail").classList.remove("preview-masked");
  if (state.blob) URL.revokeObjectURL(state.blob);
  state.blob = null;
}
$("#detail").addEventListener("close", () => {
  if ($("#detail").open) return;
  if ($("#detail-content .account-form")) $("#detail-content").replaceChildren();
  if (!previewRequest) return;
  releasePreview();
  $("#detail-content").replaceChildren();
});

function renderClause(c) {
  const line = item => `<p class="rule-line"><small>${esc(item.locator)}</small>${esc(item.text).replace(/禁止|严禁|不得|不准|不应|必须|应当|须按|要求|应(?=设置|建立|符合|采取|进行|配备|满足|按照|及时|有|对|由|保持|制订|制定|在|确保|保存|具备|提供|采用|检查|安装|明确|防止|使用|根据|定期)/g, word => `<mark class="${/禁止|严禁|不得|不准|不应/.test(word)?"ban":word==="必须"?"must":"require"}">${word}</mark>`)}</p>`;
  return line(c) + (c.items?.length ? `<details class="guide-items"><summary>展开原文分项（${c.items.length}）</summary>${c.items.map(line).join("")}</details>` : "");
}

function guideContent(g) {
  const summary = `<div class="guide-title"><strong>法规解读</strong>${status(g.status)}</div>
    <p>${esc(g.industry.join(" · ") || "行业待核对")}</p>
    <p class="hint">约束条款 ${g.counts.mandatory_clauses} · 风险提示 ${g.counts.risk_prompts} · 预案匹配 ${g.counts.emergency_matches}</p>`;
  if (!g.text_access) return summary + '<p class="hint">当前仅可预览，请在左侧原页核对条文。</p>';
  const clauses = (g.mandatory_clauses || []).map(renderClause).join("");
  const scope = g.applicability || (g.scope_clauses || []).map(c => c.text + " · " + c.locator).join("\n");
  const source = /^https:\/\//.test(g.source_url || "") ? `<a href="${esc(g.source_url)}" target="_blank" rel="noopener noreferrer">官方来源</a>` : "";
  const scenes = (g.scenarios || []).map(c=>`<span class="scene-tag" title="${esc(c.locator)}">${esc(c.name)}</span>`).join("");
  return summary + `<h3>适用场景</h3>${scenes || "<p>未定位到具体场景，请结合适用范围核对。</p>"}<h3>适用范围</h3><p>${esc(scope || "未识别到明确范围，请核对原页。")}</p>
    <p class="hint">${esc(g.validity_evidence || "")}
    ${g.effective_date ? "实施 " + esc(g.effective_date) : ""}
    ${g.effective_to ? " 截止 " + esc(g.effective_to) : ""}</p>
    <p>${source} ${g.status_snapshot_id ? action("snapshot","废止依据",g.status_snapshot_id) : ""} ${g.snapshot_id ? action("snapshot", "查看快照", g.snapshot_id) : ""}</p>
    ${g.fetched_at ? `<small>抓取于 ${esc(date(g.fetched_at))}</small>` : ""}
    <details open><summary>合规要求摘选</summary>${(g.compliance_checks||[]).map(renderClause).join("") || "未识别到明确要求。"}</details>
    <details><summary>禁止、必须及要求条款</summary>${clauses || "<p>未识别到明确条款。</p>"}</details>
    <details open><summary>风险核对</summary>${(g.risk_prompts || []).map(c => `<p>${esc(c.text)}<small>${esc(c.locator)}</small></p>`).join("") || "待人工核对"}</details>
    <details open><summary>应急预案匹配</summary>${(g.emergency_matches || []).map(c => `<p>${esc(c.topic)}<small>依据 · ${esc(c.basis)} · ${esc(c.locator)}</small>
      ${c.documents?.length ? c.documents.map(d=>
        action("preview",d.name+" · v"+d.revision,d.id)+
        (d.match_type==="body" ? `<small>正文匹配 · ${esc(d.keyword)} · ${esc(d.locator)}</small><span>${esc(d.excerpt)}</span>` :
          "<small>标题相关，请打开预案核对内容。</small>")).join("") : "<small>建议类型，未找到有权预览的同主题预案。</small>"}</p>`).join("") || "未识别到明确的应急场景。"}</details>
    <p class="hint">按文本规则提取，适用性和完整性请对照原件核验。</p>`;
}

function monitorPreview(request, preview, headers) {
  const stamp = $(".moving-stamp span");
  const identity = (state.user.username || state.user.name).slice(0, 16) + " · " + state.user.id.slice(0, 8);
  const offset = (Date.parse(headers.get("date")) || Date.now()) - Date.now();
  const tick = () => {
    stamp.textContent = identity + "  " + new Date(Date.now() + offset).toLocaleString("zh-CN", {timeZone: "Asia/Shanghai", hour12: false});
  };
  clearInterval(watermarkClock);
  tick();
  watermarkClock = setInterval(tick, 1000);
  clearTimeout(permissionCheck);
  const verify = async () => {
    if (request.signal.aborted || !previewOpen()) return;
    try {
      const current = await api("/api/preview-status?id=" + encodeURIComponent(preview.did), undefined, false, request.signal);
      if (current.revision !== preview.revision || (preview.textAccess && !current.text_access))
        throw Error("权限或资料版本已变更，请刷新后重新打开。");
      if (!request.signal.aborted) permissionCheck = setTimeout(verify, 15000);
    } catch (e) {
      if (!request.signal.aborted) modal("预览已关闭", empty("请重新核对权限", e.message));
    }
  };
  permissionCheck = setTimeout(verify, 15000);
}

async function showPreview(did, page = 1, play = 0) {
  const doc = projectVideos.get(did) || state.docs.find((d) => d.id === did);
  const video = videoName(doc?.name);
  const previous = state.preview;
  const changing = $("#detail").open && previous?.did === did && $(".preview-wrap");
  const zoomed = changing?.classList?.contains("zoomed");
  if (!changing) {
    releasePreview();
    modal(doc?.name || "文档预览",
      `<div class="preview-stage"><div class="preview-wrap protected"><div class="preview-sheet"></div></div>
       <div class="moving-stamp" aria-hidden="true"><span></span></div></div>
       ${video && doc?.permission === "download" ? '<section class="regulation-guide video-guide protected" aria-label="视频解析明细">正在加载视频解析明细…</section>' : ""}
       ${!video && doc?.classification === "public_regulation" ? '<section class="regulation-guide protected" aria-label="法规解读">正在读取法规解读…</section>' : ""}
       <div class="page-controls"></div>`);
  }
  previewRequest?.abort();
  const request = new AbortController();
  previewRequest = request;
  const wrap = $(".preview-wrap");
  const controls = $(".page-controls");
  wrap.querySelector(".preview-progress")?.remove();
  const progress = document.createElement("span");
  progress.className = "preview-progress";
  progress.setAttribute("role", "status");
  progress.textContent = play ? `正在准备 ${play} 秒视频片段…` : /\.dwg$/i.test(doc?.name || "") ? "正在生成图纸预览，大型图纸首次打开可能需要数十秒…" : "正在打开…";
  wrap.append(progress);
  wrap.setAttribute("aria-busy", "true");
  const buttons = [...controls.querySelectorAll("button:enabled")];
  buttons.forEach(b => b.disabled = true);
  const id = encodeURIComponent(did);
  if (changing) monitorPreview(request, previous, new Headers());
  const path = play ? `/api/video?id=${id}&offset=${page - 1}&seconds=${play}` : `/api/page?id=${id}&page=${page}`;
  let nextUrl;
  try {
    const result = await api(path, undefined, true, request.signal);
    if (request.signal.aborted || !$("#detail").open) return;
    nextUrl = URL.createObjectURL(result.blob);
    const media = document.createElement(play ? "video" : "img");
    media.className = "preview-image";
    media.src = nextUrl;
    if (play) {
      media.controls = true;
      media.setAttribute("controlslist", "nodownload noremoteplayback");
      media.disablePictureInPicture = true;
    } else {
      media.alt = `${doc?.name || "文档"} · 第 ${page} 页`;
      media.draggable = false;
      await media.decode();
    }
    if (request.signal.aborted || !$("#detail").open) return;
    const count = play ? previous.count : Number(result.headers.get("X-Page-Count") || 1);
    state.preview = {did, page, count, play, revision: Number(result.headers.get("X-Document-Revision") || doc?.current_revision)};
    monitorPreview(request, state.preview, result.headers);
    const timeline = $(".video-guide");
    if (timeline) {
      const current = state.preview;
      current.textAccess = true;
      if (!changing || previous.revision !== current.revision || !timeline.querySelector(".video-rows")) {
        timeline.textContent = "正在加载视频解析明细…";
        api(`/api/preview?id=${id}&revision=${current.revision}`, undefined, false, request.signal).then(data => {
          if (request.signal.aborted) return;
          if (data.revision && data.revision !== current.revision) throw Error("版本已变更，请重新打开。");
          renderVideoGuide(timeline, did, data);
        }).catch(e => { if (!request.signal.aborted) timeline.textContent = e.message; });
      } else if (timeline.querySelector("input")?.value) timeline.refreshFrame?.();
    }
    const guide = $(".regulation-guide:not(.video-guide)");
    if (guide) {
      const current = state.preview;
      if (changing && previous.revision !== current.revision) guide.textContent = "正在读取法规解读…";
      if (!changing || previous.revision !== current.revision || !guide.querySelector(".guide-title")) {
        api("/api/reading-guide?id=" + id, undefined, false, request.signal).then(g => {
          if (request.signal.aborted) return;
          if (g.revision !== current.revision) throw Error("版本已变更，请重新打开。");
          current.textAccess = g.text_access;
          guide.innerHTML = guideContent(g);
        }).catch(e => { if (!request.signal.aborted) guide.textContent = e.message; });
      } else current.textAccess = previous.textAccess;
    }
    wrap.replaceChildren(media);
    wrap.classList.toggle("zoomed", !!zoomed && !play);
    wrap.scrollTo(0, 0);
    wrap.oncontextmenu = (e) => e.preventDefault();
    if (state.blob) URL.revokeObjectURL(state.blob);
    state.blob = nextUrl;
    nextUrl = null;
    if (play) {
      controls.innerHTML = action("back-to-frame", "返回画面", did) +
        `<span>从第 ${page-1} 秒起，最多 ${play} 秒</span>` +
        (play === 15 && page + 15 <= count ? action("play-long", "播放长片段（最多 120 秒）", did) : "");
      media.play().catch(() => {});  // Some browsers require a second gesture for sound.
    } else {
      controls.innerHTML = `${action("prev-page", "上一页")}<span aria-live="polite">${video ? "时间 " + (page - 1) + " 秒" : page + " / " + count + " 页"}</span>${action("next-page", "下一页")}${action("zoom-preview", "放大 / 还原")}${video ? action("play-video", "从这里播放", did) : ""}`;
      controls.querySelector('[data-action="prev-page"]').disabled = page <= 1;
      controls.querySelector('[data-action="next-page"]').disabled = page >= count;
    }
  } catch (e) {
    if (request.signal.aborted) return;
    if (changing) {
      if ([401, 402, 403].includes(e.status)) {
        modal("预览已关闭", empty("请重新核对权限", e.message));
        return;
      }
      monitorPreview(request, previous, new Headers());
      buttons.forEach(b => b.disabled = false);
      progress.textContent = e.message;
      progress.classList.add("preview-error");
    } else {
      $("#detail-content").innerHTML = empty("预览未完成", e.message) + action("preview", "重试", did);
    }
  } finally {
    if (nextUrl) URL.revokeObjectURL(nextUrl);
    if (request === previewRequest) wrap.removeAttribute("aria-busy");
  }
}
async function download(path, name) {
  const { blob } = await api(path, undefined, true);
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function progressText(text) {
  try {
    const r = JSON.parse(text);
    if (r.video) {
      const v = r.video;
      const subs = v.subtitle_tracks ? `独立字幕 ${v.subtitles} 段` : "无独立字幕轨";
      const speech = v.has_audio ? `语音转写 ${v.speech} 段` : "无音轨";
      return `${r.name} · 抽帧 ${v.frames} 张 · 画面文字 ${v.ocr} 帧 · ${subs} · ${speech} · ${r.note || "请到资料列表审核启用"}`;
    }
    if (r.revision) return "已入库 · 修订 v" + r.revision + " · 待审核";
    if (r.sections_completed && !r.sections_with_text) return "未生成正文，请查看各节资料缺口";
    if (r.sections_completed && r.sections_completed===r.sections_with_text) return "已生成 "+r.sections_completed+" 节草稿，请核对来源";
    if (r.sections_completed) return `已处理 ${r.sections_completed} 节 · ${r.sections_with_text} 节有正文 · 其余请核对缺口`;
    if (r.result_available) return "结果已保存，可查看";
    if (r.catalog_entries) return "已保存 " + r.catalog_entries + " 条标准线索，标记废止 " + (r.updated?.length||0) + " 份，详情见法规更新的结果与快照";
    if (Array.isArray(r.new))
      return (
        "新增 " +
        r.new.length +
        " 份，修订 " +
        r.updated.length +
        " 份" +
        (r.review_required ? "，请审核后使用" : "") + (r.failures?.length ? "，未完成 " + r.failures.length + " 项 · " + r.failures[0] : "")
      );
    return text;
  } catch {
    return text;
  }
}
async function waitAnswer(id) {
  state.activeTask = id;
  if ($("#answer"))
    $("#answer").innerHTML =
      `<div class="panel"><p id="answer-progress">等待内网模型处理…</p><div class="form-actions">${action("stop-answer", "停止本次回答", id)}</div></div>`;
  try {
    for (;;) {
      await new Promise((resolve) => setTimeout(resolve, 2500));
      const rows = await api("/api/jobs");
      const row = rows.find((r) => r.id === id);
      if (!row) throw Error("任务记录不可用，请在任务中心中查看");
      if ($("#answer-progress"))
        $("#answer-progress").textContent = progressText(row.progress);
      if (row.state === "completed")
        return (await api("/api/job-result?id=" + id)).documents[0];
      if (["failed", "cancelled", "interrupted"].includes(row.state))
        throw Error(row.progress);
    }
  } finally {
    state.activeTask = null;
  }
}

const actions = {
  "upgrade-frames": async id => {
    if(!confirm("将增量更新该项目的旧视频，保存新增画面文字并同步检索索引。保留已有语音转写，不调用写作模型。完成后请从任务中心重新打开视频。")) return;
    await api("/api/projects/"+id+"/analyze", {upgrade_video:true});
    $("#detail").close();
    state.jobScope=id;
    if (state.page==="jobs") await render();
    else location.hash="jobs";
    message("已开始补识别。可在任务中心查看进度或停止。");
  },
  "open-project": id => window.parent.postMessage({type:"anshe-project",id},location.origin),
  "stop-project-qa": id => api("/api/projects/"+id+"/cancel",{}),
  "stop-project": async id => {await api("/api/projects/"+id+"/cancel",{});await render();},
  "match-preview": value => {
    const [did, page] = value.split(":");
    return showPreview(did, Number(page));
  },
  updates: async () => {
    const rows = await api("/api/updates");
    modal("法规与标准更新日志", `<p class="hint">最近 100 条变化。点击快照查看当次抓取结果，点击对比核查当次修订。未变化的检查记录在各订阅源的快照中。</p>` +
      table(["抓取时间", "来源 / 文件", "本次变化", "操作"], rows.map(r =>
        `<tr><td>${esc(date(r.at))}</td><td class="filename">${esc(r.name || r.feed)}<small>${esc(r.feed)}</small></td>
         <td>${r.revision ? "v" + r.revision + " " + status(r.validity) : r.document_id ? "历史记录" : "标准目录"}</td>
         <td><div class="actions">${action("snapshot", "快照", r.id)}${r.revision > 1 ? action("update-diff", "对比", r.document_id + ":" + r.revision) : ""}</div></td></tr>`)));
  },
  "update-diff": value => {
    const [id, revision] = value.split(":");
    state.history = {id};
    return actions.compare(revision);
  },
  "stop-answer": async (id) => {
    await api("/api/cancel-job", { id });
    message("已请求停止模型调用");
  },
  "local-model": async () => {
    const m = await api("/api/model");
    form(
      "独立内网模型",
      label(
        "兼容 OpenAI 的内网地址",
        input("url", "url", m.url || "http://127.0.0.1:11434/v1", "required"),
        true,
      ) +
        label(
          "已安装的模型名称",
          input("model", "text", m.model || "qwen3.5:4b", "required"),
          true,
        ),
      async (f) => {
        await api("/api/model", Object.fromEntries(f));
        state.status = await api("/api/status");
      },
    );
  },
  close: () => $("#detail").close(),
  upload: () => upload(),
  update: (id) => upload(state.docs.find((d) => d.id === id)),
  preview: (id) => showPreview(id),
  "video-detail": async value => {
    const [id, revision] = value.split(":");
    if (revision) state.docs = await api("/api/documents");
    const doc = state.docs.find(d => d.id === id);
    if (doc?.permission !== "download") throw Error("当前无权读取解析原文");
    if (revision && Number(revision) !== Number(doc.current_revision)) throw Error("此任务对应旧版，请在资料列表查看当前版本。");
    return showPreview(id);
  },
  "prev-page": () => {
    const p = state.preview;
    if (p?.page > 1) return showPreview(p.did, p.page - 1);
  },
  "next-page": () => {
    const p = state.preview;
    if (p?.page < p.count) return showPreview(p.did, p.page + 1);
  },
  "zoom-preview": () => $(".preview-wrap")?.classList.toggle("zoomed"),
  "play-video": (id) => showPreview(id, state.preview.page, 15),
  "play-long": (id) => showPreview(id, state.preview.page, 120),
  "back-to-frame": (id) => showPreview(id, state.preview.page),
  download: (id) =>
    download(
      "/api/download?id=" + id,
      state.docs.find((d) => d.id === id)?.name || "原文件",
    ),
  categories: () => {
    const path = c => categoryLabel(c, state.categories);
    const list = [...state.categories].sort((a,b)=>path(a).localeCompare(path(b),"zh-CN"));
    modal("管理分类", action("category", "新增分类", "", "primary") +
      '<p class="hint">编辑可更名或调整上级。分类下有文件、子分类或关联套餐时，需先解除关联。</p>' +
      table(["分类路径", "操作"], list.map(c =>
        `<tr><td>${esc(path(c))}</td><td>${action("category","编辑",c.id)}${action("category-delete","删除",c.id,"danger")}</td></tr>`)));
  },
  category: (id) => {
    const item = state.categories.find(c=>c.id===id);
    const descendants = new Set(item ? [id] : []);
    if (item) {
      let previous;
      do {
        previous = descendants.size;
        for (const c of state.categories) if (descendants.has(c.parent_id)) descendants.add(c.id);
      } while (descendants.size !== previous);
    }
    const parents = state.categories.filter(c=>!descendants.has(c.id));
    form(item ? "编辑分类" : "新增分类",
      label("分类名称", input("name", "text", item?.name || "", 'required maxlength="100"')) +
      label("上级分类", select("parent_id", [["", "根目录"],
        ...parents.map(c=>[c.id, categoryLabel(c, state.categories)])], item?.parent_id || "")) +
      '<p class="full verification-error" role="alert" data-form-error></p>',
      f => api("/api/categories", {...Object.fromEntries(f), ...(item ? {category_id:id} : {})}));
  },
  "category-delete": id => {
    const item = state.categories.find(c=>c.id===id);
    if (!item) throw Error("请刷新资料列表");
    form("删除空分类",
      `<p class="full">确认删除「${esc(categoryLabel(item,state.categories))}」？此操作无法撤销。</p>
      <p class="full verification-error" role="alert" data-form-error></p>`,
      () => api("/api/category-delete", {category_id:id}), "确认删除");
  },
  "batch-category": () => {
    const ids = selected();
    form(
      "移动所选资料",
      label(
        "目标分类",
        select("category_id", [
          ["", "未分类"],
          ...state.categories.map((c) => [
            c.id,
            categoryLabel(c, state.categories),
          ]),
        ]),
        true,
      ),
      (f) =>
        api("/api/batch-documents", {
          ids,
          action: "category",
          category_id: f.get("category_id"),
        }),
    );
  },
  approve: () => batch("approve"),
  retire: () => batch("retire"),
  delete: () => batch("delete"),
  grant: async () => {
    const ids = selected();
    const users = (await api("/api/users")).filter(u => !u.disabled && ["employee", "customer"].includes(u.role));
    if (!users.length) throw Error("请先在账号与权限中创建可授权账号");
    const grants = ids.length === 1 ? await api("/api/grants?id=" + ids[0]) : null;
    const labels = {deny: "禁止访问", preview: "仅预览", download: "可预览、下载", qa: "仅 AI 问答"};
    const settings = users.map(u => {
      const current = grants && (labels[grants[u.id]] || (isInternal() ? labels.deny : "按订阅权限"));
      return `<label><input type="checkbox" name="users" value="${esc(u.id)}">
        <span>${esc(u.name)}${u.username ? " · " + esc(u.username) : ""}
        <small>${esc(u.department || "未指定部门")}${current ? " · " + current : ""}</small></span></label>`;
    });
    form(
      "设置文件权限",
      `<p class="full hint">${grants ? esc(state.docs.find(d => d.id === ids[0])?.name) + " · 下方显示当前权限" : "将统一修改所选 " + ids.length + " 份资料的权限"}。只修改勾选的账号。</p>
       <div class="full checklist permission-list">${settings.join("")}</div>` +
        label("新权限", select("mode", [
          ["", "请选择权限"],
          ["preview", "仅预览 · 禁止复制和下载原件"],
          ["download", "可预览和下载原件"],
          ["deny", "禁止访问 · 同时停用问答"],
          ["qa", "仅 AI 问答 · 不显示原文"],
        ]), true),
      (f) => {
        const user_ids = f.getAll("users"), mode = f.get("mode");
        if (!user_ids.length || !mode) throw Error("请勾选账号并选择新权限");
        return api("/api/batch-grants", {ids, user_ids, mode});
      },
      "保存权限",
    );
  },
  trash: async () => {
    const docs = await api("/api/trash");
    modal(
      "回收站",
      table(
        ["文件", "操作"],
        docs.map(
          (d) =>
            `<tr><td>${esc(d.name)}</td><td>${action("restore", "恢复为待审核", d.id)}</td></tr>`,
        ),
      ),
    );
  },
  restore: async (id) => {
    await api("/api/batch-documents", { ids: [id], action: "restore" });
    $("#detail").close();
    await render();
    message("已恢复，重新审核后可检索");
  },
  history: async (id) => {
    const rows = await api("/api/history?id=" + id);
    state.history = { id, rows };
    const choices = rows.map(r => [r.revision, "v" + r.revision]);
    const pick = rows.length > 1 ? `<div class="toolbar">
      <label>旧版${select("compare-before",choices,rows[1].revision)}</label>
      <label>新版${select("compare-after",choices,rows[0].revision)}</label>
      ${action("compare-pair","对比所选版本",id,"primary")}</div>` : "";
    modal(
      "版本历史",
      pick + table(
        ["版本", "保存时间", "内容摘要校验", "操作"],
        rows.map(
          (r) =>
            `<tr><td>v${r.revision}${r.revision===rows[0].revision?" · 当前":""}</td><td>${esc(date(r.created))}</td><td>${esc(r.sha256.slice(0, 16))}…</td><td><div class="actions">${r.revision > 1 ? action("compare", "与上一版比较", r.revision) : ""}${r.revision!==rows[0].revision && ["superadmin", "department_admin"].includes(state.user.role) ? action("rollback", "恢复此版", r.revision) : ""}</div></td></tr>`,
        ),
      ),
    );
  },
  "compare-pair": () => {
    const before = Number($('[name="compare-before"]').value);
    const after = Number($('[name="compare-after"]').value);
    if (before >= after) throw Error("请选择早于新版的旧版本");
    return actions.compare(after + ":" + before);
  },
  compare: async value => {
    const [revision, before] = String(value).split(":").map(Number);
    const h = state.history;
    const side = (change, n) => change.spans ? change.spans.map(part =>
      part[0]==="equal" ? esc(part[n]) : part[n] ? `<mark>${esc(part[n])}</mark>` : ""
    ).join("") : esc(n===1 ? change.before : change.after);
    const diff = await api(
      `/api/compare?id=${h.id}&before=${before || revision - 1}&after=${revision}`,
    );
    modal(
      "版本内容差异",
      `${action("history","返回版本历史",h.id)}
       ${!diff.changes.some(c=>c.kind!=="equal") ? "<p>可提取的正文无差异。图像、视频及排版变化请核对原件。</p>" : ""}
       <div class="diff-row"><strong>旧版 v${diff.before}</strong><strong>新版 v${diff.after}</strong></div>
       ${(diff.metadata_changes || []).map(c => `<div class="diff-row replace"><div>${esc(c.label)} · ${esc(names[c.before] || c.before || "未填写")}</div><div>${esc(c.label)} · ${esc(names[c.after] || c.after || "未填写")}</div></div>`).join("")}${diff.changes.map((c) => `<div class="diff-row ${esc(c.kind)}"><div>${side(c,1)}</div><div>${side(c,2)}</div></div>`).join("")}`,
    );
  },
  rollback: async (revision) => {
    if (!confirm("将此版本恢复为新修订？历史记录会保留，恢复后需重新审核。"))
      return;
    await api("/api/rollback", {
      id: state.history.id,
      revision: Number(revision),
    });
    $("#detail").close();
    await render();
    message("已恢复为新的待审核修订");
  },
  "edit-metadata": async (id) => {
    const m = await api("/api/metadata?id=" + id);
    form(
      "维护法规信息",
      label("编号与版本", input("version", "text", m.version || "")) +
        label(
          "实施日期",
          input("effective_date", "date", m.effective_date || m.effective_from || ""),
        ) +
        label(
          "有效截止日期（含当日）",
          input("effective_to", "date", m.effective_to || ""),
        ) +
        label(
          "有效状态",
          select(
            "validity_status",
            [
              ["unknown", "待核验"],
              ["current", "已核验现行"],
              ["upcoming", "尚未实施"],
              ["repealed", "已废止"],
              ["superseded", "已被替代"],
              ["revised", "已修订"],
            ],
            m.validity_status || "unknown",
          ),
        ) +
        label("官方来源", input("source_url", "url", m.source_url || "")) +
        label(
          "适用范围",
          input("applicability", "text", m.applicability || ""),
          true,
        ) +
        label(
          "核验说明",
          input("review_note", "text", m.review_note || ""),
          true,
        ),
      (f) => api("/api/metadata", { id, metadata: Object.fromEntries(f) }),
    );
  },
  "job-result": async (id) => {
    const result = await api("/api/job-result?id=" + id);
    const combined=["summary_joint","plan_joint"].includes(result.task);
    const count=new Set(result.documents.flatMap(d=>d.sources.map(s=>s.id.split(":")[0]))).size;
    const header=combined ? `<p class="scope-note">${result.method==="exact_names"?"按清单名称逐项精确核对 · 未调用生成模型。":""}已暂存 ${result.documents.length}/${result.sections_total} 节，检索命中 ${result.matched_count} 份，当前可见正文引用 ${count}/${result.selected_count} 份资料。${count<2?"现有引用不足两份，尚未形成跨资料印证。":""}仅供专业复核。</p>` : "";
    modal(
      combined ? (result.task==="plan_joint"?"应急预案 · 综合草稿":"多文档综合总结") : "已完成的编写结果",
      header+result.documents
        .map(
          (d) =>
            `<section class="panel answer"><h3>${esc(d.heading || state.docs.find(doc=>doc.id===d.id)?.name || d.sources[0]?.source || "资料处理结果")}</h3>${(d.validity_warnings||[]).map(w=>`<p class="hint">${esc(w)}</p>`).join("")}${d.paragraphs.map((p) => `<p>${answerParagraph(p, d.sources)}</p>`).join("")}<ul>${d.missing.map((m) => `<li>${esc(m)}</li>`).join("")}</ul><details><summary>参考来源</summary>${d.sources.map((s, index) => `<p>[${index + 1}] ${esc(citationLabel(s))}${videoJump(s)}</p>`).join("")}</details></section>`,
        )
        .join(""),
    );
  },
  "batch-update": () =>
    upload(state.docs.filter((d) => selected().includes(d.id))),
  "export-files": async () => {
    const { blob } = await api("/api/export-files", { ids: selected() }, true);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "所选资料原件.zip";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },
  interpretation: async (id) => {
    if (state.docs.find(d=>d.id===id)?.classification==="public_regulation") {
      const guide = await api("/api/reading-guide?id="+id);
      const manage = ["superadmin","department_admin"].includes(state.user.role)
        ? action("edit-metadata","维护版本与有效状态",id) : "";
      return modal("结构化知识与来源", manage + `<div class="knowledge-reading">${guideContent(guide)}</div>`);
    }
    const m = await api("/api/metadata?id=" + id);
    modal(
      "结构化知识与来源",
      `<p>有效状态：${esc(names[state.docs.find(d => d.id === id)?.validity_status || m.validity_status] || "待核验")}</p><p>行业检索标签：${esc((m.industry_tags || []).join("、") || "尚未加工")}</p>${m.source_url ? `<p><a href="${esc(/^https:\/\//.test(m.source_url) ? m.source_url : "#")}" target="_blank" rel="noopener noreferrer">查看官方来源</a></p>` : ""}${["superadmin", "department_admin"].includes(state.user.role) ? action("edit-metadata", "维护版本与有效状态", id) : ""}<h3>禁止、必须及要求条款</h3>${(m.mandatory_clauses || []).map(renderClause).join("") || '<p class="hint">上传的原始文件尚无此加工信息；官方订阅内容会自动提炼，需人工核对。</p>'}<h3>风险核对与合规提示</h3><p class="hint">标签由原文关键词提取，需核对实际适用范围；以下是核对事项，不代表已判定项目存在风险或不合规。</p>${(m.risk_prompts || []).map((c) => `<p>${esc(c.text)}<small>${esc(c.locator)}</small></p>`).join("") || "<p>尚无风险核对提示。</p>"}<h3>应急预案匹配提示</h3>${(m.emergency_matches || []).map((c) => `<p>${esc(c.topic)} · 触发词：${esc(c.basis)} · ${esc(c.status)}</p>`).join("")}`,
    );
  },
  "cancel-job": async (id) => {
    await api("/api/cancel-job", { id });
    await render();
    message("已请求停止；当前本地解析完成后丢弃未保存结果");
  },
  "new-user": () =>
    form("创建账号", userFields(), async (f) => {
      const v = Object.fromEntries(f);
      v.expires = v.expires ? Date.parse(v.expires + "+08:00") / 1000 : 0;
      const result = await api("/api/users", v);
      message(state.privatePasswordLogin
        ? "账号已创建，请使用设置的登录名和密码登录。"
        : "账号已创建，请使用设置的登录名和密码登录。访问凭据仅创建时返回，请受控保管。");
      return result;
    }),
  offboard: async (id) => {
    const user = state.users.find(u => u.id === id);
    if (!confirm(`确认回收 ${user.name}（${user.username || user.id}）的权限？\n账号将停用，原登录密码、凭据、会话、API 密钥及文件授权将失效。部门管理员将转为普通员工。保留项目和日志。\n若只需暂停使用，请取消并选择「停用」。`)) return;
    const counts = await api("/api/offboard", {id});
    state.accountPhase = "未归档";
    await render();
    message(`已离职回收，撤销文件权限 ${counts.grants} 项、登录会话 ${counts.sessions} 个、API 密钥 ${counts.keys} 个，停止资料库任务 ${counts.jobs} 项。`);
  },
  "archive-employee": async (id) => {
    const user = state.users.find(u => u.id === id);
    if (!confirm("归档离职账号 " + user.name + "？归档后不能重新启用，项目和日志继续保留。")) return;
    await api("/api/archive-employee", {id});
    state.accountPhase = "已归档";
    await render();
    message("已归档，可通过账号状态筛选查看。");
  },
  "toggle-user": async (id) => {
    const u = state.users.find((u) => u.id === id);
    if (!confirm(`${u.disabled ? "恢复" : "禁用"}账号 ${u.name}？`)) return;
    await api("/api/account", { id, disabled: !u.disabled });
    state.accountPhase = "未归档";
    await render();
    message(u.offboarded_at ? "账号已恢复，请重新设置登录密码和文件授权。" : u.disabled ? "账号已恢复。" : "账号已停用。");
  },
  "reset-password": (id) => passwordForm(id),
  "self-password": () => passwordForm(state.user.id),
  "bind-email": (masked) => emailVerificationForm(masked, false),
  "email-password": (masked) => emailVerificationForm(masked, true),
  "qq-sender": (operation, button) => qqSenderForm(operation, button.parentElement.dataset.senderScope),
  role: (id) => {
    const current = state.users.find(u => u.id === id);
    const roles =
      state.status.realm === "commercial"
        ? [
            ["customer", "客户"],
            ["superadmin", "超级管理员"],
          ]
        : [
            ["employee", "普通员工"],
            ["department_admin", "部门管理员"],
            ["superadmin", "超级管理员"],
          ];
    form(
      "修改角色",
      label("角色", select("role", roles, current.role)) +
      label("部门", input("department", "text", current.department)) +
      '<p class="full hint">更换角色或部门将清除该账号的文件授权，保存后需要重新授权。部门管理员必须指定部门。</p>',
      (f) => api("/api/role", { id, ...Object.fromEntries(f) }),
    );
  },
  "expire-user": (id) =>
    form(
      "调整账号有效期",
      label(
        "新的到期时间",
        input("expires", "datetime-local", "", "required"),
        true,
      ),
      (f) =>
        api("/api/account", {
          id,
          expires: Date.parse(f.get("expires") + "+08:00") / 1000,
        }),
    ),
  "new-key": () =>
    form(
      "创建API密钥",
      label("用途", input("label", "text", "", "required")) +
        label("到期时间", input("expires", "datetime-local", "", "required")) +
        `<div class="checklist full">${["search", "ask", "preview", "download", "documents", ...(state.user.role === "superadmin" ? ["manage"] : [])].map((s) => `<label><input name="scopes" type="checkbox" value="${s}">${esc({ search: "原文检索", ask: "问答", preview: "原件预览", download: "下载", documents: "文件目录", manage: "管理接口" }[s])}</label>`).join("")}</div>`,
      async (f) => {
        const r = await api("/api/api-keys", {
          label: f.get("label"),
          expires: Date.parse(f.get("expires") + "+08:00") / 1000,
          scopes: f.getAll("scopes"),
        });
        setTimeout(
          () =>
            modal(
              "请保存一次性API凭据",
              `<p class="secret-output">${esc(r.token)}</p><p class="hint">此凭据仅显示一次，不保存到浏览器。权限范围不能突破账号的文件授权。</p>`,
            ),
          0,
        );
      },
    ),
  "revoke-key": async (id) => {
    await api("/api/revoke-key", { id });
    await render();
  },
  "add-recommended-feed": async (id) => {
    const feed = state.recommendations[Number(id)];
    if (state.feeds.some(f=>f.url===feed.url)) return message("来源已添加，请在上方订阅列表查看。");
    await api("/api/feeds", feed);
    await render();
    message("已添加，每日检查会自动发现更新；也可立即检查。");
  },
  "discover-regulation": async () => {
    const picker = $("#regulation-topic");
    const selection = picker.value;
    const topic = state.regulationTopics[Number(selection)];
    if (!topic) return;
    const target = $("#regulation-candidates");
    const loading = document.createElement("p");
    loading.textContent = "正在查找政府来源…";
    target.hidden = false;
    target.replaceChildren(loading);
    const stillSelected = () => loading.isConnected && picker.value === selection;
    try {
      const response = await fetch("/api/knowledge/discover?q=" + encodeURIComponent(topic.query));
      const value = await response.json();
      if (!stillSelected()) return;
      if (!response.ok) throw Error(value.error);
      state.regulationCandidates = value.results;
      target.innerHTML = `<h3>官方候选 · ${value.results.length} 条</h3>
        ${value.mode === "official_directory" ? '<p class="hint">结果来自政府发布目录。</p>' : ""}
        ${value.results.length ? `<ul class="regulation-results">${value.results.map((item, index) =>
          `<li><a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.name)}</a>
            ${action("subscribe-candidate", "加入并检查", index)}<span class="candidate-feedback" role="status"></span></li>`
        ).join("")}</ul>` : '<p>未找到匹配的政府文件。可换一个主题，或查看下方官方来源。</p>'}`;
    } catch (error) {
      if (stillSelected()) target.textContent = "查找未完成：" + error.message;
    }
  },
  "preview-regulation": async (id) => {
    state.docs = await api("/api/documents");
    if (!state.docs.some(d => d.id === id)) throw Error("此条目已更新，请重新搜索。");
    await showPreview(id);
  },
  "subscribe-candidate": async (id, button) => {
    const match = id.startsWith("result-")
      ? state.regulationMatches[Number(id.slice(7))] : state.regulationCandidates[Number(id)];
    if (!match?.url) throw Error("请重新搜索官方来源。");
    const candidate = {name: match.name, url: match.url, kind: match.kind || "document"};
    const feedback = button.closest("li").querySelector(".candidate-feedback");
    try {
      const existing = state.feeds.find((feed) => feed.url === candidate.url);
      feedback.textContent = "正在提交检查…";
      const saved = existing || await api("/api/feeds", candidate);
      if (!existing) state.feeds.push({...candidate, id: saved.id, enabled: true});
      await api("/api/check-feed", {id: saved.id});
      const link = document.createElement("a");
      link.href = "#jobs";
      link.textContent = "查看任务中心";
      const note = existing && !existing.enabled ? "已提交单次检查，原订阅仍停用" : "已提交检查";
      feedback.replaceChildren(document.createTextNode(note + " · "), link);
      button.hidden = true;
    } catch (error) {
      feedback.textContent = (state.feeds.some(feed => feed.url === candidate.url)
        ? "来源已存在，检查未提交。请重试。" : "未添加来源。") + error.message;
    }
  },
  "new-feed": () => feedForm(),
  "edit-feed": (id) => feedForm(state.feeds.find((f) => f.id === id)),
  "check-feed": async (id) => {
    await api("/api/check-feed", { id });
    state.page = "jobs";
    location.hash = "jobs";
    await render();
    message("已提交检查，请在任务完成后查看法规更新的结果与快照");
  },
  snapshots: async (id) => {
    const snapshots = await api("/api/snapshots?feed_id=" + id);
    modal(
      "法规检查结果与快照",
      table(
        ["抓取时间", "是否变化", "来源", "操作"],
        snapshots.map(
          (s) =>
            `<tr><td>${esc(date(s.at))}</td><td>${s.changed ? "新增或发生变化" : "无变化"}</td><td><a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">政府原页</a></td><td>${action("snapshot", "查看快照", s.id)}</td></tr>`,
        ),
      ),
    );
  },
  snapshot: async (id) => {
    const s = await api("/api/snapshot?id=" + id);
    if (s.interpretation.kind === "standard_catalog") {
      modal(
        "标准目录更新线索",
        `<p>${esc(date(s.at))} · SHA256 ${esc(s.sha256)}</p>
        <p class="hint">此处保存官方目录或备案公告线索。需核对正式全文与使用授权后再入库。</p>
        <p>新增或变动 ${s.catalog_added?.length || 0} 条 · 移出本页 ${s.catalog_removed?.length || 0} 条</p>
        <ol class="regulation-results">${s.catalog_entries.map((item) =>
          `<li>${s.catalog_added?.some(a=>a.url===item.url)?"<mark>新增或变动</mark> ":""}${esc(item.event)} ${esc(item.industry_tags?.join(" · "))}
          <a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.name)}</a></li>`).join("")}</ol>
        <details><summary>已移出目录页的记录（仅表示列表变化）</summary>${(s.catalog_removed||[]).map(e=>`<p><del>${esc(e.name)}</del></p>`).join("")}</details>`,
      );
      return;
    }
    modal(
      "抓取时的官方内容",
      `<p>${esc(date(s.at))} · SHA256 ${esc(s.sha256)}</p><p>有效状态：${esc(s.interpretation.validity_status)}；${esc(s.interpretation.validity_evidence || "官方页面未明确标示，需人工核对")}</p><div class="source-text">${esc(s.text)}</div>`,
    );
  },
  "new-plan": () => planForm(),
  "edit-plan": (id) => planForm(state.plans.find((p) => p.id === id)),
  "buy-month": (id) => buy(id, "monthly"),
  "buy-year": (id) => buy(id, "yearly"),
  "refresh-subscription": async () => {
    if (state.status.billing_only) await connect();
    else {
      state.user = await api("/api/me");
      state.status = await api("/api/status");
      await views.billing($("#detail[open] #subscription-plans") || $("#content"));
    }
    if (state.status.billing_only || state.status.free_tier) message("尚未开通，请稍后再次刷新。");
    else if (window.ANSHE_EMBEDDED)
      window.parent.postMessage({type: "anshe-subscription-activated"}, location.origin);
    else message("账号已开通，您可以使用已授权的资料。");
  },
  checkout: checkoutOptions,
  "cancel-payment": cancelPayment,
  "copy-order": async (id, button) => { await navigator.clipboard.writeText(id); button.textContent="已复制"; },
  "pay-channel": payChannel,
  "review-transfer": reviewTransfer,
  "reject-transfer": id => form("退回核账",label("客户可见的原因",input("reason","text","","required maxlength=120"),true),
    f => api("/api/payment/review",{id,decision:"reject",reason:f.get("reason")}),"确认退回"),
  notice: () =>
    form(
      "发布公告",
      label("标题", input("title", "text", "", "required")) +
        label(
          "接收范围",
          select("audience", [
            ["all", "全部"],
            ["employee", "员工"],
            ["customer", "客户"],
          ]),
        ) +
        label("内容", '<textarea name="content" required></textarea>', true),
      (f) => api("/api/notices", Object.fromEntries(f)),
    ),
  message: () =>
    form(
      "提交留言",
      label(
        "问题或建议",
        '<textarea name="content" required maxlength="5000"></textarea>',
        true,
      ),
      (f) => api("/api/messages", Object.fromEntries(f)),
    ),
  "reply-message": (id) =>
    form(
      "回复留言",
      label(
        "回复",
        '<textarea name="reply" required maxlength="5000"></textarea>',
        true,
      ),
      (f) => api("/api/reply-message", { id, reply: f.get("reply") }),
    ),
  "new-org": () =>
    form(
      "创建企业空间",
      label("企业名称", input("name", "text", "", "required")) +
        label("成员席位", input("seats", "number", 1, 'min="1" max="1000"')),
      (f) =>
        api("/api/organizations", {
          name: f.get("name"),
          seats: Number(f.get("seats")),
        }),
    ),
  member: () =>
    form(
      "增加企业成员",
      label(
        "企业空间",
        select(
          "oid",
          state.organizations.map((o) => [o.id, o.name]),
        ),
      ) +
        label("成员名称", input("name", "text", "", "required")) +
        label("成员授权截止时间", input("expires", "datetime-local", "", "required")) +
        '<p class="full hint">成员使用期间主账号订阅须有效。提前续费可延续订阅，到达这里设置的截止时间后，成员授权仍会结束。</p>',
      async (f) => {
        const r = await api("/api/members", {
          oid: f.get("oid"),
          name: f.get("name"),
          expires: Date.parse(f.get("expires") + "+08:00") / 1000,
        });
        setTimeout(
          () =>
            modal(
              "新成员凭据",
              `<p class="secret-output">${esc(r.token)}</p><p>成员首次连接后可在账号设置中建立登录名和密码。</p>`,
            ),
          0,
        );
      },
    ),
  "verify-audit": async () => {
    const r = await api("/api/audit-verify");
    message(
      r.valid
        ? "日志链校验通过，共 " + r.checked + " 条"
        : "日志链异常，首个问题记录 " + r.first_invalid,
      !r.valid,
    );
  },
  "export-audit": async () => {
    await download("/api/audit-export?format=csv&all=1", "全部审计记录.csv");
    message("已导出当前账号域的全部审计记录");
  },
};
async function batch(operation) {
  const ids = selected();
  if (
    !confirm(
      `将所选 ${ids.length} 份资料${{ approve: "审核启用", retire: "下架", delete: "移入回收站" }[operation]}？`,
    )
  )
    return;
  await api("/api/batch-documents", { ids, action: operation });
  state.selected.clear();
  await render();
  message("批量操作已完成");
}
function userFields() {
  const roles =
    state.status.realm === "commercial"
      ? [["customer", "客户"]]
      : state.user.role === "superadmin"
        ? [
            ["employee", "普通员工"],
            ["department_admin", "部门管理员"],
            ["superadmin", "超级管理员"],
          ]
        : [["employee", "普通员工"]];
  return (
    label("姓名", input("name", "text", "", "required")) +
    label("角色", select("role", roles)) +
    label("部门", input("department", "text", state.user.department || "", state.user.role === "department_admin" ? "readonly" : "")) +
    label(
      "到期时间",
      input(
        "expires",
        "datetime-local",
        "",
        state.status.realm === "commercial" ? "required" : "",
      ),
    ) +
    label("登录名", input("username", "text", "", 'required minlength="2"')) +
    label(
      "密码（至少6位）",
      input(
        "password",
        "password",
        "",
        'required minlength="6" autocomplete="new-password"',
      ),
    )
  );
}
async function passwordForm(id) {
  const account = state.user, page = state.page;
  const self = id === account.id;
  const owner = self ? account : state.users?.find(item => item.id === id);
  const info = self ? await api("/api/recovery/info").catch(() => null) : null;
  if (state.user !== account || state.page !== page) return;
  const hasPassword = self && (info?.has_password ?? !!owner?.username);
  const newPassword = 'required minlength="6" maxlength="256" autocomplete="new-password"';
  form(
    hasPassword ? "修改密码" : "设置登录名和密码",
    label("登录名", input("username", "text", owner?.username || "", 'required minlength="2" maxlength="80" autocomplete="username"'), true) +
    (info?.email_masked ? '<p class="hint full">修改登录名会解除邮箱绑定。若只需更换密码，请保留原登录名。</p>' : "") +
    (hasPassword ? label("当前密码", input("current_password", "password", "", 'required autocomplete="current-password"'), true) : "") +
    label("新密码（至少 6 位）", input("password", "password", "", newPassword), true) +
    label("确认新密码", input("confirm", "password", "", newPassword), true) +
    (self ? '<p class="hint full">保存后需要重新登录。请先保存正在编辑的内容。</p>' : "") +
    '<p class="full verification-error" role="alert" data-form-error></p>',
    async (f) => {
      if (f.get("password") !== f.get("confirm")) throw Error("两次输入的密码不一致，请重新确认。");
      const username = f.get("username").trim();
      const payload = {user_id: id, username, password: f.get("password")};
      if (hasPassword) payload.current_password = f.get("current_password");
      await api("/api/password", payload);
      if (!self) return;
      passwordUpdated(username);
    },
  );
  $("#detail-form").classList.add("account-form");
  $("#detail-form [name=" + (hasPassword ? "current_password" : "username") + "]").focus();
}

function passwordUpdated(username) {
  state.token = "";
  state.user = null;
  state.selected.clear();
  clearTimeout(state.poll);
  $("#content").replaceChildren();
  $("#app").hidden = true;
  $("#login-view").hidden = false;
  if (window.ANSHE_EMBEDDED) {
    window.parent.postMessage({type:"anshe-password-updated", username}, location.origin);
  } else {
    const login = $("#login-form");
    window.showPasswordUpdated(login, login.elements.username, username);
    login.elements.password.focus();
  }
}

function qqSenderScope(scope) {
  if (scope === "publish") return "企业内部账号和未单独配置发信的订阅账号共用此邮箱。";
  if (scope === "fallback") return "订阅账号优先使用独立发件邮箱，停用后恢复使用共用邮箱。";
  return "此邮箱为本工作台的" + (isInternal() ? "企业内部账号" : "订阅账号") + "发送验证码。";
}

function qqSenderForm(operation, scope) {
  if (!window.isSecureContext) throw Error("请使用 HTTPS 或本机工作台设置发信。");
  const remove = operation === "remove";
  const title = remove ? "停用 QQ 发件邮箱" : operation === "replace" ? "更换 QQ 发件邮箱" : "设置 QQ 发件邮箱";
  const affected = scope === "publish" ? "企业内部账号和使用共用邮箱的订阅账号" : isInternal() ? "企业内部账号" : "订阅账号";
  const impact = scope === "fallback" ? "订阅账号将恢复使用共用发件邮箱。如果共用邮箱不可用，验证码将无法发送。" :
    affected + "将无法接收验证码。";
  const help = remove
    ? `<p>停用后，${impact}已绑定的邮箱会保留，用户仍可使用当前密码改密。</p>`
    : `<p>${qqSenderScope(scope)}会先向发件邮箱本身发送测试信，投递请求成功后加密保存授权码。</p>
       ${label("QQ 发件邮箱", input("email", "email", "", 'placeholder="邮箱地址，以 @qq.com 结尾" required autocomplete="off" maxlength="254"'))}
       ${label("QQ 邮箱 SMTP 授权码", input("authorization", "password", "", 'placeholder="请输入专用授权码" autocomplete="off" required maxlength="64"'))}
       <p class="hint">在 <a href="https://mail.qq.com/" target="_blank" rel="noopener noreferrer">QQ 邮箱 ↗</a> 的设置中开启 SMTP 并生成授权码。请勿填写 QQ 登录密码。建议使用专用发件邮箱。</p>`;
  modal(title, `<form id="qq-sender-form" class="account-form" autocomplete="off">
      ${help}
      ${label("当前工作台管理员密码", input("current_password", "password", "", 'required autocomplete="current-password" maxlength="256"'))}
      <p role="status" class="verification-error"></p>
      <div class="form-actions"><button type="submit" class="primary">${remove ? "确认停用" : "发送测试信并启用"}</button>${action("close", "取消")}</div>
    </form>`);
  const form = $("#qq-sender-form");
  const submit = form.querySelector("button.primary");
  const error = form.querySelector('[role="status"]');
  const original = submit.textContent;
  form.querySelector("input").focus();
  form.onsubmit = async e => {
    e.preventDefault();
    if (submit.disabled) return;
    const payload = Object.fromEntries(new FormData(form));
    submit.disabled = true;
    submit.textContent = remove ? "正在停用…" : "正在测试发信…";
    error.textContent = "";
    try {
      await api("/api/recovery/sender", {...payload, operation: remove ? "remove" : "configure"});
      form.reset();
      if (form.isConnected) $("#detail").close();
      if (state.page === "settings" && state.user) {
        await render();
        message(remove ? (scope === "fallback" ? "独立发信已停用，请核对共用邮箱状态。" : "QQ 发信已停用。") :
          "QQ 已接受测试信，请检查收件箱。");
      }
    } catch (err) {
      error.textContent = err.message;
    } finally {
      form.elements.current_password.value = "";
      if (!remove) form.elements.authorization.value = "";
      submit.disabled = false;
      submit.textContent = original;
    }
  };
}

function emailVerificationForm(masked, change) {
  const owner = state.user;
  const title = change ? "用邮箱验证码改密" : masked ? "更换验证邮箱" : "绑定验证邮箱";
  const intro = change ? "请填写已验证的邮箱 " + esc(masked) + "，无需旧密码。" :
    masked ? "当前邮箱为 " + esc(masked) + "。验证新邮箱后，原邮箱将失效。" : "验证后可在本页用邮箱改密，或在登录页找回密码。";
  const purpose = change ? "change" : "bind";
  const id = purpose + "-email";
  const pw = 'required minlength="6" maxlength="256" autocomplete="new-password"';
  modal(title, `<form id="${id}-form" class="account-form">
      <p>${intro}</p>
      ${label(change ? "已绑定的邮箱" : masked ? "新邮箱" : "邮箱地址", input("email", "email", "", 'required autocomplete="email" maxlength="254"'))}
      ${change ? "" : label("当前登录密码", input("current_password", "password", "", 'autocomplete="current-password" required'))}
      <label for="${id}-code">邮箱验证码</label>
      <div class="verification-row">
        <input name="code" id="${id}-code" maxlength="8" pattern="[0-9]{8}" inputmode="numeric" autocomplete="one-time-code" placeholder="8 位数字" required>
        <button type="button" id="${id}-send">获取验证码</button>
      </div>
      <p class="hint">验证码 10 分钟内有效，仅可使用一次。</p>
      <p id="${id}-message" class="email-feedback" role="status"></p>
      ${change ? '<div class="password-pair">' +
        label("新密码（至少 6 位）", input("password", "password", "", pw)) +
        label("确认新密码", input("confirm", "password", "", pw)) +
        '</div><p class="hint">请先保存报告。改密后所有设备都需要重新登录。</p>' : ""}
      <div class="form-actions"><button id="${id}-submit" class="primary">${change ? "确认修改密码" : "验证并保存"}</button>${action("close", "取消")}</div>
    </form>`);
  const form = $("#" + id + "-form");
  const fields = form.elements;
  const feedback = $("#" + id + "-message");
  const submit = $("#" + id + "-submit");
  const send = $("#" + id + "-send");
  const current = fields.current_password;
  const tell = (text, error = false) => {
    feedback.classList.toggle("verification-error", error);
    feedback.textContent = text;
  };
  function requirePassword(required) {
    if (!current) return;
    current.closest("label").hidden = !required;
    current.required = required;
  }
  fields.email.focus();
  fields.email.oninput = () => {
    fields.code.value = "";
    requirePassword(true);
    tell("");
  };
  window.setupCodeSender(send, async () => {
    if (submit.disabled) return false;
    requirePassword(true);
    if (!fields.email.reportValidity() || (current && !current.reportValidity())) return false;
    tell("");
    submit.disabled = fields.email.readOnly = true;
    if (current) current.readOnly = true;
    try {
      await api("/api/recovery/" + purpose + "-request", {
        email: fields.email.value.trim(), ...(current ? {current_password: current.value} : {}),
      });
      requirePassword(false);
      fields.code.value = "";
      tell("验证码已发送。请查看收件箱，必要时检查垃圾邮件。");
      if (form.isConnected) fields.code.focus();
      return true;
    } finally {
      if (current) {
        current.value = "";
        current.readOnly = false;
      }
      submit.disabled = fields.email.readOnly = false;
    }
  }, error => tell(error.message, true));
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    if (change && fields.password.value !== fields.confirm.value) {
      tell("两次输入的新密码不一致，请重新确认。", true);
      fields.confirm.focus();
      return;
    }
    submit.disabled = true;
    tell("");
    try {
      await api("/api/recovery/" + purpose + "-confirm", {
        email: fields.email.value.trim(), code: fields.code.value,
        ...(change ? {password: fields.password.value} : {}),
      });
      form.reset();
      if (form.isConnected) $("#detail").close();
      if (change) {
        if (state.user?.id === owner.id) passwordUpdated(owner.username);
        return;
      }
      if (state.page !== "settings" || !state.user) return;
      await render();
      message(masked ? "已更换验证邮箱。" : "邮箱已验证，可用于修改或找回密码。");
    } catch (err) {
      tell(err.message, true);
      fields.code.focus();
    } finally {
      submit.disabled = false;
    }
  };
}
function feedForm(feed) {
  form(
    "官方来源订阅",
    label("名称", input("name", "text", feed?.name || "", "required")) +
      label(
        "内容类型",
        select(
          "kind",
          [
            ["document", "单份法规正文"],
            ["listing", "法规发布目录"],
            ["standard_catalog", "标准目录（只保留线索）"],
          ],
          feed?.kind,
        ),
      ) +
      label(
        "政府HTTPS地址",
        input("url", "url", feed?.url || "", "required"),
        true,
      ) +
      label(
        "运行状态",
        select(
          "enabled",
          [
            ["1", "启用每日检查"],
            ["0", "停用"],
          ],
          feed?.enabled === 0 ? "0" : "1",
        ),
      ),
    (f) =>
      api("/api/feeds", {
        ...Object.fromEntries(f),
        enabled: f.get("enabled") === "1",
        feed_id: feed?.id,
      }),
  );
}
async function planForm(plan) {
  const r = plan?.entitlements || {};
  const categories = await api("/api/categories");
  form(
    "套餐配置",
    label("套餐标识", input("id", "text", plan?.id || "", "required")) +
      label("名称", input("name", "text", plan?.name || "", "required")) +
      label(
        "月付价格（元）",
        input(
          "monthly",
          "number",
          (plan?.price_cents ?? 5000) / 100,
          'min="0" step="0.01" required',
        ),
      ) +
      label(
        "年付价格（元）",
        input(
          "annual",
          "number",
          (plan?.annual_price_cents ?? 50000) / 100,
          'min="0" step="0.01" required',
        ),
      ) +
      label(
        "每日问答次数",
        input(
          "daily_questions",
          "number",
          r.daily_questions ?? 50,
          'min="0" required',
        ),
      ) +
      label(
        "每日下载次数",
        input(
          "daily_downloads",
          "number",
          r.daily_downloads ?? 20,
          'min="0" required',
        ),
      ) +
      label(
        "企业席位",
        input("seats", "number", r.seats ?? 1, 'min="1" required'),
      ) +
      label(
        "状态",
        select("active", [
          ["1", "上架"],
          ["0", "下架"],
        ], plan?.active === 0 ? "0" : "1"),
      ) +
      `<div class="full"><h3>可访问的公开资料分类</h3><p class="hint">留空表示全部公开法规分类。</p>${categories.map((c) => `<label class="actions"><input type="checkbox" name="categories" value="${c.id}"${r.categories?.includes(c.id) ? " checked" : ""}>${esc(c.name)}</label>`).join("")}</div>`,
    (f) =>
      api("/api/plans", {
        id: f.get("id"),
        name: f.get("name"),
        price_cents: Math.round(Number(f.get("monthly")) * 100),
        annual_price_cents: Math.round(Number(f.get("annual")) * 100),
        days: 30,
        active: f.get("active") === "1",
        entitlements: {
          classifications: ["public_regulation"],
          ...(f.getAll("categories").length
            ? { categories: f.getAll("categories") }
            : {}),
          daily_questions: Number(f.get("daily_questions")),
          daily_downloads: Number(f.get("daily_downloads")),
          seats: Number(f.get("seats")),
        },
      }),
  );
}
function paymentNames() {
  return {
    manual_wechat: "微信收款码 · 人工核账",
    manual_alipay: "支付宝收款码 · 人工核账",
    wechat: "微信扫码 · 自动确认",
    alipay: state.status.alipay_sandbox ? "支付宝沙箱 · 仅测试" : "支付宝 · 自动确认",
  };
}

function orderAction(o, admin) {
  if (o.status === "review") return admin
    ? action("review-transfer", "核对到账", o.id, "primary") : "等待管理员核账，请勿重复付款";
  if (o.status === "rejected") return esc(o.review_note);
  if (o.status === "paid") return admin ? esc(o.trade_no) : "已确认";
  if (o.status !== "pending") return "—";
  if (admin && o.channel.startsWith("manual_")) return action("review-transfer", "核对到账", o.id);
  if (admin || o.user_id !== state.user.id) return esc(date(o.expires)) + " 前支付";
  return '<div class="actions">' + (state.status.payments_configured ? action("checkout", "去付款", o.id, "primary") : "")
    + action("cancel-payment", "取消付款", o.id) + "</div>";
}

async function cancelPayment(id) {
  if (!confirm("确定取消这笔订单？取消后需重新下单。若已转账，请勿取消，取消不会退款。")) return;
  await api("/api/payment/cancel", {id});
  const order = state.orders.find(row=>row.id===id);
  if (order) order.status="voided";
  $("#detail").close();
  await render();
  message("已取消付款");
}

function cashier(o, content) {
  const plan = state.plans.find(p => p.id === o.plan_id);
  modal("订单支付", `<section class="cashier">
    <header><div><span>${esc(plan?.name || o.plan_id)} · ${o.period === "monthly" ? "月付" : "年付"}</span>
    <strong><small>¥</small>${(o.amount_cents/100).toFixed(2)}</strong></div>
    <div class="pay-clock"><span>剩余支付时间</span><time>--:--</time></div></header>
    <div class="pay-reference">订单号 <code>${esc(o.id)}</code>${action("copy-order","复制",o.id)}</div>
    ${content}
    <footer>${action("cancel-payment","取消付款",o.id)}<span>30 分钟内未确认将自动取消</span></footer>
  </section>`);
  const box = $(".cashier");
  $("#detail").scrollTop = 0;
  if (window.ANSHE_EMBEDDED && window.frameElement) {
    window.frameElement.scrollIntoView({block:"center", behavior:"instant"});
  }
  const clock = box.querySelector("time");
  const active = () => box.isConnected && $("#detail").open;
  const tick = () => {
    if (!active()) return;
    const left = Math.max(0, Math.ceil((o.deadline - Date.now()) / 1000));
    clock.textContent = [Math.floor(left/60),left%60].map(x=>String(x).padStart(2,"0")).join(":");
    clock.classList.toggle("urgent",left<=120);
    if (left) setTimeout(tick,500);
    else {
      box.querySelectorAll("img,a,form,button").forEach(node=>node.hidden=true);
      clearTimeout(pollTimer);
      check();
    }
  };
  let pollTimer;
  async function check() {
    try {
      const row = await api("/api/payment/status?id="+o.id);
      if (!active()) return;
      o.status = row.status;
      if (row.status === "paid") {
        $("#detail").close();
        await actions["refresh-subscription"]();
        return;
      }
      if (row.status !== "pending") {
        box.innerHTML = `<h3>${esc(names[row.status])}</h3><p>如已付款，请联系管理员核对订单 ${esc(o.id)}，请勿重复支付。</p>${action("close","返回订单")}`;
        await render();
        return;
      }
      o.deadline = Date.now() + (row.expires-row.server_time)*1000;
    } catch {
      if (active()) clock.textContent = "待刷新";
    }
    if (active()) pollTimer = setTimeout(check,5000);
  }
  tick();
  if (o.deadline > Date.now()) pollTimer = setTimeout(check,5000);
}

function checkoutOptions(id) {
  const o = state.orders.find(row => row.id === id);
  const options = state.status.payment_channels.filter(ch => !o.channel || o.channel === ch);
  if (o.channel && options.length) return payChannel(o.channel+":"+id);
  cashier(o, `<h3>选择付款方式</h3><div class="pay-options">${options.map(ch=>{
    const wx = ch.endsWith("wechat");
    return `<button type="button" data-action="pay-channel" data-id="${ch}:${id}">
      <span class="pay-brand ${wx?"wx":"ali"}">${wx?"微":"支"}</span>
      <span>${wx?"微信支付":"支付宝"}<small>${ch.startsWith("manual")?"扫码转账 · 管理员核账后开通":ch==="alipay" && state.status.alipay_sandbox?"沙箱测试":"到账后自动开通"}</small></span>
      <b aria-hidden="true">›</b></button>`;
  }).join("") || "该渠道已停用，请联系管理员"}</div><p>选定后不可换渠道。关闭窗口可稍后继续付款。</p>`);
}

async function payChannel(value) {
  const [channel,id] = value.split(":");
  const o = state.orders.find(row => row.id === id);
  const manual = channel.startsWith("manual_");
  const previous = $("#detail[open] .cashier");
  const result = await api("/api/checkout", {id, channel}, channel !== "alipay");
  o.channel = channel;
  if (previous && (!previous.isConnected || !$("#detail").open || !previous.querySelector("time"))) return;
  let body;
  if (channel === "alipay") {
    const url = new URL(result.url);
    if (!["openapi.alipay.com","openapi.alipaydev.com","openapi-sandbox.dl.alipaydev.com"].includes(url.hostname)
        || url.protocol !== "https:") throw Error("支付地址校验失败");
    body = `<a href="${esc(url.href)}" target="_blank" rel="noopener noreferrer">打开支付宝收银台 ↗</a>`;
  } else {
    const src = URL.createObjectURL(result.blob);
    $("#detail").addEventListener("close", () => URL.revokeObjectURL(src), {once:true});
    body = `<img src="${src}" alt="付款二维码">`;
  }
  cashier(o, `<div class="pay-scan"><div>${body}</div><div><h3>${paymentNames()[channel]}</h3>${manual ?
    `<p>扫码时请核对金额，在转账备注中粘贴订单号，方便核账。</p>
    <p>管理员核实到账后开通。已付款可点下方按钮，避免等待核账时订单超时。</p>
    <form id="transfer-note"><button class="primary">我已付款，提醒核账</button><small role="alert"></small></form>` :
    "<p>等待支付平台确认，请勿重复付款。</p>"}</div></div>`);
  if (manual) $("#transfer-note").onsubmit = async e => {
    e.preventDefault();
    const form = e.target;
    form.querySelector("button").disabled = true;
    try {
      await api("/api/payment/report", {id});
      o.status = "review";
      $("#detail").close();
      await render();
      message("已提交，等待管理员核账，请勿重复付款");
    } catch (err) {
      form.querySelector("small").textContent = err.message;
      form.querySelector("button").disabled = false;
    }
  };
}

function reviewTransfer(id) {
  const o = state.orders.find(row => row.id === id);
  form("核对实际到账", `<section class="full"><b>${paymentNames()[o.channel]} · ¥${(o.amount_cents/100).toFixed(2)}</b>
    <p>订单 ${esc(id)}</p>${o.payment_note ? `<p>客户说明 · ${esc(o.payment_note)}</p>` : ""}
    <p>请登录收款方账单核对订单备注、时间和流水，不能只凭客户说明开通。</p></section>` +
    label("实际到账金额（元）",input("amount","number","","min=0.01 step=0.01 required")) +
    label("收款方完整交易流水号",input("trade","text","","required minlength=8 maxlength=64")) +
    (o.status === "review" ? action("reject-transfer","未核实，退回",id) : ""),
    f => api("/api/payment/review",{id,decision:"approve",trade_no:f.get("trade").trim(),
      amount_cents:Math.round(Number(f.get("amount"))*100)}), "确认到账并开通");
}

async function buy(id, period) {
  const order = await api("/api/orders", { plan_id: id, period });
  // Show the cashier directly from the order response even on a slow connection.
  if (order.payment_channels) {
    state.status.payment_channels = order.payment_channels;
    state.status.payments_configured = order.payments_configured;
    state.status.alipay_sandbox = order.alipay_sandbox;
  }
  if (state.status.payments_configured) {
    order.deadline = Date.now() + (order.expires - (order.server_time || order.created))*1000;
    state.orders.unshift(order);
    if (state.page === "billing") {
      $("#detail").addEventListener("close", () => {
        if (state.page === "billing" && order.status === "pending") render();
      }, {once:true});
    }
    return checkoutOptions(order.id);
  }
  const plans = $("#detail[open] #subscription-plans");
  if (plans) await views.billing(plans);
  else await render();
  message("测试订单已创建。当前未配置收款，订阅尚未开通。");
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-action]");
  if (!b) return;
  const fn = actions[b.dataset.action];
  if (!fn) return;
  b.disabled = true;
  try {
    await fn(b.dataset.id, b);
  } catch (err) {
    if (!err.subscriptionRequired) message(err.message, true);
  } finally {
    b.disabled = false;
  }
});
document.addEventListener("change", (e) => {
  if (e.target.matches("[data-select]")) {
    const id = e.target.dataset.select;
    if (e.target.checked) state.selected.add(id);
    else state.selected.delete(id);
    $("#selected-count").textContent = "已选择 " + state.selected.size + " 份";
  }
});
window.addEventListener("hashchange", () => {
  if($("#detail").open) $("#detail").close();
  const p = location.hash.slice(1);
  if (state.user && routes[p] && document.querySelector('nav [data-page="' + CSS.escape(p) + '"]')) {
    state.page = p;
    render();
  }
});
$("#login-form").addEventListener(
  "invalid",
  () => {
    $("#login-error").textContent = "请填写登录名和密码后再登录。";
  },
  true,
);
$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  const b = e.submitter;
  b.disabled = true;
  $("#login-error").textContent = "";
  try {
    const data = await api(
      "/api/login",
      Object.fromEntries(new FormData(e.target)),
    );
    state.token = data.token;
    await connect();
    e.target.reset();
  } catch (err) {
    $("#login-error").textContent = err.message;
    state.token = "";
  } finally {
    b.disabled = false;
  }
};
async function connectWithCredential() {
  state.token = $("#bootstrap-token").value.trim();
  try {
    await connect();
    $("#bootstrap-token").value = "";
  } catch (e) {
    $("#login-error").textContent = e.message;
    state.token = "";
  }
}
$("#logout").onclick = async () => {
  try {
    if (state.activeTask)
      await api("/api/cancel-job", { id: state.activeTask });
    await api("/api/logout", {});
  } finally {
    state.token = "";
    state.user = null;
    state.selected.clear();
    clearTimeout(state.poll);
    releasePreview();
    $("#content").replaceChildren();
    $("#detail-content").replaceChildren();
    $("#detail").close();
    $("#app").hidden = true;
    $("#login-view").hidden = false;
  }
};

if (!window.ANSHE_EMBEDDED) {
  const form = $("#login-form");
  window.setupPasswordRecovery?.(form, form.elements.username, form.elements.password);
  api("/api/login-options").then((options) => {
    if (options.private_password_login === true) {
      state.privatePasswordLogin = true;
      $("#credential-login").remove();
      $("#login-hint").textContent = "首次登录后，请在「账号设置」修改密码并绑定邮箱。";
      return;
    }
    $("#connect").onclick = connectWithCredential;
    $("#credential-login").hidden = false;
    if (options.registration_enabled)
      window.setupCustomerRegistration(form, form.elements.username, form.elements.password);
  }).catch(() => {
    $("#login-hint").textContent = "登录选项加载失败。仍可使用登录名和密码，或刷新页面重试。";
  });
}
if (window.ANSHE_EMBEDDED) {
  connect().catch((error) => {
    document.querySelector('#app').hidden = false;
    message(error.message, true);
    window.parent.postMessage({type:'anshe-session-check'}, location.origin);
  });
}
$("#refresh").onclick = () => render();
$("#close-detail").onclick = () => $("#detail").close();
// Best-effort browser controls. Original access is enforced by the server.
const previewOpen = () => $("#detail").open && !!$(".preview-wrap");
function maskPreview(masked) {
  if (!previewOpen()) return;
  $("#detail").classList.toggle("preview-masked", masked);
  if (masked) $(".preview-wrap video")?.pause();
}
for (const event of ["copy", "cut", "dragstart", "selectstart", "contextmenu"]) {
  document.addEventListener(event, e => {
    if (previewOpen()) e.preventDefault();
  }, true);
}
let captureTimer;
function protectKeys(e) {
  if (!previewOpen()) return;
  const key = e.key.toLowerCase();
  const capture = key === "printscreen" ||
    (e.metaKey && e.shiftKey && (["Digit3", "Digit4", "Digit5"].includes(e.code) || key === "s"));
  if (capture || ((e.metaKey || e.ctrlKey) && ["s", "p", "c", "x", "insert"].includes(key))) {
    e.preventDefault();
    if (capture) {
      maskPreview(true);
      clearTimeout(captureTimer);
      captureTimer = setTimeout(() => maskPreview(document.hidden || !document.hasFocus()), 1600);
    }
  }
}
document.addEventListener("keydown", protectKeys, true);
document.addEventListener("keyup", protectKeys, true);
window.addEventListener("blur", () => maskPreview(true));
window.addEventListener("focus", () => maskPreview(document.hidden));
document.addEventListener("visibilitychange", () => maskPreview(document.hidden));
window.addEventListener("beforeprint", () => maskPreview(true));
window.addEventListener("afterprint", () => maskPreview(document.hidden));
