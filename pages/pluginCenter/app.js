/* B站之眼 · 设置中心
 * 无构建、无外部依赖；通过 AstrBot Plugin View 桥接调用后端。
 */

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const CLEAR = "__clear__";

const ICONS = {
  overview: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></svg>',
  login: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="8" r="4"/><path d="M4.5 20c1.6-3.4 4.2-5 7.5-5s5.9 1.6 7.5 5"/></svg>',
  tasks: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 6h10M4 12h7M4 18h9"/><path d="m15 10 5 3-5 3v-6Z"/></svg>',
  cache: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 3 3 7.5 12 12l9-4.5L12 3Z"/><path d="m3 12 9 4.5 9-4.5M3 16.5 12 21l9-4.5"/></svg>',
  diagnostics: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 12h4l2.5-6 4 12 2.5-6H21"/></svg>',
  config: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-1.8 1.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.6v.2h-2.6v-.2a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1L7.5 17l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.6-1H6v-2.6h.3a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9L7.5 7l1.8-1.8.1.1a1.7 1.7 0 0 0 1.9.3 1.7 1.7 0 0 0 1-1.6v-.2h2.6V4a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1 1.8 1.8-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.6 1h.2v2.6h-.2a1.7 1.7 0 0 0-1.6 1Z"/></svg>',
};

const state = {
  status: null,
  groups: [],
  values: {},
  secrets: {},
  original: {},
  secretsOriginal: {},
  dirty: new Set(),
  active: "overview",
  tasks: { rows: [], allRows: [], total: 0, counts: {}, background: null, labels: {} },
  taskQuery: { status: "", q: "" },
  taskDraft: "",
  taskTimer: null,
  taskBusy: false,
  cache: null,
  diagnostics: null,
  detail: null,
  login: { key: "", url: "", image: "", state: "idle", message: "", timer: null, countdown: null, expiresAt: 0 },
  saving: false,
};

const NAV_META = {
  overview: { title: "概览", desc: "插件运行状态、登录情况与最近任务。" },
  login: { title: "登录", desc: "扫码绑定 B 站账号，解锁更高画质与更稳的字幕/评论接口。" },
  tasks: { title: "任务", desc: "观看任务的排队、执行、完成与失败记录。" },
  cache: { title: "缓存", desc: "笔记、原文、帧与临时音频缓存。" },
  diagnostics: { title: "诊断", desc: "运行环境、接口注册与路径信息。" },
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}
function fmtBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = n / 1024;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1; }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[index]}`;
}
function fmtAge(seconds) {
  const s = Math.max(0, Number(seconds || 0));
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  return `${Math.floor(s / 86400)} 天前`;
}
function modeLabel(mode) {
  return { normal: "普通", enhanced: "增强", extreme: "极致", "": "未记录" }[mode] || mode || "未知";
}
function sourceLabel(source) {
  return { official: "官方人工", ai: "B站 AI", ocr: "内嵌 OCR", asr: "ASR", guest: "游客", qr: "扫码", config: "配置 SESSDATA" }[source] || source || "未知";
}

const TASK_STATUS_LABELS = {
  queued: "排队中",
  running: "正在观看",
  succeeded: "已完成",
  failed: "观看失败",
  cancelled: "已取消",
  rejected: "已拒收",
  duplicate: "重复派发",
  interrupted: "已中断",
};
const TASK_KIND_LABELS = { video: "视频", local_video: "聊天视频", up: "UP" };
const TASK_SOURCE_LABELS = { tool: "工具", command: "指令", auto: "自动" };
const TASK_BUSY_LABELS = { queue: "排队", reject: "拒收", ignore: "忽略" };
const TASK_FILTERS = [
  { value: "", label: "全部" },
  { value: "running", label: "正在观看" },
  { value: "queued", label: "排队中" },
  { value: "succeeded", label: "已完成" },
  { value: "failed", label: "失败" },
  { value: "cancelled", label: "已取消" },
  { value: "rejected,duplicate", label: "已拒收/重复" },
  { value: "interrupted", label: "已中断" },
];

function taskStatusLabel(status, labels = {}) {
  const key = String(status || "");
  return (labels && labels[key]) || TASK_STATUS_LABELS[key] || (key ? "未知状态" : "—");
}
function taskKindLabel(kind) { return TASK_KIND_LABELS[kind] || "视频"; }
function taskSourceLabel(source) { return TASK_SOURCE_LABELS[source] || "未知"; }
function busyPolicyLabel(policy) { return TASK_BUSY_LABELS[policy] || policy || "—"; }
function taskTitle(row) {
  const item = row || {};
  return item.title || item.label || item.bvid || item.task_id || "（无标题）";
}
function fmtDuration(seconds) {
  const total = Math.round(Number(seconds || 0));
  if (!Number.isFinite(total) || total <= 0) return "—";
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} 分 ${total % 60} 秒`;
  return `${Math.floor(minutes / 60)} 时 ${minutes % 60} 分`;
}
function fmtClock(ts) {
  const value = Number(ts || 0);
  return value > 0 ? new Date(value * 1000).toLocaleString("zh-CN", { hour12: false }) : "—";
}
function fmtTaskAge(created) {
  const value = Number(created || 0);
  return value > 0 ? fmtAge(Math.max(0, Date.now() / 1000 - value)) : "—";
}
function isToday(ts) {
  const value = Number(ts || 0);
  if (value <= 0) return false;
  const target = new Date(value * 1000);
  const now = new Date();
  return target.getFullYear() === now.getFullYear() && target.getMonth() === now.getMonth() && target.getDate() === now.getDate();
}
function shortUmo(umo) {
  const text = String(umo || "");
  if (!text) return "—";
  return text.length <= 24 ? text : `${text.slice(0, 10)}…${text.slice(-10)}`;
}
function taskFilterCount(value, counts) {
  if (!value) return Number(counts.total || 0);
  return String(value).split(",").reduce((sum, key) => sum + Number(counts[key] || 0), 0);
}
function taskFiltersActive() { return Boolean(state.taskQuery.status || state.taskQuery.q); }

async function apiGet(endpoint, params = {}) {
  if (!bridge) throw new Error("AstrBot 插件页桥接未注入");
  const result = await bridge.apiGet(endpoint, params);
  if (result?.success === false) throw new Error(result.error || "请求失败");
  return result || {};
}
async function apiPost(endpoint, body = {}) {
  if (!bridge) throw new Error("AstrBot 插件页桥接未注入");
  const result = await bridge.apiPost(endpoint, body);
  if (result?.success === false) throw new Error(result.error || "请求失败");
  return result || {};
}
function showAlert(message) {
  const el = $("#alert");
  if (!message) { el.hidden = true; el.textContent = ""; return; }
  el.hidden = false; el.textContent = String(message);
  console.error("[B站之眼 WebUI]", message);
}
function toast(message, kind = "ok") {
  const box = $("#toasts");
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  box.appendChild(node);
  window.setTimeout(() => node.remove(), 4200);
}
function copyText(text) {
  if (!text) return;
  const fallback = () => {
    const input = document.createElement("textarea");
    input.value = text; input.style.position = "fixed"; input.style.opacity = "0";
    document.body.appendChild(input); input.select();
    try { document.execCommand("copy"); } catch { /* ignore */ }
    input.remove();
  };
  if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).catch(fallback);
  else fallback();
}
function confirmDialog(title, body, okText = "确认") {
  return new Promise((resolve) => {
    const modal = $("#modal");
    $("#modal-title").textContent = title;
    $("#modal-body").textContent = body;
    $("#modal-ok").textContent = okText;
    modal.hidden = false;
    const close = (value) => { modal.hidden = true; resolve(value); };
    $("#modal-ok").onclick = () => close(true);
    $("#modal-cancel").onclick = () => close(false);
    modal.querySelector("[data-close]")?.addEventListener("click", () => close(false), { once: true });
    window.setTimeout(() => $("#modal-ok").focus(), 20);
  });
}

