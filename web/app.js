"use strict";

const $ = (id) => document.getElementById(id);
const dayMs = 86_400_000;
const weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const DEFAULT_PRESETS = [["08:00", "11:40"], ["14:00", "17:40"], ["18:40", "22:00"]];
let presets = DEFAULT_PRESETS.map((pair) => [...pair]);
const dateFields = ["query-date", "start-time", "end-time"];
const weekFields = ["query-week", "query-weekday", "first-period", "last-period"];
const roomOrder = new Intl.Collator("zh-CN", { numeric: true });
const offline = window.EMPTY_ROOM_OFFLINE;
let meta;
let mode = "date";
let result;
let showOccupied = false;
let requestNumber = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function fillSelect(id, values) {
  $(id).replaceChildren(...values.map(([value, title]) => new Option(title, value)));
}

async function request(path, options) {
  if (offline) return fromSnapshot(path);
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("无法连接本地服务，请确认 EmptyRoomFinder 仍在运行。");
  }
  const text = await response.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    throw new Error(`服务端返回格式异常（HTTP ${response.status}）`);
  }
  if (!response.ok) throw new Error(data.error || "读取失败，请重试。");
  return data;
}

function fromSnapshot(path) {
  const [endpoint, queryString] = path.split("?");
  if (endpoint === "/api/meta") return offline.meta;
  if (endpoint !== "/api/availability") throw new Error("请在电脑端更新课表后重新导出离线版。");

  const params = new URLSearchParams(queryString);
  const date = params.get("date");
  const start = params.get("start");
  const end = params.get("end");
  const teaching = teachingDay(date, offline.meta);
  if (!teaching || !start || !end || start >= end) throw new Error("请检查查询日期和时段。");

  const day = offline.days[date] || {};
  const rooms = offline.rooms.map((room) => {
    const classes = day[room.number] || [];
    return {
      ...room,
      classes,
      available: classes.every((lesson) => lesson.end <= start || lesson.start >= end),
      next_class: classes.find((lesson) => lesson.start >= end)?.start || null,
    };
  });
  return { date, start, end, ...teaching, rooms };
}

