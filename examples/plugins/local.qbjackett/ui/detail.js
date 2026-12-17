// 搜索结果详情页: 展示单条结果的字段. 数据取自 /api/plugin/<id>/search/latest (同源, 自动带 cookie).
// 只读; 不含 link / magnet / apikey (网关只回 public() 字段).

const PLUGIN_ID = "local.qbjackett";
const BASE = `/api/plugin/${PLUGIN_ID}`;

function applyTheme() {
  const stored = localStorage.getItem("mantine-color-scheme-value");
  if (stored === "dark" || stored === "light") document.body.dataset.theme = stored;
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

function addRow(tbody, label, value) {
  const tr = document.createElement("tr");
  const th = document.createElement("th");
  th.textContent = label;
  const td = document.createElement("td");
  td.textContent = value === null || value === undefined || value === "" ? "—" : String(value);
  tr.append(th, td);
  tbody.appendChild(tr);
}

async function main() {
  applyTheme();
  const key = new URLSearchParams(location.search).get("key") || "";
  const empty = document.getElementById("detail-empty");
  const table = document.getElementById("detail-table");
  const tbody = document.getElementById("detail-rows");

  if (!key) {
    empty.hidden = false;
    empty.textContent = "缺少结果标识，请从搜索结果页的「查看详情」进入。";
    return;
  }

  let data = null;
  try {
    const response = await fetch(`${BASE}/search/latest`, { credentials: "same-origin" });
    if (response.ok) data = await response.json();
    else if (response.status === 401) throw new Error("登录已过期, 请回到主界面重新登录后再打开本页");
    else throw new Error(`读取结果失败 (HTTP ${response.status})`);
  } catch (error) {
    empty.hidden = false;
    empty.textContent = error.message;
    return;
  }

  const items = data && Array.isArray(data.items) ? data.items : [];
  const item = items.find((entry) => entry.key === key);
  if (!item) {
    empty.hidden = false;
    empty.textContent = "该结果已过期或不存在（可能又搜了一次覆盖了缓存），请返回搜索页重新搜索。";
    return;
  }

  table.hidden = false;
  addRow(tbody, "标题", item.title);
  addRow(tbody, "索引器", item.indexer);
  addRow(tbody, "分类", item.category);
  addRow(tbody, "大小", formatSize(item.size));
  addRow(tbody, "做种 / 连接", `${item.seeders ?? "—"} / ${item.peers ?? "—"}`);
  addRow(tbody, "发布时间", item.published);
  addRow(tbody, "infohash", item.infohash);
  addRow(
    tbody,
    "资源",
    [item.has_torrent ? "种子" : "", item.has_magnet ? "磁力" : ""].filter(Boolean).join(" / ") || "—",
  );
  if (data.query) addRow(tbody, "搜索关键词", data.query);
}

main();