async function boot() {
  if (!bridge) {
    showAlert("未检测到 AstrBot 插件页桥接，请从 AstrBot 插件管理页打开本页面。");
    $("#page-title").textContent = "无法加载";
    return;
  }
  try {
    const context = await bridge.ready();
    applyTheme(context?.isDark);
    bridge.onContext?.((ctx) => applyTheme(ctx?.isDark));
  } catch { /* bridge ready 可选 */ }
  bindShell();
  try { await refreshAll(); showView("overview"); }
  catch (error) { showAlert(`初始化失败：${error.message || error}`); }
}
function applyTheme(isDark) { document.documentElement.dataset.theme = isDark ? "dark" : "light"; }

function bindShell() {
  $("#btn-reload").addEventListener("click", async () => {
    if (state.dirty.size && !(await confirmDialog("放弃未保存更改？", "刷新会丢弃尚未保存的配置修改。", "刷新"))) return;
    await refreshAll(); toast("已刷新");
  });
  $("#btn-save").addEventListener("click", saveSettings);
  $("#btn-save-2").addEventListener("click", saveSettings);
  $("#btn-discard").addEventListener("click", () => {
    state.values = structuredCloneSafe(state.original);
    state.secrets = structuredCloneSafe(state.secretsOriginal);
    state.dirty.clear(); renderSettings(); updateSaveBar(); renderNav();
    toast("已放弃未保存修改");
  });
  $("#nav").addEventListener("click", (event) => {
    const button = event.target.closest("[data-nav]");
    if (button) showView(button.dataset.nav);
  });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      if (state.dirty.size) saveSettings();
    }
  });
}
function structuredCloneSafe(value) {
  try { return structuredClone(value); } catch { return JSON.parse(JSON.stringify(value)); }
}

async function refreshAll() {
  showAlert("");
  const statusResult = await apiGet("status").catch(() => null);
  const settingsResult = await apiGet("settings").catch((error) => { showAlert(`设置加载失败：${error.message}`); return null; });
  if (statusResult?.status) state.status = statusResult.status;
  if (settingsResult) {
    state.groups = settingsResult.groups || [];
    state.values = settingsResult.values || {};
    state.secrets = settingsResult.secrets_present || {};
    state.original = structuredCloneSafe(state.values);
    state.secretsOriginal = structuredCloneSafe(state.secrets);
    state.dirty.clear();
  }
  try { await fetchTasks(); } catch (error) { showAlert(`任务列表加载失败：${error.message || error}`); }
  try { state.cache = await apiGet("cache"); } catch { state.cache = null; }
  renderAll();
}
function renderAll() {
  renderNav();
  renderOverview();
  renderTaskPage();
  renderSettings();
  renderLogin();
  renderCache();
  renderDiagnostics();
  renderDetail();
  renderSidebar();
  updateLoginPill();
  updateSaveBar();
  showView(state.active);
}
function renderSidebar() {
  const status = state.status || {};
  $("#side-version").textContent = `v${status.version || "—"}`;
  $("#side-path").textContent = status.data_dir || "—";
  $("#side-path").title = status.data_dir || "";
  $("#side-dot").classList.toggle("warn", !status.login?.logged_in);
}
function updateLoginPill() {
  const pill = $("#login-pill");
  const login = state.status?.login;
  if (!login) { pill.className = "pill"; pill.textContent = "读取中…"; return; }
  if (login.logged_in) {
    pill.className = "pill ok";
    pill.textContent = login.account?.uname ? `已登录 · ${login.account.uname}` : `已登录 · ${sourceLabel(login.source)}`;
  } else { pill.className = "pill warn"; pill.textContent = "游客模式"; }
}
function updateSaveBar() {
  const dirty = state.dirty.size;
  $("#savebar").hidden = !dirty;
  $("#dirty-note").textContent = `有 ${dirty} 项未保存更改`;
  $("#btn-save").disabled = !dirty;
  $("#btn-save-2").disabled = !dirty;
}

function navItems() {
  const items = [
    { id: "overview", ...NAV_META.overview, icon: ICONS.overview },
    { id: "login", ...NAV_META.login, icon: ICONS.login },
    { id: "tasks", ...NAV_META.tasks, icon: ICONS.tasks },
  ];
  state.groups.forEach((group) => items.push({ id: `group-${group.id}`, title: group.title, desc: group.desc || "", group, icon: ICONS.config }));
  items.push({ id: "cache", ...NAV_META.cache, icon: ICONS.cache });
  items.push({ id: "diagnostics", ...NAV_META.diagnostics, icon: ICONS.diagnostics });
  return items;
}
function renderNav() {
  const items = navItems();
  let html = "";
  items.forEach((item, index) => {
    if (item.group && !items[index - 1]?.group) html += '<div class="nav-sep">配置</div>';
    const active = state.active === item.id ? " active" : "";
    const dirty = item.group ? groupDirtyCount(item.group) : 0;
    html += `<button class="nav-item${active}" type="button" data-nav="${esc(item.id)}"><span class="icon">${item.icon}</span><span>${esc(item.title)}</span>${dirty ? `<span class="badge-count">${dirty}</span>` : ""}</button>`;
  });
  $("#nav").innerHTML = html;
}
function groupDirtyCount(group) {
  return (group.fields || []).filter((field) => state.dirty.has(field.key)).length;
}
function showView(id) {
  state.active = id;
  const item = navItems().find((entry) => entry.id === id);
  $$(".view").forEach((node) => node.classList.toggle("active", node.dataset.view === id));
  if (id === "overview") renderOverview();
  if (id === "login") renderLogin();
  if (id === "tasks") renderTaskPage();
  if (id === "cache") loadCachePage();
  if (id === "diagnostics") loadDiagnostics();
  syncTaskPolling();
  $("#page-title").textContent = item?.title || (id === "detail" ? "任务详情" : "设置");
  $("#page-desc").textContent = item?.desc || (id === "detail" ? "任务元信息、笔记与原文检索。" : "");
  renderNav();
  updateSaveBar();
}

