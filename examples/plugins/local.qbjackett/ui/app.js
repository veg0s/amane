// 插件自带界面: 纯 ES module, 无构建步骤.
// 读写走宿主已有接口: GET/PATCH /api/plugins/<id> 取存配置, GET /api/libraries 取媒体库,
// 测试/搜索/下发走本插件路由 /api/plugin/<id>/...

const PLUGIN_ID = "local.qbjackett";
const BASE = `/api/plugin/${PLUGIN_ID}`;
const QB_DEFAULT_PORT = 8080;
const JACKETT_DEFAULT_PORT = 9117;

const state = {
  config: { qb: {}, jackett: {} },
  libraries: [],
  mappings: [],
  result: [],
};

const $ = (id) => document.getElementById(id);

// --- 主题: 读宿主的配色选择, 读不到就交给 prefers-color-scheme ---

function applyTheme() {
  const stored = localStorage.getItem("mantine-color-scheme-value");
  if (stored === "dark" || stored === "light") document.body.dataset.theme = stored;
}

// --- 请求 ---

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (res.status === 401) throw new Error("登录已过期, 请回到主界面重新登录后再打开本页");
  if (!res.ok) throw new Error((data && data.detail) || `请求失败 (HTTP ${res.status})`);
  return data;
}

// --- 地址与端口 ---