function beijingToday() {
  const parts = new Intl.DateTimeFormat("en", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return [values.year, values.month, values.day].join("-");
}

function teachingDay(date, term = meta) {
  if (!date || date < term.start_date || date > term.end_date) return null;
  const offset = Math.round((Date.parse(date) - Date.parse(term.start_date)) / dayMs);
  return { week: Math.floor(offset / 7) + 1, weekday: offset % 7 + 1 };
}

function selectedTeachingDate() {
  const offset = (Number($("query-week").value) - 1) * 7 + Number($("query-weekday").value) - 1;
  return new Date(Date.parse(meta.start_date) + offset * dayMs).toISOString().slice(0, 10);
}

function selectedPeriodTimes() {
  const first = meta.periods.find((period) => period.number === Number($("first-period").value));
  const last = meta.periods.find((period) => period.number === Number($("last-period").value));
  return { start: first.start, end: last.end };
}

function selectedQuery() {
  if (mode === "week") return { date: selectedTeachingDate(), ...selectedPeriodTimes() };
  return {
    date: $("query-date").value,
    start: $("start-time").value,
    end: $("end-time").value,
  };
}

function renderSelection() {
  const selection = selectedQuery();
  if (mode === "week") {
    $("selection-note").textContent = [selection.date, `${selection.start}–${selection.end}`].join(" · ");
    return;
  }
  const teaching = teachingDay(selection.date);
  $("selection-note").textContent = teaching
    ? `第 ${teaching.week} 教学周 · ${weekdays[teaching.weekday - 1]} · 北京时间`
    : "请选择学期内的日期";
}

function syncWeekFields() {
  const teaching = teachingDay($("query-date").value);
  if (teaching) {
    $("query-week").value = teaching.week;
    $("query-weekday").value = teaching.weekday;
  }
  const start = $("start-time").value;
  const end = $("end-time").value;
  const overlapping = meta.periods.filter((period) => period.start < end && start < period.end);
  const first = overlapping[0] || meta.periods.find((period) => period.end > start) || meta.periods.at(-1);
  const last = overlapping.at(-1) || first;
  $("first-period").value = first.number;
  $("last-period").value = last.number;
}

function syncDateFields() {
  $("query-date").value = selectedTeachingDate();
  const { start, end } = selectedPeriodTimes();
  $("start-time").value = start;
  $("end-time").value = end;
}

function setMode(next, sync = true) {
  if (next === mode) return;
  if (sync) {
    if (next === "week") syncWeekFields();
    else syncDateFields();
  }
  mode = next;
  for (const [group, fields] of [["date", dateFields], ["week", weekFields]]) {
    const selected = group === mode;
    $(`${group}-mode`).setAttribute("aria-pressed", selected);
    $(`${group}-fields`).hidden = !selected;
    for (const id of fields) $(id).disabled = !selected;
  }
  renderSelection();
}

function computePresets(periods) {
  const list = Array.isArray(periods) ? periods : [];
  const morning = list.filter((period) => period.start < "12:00");
  const afternoon = list.filter((period) => period.start >= "12:00" && period.start < "18:00");
  const evening = list.filter((period) => period.start >= "18:00");
  return [
    morning.length ? [morning[0].start, morning.at(-1).end] : [...DEFAULT_PRESETS[0]],
    afternoon.length ? [afternoon[0].start, afternoon.at(-1).end] : [...DEFAULT_PRESETS[1]],
    evening.length ? [evening[0].start, evening.at(-1).end] : [...DEFAULT_PRESETS[2]],
  ];
}

function configureFilters(selection) {
  presets = computePresets(meta.periods);
  fillSelect("query-week", Array.from({ length: meta.weeks }, (_, index) => [index + 1, `第 ${index + 1} 周`]));
  fillSelect("query-weekday", weekdays.map((day, index) => [index + 1, day]));
  const periods = meta.periods.map(({ number }) => [number, `第 ${number} 节`]);
  fillSelect("first-period", periods);
  fillSelect("last-period", periods);
  const date = $("query-date");
  date.min = meta.start_date;
  date.max = meta.end_date;
  const requestedDate = selection?.date || beijingToday();
  date.value = teachingDay(requestedDate) ? requestedDate : meta.start_date;
  if (selection) {
    $("start-time").value = selection.start;
    $("end-time").value = selection.end;
  }

  $("week-mode").disabled = periods.length === 0;
  if (periods.length) syncWeekFields();
  else setMode("date", false);
  renderSelection();
}

function setStatus(text, type) {
  const status = $("result-status");
  status.textContent = text;
  status.className = type ? `result-status ${type}` : "result-status";
}

function formatTimestamp(value) {
  if (!value) return "暂无导入时间";
  const time = new Date(value);
  if (Number.isNaN(time.valueOf())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(time);
}

function renderMeta() {
  const canReload = !offline && meta.can_reload === true;
  $("term-name").textContent = meta.term_name;
  $("term-dates").textContent = `${meta.start_date} 至 ${meta.end_date}`;
  $("snapshot-note").hidden = !offline;
  if (offline) {
    const exportedAt = offline.exported_at || meta.imported_at;
    $("snapshot-note").textContent = exportedAt
      ? `离线版 · 导出于 ${formatTimestamp(exportedAt)}` : "离线版";
  }
  $("scope-note").textContent = `按 ${meta.source_count} 份已导入的班级课表计算，临时占用以现场为准。`;
  $("data-count").textContent = `${meta.source_count} 份班级课表 · ${meta.room_count} 间教室`;
  $("data-timestamp").textContent = `最近导入 ${formatTimestamp(meta.imported_at)}`;
  $("data-actions").hidden = !canReload;
  $("source-details").hidden = !canReload;

  const mobileUrls = canReload ? (meta.mobile_urls || []) : [];
  $("mobile-access").hidden = mobileUrls.length === 0;
  $("mobile-urls").replaceChildren(...mobileUrls.map((url) => {
    const item = element("li");
    const link = element("a", url);
    link.href = url;
    item.append(link);
    return item;
  }));

  const issueList = $("import-issues");
  issueList.replaceChildren(...meta.issues.map((issue) => element(
    "li",
    typeof issue === "string" ? issue : [issue.file, issue.error || issue.message].filter(Boolean).join(" · "),
  )));
  issueList.hidden = meta.issues.length === 0;

  $("period-list").replaceChildren(...meta.periods.map(({ number, start, end }) => {
    const item = element("div");
    item.append(element("dt", `第 ${number} 节`), element("dd", `${start}–${end}`));
    return item;
  }));
  $("source-list").replaceChildren(...meta.sources.map((source) => {
    const item = element("li", source.name);
    item.append(element("span", [source.file, formatTimestamp(source.imported_at)].filter(Boolean).join(" · ")));
    return item;
  }));
}

function roomLabel(room) {
  const name = (room.name || "").trim();
  return name && name !== room.number ? name : "";
}

function openRoom(room) {
  const label = roomLabel(room);
  $("room-heading").textContent = `${room.number}${label ? ` · ${label}` : ""}`;
  $("room-date").textContent = `${result.date} · 第 ${result.week} 周 · ${weekdays[result.weekday - 1]}`;
  const content = $("room-schedule");
  content.replaceChildren(element("h3", "当天已知排课"));
  if (room.classes.length === 0) {
    content.append(element("p", "已导入的班级课表中，当天没有排课。"));
  } else {
    const list = element("ul", null, "schedule-list");
    list.append(...room.classes.map(({ start, end }) => element("li", `${start}–${end}`)));
    content.append(list);
  }
  $("room-dialog").showModal();
}

function roomCard(room) {
  const button = element("button", null, room.available ? "room-card" : "room-card occupied");
  button.type = "button";
  button.append(element("span", room.number, "room-number"));
  const label = roomLabel(room);
  if (label) button.append(element("span", label, "room-name"));
  const bottom = element("span", null, "room-bottom");
  bottom.append(element("span", room.available ? "按课表空闲" : "有课", "badge"));
  if (room.available) {
    bottom.append(element("span", room.next_class ? `下次 ${room.next_class} 有课` : "今日无后续排课"));
  }
  button.append(bottom);
  button.addEventListener("click", () => openRoom(room));
  return button;
}

function renderRooms() {
  const { rooms } = result;
  const available = rooms.filter((room) => room.available);
  const occupied = rooms.filter((room) => !room.available);
  available.sort((a, b) => {
    const nextA = a.next_class || "24:00";
    const nextB = b.next_class || "24:00";
    return nextB.localeCompare(nextA) || roomOrder.compare(a.number, b.number);
  });
  occupied.sort((a, b) => roomOrder.compare(a.number, b.number));

  const toggle = $("toggle-occupied");
  toggle.hidden = occupied.length === 0;
  toggle.setAttribute("aria-pressed", showOccupied);
  toggle.textContent = showOccupied ? "隐藏占用教室" : `显示占用教室（${occupied.length}）`;
  $("result-cards").replaceChildren(...(showOccupied ? [...available, ...occupied] : available).map(roomCard));
  $("scope-note").hidden = false;
  if (rooms.length === 0) setStatus("还没有可查询的教室，请检查课表数据。", "error");
  else if (available.length === 0) setStatus("这个时段没有全程空闲的教室。试试缩短时段。");
  else setStatus(`${available.length} 间教室全程空闲 · 共 ${rooms.length} 间`, "success");
}

async function query() {
  const number = ++requestNumber;
  result = null;
  $("result-cards").replaceChildren();
  $("scope-note").hidden = true;
  $("toggle-occupied").hidden = true;
  const selection = selectedQuery();
  const teaching = teachingDay(selection.date);
  if (!teaching || !selection.start || !selection.end || selection.start >= selection.end) {
    $("results-date").textContent = "请调整查询时段";
    setStatus(teaching ? "离开时间必须晚于开始时间。" : "请选择学期内的日期。", "error");
    return;
  }
  $("results-date").textContent = `${selection.date} · 第 ${teaching.week} 周 · ${weekdays[teaching.weekday - 1]} · ${selection.start}–${selection.end}`;
  setStatus("正在查询教室…");
  try {
    const data = await request(`/api/availability?${new URLSearchParams(selection)}`);
    if (number !== requestNumber) return false;
    result = data;
    renderRooms();
    return true;
  } catch (error) {
    if (number === requestNumber) setStatus(error.message, "error");
    return false;
  }
}

async function reload() {
  const status = $("reload-status");
  const button = $("reload-data");
  button.disabled = true;
  status.textContent = "正在读取项目中的课表…";
  try {
    const selection = selectedQuery();
    meta = await request("/api/reload", { method: "POST" });
    renderMeta();
    configureFilters(selection);
    status.textContent = meta.issues.length ? "已读取课表，请查看下方导入信息。" : "已重新读取课表。";
    await query();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function init() {
  try {
    meta = await request("/api/meta");
    renderMeta();
    configureFilters();
    $("query-fields").disabled = false;
    $("open-data").disabled = false;
    await query();
  } catch (error) {
    $("term-name").textContent = "课表读取失败";
    $("results-date").textContent = "";
    setStatus(error.message, "error");
  }
}

$("date-mode").addEventListener("click", () => setMode("date"));
$("week-mode").addEventListener("click", () => setMode("week"));
$("query-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (await query() && window.matchMedia("(max-width: 700px)").matches) {
    const results = $("results-heading");
    results.focus({ preventScroll: true });
    results.scrollIntoView({ block: "start" });
  }
});
for (const id of [...dateFields, ...weekFields]) {
  $(id).addEventListener("input", () => {
    const first = $("first-period");
    const last = $("last-period");
    if (Number(first.value) > Number(last.value)) {
      if (id === first.id) last.value = first.value;
      if (id === last.id) first.value = last.value;
    }
    renderSelection();
  });
}
for (const button of document.querySelectorAll("[data-preset]")) {
  button.addEventListener("click", () => {
    const [start, end] = presets[button.dataset.preset];
    $("start-time").value = start;
    $("end-time").value = end;
    renderSelection();
  });
}
$("toggle-occupied").addEventListener("click", () => {
  showOccupied = !showOccupied;
  if (result) renderRooms();
});
$("open-data").addEventListener("click", () => $("data-dialog").showModal());
$("reload-data").addEventListener("click", reload);

init();