function renderOverview() {
  const host = $("#view-overview");
  const status = state.status;
  if (!status) { host.innerHTML = `<div class="card"><div class="empty">正在读取插件状态…</div></div>`; return; }
  const login = status.login || {};
  const cache = status.cache || {};
  const stats = [
    { k: "B站登录", v: login.logged_in ? (login.account?.uname || "已登录") : "游客", ok: login.logged_in, s: login.logged_in ? `来源：${sourceLabel(login.source)}${login.sessdata_tail ? ` · ${login.sessdata_tail}` : ""}` : "未登录只能取 360P/480P，字幕接口更易风控" },
    { k: "当前模式", v: modeLabel(status.video_mode), s: "普通 / 增强 / 极致" },
    { k: "视觉子代理", v: status.vision_provider_id || "跟随全局默认模型", muted: !status.vision_provider_id, s: status.vision_provider_id ? "设置页指定了视觉 Provider" : "可在配置中单独指定" },
    { k: "文本证据", v: status.ocr?.enabled ? "官方/AI/OCR 优先" : "官方/AI 优先", s: `OCR ${status.ocr?.enabled ? "已启用" : "未启用"} · ASR ${status.asr?.enabled ? "已启用" : "未启用"}` },
    { k: "缓存", v: fmtBytes(cache.notes?.bytes || 0), s: `${cache.notes?.count || 0} 条笔记 · ${cache.frames?.count || 0} 个帧文件` },
    { k: "FFmpeg", v: status.ffmpeg?.available ? "可用" : "未找到", ok: status.ffmpeg?.available, s: status.ffmpeg?.path || "视觉截帧与 ASR 依赖 ffmpeg" },
  ];
  const runtime = [["插件版本", `v${status.version || "—"}`], ["数据目录", status.data_dir || "—"], ["服务时间", status.server_time ? new Date(status.server_time * 1000).toLocaleString() : "—"], ["已注册接口", `${(status.registered_apis || []).length} 个`]];
  const recentTasks = (state.tasks.rows || []).slice(0, 8);
  host.innerHTML = `<div class="stat-grid">${stats.map(statCard).join("")}</div>
    <div class="card"><div class="card-head"><div><h2>最近任务</h2><p>最近 8 条观看任务，点击任意一行查看任务详情、笔记与原文。</p></div><div class="card-actions"><button class="btn small ghost" data-nav-jump="tasks" type="button">去任务页</button></div></div>${renderTaskTable(recentTasks, { compact: true, showActions: false })}</div>
    <div class="card"><div class="card-head"><div><h2>运行信息</h2><p>排查问题时优先看这里。</p></div><div class="card-actions"><button class="btn small ghost" data-copy="${esc(status.data_dir || "")}" type="button">复制数据目录</button></div></div><dl class="kv">${runtime.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl></div>`;
  host.querySelectorAll("[data-nav-jump]").forEach((node) => node.addEventListener("click", () => showView(node.dataset.navJump)));
  host.querySelectorAll("[data-copy]").forEach((node) => node.addEventListener("click", () => { copyText(node.dataset.copy); toast("已复制"); }));
  bindTaskTable(host);
}
function statCard(item) {
  const cls = item.ok === true ? "ok" : item.ok === false ? "warn" : item.muted ? "muted" : "";
  return `<div class="stat"><div class="k">${esc(item.k)}</div><div class="v ${cls}">${esc(item.v)}</div><div class="s">${esc(item.s || "")}</div></div>`;
}
function taskStatusTag(row) {
  const status = String(row.status || "");
  const label = taskStatusLabel(status, state.tasks.labels);
  const suffix = status === "queued" && Number(row.queue_position || 0) > 1 ? `<span class="t-queue">第 ${Number(row.queue_position)} 位</span>` : "";
  const progress = String(row.progress || "");
  const titleAttr = progress ? ` title="${esc(progress)}"` : "";
  return `<span class="t-status ${esc(status || "unknown")}"${titleAttr}>${esc(label)}</span>${suffix}`;
}
function renderTaskTable(rows, options = {}) {
  const compact = Boolean(options.compact);
  const showActions = options.showActions !== false;
  const list = rows || [];
  if (!list.length) return `<div class="empty"><div class="big">🗂</div>${esc(options.emptyText || "还没有任何任务")}</div>`;
  const head = `<thead><tr><th>状态</th><th>标题</th><th>类型</th><th>BV</th>${compact ? "" : "<th>来源</th>"}<th>会话</th><th>派发时间</th><th>耗时</th><th>当前阶段</th>${showActions ? "<th>操作</th>" : ""}</tr></thead>`;
  const body = list.map((row) => {
    const status = String(row.status || "");
    const title = taskTitle(row);
    const canCancel = status === "queued" || status === "running";
    const actions = showActions
      ? `<td class="t-actions"><button class="btn small ghost" data-task-open="${esc(row.task_id)}" type="button">详情</button>${canCancel ? `<button class="btn small danger" data-task-cancel="${esc(row.task_id)}" type="button">取消</button>` : ""}</td>`
      : "";
    return `<tr data-task="${esc(row.task_id)}"><td>${taskStatusTag(row)}</td><td class="t-title" title="${esc(title)}">${esc(title)}</td><td><span class="tag">${esc(taskKindLabel(row.kind))}</span></td><td>${row.bvid ? `<code>${esc(row.bvid)}</code>` : `<span class="muted">—</span>`}</td>${compact ? "" : `<td><span class="tag brand">${esc(taskSourceLabel(row.source))}</span></td>`}<td class="t-umo" title="${esc(row.umo || "")}">${esc(shortUmo(row.umo))}</td><td>${esc(fmtTaskAge(row.created))}</td><td>${esc(fmtDuration(row.duration))}</td><td>${esc(row.stage_label || row.stage || "—")}</td>${actions}</tr>`;
  }).join("");
  return `<div class="table-wrap"><table class="table task-table">${head}<tbody>${body}</tbody></table></div>`;
}
function bindTaskTable(root) {
  if (!root) return;
  root.querySelectorAll("[data-task]").forEach((row) => row.addEventListener("click", (event) => {
    if (event.target.closest("[data-task-cancel]")) return;
    openTaskDetail(row.dataset.task);
  }));
  root.querySelectorAll("[data-task-open]").forEach((button) => button.addEventListener("click", (event) => {
    event.stopPropagation(); openTaskDetail(button.dataset.taskOpen);
  }));
  root.querySelectorAll("[data-task-cancel]").forEach((button) => button.addEventListener("click", (event) => {
    event.stopPropagation(); cancelTask(button.dataset.taskCancel);
  }));
}