function splitUrl(url, fallbackPort) {
  if (!url) return { host: "", port: "" };
  try {
    const parsed = new URL(/^https?:\/\//i.test(url) ? url : `http://${url}`);
    const path = parsed.pathname && parsed.pathname !== "/" ? parsed.pathname.replace(/\/+$/, "") : "";
    return { host: `${parsed.hostname}${path}`, port: parsed.port || String(fallbackPort) };
  } catch {
    return { host: url, port: "" };
  }
}

function composeUrl(host, port) {
  let value = String(host ?? "").trim();
  if (!value) return null;
  if (!/^https?:\/\//i.test(value)) value = `http://${value}`;
  try {
    const parsed = new URL(value);
    const chosen = String(port ?? "").trim();
    if (chosen && !parsed.port) parsed.port = chosen;
    const path = parsed.pathname.replace(/\/+$/, "");
    return `${parsed.origin}${path === "/" ? "" : path}`;
  } catch {
    return value.replace(/\/+$/, "");
  }
}

// --- 提示 ---

let toastTimer = null;
function toast(message, kind = "info") {
  const el = $("toast");
  el.textContent = message;
  el.className = `show${kind === "err" ? " err" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.className = "";
  }, kind === "err" ? 5200 : 2600);
}

function setStatus(id, message, kind = "") {
  const el = $(id);
  el.textContent = message || "";
  el.className = `status${kind ? ` ${kind}` : ""}`;
}

function busy(button, value) {
  button.disabled = value;
  button.dataset.busy = value ? "1" : "";
}

function libraryById(id) {
  return state.libraries.find((item) => item.id === Number(id)) || null;
}

function mappingForLibrary(id) {
  return state.mappings.find((item) => Number(item.library_id) === Number(id)) || null;
}

// --- 配置读写 ---

async function loadAll() {
  const [plugin, libraries] = await Promise.all([api(`/api/plugins/${PLUGIN_ID}`), api("/api/libraries")]);
  const config = (plugin && plugin.config && plugin.config.config) || {};
  state.config = { qb: config.qb || {}, jackett: config.jackett || {} };
  state.libraries = (libraries && libraries.items) || [];
  state.mappings = (state.config.qb.mappings || []).map((item) => ({ ...item }));
  renderQb();
  renderJackett();
  renderSearchLibraries();
}

function fillQb() {
  const qb = state.config.qb || {};
  const { host, port } = splitUrl(qb.url, QB_DEFAULT_PORT);
  $("qb-host").value = host;
  $("qb-port").value = port;
  $("qb-user").value = qb.username || "";
  $("qb-pass").value = qb.password || "";
  $("qb-key").value = qb.api_key || "";
  $("qb-paused").value = qb.paused ? "true" : "false";
  renderMappings();
}

function renderQb() {
  fillQb();
  setStatus("qb-status", "");
}

function fillJackett() {
  const jackett = state.config.jackett || {};
  const { host, port } = splitUrl(jackett.url, JACKETT_DEFAULT_PORT);
  $("jk-host").value = host;
  $("jk-port").value = port;
  $("jk-key").value = jackett.api_key || "";
}

function renderJackett() {
  fillJackett();
  setStatus("jk-status", "");
}

function qbPayload() {
  return {
    url: composeUrl($("qb-host").value, $("qb-port").value),
    username: $("qb-user").value.trim() || null,
    password: $("qb-pass").value || null,
    api_key: $("qb-key").value.trim() || null,
    paused: $("qb-paused").value === "true",
    mappings: state.mappings.map((item) => ({
      tag: String(item.tag || "").trim(),
      library_id: Number(item.library_id) || 0,
      savepath_override: String(item.savepath_override || "").trim() || null,
    })),
  };
}

function jackettPayload() {
  return {
    url: composeUrl($("jk-host").value, $("jk-port").value),
    api_key: $("jk-key").value.trim() || null,
  };
}

async function saveConfig(partial, statusId, button) {
  busy(button, true);
  setStatus(statusId, "保存中…");
  try {
    const current = state.config;
    const next = {
      qb: partial.qb ? { ...current.qb, ...partial.qb } : current.qb,
      jackett: partial.jackett ? { ...current.jackett, ...partial.jackett } : current.jackett,
    };
    // PATCH 是浅合并: 必须把 qb / jackett 两个子对象完整提交, 否则另一半会被保留旧值.
    await api(`/api/plugins/${PLUGIN_ID}`, { method: "PATCH", body: { config: next } });
    state.config = next;
    state.mappings = (next.qb.mappings || []).map((item) => ({ ...item }));
    setStatus(statusId, "已保存", "ok");
    toast("配置已保存, 插件已重载");
    renderSearchLibraries();
  } catch (error) {
    setStatus(statusId, error.message, "err");
    toast(error.message, "err");
  } finally {
    busy(button, false);
  }
}

// --- 映射表 ---

function renderMappings() {
  const tbody = $("qb-mappings");
  tbody.textContent = "";
  if (state.mappings.length === 0) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 4;
    td.className = "empty";
    td.textContent = "还没有映射。点下面的「添加映射」建一条, 例如 标签 amane → 媒体库「电影」。";
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }
  state.mappings.forEach((mapping, index) => {
    tbody.appendChild(mappingRow(mapping, index));
  });
}

function mappingRow(mapping, index) {
  const tr = document.createElement("tr");

  const tagCell = document.createElement("td");
  const tagInput = document.createElement("input");
  tagInput.type = "text";
  tagInput.placeholder = "例如 amane";
  tagInput.value = mapping.tag || "";
  tagInput.addEventListener("input", () => {
    state.mappings[index].tag = tagInput.value;
  });
  tagCell.appendChild(tagInput);

  const libCell = document.createElement("td");
  const select = document.createElement("select");
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = "选择媒体库";
  select.appendChild(empty);
  for (const library of state.libraries) {
    const option = document.createElement("option");
    option.value = String(library.id);
    option.textContent = library.name ? `${library.name} (${library.path})` : library.path;
    select.appendChild(option);
  }
  select.value = mapping.library_id ? String(mapping.library_id) : "";
  libCell.appendChild(select);

  const echoCell = document.createElement("td");
  const echo = document.createElement("span");
  echo.className = "echo";
  echoCell.appendChild(echo);

  const overrideInput = document.createElement("input");
  overrideInput.type = "text";
  overrideInput.placeholder = "qb 侧路径 (可选, 默认用媒体库路径)";
  overrideInput.value = mapping.savepath_override || "";
  overrideInput.style.marginTop = "4px";
  overrideInput.addEventListener("input", () => {
    state.mappings[index].savepath_override = overrideInput.value;
  });
  echoCell.appendChild(overrideInput);

  const refreshEcho = () => {
    const library = libraryById(mapping.library_id);
    if (!library) {
      echo.textContent = "未选择媒体库";
      return;
    }
    echo.textContent = `路径: ${library.path}\n模板: ${library.video_template}`;
  };
  select.addEventListener("change", () => {
    state.mappings[index].library_id = select.value ? Number(select.value) : 0;
    refreshEcho();
  });
  refreshEcho();

  const actionCell = document.createElement("td");
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "btn tiny";
  remove.textContent = "删除";
  remove.addEventListener("click", () => {
    state.mappings.splice(index, 1);
    renderMappings();
  });
  actionCell.appendChild(remove);

  tr.append(tagCell, libCell, echoCell, actionCell);
  return tr;
}

// --- 搜索 ---

function renderSearchLibraries() {
  const select = $("search-lib");
  const previous = select.value;
  select.textContent = "";
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "目标媒体库";
  select.appendChild(placeholder);
  for (const library of state.libraries) {
    const option = document.createElement("option");
    option.value = String(library.id);
    option.textContent = library.name || library.path;
    select.appendChild(option);
  }
  if (previous && libraryById(previous)) select.value = previous;
  updateSearchEcho();
}

function updateSearchEcho() {
  const library = libraryById($("search-lib").value);
  const echo = $("search-echo");
  if (!library) {
    echo.textContent = "选择目标媒体库后可查看它的保存路径与视频路径模板。";
    return;
  }
  const mapping = mappingForLibrary(library.id);
  const savepath = (mapping && mapping.savepath_override) || library.path;
  const tag = mapping && mapping.tag ? `, 打标签「${mapping.tag}」` : "";
  echo.textContent = `保存路径: ${savepath}    视频模板: ${library.video_template}${tag}`;
}

function formatSize(bytes) {
  if (!bytes && bytes !== 0) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = Number(bytes);
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function renderResults() {
  const tbody = $("search-rows");
  tbody.textContent = "";
  $("search-empty").hidden = state.result.length !== 0;
  if (state.result.length === 0) {
    $("search-empty").textContent = "没有结果。";
    return;
  }
  for (const item of state.result) {
    const tr = document.createElement("tr");

    const titleCell = document.createElement("td");
    titleCell.textContent = item.title;
    if (item.category) {
      const meta = document.createElement("span");
      meta.className = "echo";
      meta.textContent = item.category;
      titleCell.appendChild(meta);
    }

    const sizeCell = document.createElement("td");
    sizeCell.className = "num";
    sizeCell.textContent = formatSize(item.size);

    const peersCell = document.createElement("td");
    peersCell.className = "num";
    peersCell.textContent = `${item.seeders ?? "—"} / ${item.peers ?? "—"}`;

    const indexerCell = document.createElement("td");
    indexCellText(indexerCell, item.indexer);

    const actionCell = document.createElement("td");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn tiny";
    button.textContent = "下发";
    button.addEventListener("click", () => dispatch(item, button));
    actionCell.appendChild(button);

    const viewCell = document.createElement("td");
    const detailLink = document.createElement("a");
    detailLink.className = "btn tiny";
    detailLink.textContent = "查看详情";
    detailLink.href = `./detail.html?key=${encodeURIComponent(item.key)}`;
    detailLink.target = "_blank";
    detailLink.rel = "noopener";
    viewCell.appendChild(detailLink);

    tr.append(titleCell, sizeCell, peersCell, indexerCell, actionCell, viewCell);
    tbody.appendChild(tr);
  }
}

function indexCellText(cell, value) {
  cell.textContent = value || "—";
  cell.style.color = value ? "" : "var(--fg-dim)";
}

async function dispatch(item, button) {
  const libraryId = Number($("search-lib").value);
  if (!libraryId) {
    toast("请先选择目标媒体库", "err");
    $("search-lib").focus();
    return;
  }
  const mapping = mappingForLibrary(libraryId);
  busy(button, true);
  button.textContent = "下发中…";
  try {
    const result = await api(`${BASE}/download`, {
      method: "POST",
      body: { key: item.key, library_id: libraryId, tag: mapping ? mapping.tag : "" },
    });
    toast(`已下发到 qb (任务 #${result.task_id})`);
    button.textContent = "已下发";
  } catch (error) {
    toast(error.message, "err");
    button.textContent = "下发";
    busy(button, false);
  }
}

async function loadLatest() {
  // 切回搜索页 (或刷新/重启) 时默认显示最近一次搜索结果; 没有就保持空态.
  try {
    const data = await api(`${BASE}/search/latest`);
    if (!data || !Array.isArray(data.items) || data.items.length === 0) return;
    if (data.query) $("search-q").value = data.query;
    state.result = data.items;
    renderResults();
  } catch {
    // 读不到上次结果不影响正常搜索
  }
}

async function runSearch() {
  const query = $("search-q").value.trim();
  if (!query) {
    $("search-q").focus();
    return;
  }
  const button = $("search-go");
  busy(button, true);
  button.textContent = "搜索中…";
  try {
    const data = await api(`${BASE}/jackett/search`, { method: "POST", body: { query } });
    state.result = (data && data.items) || [];
    renderResults();
    if (state.result.length === 0) toast("没有搜到结果");
  } catch (error) {
    state.result = [];
    renderResults();
    $("search-empty").textContent = `搜索失败: ${error.message}`;
    toast(error.message, "err");
  } finally {
    busy(button, false);
    button.textContent = "搜索";
  }
}

// --- 测试连接 ---

async function testQb() {
  const button = $("qb-test");
  busy(button, true);
  setStatus("qb-status", "测试中…");
  try {
    const result = await api(`${BASE}/qb/test`, { method: "POST", body: qbPayload() });
    setStatus("qb-status", `连接正常: ${result.detail}`, "ok");
  } catch (error) {
    setStatus("qb-status", error.message, "err");
  } finally {
    busy(button, false);
  }
}

async function testJackett() {
  const button = $("jk-test");
  busy(button, true);
  setStatus("jk-status", "测试中…");
  try {
    const result = await api(`${BASE}/jackett/test`, { method: "POST", body: jackettPayload() });
    setStatus("jk-status", `连接正常: ${result.detail}`, "ok");
  } catch (error) {
    setStatus("jk-status", error.message, "err");
  } finally {
    busy(button, false);
  }
}

// --- 绑定 ---

function bindTabs() {
  const buttons = Array.from(document.querySelectorAll(".tabs button"));
  for (const button of buttons) {
    button.addEventListener("click", () => {
      for (const item of buttons) item.classList.toggle("active", item === button);
      for (const section of document.querySelectorAll("main > section")) {
        section.hidden = section.id !== `tab-${button.dataset.tab}`;
      }
    });
  }
  const initial = (location.hash || "").replace(/^#/, "");
  const wanted = buttons.find((button) => button.dataset.tab === initial);
  if (wanted) wanted.click();
}

function bind() {
  bindTabs();
  $("qb-add-mapping").addEventListener("click", () => {
    const first = state.libraries[0];
    state.mappings.push({ tag: "", library_id: first ? first.id : 0, savepath_override: null });
    renderMappings();
  });
  $("qb-test").addEventListener("click", testQb);
  $("qb-reset").addEventListener("click", () => {
    renderQb();
    toast("已还原为已保存的配置");
  });
  $("qb-save").addEventListener("click", (event) => {
    saveConfig({ qb: qbPayload() }, "qb-status", event.currentTarget);
  });

  $("jk-test").addEventListener("click", testJackett);
  $("jk-reset").addEventListener("click", () => {
    renderJackett();
    toast("已还原为已保存的配置");
  });
  $("jk-save").addEventListener("click", (event) => {
    saveConfig({ jackett: jackettPayload() }, "jk-status", event.currentTarget);
  });

  $("search-go").addEventListener("click", runSearch);
  $("search-q").addEventListener("keydown", (event) => {
    if (event.key === "Enter") runSearch();
  });
  $("search-lib").addEventListener("change", updateSearchEcho);
}

applyTheme();
bind();
loadAll()
  .then(loadLatest)
  .catch((error) => toast(error.message, "err"));