function renderSettings() {
  const host = $("#settings-views");
  if (!state.groups.length) { host.innerHTML = `<section class="view" data-view="settings-empty"><div class="card"><div class="empty">正在读取配置项…</div></div></section>`; return; }
  host.innerHTML = state.groups.map((group) => renderGroup(group)).join("");
  host.querySelectorAll("[data-field]").forEach((input) => { input.addEventListener("input", onFieldInput); input.addEventListener("change", onFieldInput); });
  host.querySelectorAll("[data-action]").forEach((node) => node.addEventListener("click", handleSettingsAction));
  $$(".view", host).forEach((node) => node.classList.toggle("active", node.dataset.view === state.active));
}
function renderGroup(group) {
  const dirty = groupDirtyCount(group);
  const normal = group.fields.filter((field) => !field.wide);
  const wide = group.fields.filter((field) => field.wide);
  return `<section class="view" data-view="group-${esc(group.id)}"><div class="card form-group"><div class="group-head"><div><h2>${esc(group.title)}</h2><p>${esc(group.desc || "")}</p></div><div class="card-actions">${dirty ? `<span class="tag warn">${dirty} 项待保存</span>` : ""}<button class="btn small ghost" type="button" data-action="reset-group" data-group="${esc(group.id)}">恢复本组默认</button></div></div><div class="fields">${normal.map((field) => renderField(field)).join("")}${wide.map((field) => renderField(field)).join("")}</div></div></section>`;
}
function fieldValue(key) { return state.values[key] ?? ""; }
function renderField(field) {
  const id = `f_${field.key}`;
  const value = fieldValue(field.key);
  const hint = field.hint ? `<div class="hint">${esc(field.hint)}</div>` : "";
  if (field.kind === "bool") return `<div class="field wide"><div class="bool-row"><div class="bool-text"><b>${esc(field.label)}</b><small>${esc(field.hint || "")}</small></div><label class="switch"><input type="checkbox" id="${id}" data-field="${esc(field.key)}" ${value ? "checked" : ""} /><span></span></label></div></div>`;
  if (field.kind === "secret") {
    const present = Boolean(state.secrets[field.key]);
    return `<div class="field"><label for="${id}">${esc(field.label)}</label><div class="secret-box"><div class="secret-top"><span>${present ? "已配置；留空表示保持当前值" : "尚未配置"}</span>${present ? `<button class="btn link" type="button" data-action="clear-secret" data-key="${esc(field.key)}">清除</button>` : ""}</div><input type="password" id="${id}" data-field="${esc(field.key)}" data-kind="secret" autocomplete="new-password" placeholder="${present ? "输入新值" : "输入凭据"}" /></div>${hint}</div>`;
  }
  if (field.kind === "select") {
    const options = (field.options || []).map((opt) => `<option value="${esc(opt.value)}" ${String(value) === String(opt.value) ? "selected" : ""}>${esc(opt.label)}</option>`).join("");
    return `<div class="field"><label for="${id}">${esc(field.label)}</label><select id="${id}" data-field="${esc(field.key)}">${options}</select>${hint}</div>`;
  }
  if (field.kind === "list") {
    const text = Array.isArray(value) ? value.join("\n") : String(value || "");
    return `<div class="field wide"><label for="${id}">${esc(field.label)}</label><textarea id="${id}" data-field="${esc(field.key)}" data-kind="list" placeholder="每行一个，或用逗号分隔">${esc(text)}</textarea>${hint}</div>`;
  }
  if (field.kind === "text") return `<div class="field wide"><label for="${id}">${esc(field.label)}</label><textarea id="${id}" data-field="${esc(field.key)}" data-kind="text">${esc(value)}</textarea>${hint}</div>`;
  const type = field.kind === "int" || field.kind === "float" ? "number" : "text";
  const step = field.kind === "float" ? ' step="any"' : "";
  return `<div class="field"><label for="${id}">${esc(field.label)}</label><input type="${type}"${step} id="${id}" data-field="${esc(field.key)}" value="${esc(value)}" />${hint}</div>`;
}
function onFieldInput(event) {
  const input = event.target;
  const key = input.dataset.field;
  if (!key) return;
  if (input.dataset.kind === "secret") {
    if (input.value.trim()) { state.values[key] = input.value; state.dirty.add(key); }
    else { state.values[key] = ""; state.dirty.delete(key); }
  } else if (input.type === "checkbox") { state.values[key] = Boolean(input.checked); state.dirty.add(key); }
  else { state.values[key] = input.value; state.dirty.add(key); }
  renderNav(); updateSaveBar();
}
async function handleSettingsAction(event) {
  const action = event.currentTarget.dataset.action;
  if (action === "clear-secret") {
    const key = event.currentTarget.dataset.key;
    state.values[key] = CLEAR; state.dirty.add(key);
    toast("已标记清除，保存后生效"); renderNav(); updateSaveBar();
  }
  if (action === "reset-group") {
    const group = event.currentTarget.dataset.group;
    if (!(await confirmDialog("恢复本组默认？", "本组所有字段会恢复为默认值，保存后立即生效。", "恢复默认"))) return;
    try {
      const result = await apiPost("settings/reset", { group });
      state.values = result.values || state.values; state.secrets = result.secrets_present || state.secrets;
      state.original = structuredCloneSafe(state.values); state.secretsOriginal = structuredCloneSafe(state.secrets); state.dirty.clear();
      renderSettings(); renderNav(); updateSaveBar(); toast(result.message || "已恢复默认");
    } catch (error) { showAlert(`恢复默认失败：${error.message}`); }
  }
}
async function saveSettings() {
  if (!state.dirty.size || state.saving) return;
  state.saving = true; $("#btn-save").disabled = true; $("#btn-save-2").disabled = true;
  const payload = {};
  for (const key of state.dirty) {
    const field = findField(key); if (!field) continue;
    if (field.kind === "secret") {
      if (state.values[key] === CLEAR) payload[key] = CLEAR;
      else if (String(state.values[key] || "").trim()) payload[key] = state.values[key];
    } else payload[key] = state.values[key];
  }
  try {
    const result = await apiPost("settings/save", { values: payload });
    state.values = result.values || state.values; state.secrets = result.secrets_present || state.secrets;
    state.original = structuredCloneSafe(state.values); state.secretsOriginal = structuredCloneSafe(state.secrets);
    state.dirty.clear(); renderSettings(); renderNav(); updateSaveBar(); updateLoginPill();
    toast(result.message || "设置已保存");
    if (result.restart_required) toast("线程池相关设置需要重载插件后生效", "err");
    if (payload.sessdata !== undefined) await refreshAll();
  } catch (error) { showAlert(`保存失败：${error.message}`); }
  finally { state.saving = false; }
}
function findField(key) {
  for (const group of state.groups) for (const field of group.fields || []) if (field.key === key) return field;
  return null;
}

function stopLoginTimers() {
  if (state.login.timer) window.clearInterval(state.login.timer);
  if (state.login.countdown) window.clearInterval(state.login.countdown);
  state.login.timer = null; state.login.countdown = null;
}
function renderLogin() {
  const host = $("#view-login");
  const login = state.status?.login || {};
  const account = login.account || {};
  const loggedIn = Boolean(login.logged_in);
  const qr = state.login;
  const avatar = account.avatar ? `<img src="${esc(account.avatar)}" alt="${esc(account.uname || "B站头像")}" />` : esc((account.uname || "B").slice(0, 1).toUpperCase());
  const accountHtml = loggedIn
    ? `<div class="account-card"><div class="avatar">${avatar}</div><div class="account-meta"><h3>${esc(account.uname || "已登录")}</h3><p>UID ${esc(account.mid || "—")} · LV${esc(account.level ?? "—")}${account.vip ? " · 大会员" : ""}</p><p>凭据来源：${esc(sourceLabel(login.source))}${login.sessdata_tail ? ` · ${esc(login.sessdata_tail)}` : ""}</p></div><div class="account-side"><span class="tag ok">已登录</span><button class="btn small ghost" data-action="logout" type="button">退出登录</button></div></div>`
    : `<div class="account-card"><div class="avatar">?</div><div class="account-meta"><h3>游客模式</h3><p>只能取 360P/480P，字幕与评论接口更易触发风控。</p></div><div class="account-side"><span class="tag warn">未登录</span></div></div>`;
  const qrImage = qr.image ? `<img src="${esc(qr.image)}" alt="B站登录二维码" />` : `<div class="empty">${qr.key ? "二维码图片不可用" : "点击生成登录二维码"}</div>`;
  const mask = qr.state === "confirmed" ? `<div class="mask">登录成功</div>` : qr.state === "expired" ? `<div class="mask">二维码已过期<br/>请刷新</div>` : qr.state === "error" ? `<div class="mask">${esc(qr.message || "登录失败")}</div>` : "";
  host.innerHTML = `<div class="login-grid">
    <div class="card"><div class="card-head"><div><h2>账号</h2><p>扫码凭据优先于配置中的手动 SESSDATA；退出登录会自动回退。</p></div><div class="card-actions">${loggedIn ? `<button class="btn small" data-action="start-login" type="button">重新扫码</button>` : ""}</div></div>${accountHtml}<div class="section-title">登录能带来什么</div><ul class="login-tips"><li><span class="tick">✓</span><span><b>更高画质</b>：登录后可获取更高清晰度的视频流，截帧与内嵌字幕 OCR 更清楚。</span></li><li><span class="tick">✓</span><span><b>更稳的字幕/评论接口</b>：游客态常见 -101 / -352 风控。</span></li><li><span class="tick">✓</span><span><b>扫码凭据优先</b>：不会覆盖手动配置，退出后自动回退。</span></li><li><span class="tick">!</span><span><b>建议使用小号</b>：凭据以明文 JSON 保存在插件 data 目录，请勿分享。</span></li></ul></div>
    <div class="card"><div class="card-head"><div><h2>扫码登录</h2><p>使用哔哩哔哩手机客户端扫描。</p></div></div><div class="qr-panel"><div class="qr-frame">${qrImage}${mask}</div><div class="qr-status ${qr.state === "confirmed" ? "ok" : qr.state === "expired" || qr.state === "error" ? "warn" : ""}" id="qr-status">${esc(loginQrStatusText())}</div><button class="btn primary" data-action="start-login" type="button">${qr.key ? "刷新二维码" : "生成登录二维码"}</button>${qr.url ? `<div class="qr-url">${esc(qr.url)}</div><button class="btn small ghost" data-action="copy-url" type="button">复制登录链接</button>` : ""}</div></div>
  </div>`;
  host.querySelectorAll("[data-action]").forEach((node) => node.addEventListener("click", handleLoginAction));
}
function loginQrStatusText() {
  const qr = state.login;
  if (qr.state === "loading") return "正在申请二维码…";
  if (qr.state === "waiting") return `等待扫码 · 剩余 ${Math.max(0, Math.ceil(qr.expiresAt - Date.now() / 1000))}s`;
  if (qr.state === "scanned") return "已扫码，请在手机上确认";
  if (qr.state === "confirmed") return "登录成功";
  if (qr.state === "expired") return "二维码已过期，请刷新";
  if (qr.state === "error") return qr.message || "登录失败";
  return "点击下方按钮生成二维码";
}
async function handleLoginAction(event) {
  const action = event.currentTarget.dataset.action;
  if (action === "start-login") await startLogin();
  if (action === "copy-url") { copyText(state.login.url); toast("登录链接已复制"); }
  if (action === "logout") {
    if (!(await confirmDialog("退出扫码登录？", "只清除扫码凭据，配置里的手动 SESSDATA 会继续作为回退。", "退出登录"))) return;
    try {
      await apiPost("login/logout");
      state.login = { key: "", url: "", image: "", state: "idle", message: "", timer: null, countdown: null, expiresAt: 0 };
      await refreshAll(); toast("已退出扫码登录");
    } catch (error) { showAlert(`退出失败：${error.message}`); }
  }
}
async function startLogin() {
  stopLoginTimers();
  state.login = { ...state.login, state: "loading", message: "", image: "", key: "", url: "" };
  renderLogin();
  try {
    const result = await apiPost("login/qr");
    state.login.key = result.key || ""; state.login.url = result.url || ""; state.login.image = result.image || "";
    state.login.state = "waiting"; state.login.expiresAt = Date.now() / 1000 + Number(result.expires_in || 180);
    renderLogin();
    state.login.countdown = window.setInterval(() => {
      const node = $("#qr-status");
      if (node) node.textContent = loginQrStatusText();
      if (Date.now() / 1000 >= state.login.expiresAt) { state.login.state = "expired"; stopLoginTimers(); renderLogin(); }
    }, 1000);
    state.login.timer = window.setInterval(pollLogin, 2500);
  } catch (error) { state.login.state = "error"; state.login.message = error.message; renderLogin(); }
}
async function pollLogin() {
  if (!state.login.key) return;
  try {
    const result = await apiGet("login/status", { key: state.login.key });
    if (result.state === "confirmed") {
      stopLoginTimers(); state.login.state = "confirmed"; renderLogin(); toast("登录成功"); await refreshAll();
    } else if (result.state === "expired" || result.state === "error") {
      stopLoginTimers(); state.login.state = result.state; state.login.message = result.message || ""; renderLogin();
    } else if (result.state === "scanned") { state.login.state = "scanned"; renderLogin(); }
  } catch { /* 下一轮再试 */ }
}

async function fetchTasks() {
  const filtered = taskFiltersActive();
  const params = { limit: 80 };
  if (state.taskQuery.status) params.status = state.taskQuery.status;
  if (state.taskQuery.q) params.q = state.taskQuery.q;
  const requests = [apiGet("tasks", params)];
  if (filtered) requests.push(apiGet("tasks", { limit: 300 }).catch(() => null));
  const [data, all] = await Promise.all(requests);
  const rows = data.rows || [];
  state.tasks = {
    rows,
    allRows: all ? all.rows || [] : rows,
    total: Number(data.total || 0),
    counts: data.counts || {},
    background: data.background || null,
    labels: data.status_labels || state.tasks.labels || {},
  };
}
async function loadTasks(manual = false) {
  if (state.taskBusy) return;
  state.taskBusy = true;
  try {
    await fetchTasks();
    renderTaskPage();
    if (manual) toast(`任务已刷新 · 共 ${state.tasks.total} 条`);
  } catch (error) { showAlert(`任务列表加载失败：${error.message}`); }
  finally { state.taskBusy = false; }
}
function syncTaskPolling() {
  const shouldPoll = state.active === "tasks";
  if (shouldPoll && !state.taskTimer) state.taskTimer = window.setInterval(pollTasks, 5000);
  if (!shouldPoll && state.taskTimer) { window.clearInterval(state.taskTimer); state.taskTimer = null; }
}
async function pollTasks() {
  if (state.active !== "tasks" || state.taskBusy) return;
  try { await fetchTasks(); renderTaskPage(); } catch { /* 轮询失败留给下一轮 */ }
}
function renderTaskPage() {
  const host = $("#view-tasks");
  if (!host) return;
  const focusedInput = $("#task-search");
  const focused = Boolean(focusedInput) && document.activeElement === focusedInput;
  const caret = focused ? focusedInput.selectionStart || 0 : 0;
  const counts = state.tasks.counts || {};
  const background = state.tasks.background || {};
  const rows = state.tasks.rows || [];
  const base = state.tasks.allRows && state.tasks.allRows.length ? state.tasks.allRows : rows;
  const todayRows = base.filter((row) => isToday(row.created));
  const todayDone = todayRows.filter((row) => row.status === "succeeded").length;
  const todayFailed = todayRows.filter((row) => row.status === "failed").length;
  const running = Number(background.running ?? counts.running ?? 0);
  const maxConcurrency = Number(background.max_concurrency || 0);
  const filtered = taskFiltersActive();
  const stats = [
    { k: "正在观看", v: String(running), ok: running > 0 ? true : null, s: maxConcurrency ? `并发 ${running}/${maxConcurrency} · 策略 ${busyPolicyLabel(background.busy_policy)}` : "后台任务管理器尚未就绪" },
    { k: "排队中", v: String(counts.queued || 0), s: `任务记录共 ${counts.total || 0} 条 · 策略 ${busyPolicyLabel(background.busy_policy)}` },
    { k: "今日完成", v: String(todayDone), ok: todayDone > 0 ? true : null, s: `累计完成 ${counts.succeeded || 0}` },
    { k: "今日失败", v: String(todayFailed), ok: todayFailed > 0 ? false : null, s: `累计失败 ${counts.failed || 0}` },
    { k: "已取消", v: String(counts.cancelled || 0), s: `拒收 ${counts.rejected || 0} · 重复 ${counts.duplicate || 0} · 中断 ${counts.interrupted || 0}` },
  ];
  const chips = TASK_FILTERS.map((item) => `<button class="chip${state.taskQuery.status === item.value ? " active" : ""}" type="button" data-task-status="${esc(item.value)}">${esc(item.label)}<span class="num">${taskFilterCount(item.value, counts)}</span></button>`).join("");
  const bgText = maxConcurrency ? `并发 ${running}/${maxConcurrency} · 策略 ${busyPolicyLabel(background.busy_policy)}` : "并发信息读取中";
  host.innerHTML = `<div class="stat-grid">${stats.map(statCard).join("")}</div>
    <div class="card"><div class="card-head"><div><h2>任务队列</h2><p>${filtered ? "当前显示筛选结果，点「重置」回到全部任务。" : "正在观看、排队与已结束的任务都在这里，每 5 秒自动刷新。"}</p></div><div class="card-actions"><button class="btn small ghost" data-action="task-clear" type="button">清理已结束</button></div></div>
    <div class="toolbar task-toolbar"><label class="field"><span>搜索</span><input id="task-search" type="search" placeholder="标题 / BV / 会话 / 任务 ID" value="${esc(state.taskDraft)}" /></label><button class="btn" data-action="task-search" type="button">搜索</button><button class="btn ghost" data-action="task-refresh" type="button">刷新</button>${filtered ? `<button class="btn ghost" data-action="task-reset" type="button">重置</button>` : ""}<span class="pill task-bg">${esc(bgText)}</span></div>
    <div class="chip-row">${chips}</div>
    <div class="task-summary">共 ${Number(state.tasks.total || 0)} 条${filtered ? "（已筛选）" : ""} · 上次读取 ${esc(new Date().toLocaleTimeString("zh-CN", { hour12: false }))}</div>
    ${renderTaskTable(rows, { emptyText: filtered ? "当前筛选没有记录" : "还没有任何任务" })}</div>`;
  host.querySelectorAll("[data-task-status]").forEach((chip) => chip.addEventListener("click", () => {
    state.taskQuery.q = (state.taskDraft || "").trim();
    state.taskQuery.status = chip.dataset.taskStatus;
    loadTasks();
  }));
  host.querySelectorAll("[data-action]").forEach((node) => node.addEventListener("click", handleTaskAction));
  const input = $("#task-search");
  if (input) {
    input.addEventListener("input", () => { state.taskDraft = input.value; });
    input.addEventListener("change", () => { state.taskDraft = input.value; });
    input.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); applyTaskSearch(); } });
  }
  if (focused) {
    const again = $("#task-search");
    if (again) { again.focus(); try { again.setSelectionRange(caret, caret); } catch { /* ignore */ } }
  }
  bindTaskTable(host);
}
const handleTaskAction = async (event) => {
  const action = event.currentTarget.dataset.action;
  if (action === "task-refresh") await loadTasks(true);
  if (action === "task-search") applyTaskSearch();
  if (action === "task-reset") { state.taskDraft = ""; state.taskQuery = { status: "", q: "" }; await loadTasks(true); }
  if (action === "task-clear") {
    if (!(await confirmDialog("清理已结束的任务记录？", "只清理已完成、失败、已取消、已拒收、重复派发与已中断的记录；排队中和正在观看的任务不受影响。", "清理"))) return;
    try {
      const result = await apiPost("tasks/clear", {});
      toast(result.message || `已清理 ${result.removed || 0} 条记录`);
      await loadTasks();
    } catch (error) { showAlert(`清理失败：${error.message}`); }
  }
};
function applyTaskSearch() {
  state.taskQuery.q = (state.taskDraft || "").trim();
  loadTasks();
}
async function cancelTask(taskId) {
  if (!taskId) return;
  const row = (state.tasks.rows || []).find((item) => item.task_id === taskId)
    || (state.tasks.allRows || []).find((item) => item.task_id === taskId)
    || { task_id: taskId };
  if (!(await confirmDialog("取消这个任务？", `将停止「${taskTitle(row)}」并标记为已取消；已经生成的笔记与原文不会删除。`, "取消任务"))) return;
  try {
    const result = await apiPost("tasks/cancel", { task_id: taskId, reason: "WebUI 手动取消" });
    toast(result.message || (result.cancelled ? "已取消任务" : "没有可取消的任务"), result.cancelled ? "ok" : "err");
    await loadTasks();
  } catch (error) { showAlert(`取消失败：${error.message}`); }
}

async function openTaskDetail(taskId) {
  if (!taskId) return;
  showView("detail");
  $("#page-title").textContent = "任务详情";
  $("#page-desc").textContent = `任务 ${taskId}`;
  const host = $("#view-detail");
  host.innerHTML = `<div id="detail-body"><div class="card"><div class="empty">正在读取任务详情…</div></div></div>`;
  try {
    const data = await apiGet("task", { task_id: taskId });
    state.detail = data;
    $("#detail-body").innerHTML = renderTaskDetailContent(data);
    bindDetailActions();
  } catch (error) { $("#detail-body").innerHTML = `<div class="card"><div class="empty">${esc(error.message || "读取任务详情失败")}</div></div>`; }
}
function renderDetail() {
  const host = $("#view-detail");
  if (!host.innerHTML) host.innerHTML = `<div id="detail-body"><div class="card"><div class="empty">从「任务」页点击任意一条任务，查看元信息、笔记与原文。</div></div></div>`;
}
function renderTaskMeta(task) {
  const rows = [
    ["任务 ID", task.task_id || "—"],
    ["状态", taskStatusLabel(task.status, state.tasks.labels)],
    ["唤醒结果", task.progress || "—"],
    ["当前阶段", task.stage_label || task.stage || "—"],
    ["类型", taskKindLabel(task.kind)],
    ["来源", taskSourceLabel(task.source)],
    ["观看模式", modeLabel(task.mode)],
    ["BV 号", task.bvid || "—"],
    ["分 P", `P${Number(task.page || 1)}`],
    ["UP 主", task.up_name || "—"],
    ["会话", task.umo || "—"],
    ["派发时间", fmtClock(task.created)],
    ["开始时间", task.started ? fmtClock(task.started) : "—"],
    ["结束时间", task.finished ? fmtClock(task.finished) : "—"],
    ["耗时", fmtDuration(task.duration)],
    ["截帧数量", `${Number(task.frames || 0)} 张`],
    ["笔记 / 原文", `${task.note_available ? "有笔记" : "无笔记"} / ${task.transcript_available ? "有原文" : "无原文"}`],
    ["上下文长度", `${Number(task.context_chars || 0)} 字`],
  ];
  if (Number(task.queue_position || 0) > 0) rows.push(["排队位置", `第 ${Number(task.queue_position)} 位`]);
  if (Number(task.duplicate_hits || 0) > 0) rows.push(["重复派发", `${Number(task.duplicate_hits)} 次`]);
  return `<dl class="kv task-kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`;
}
function renderTaskTimeline(task) {
  const events = [
    { title: "任务派发", ts: Number(task.created || 0), desc: `来源：${taskSourceLabel(task.source)}${task.umo ? ` · 会话 ${task.umo}` : ""}` },
    { title: "开始观看", ts: Number(task.started || 0), desc: Number(task.started || 0) > 0 ? "任务已进入后台处理线程" : "还没有开始（排队中或未执行）" },
    { title: "任务结束", ts: Number(task.finished || 0), desc: Number(task.finished || 0) > 0 ? `总耗时 ${fmtDuration(task.duration)}` : "任务仍在进行中" },
  ];
  return `<ol class="timeline">${events.map((event) => `<li class="${event.ts > 0 ? "done" : ""}"><div class="tl-title">${esc(event.title)}</div><div class="tl-meta">${esc(event.ts > 0 ? `${fmtClock(event.ts)} · ${fmtAge(Math.max(0, Date.now() / 1000 - event.ts))}` : "尚未发生")}</div><div class="tl-desc">${esc(event.desc)}</div></li>`).join("")}</ol>`;
}
function renderTaskIssues(task) {
  const items = [];
  if (task.reason) items.push(`<div class="issue"><b>原因说明</b><span>${esc(task.reason)}</span></div>`);
  if (task.error) items.push(`<div class="issue bad"><b>错误信息</b><span>${esc(task.error)}</span></div>`);
  if (task.cancel_reason || task.cancel_by || Number(task.cancelled_at || 0) > 0) {
    const parts = [];
    if (task.cancel_reason) parts.push(`原因：${task.cancel_reason}`);
    if (task.cancel_by) parts.push(`操作方：${task.cancel_by === "webui" ? "WebUI" : task.cancel_by}`);
    if (Number(task.cancelled_at || 0) > 0) parts.push(`时间：${fmtClock(task.cancelled_at)}`);
    items.push(`<div class="issue warn"><b>取消记录</b><span>${esc(parts.join(" · "))}</span></div>`);
  }
  return items.length ? `<div class="section-title">异常与取消</div><div class="issue-list">${items.join("")}</div>` : "";
}
function renderTaskNoteSection(note, transcript, task) {
  const tracks = transcript.tracks || [];
  const hasNote = Boolean(note.available);
  const hasTranscript = Boolean(transcript.available);
  if (!hasNote && !hasTranscript) {
    const tail = String(task.status || "") === "running" ? "，任务完成后再来看看" : "";
    return `<div class="card"><div class="empty"><div class="big">📝</div>这个任务还没有笔记与原文缓存${esc(tail)}</div></div>`;
  }
  const trackLine = hasTranscript
    ? `已缓存原文：${tracks.length ? tracks.map((track) => `${track.lang_doc || track.lang || track.origin}（${Number(track.line_count || 0)} 行）`).join(" / ") : "无字幕轨道"}${transcript.title ? ` · ${transcript.title}` : ""}`
    : "没有找到这个 BV 的原文缓存，仍可直接发起检索（可能触发 B 站风控）。";
  const framePlan = note.meta?.frame_plan;
  const planText = framePlan ? JSON.stringify(framePlan, null, 2) : (Number(task.frames || 0) > 0 ? `已截帧 ${Number(task.frames)} 张；这个任务没有保存帧预算明细。` : "这个任务没有截帧记录。");
  const noteWarning = !hasNote && hasTranscript ? `<div class="notice">笔记子代理没有完成，当前仅保留原文缓存；可以在「原文」中检索字幕。</div>` : "";
  return `<div class="card">${noteWarning}<div class="card-head"><div><h2>笔记与原文</h2><p>任务产出按标签页展示；原文检索直接读取字幕缓存。</p></div></div><div class="tabs"><button class="tab active" data-tab="core" type="button">核心笔记</button><button class="tab" data-tab="other" type="button">其他客观内容</button><button class="tab" data-tab="plan" type="button">帧预算</button><button class="tab" data-tab="raw" type="button">原文</button></div><pre class="pre output" data-panel="core">${esc(note.core || "暂无核心笔记")}</pre><pre class="pre output" data-panel="other" hidden>${esc(note.other || "暂无其他客观内容")}</pre><pre class="pre output" data-panel="plan" hidden>${esc(planText)}</pre><div data-panel="raw" hidden><div class="notice">${esc(trackLine)}</div><div class="toolbar"><label class="field"><span>关键词</span><input id="detail-query" type="search" placeholder="关键词或原话片段" /></label><label class="field"><span>来源</span><select id="detail-source"><option value="both">全部来源</option><option value="official">官方</option><option value="ai">B站 AI</option><option value="ocr">内嵌 OCR</option><option value="asr">ASR</option></select></label><label class="field"><span>语言</span><select id="detail-lang"><option value="">全部</option><option value="zh">中文</option><option value="en">English</option></select></label><label class="field time"><span>起</span><input id="detail-start" type="number" min="0" placeholder="秒" /></label><label class="field time"><span>止</span><input id="detail-end" type="number" min="0" placeholder="秒" /></label><button class="btn" data-action="detail-search" type="button">查询</button></div><pre class="pre output" id="detail-raw-result">输入关键词或时间范围查询原文。</pre></div></div>`;
}
function renderTaskDetailContent(data) {
  const task = data.task || {};
  const note = data.note || {};
  const transcript = data.transcript || {};
  const hasVideo = Boolean(String(task.bvid || "").trim());
  const context = String(task.chat_context || "").trim();
  const contextBlock = context ? `<details class="advanced"><summary>聊天上下文（${context.length} 字）</summary><pre class="pre output">${esc(context)}</pre></details>` : "";
  const noteBlock = hasVideo ? renderTaskNoteSection(note, transcript, task) : `<div class="card"><div class="empty"><div class="big">📝</div>这个任务没有可查看的笔记</div></div>`;
  return `<div class="card"><div class="card-head"><div><h2>${esc(taskTitle(task))}</h2><p>${esc(task.task_id || "")}${task.bvid ? ` · ${esc(task.bvid)} · P${esc(task.page || 1)}` : ""} · ${esc(taskStatusLabel(task.status, state.tasks.labels))}</p></div><div class="card-actions"><button class="btn small ghost" data-action="back-tasks" type="button">返回任务页</button></div></div>${renderTaskMeta(task)}<div class="section-title">阶段时间线</div>${renderTaskTimeline(task)}${renderTaskIssues(task)}${contextBlock}</div>${noteBlock}`;
}
function bindDetailActions() {
  const host = $("#view-detail");
  host.querySelectorAll("[data-tab]").forEach((tab) => tab.addEventListener("click", () => {
    host.querySelectorAll("[data-tab]").forEach((node) => node.classList.toggle("active", node === tab));
    host.querySelectorAll("[data-panel]").forEach((panel) => { panel.hidden = panel.dataset.panel !== tab.dataset.tab; });
  }));
  host.querySelector("[data-action='back-tasks']")?.addEventListener("click", () => showView("tasks"));
  host.querySelector("[data-action='detail-search']")?.addEventListener("click", async () => {
    const task = state.detail?.task || {};
    const bvid = String(task.bvid || "").trim();
    const output = $("#detail-raw-result");
    if (!output) return;
    if (!bvid) { output.textContent = "这个任务没有 BV 号，无法检索原文。"; return; }
    try {
      const result = await apiGet("transcript", { bvid, page: Number(task.page || 1), query: $("#detail-query")?.value || "", source: $("#detail-source")?.value || "both", lang: $("#detail-lang")?.value || "", start: $("#detail-start")?.value || 0, end: $("#detail-end")?.value || 0, limit: 20 });
      output.textContent = result.text || "没有结果";
    } catch (error) { output.textContent = `查询失败：${error.message}`; }
  });
}

async function loadCachePage() {
  try { state.cache = await apiGet("cache"); renderCache(); }
  catch (error) { showAlert(`缓存读取失败：${error.message}`); }
}
function renderCache() {
  const host = $("#view-cache");
  const cache = state.cache || {};
  const rows = [["笔记", cache.notes], ["原文", cache.transcripts], ["帧", cache.frames]];
  const total = Math.max(1, rows.reduce((sum, [, item]) => sum + Number(item?.bytes || 0), 0));
  host.innerHTML = `<div class="cache-grid">${rows.map(([label, item]) => `<div class="stat"><div class="k">${esc(label)}</div><div class="v">${fmtBytes(item?.bytes)}</div><div class="s">${item?.count || 0} 个文件</div></div>`).join("")}</div><div class="card"><div class="card-head"><div><h2>缓存清理</h2><p>清理不可恢复；有视频处理中时不会清理帧缓存。</p></div></div>${rows.map(([label, item]) => `<div class="cache-row"><b>${esc(label)}</b><div class="cache-bar"><span style="width:${Math.round((Number(item?.bytes || 0) / total) * 100)}%"></span></div><button class="btn small danger" data-clean="${esc(label === "笔记" ? "notes" : label === "原文" ? "transcripts" : "frames")}" type="button">清理</button></div>`).join("")}<div style="display:flex;justify-content:flex-end;margin-top:14px"><button class="btn danger" data-clean="all" type="button">清理全部</button></div></div>`;
  host.querySelectorAll("[data-clean]").forEach((button) => button.addEventListener("click", async () => {
    const kind = button.dataset.clean;
    if (!(await confirmDialog("确认清理缓存？", "清理后不可恢复。", "清理"))) return;
    try { const result = await apiPost("cache/cleanup", { kind }); toast(`已清理 ${JSON.stringify(result.removed || {})}`); await loadCachePage(); await refreshAll(); }
    catch (error) { showAlert(`清理失败：${error.message}`); }
  }));
}

async function loadDiagnostics() {
  try { state.diagnostics = await apiGet("diagnostics"); renderDiagnostics(); }
  catch (error) { showAlert(`诊断读取失败：${error.message}`); }
}
function renderDiagnostics() {
  const host = $("#view-diagnostics");
  const data = state.diagnostics || {}; const status = state.status || {};
  host.innerHTML = `<div class="card"><div class="card-head"><div><h2>运行诊断</h2><p>排查优先看这里；不展示凭据。</p></div><div class="card-actions"><button class="btn small ghost" data-copy="${esc(JSON.stringify(data))}" type="button">复制诊断 JSON</button></div></div><dl class="kv"><dt>插件版本</dt><dd>v${esc(status.version || "—")}</dd><dt>数据目录</dt><dd><code>${esc(status.data_dir || "—")}</code></dd><dt>模式</dt><dd>${esc(modeLabel(status.video_mode))}</dd><dt>登录</dt><dd>${status.login?.logged_in ? "已登录" : "游客"}</dd><dt>OCR</dt><dd>${status.ocr?.enabled ? "已启用" : "未启用"}</dd><dt>已注册接口</dt><dd>${(status.registered_apis || []).length} 个</dd><dt>笔记数</dt><dd>${esc(data.notes ?? "—")}</dd><dt>原文数</dt><dd>${esc(data.transcripts ?? "—")}</dd></dl>${data.recent?.length ? `<div class="section-title">最近记录</div><div class="table-wrap"><table class="table"><thead><tr><th>BV</th><th>模式</th><th>时间</th></tr></thead><tbody>${data.recent.map((item) => `<tr><td><code>${esc(item.bvid)}</code></td><td>${esc(modeLabel(item.mode))}</td><td>${esc(item.created ? new Date(item.created * 1000).toLocaleString() : "—")}</td></tr>`).join("")}</tbody></table></div>` : ""}</div>`;
  host.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", () => { copyText(button.dataset.copy); toast("已复制"); }));
}

boot();
