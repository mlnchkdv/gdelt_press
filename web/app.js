"use strict";

const $ = (id) => document.getElementById(id);
const catalog = JSON.parse($("catalog").textContent);
const topics = new Map(catalog.topics.map((topic) => [topic.id, topic]));
const online = location.protocol !== "file:";
const hosting = $("hosting-limits") ? JSON.parse($("hosting-limits").textContent) : null;
const topicLimit = hosting?.topics ?? 8;
const modes = {
  ArtList:"Публикации DOC", TimelineVolRaw:"Количество DOC", TimelineSourceCountry:"Ряд по странам DOC",
  TimelineTone:"Тональность DOC", GKGMetadata:"Совпадения в архивах GKG", share:"Глобальная доля DOC, %",
  GKGCountryShare:"Страновая доля GKG, %", GKGTone:"Тональность GKG"
};
const statuses = {
  queued:"В очереди", running:"Выполняется", ok:"Получены данные", empty:"Совпадений нет",
  limit:"Достигнут лимит записей", partial:"Частичная выгрузка", rate_limited:"Лимит частоты API",
  network_error:"Сетевой сбой", service_error:"Источник недоступен", invalid_response:"Некорректный ответ",
  budget:"Исчерпан бюджет запросов", deferred:"Отложено из-за лимита API", not_requested:"Архивы не подключены",
  archive_unavailable:"Нет доступных пар архивов", archive_limit:"Слишком много архивов для одного запуска",
  unpaired:"Отсутствует второй поток"
};
const metricNotes = {
  TimelineVolRaw:"Число публикаций по определению DOC API. Норма глобального мониторинга доступна в таблице.",
  share:"Совпадения делятся на объём всех публикаций, мониторившихся GDELT в этом интервале. Знаменатель глобальный и при фильтре по стране.",
  TimelineSourceCountry:"Показатель API по странам источника. Локальный знаменатель нужно проверить перед интерпретацией.",
  TimelineTone:"Средняя тональность целых материалов. Единица соответствует шкале GDELT.",
  GKGMetadata:"Самостоятельный поиск в метаданных выбранных архивов GKG. Точка соответствует одному 15-минутному архиву.",
  GKGCountryShare:"Доля уникальных URL по теме среди URL этой страны в парных архивах недели. Страна — оценка по справочнику доменов GDELT 2018.",
  GKGTone:"Среднее V2Tone по уникальным материалам недели с проверенным значением. Знаменатель в таблице показывает число этих материалов."
};
const config = new URLSearchParams(location.search);
const selected = new Set((config.get("topics") || "i-01").split(",").filter((id) => topics.has(id)).slice(0, topicLimit));
if (!selected.size) selected.add("i-01");
const openSections = new Set([topics.get(selected.values().next().value).section]);
let currentRun = null;
let annotations = [];
let pollTimer;
let landPromise;
let drill;
let visibleArticles = 40;
let activeArticle;

function node(tag, value, props) {
  const out = document.createElement(tag);
  if (value !== undefined) out.textContent = value;
  for (const [key, val] of Object.entries(props || {})) out.setAttribute(key, val);
  return out;
}

function button(text, fn, className = "quiet") {
  const out = node("button", text, {type:"button", class:className});
  out.addEventListener("click", fn);
  return out;
}

function link(text, href, props = {}) {
  return node("a", text, {href, ...props});
}

function external(text, href) {
  try {
    const url = new URL(href);
    if (url.protocol === "http:" || url.protocol === "https:") {
      return link(text, url.href, {target:"_blank", rel:"noopener noreferrer"});
    }
  } catch {}
  return node("span", text);
}

function table(columns, rows) {
  const out = node("table");
  const header = out.createTHead().insertRow();
  for (const label of columns) header.append(node("th", label, {scope:"col"}));
  const tbody = out.createTBody();
  for (const values of rows) {
    const row = tbody.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value === undefined || value === null || value === "" ? "—" : value;
      if (typeof value === "number") cell.className = "numeric";
    }
  }
  const wrap = node("div", undefined, {class:"table-wrap"});
  wrap.append(out);
  return wrap;
}

function dateLabel(value) {
  return value ? value.slice(0, 16).replace("T", " ") : "—";
}

function topicLabel(id) {
  return topics.get(id)?.title || currentRun?.topics.find((t) => t.id === id)?.title || id || "Архив";
}

function settings() {
  const form = new FormData($("collection-form"));
  if (form.get("source") === "archive") {
    return {source:"archive", start:form.get("start"), end:form.get("end"), topic_ids:[...selected]};
  }
  return {
    ...Object.fromEntries(form), topic_ids:[...selected], countries:form.getAll("countries"), modes:form.getAll("modes")
  };
}

function setConfiguration() {
  const form = $("collection-form");
  $("profile").replaceChildren(...Object.entries(catalog.profiles).map(([v, n]) => node("option", n, {value:v})));
  $("countries").replaceChildren(...Object.entries(catalog.countries).map(([code, name]) => {
    const label = node("label");
    const input = node("input", undefined, {type:"checkbox", name:"countries", value:code});
    label.append(input, document.createTextNode(name));
    return label;
  }));
  const yesterday = new Date(Date.now() - 86400000);
  form.elements.start.value = new Date(yesterday.valueOf() - 6 * 86400000).toISOString().slice(0, 10);
  form.elements.end.value = yesterday.toISOString().slice(0, 10);
  if (hosting) {
    form.elements.request_budget.max = hosting.artlist_budget;
    form.elements.request_budget.value = hosting.artlist_budget;
  }
  for (const name of ["source","start","end","profile","language","sort","maxrecords","request_budget","min_minutes","query"]) {
    if (config.has(name)) form.elements[name].value = config.get(name);
  }
  for (const name of ["countries", "modes"]) {
    const values = config.get(name)?.split(",");
    if (values) for (const item of form.elements[name]) item.checked = values.includes(item.value);
  }
  form.addEventListener("input", renderSelection);
}

function writeURL(runId = currentRun?.id) {
  const params = new URLSearchParams();
  const data = settings();
  for (const [key, value] of Object.entries(data)) params.set(key === "topic_ids" ? "topics" : key, value);
  if (runId) params.set("run", runId);
  const url = new URL(location.href);
  url.search = params.toString();
  return url.href;
}

async function copyURL() {
  const url = writeURL();
  try {
    await navigator.clipboard.writeText(url);
    $("form-message").textContent = "Ссылка скопирована.";
  } catch {
    const field = node("input", undefined, {value:url, readonly:"", "aria-label":"Ссылка на настройки"});
    $("form-message").replaceChildren(field);
    field.select();
  }
}

function renderTopics() {
  const term = $("topic-search").value.trim().toLocaleLowerCase("ru");
  $("topics").replaceChildren();
  catalog.sections.forEach((name, index) => {
    const number = index + 1;
    const group = catalog.topics.filter((t) => t.section === number && (!term ||
      [t.title, ...t.aliases, ...t.countries.map((c) => catalog.countries[c])].join(" ").toLocaleLowerCase("ru").includes(term)));
    if (!group.length) return;
    const detail = node("details", undefined, {class:"topic-group"});
    detail.open = Boolean(term) || openSections.has(number);
    detail.addEventListener("toggle", () => {
      if ($("topic-search").value.trim()) return;
      if (detail.open) openSections.add(number);
      else openSections.delete(number);
    });
    const list = node("ul", undefined, {class:"topic-list"});
    for (const item of group) {
      const row = node("li");
      const pick = button(item.title, () => {
        selected.clear();
        selected.add(item.id);
        renderSelection();
        updateSelectionMarkers();
      }, "");
      pick.dataset.id = item.id;
      pick.setAttribute("aria-current", selected.has(item.id));
      row.append(pick);
      list.append(row);
    }
    detail.append(node("summary", name + " (" + group.length + ")"), list);
    $("topics").append(detail);
  });
  if (!$("topics").children.length) $("topics").append(node("p", "Темы не найдены.", {class:"hint"}));
}

function updateSelectionMarkers() {
  for (const item of $("topics").querySelectorAll("button[data-id]")) item.setAttribute("aria-current", selected.has(item.dataset.id));
}

function effectiveQuery(base, data) {
  if (!base) return "";
  const clauses = data.countries.map((country) => "sourcecountry:" + country);
  return [base, clauses.length > 1 ? "(" + clauses.join(" OR ") + ")" : clauses[0],
    data.language ? "sourcelang:" + data.language : ""].filter(Boolean).join(" ");
}

function renderSelection() {
  const data = settings();
  const archive = data.source === "archive";
  for (const field of $("collection-form").querySelectorAll("[data-doc-only]")) field.hidden = archive;
  $("collect").textContent = archive ? "Искать по архивам GKG" : "Запустить сбор DOC";
  const out = $("selection");
  out.replaceChildren();
  for (const id of selected) {
    const topic = topics.get(id);
    const card = node("article", undefined, {class:"topic-card"});
    const top = node("div", undefined, {class:"topic-card-top"});
    top.append(node("h3", topic.title));
    if (selected.size > 1) top.append(button("Убрать", () => {
      selected.delete(id);
      updateSelectionMarkers();
      renderSelection();
    }));
    card.append(top);
    if (topic.historical_period) card.append(node("p", "Исторический период — " + topic.historical_period, {class:"hint"}));
    if (topic.entity !== topic.id) card.append(node("p", "Связанная карточка — " + topicLabel(topic.entity), {class:"hint"}));
    const countryLine = topic.countries.length
      ? "Страновые предустановки — " + topic.countries.map((c) => catalog.countries[c]).join(", ")
      : "Для этой темы страновой срез задаётся вручную.";
    card.append(node("p", countryLine, {class:"hint"}));
    const effective = archive ? "Расширенный словарь GKG из исследовательского выпуска."
      : effectiveQuery(data.query || topic.queries[data.profile], data);
    card.append(node("code", effective || "Этот вариант поиска отсутствует у выбранной темы."));
    const actions = node("div", undefined, {class:"actions"});
    if (!archive && topic.countries.length) actions.append(button("Применить страны темы", () => {
      for (const field of $("collection-form").elements.countries) field.checked = topic.countries.includes(field.value);
      renderSelection();
    }));
    if (!archive && effective) actions.append(external("Открыть в GDELT Summary", "https://gdelt.github.io/#" +
      new URLSearchParams({api:"doc", query:effective, contentmode:"ArtList", maxrecords:"75", timespan:"3m"})
        .toString().replaceAll("+", "%20")));
    card.append(actions);
    out.append(card);
  }
  const addition = node("select", undefined, {"aria-label":"Добавить тему к сравнению"});
  addition.append(node("option", "Добавить тему к сравнению", {value:""}));
  catalog.sections.forEach((name, index) => {
    const group = node("optgroup", undefined, {label:name});
    for (const topic of catalog.topics.filter((t) => t.section === index + 1 && !selected.has(t.id))) {
      group.append(node("option", topic.title, {value:topic.id}));
    }
    addition.append(group);
  });
  addition.disabled = selected.size >= topicLimit;
  addition.addEventListener("change", () => {
    if (!addition.value) return;
    selected.add(addition.value);
    updateSelectionMarkers();
    renderSelection();
    $("selection").querySelector("select").focus();
  });
  out.append(addition);
  $("request-info").textContent = archive
    ? (hosting && !hosting.archive_enabled ? "Для этого сервера администратор может подключить архивы GKG."
      : "Лимит ZIP за запуск — " + (hosting?.archive_limit ?? 32) + ". Поиск по заголовкам и извлечённым именам.")
    : data.modes.length ? "Режимов на тему — " + data.modes.length + ". DOC-запросы идут последовательно."
    : "Выберите хотя бы один режим.";
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
  };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => null);
  if (response.status === 401 && hosting) {
    $("connection").hidden = false;
    $("connection").replaceChildren("Сессия истекла. ", link("Войти", writeURL()));
  }
  if (!response.ok || data === null) {
    const retry = Number(response.headers.get("Retry-After"));
    const wait = retry > 0 ? " Повторная отправка через " + Math.ceil(retry / 60) + " мин. или позже." : "";
    throw Error((data?.error || "Запрос не выполнен.") + wait);
  }
  return data;
}

async function listRuns(selectId) {
  const preferred = selectId || currentRun?.id || config.get("run");
  const runs = await api("/api/runs" + (hosting && preferred ? "?run=" + encodeURIComponent(preferred) : ""));
  const selector = $("run-picker");
  selector.replaceChildren(node("option", "Выберите запуск", {value:""}));
  for (const run of runs) {
    const s = run.settings;
    const title = run.label || run.topics.map((topic) => topic.title).join(", ");
    const option = node("option", title + " / " + s.start + " — " + s.end + " / " +
      (statuses[run.status] || run.status), {value:run.id});
    selector.append(option);
  }
  if (!runs.length) $("run-overview").replaceChildren(node("p", "Пока нет сохранённых данных.", {class:"hint"}));
  const target = runs.some((run) => run.id === preferred) ? preferred : runs[0]?.id;
  if (target) {
    selector.value = target;
    await showRun(target);
  }
}

async function showRun(id) {
  clearTimeout(pollTimer);
  if (!id) {
    $("result").hidden = true;
    $("run-overview").replaceChildren();
    currentRun = null;
    return;
  }
  const overview = $("run-overview");
  if (currentRun?.id !== id) {
    $("result").hidden = true;
    overview.replaceChildren(node("p", "Загружаю сохранённый запуск…", {class:"hint"}));
    overview.setAttribute("aria-busy", "true");
  }
  let run, notes;
  try {
    [run, notes] = await Promise.all([api("/api/runs/" + id), api("/api/runs/" + id + "/annotations")]);
  } catch (error) {
    if ($("run-picker").value === id) {
      overview.removeAttribute("aria-busy");
      overview.replaceChildren(node("p", error.message, {class:"hint"}));
    }
    return;
  }
  if ($("run-picker").value !== id) return;
  if (currentRun?.id !== id) {
    drill = null;
    visibleArticles = 40;
  }
  currentRun = run;
  annotations = notes;
  overview.removeAttribute("aria-busy");
  const params = new URL(location.href);
  params.searchParams.set("run", id);
  history.replaceState(null, "", params);
  renderRun();
  if (["queued","running"].includes(run.status)) {
    pollTimer = setTimeout(() => reportErrors(() => showRun(id)), hosting ? 5000 : 3500);
  }
}

function renderRun() {
  const run = currentRun;
  const overview = $("run-overview");
  overview.replaceChildren(node("p", [statuses[run.status], run.source, run.settings.start + " — " + run.settings.end]
    .filter(Boolean).join(" / "), {class:"hint"}));
  const next = run.wait_until_utc || run.observations.find((observation) => observation.retry_after_utc)?.retry_after_utc;
  if (next && new Date(next) > new Date()) overview.append(node("p",
    "Следующее обращение к DOC возможно с " + dateLabel(next) + " UTC.", {class:"hint"}));
  if (run.archives?.length) overview.append(node("p",
    "Покрытие — " + run.archives.length + " отдельных 15-минутных архивов. Точные интервалы перечислены в журнале.",
    {class:"hint"}));
  if (run.archive_coverage?.length) {
    const observed = run.archive_coverage.filter(day => day.paired_slots).length;
    const pairs = run.archive_coverage.reduce((sum, day) => sum + day.paired_slots, 0);
    overview.append(node("p", `Парных окон — ${pairs}. Дней с парными окнами — ${observed} из ${run.archive_coverage.length}.`, {class:"hint"}));
  }
  if (Object.values(run.results).some(result => Object.values(result).some(mode => mode.status === "limit"))) {
    overview.append(node("p", "Выдача отсечена лимитом записей. Сохранённые статьи могут составлять часть совпадений.", {class:"hint"}));
  }
  const rows = [];
  for (const topic of run.topics) for (const [mode, data] of Object.entries(run.results[topic.id] || {})) {
    rows.push([topic.title, modes[mode] || mode, statuses[data.status] || data.status,
      ["ok", "empty", "limit", "partial"].includes(data.status) ? data.records : null]);
  }
  if (rows.length) overview.append(table(["Тема","Режим","Статус","Записи"], rows));
  if (run.job_error) overview.append(node("p", run.job_error, {class:"hint"}));
  const actions = node("div", undefined, {class:"actions"});
  for (const [name, endpoint] of [["Скачать данные и паспорт (ZIP)", "export"], ["Выборка для разметки (CSV)", "sample"]]) {
    actions.append(link(name, "/api/runs/" + run.id + "/" + endpoint, {class:"button-link"}));
  }
  const isDoc = !run.settings.modes.includes("GKGMetadata");
  if (isDoc && !["queued","running"].includes(run.status)) actions.append(button("Повторить запуск", () =>
    reportErrors(async () => listRuns((await api("/api/runs/" + run.id + "/retry", {})).id))));
  overview.append(actions);
  $("result").hidden = false;
  $("attach-geo").hidden = Boolean(hosting) || !isDoc || ["queued","running"].includes(run.status);
  const unique = [...new Set(run.timeline.map((r) => r.mode))];
  if (run.timeline.some((r) => Number.isFinite(r.global_share_pct))) unique.push("share");
  const metric = $("metric").value;
  $("metric").replaceChildren(...unique.map((mode) => node("option", modes[mode] || mode, {value:mode})));
  if (unique.includes(metric)) $("metric").value = metric;
  const priorTopic=$("chart-topic").value;
  const chartTopics=run.topics.length<=8?[node("option","Выбранные темы",{value:""})]:[];
  chartTopics.push(...run.topics.map((topic)=>node("option",topic.title,{value:topic.id})));
  $("chart-topic").replaceChildren(...chartTopics);
  if ([...$("chart-topic").options].some((option)=>option.value===priorTopic)) $("chart-topic").value=priorTopic;
  $("chart-topic-label").hidden=run.topics.length<=1;
  renderChart();
  renderMap();
  refreshArticleFilters();
  renderArticles();
  renderCoverage();
}

function renderCoverage() {
  const run = currentRun;
  const box = $("coverage");
  box.replaceChildren(node("p", "Запуск " + run.id + ". Время в UTC.", {class:"hint"}));
  for (const topic of run.topics) {
    const line = node("p", topic.title + " ");
    line.append(node("code", topic.query));
    box.append(line);
  }
  const rows = run.observations.map((o) => [
    topicLabel(o.topic_id), modes[o.mode] || o.mode, dateLabel(o.start_utc), dateLabel(o.end_exclusive_utc),
    statuses[o.status] || o.status, o.row_count, o.http_status, o.url ? external("Источник", o.url) : o.error
  ]);
  if (rows.length) box.append(table(["Тема","Режим","С (UTC)","До (UTC, исключ.)","Статус","Записи","HTTP","Данные"], rows));
}

const svgNS = "http://www.w3.org/2000/svg";
const colors = ["#15664f","#a25410","#3856a0","#891e67","#924129","#246774","#55521a","#32404b"];

function svg(tag, attrs, value) {
  const out = document.createElementNS(svgNS, tag);
  for (const [key, val] of Object.entries(attrs)) out.setAttribute(key, val);
  if (value !== undefined) out.textContent = value;
  return out;
}

function activate(element, label, action) {
  element.setAttribute("tabindex", "0");
  element.setAttribute("role", "button");
  element.setAttribute("aria-label", label);
  element.append(svg("title", {}, label));
  element.addEventListener("click", action);
  element.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      action();
    }
  });
}

function renderChart() {
  const metric = $("metric").value;
  const chart = $("chart");
  chart.replaceChildren();
  $("values").replaceChildren();
  $("chart-info").textContent = "";
  const extended = currentRun.settings.modes.includes("GKGCountryShare");
  const paired = currentRun.settings.method === "paired-gkg-study-1";
  const archive = metric === "GKGMetadata" && !extended;
  $("smooth").disabled = archive || paired;
  $("metric-note").textContent = metric === "GKGMetadata" && extended
    ? "Совпадения по заголовкам и извлечённым именам за дату UTC. Точка — день выборки."
    : metricNotes[metric] || "В этом запуске временной ряд отсутствует.";
  const underlying = metric === "share" ? "TimelineVolRaw" : metric;
  const onlyTopic=$("chart-topic").value;
  let points = currentRun.timeline.filter((point) => point.mode === underlying && (!onlyTopic || point.topic_id===onlyTopic));
  const byCountry = paired && metric !== "GKGMetadata";
  $("chart-country-label").hidden = !byCountry;
  if (byCountry) {
    const field = $("chart-country");
    const previous = field.value || "ALL";
    const coveragePoints = currentRun.timeline.filter(p =>
      p.mode === "GKGCountryShare" && (!onlyTopic || p.topic_id === onlyTopic));
    const selected = new Map(coveragePoints
      .filter(p => p.denominator > 0 || ["ALL", "CIS", "CIS9"].includes(p.country_fips))
      .map(p => [p.country_fips, p.series]));
    const order = ["ALL", "CIS9", "CIS"];
    const codes = [...order.filter(code => selected.has(code)),
      ...[...selected.keys()].filter(code => !order.includes(code)).sort((a,b) => selected.get(a).localeCompare(selected.get(b), "ru"))];
    field.replaceChildren(...codes.map(code => node("option", selected.get(code), {value:code})));
    field.value = selected.has(previous) ? previous : "ALL";
    points = points.filter(p => p.country_fips === field.value);
  }
  $("svg-export").disabled = !points.length;
  $("png-export").disabled = !points.length;
  if (!points.length) return;
  const size = paired ? 1 : Number($("smooth").value);
  const grouped = new Map();
  for (const point of points) {
    const key = point.topic_id + "\t" + point.series;
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(point);
  }
  const valueKey = metric === "share" ? "global_share_pct" : "value";
  const plotted = [];
  for (const [key, dataset] of grouped) {
    dataset.sort((a,b) => a.time_utc.localeCompare(b.time_utc));
    const differences = dataset.slice(1).map((point, i) => Date.parse(point.time_utc) - Date.parse(dataset[i].time_utc));
    const step = differences.filter((diff) => diff > 0).sort((a,b) => a-b)[0] || 86400000;
    const values = dataset.map((point, i) => {
      let value = point[valueKey];
      if (!archive && size > 1 && Number.isFinite(value)) {
        const start = Math.max(0, i - size + 1);
        const window = dataset.slice(start, i + 1).filter((row) =>
          Number.isFinite(row[valueKey]) && Date.parse(point.time_utc) - Date.parse(row.time_utc) < size * step);
        value = window.reduce((sum, row) => sum + row[valueKey], 0) / window.length;
      }
      return {...point, v:value, ts:Date.parse(point.time_utc), step};
    });
    plotted.push([key, values]);
  }
  const valid = plotted.flatMap(([, data]) => data.filter((p) => Number.isFinite(p.v) && Number.isFinite(p.ts)));
  const status = p => !p.paired_slots ? "Нет наблюдений"
    : p.matched_urls === 0 ? "Совпадений нет"
    : metric === "GKGTone" && p.denominator === 0 ? "Нет V2Tone"
    : metric === "GKGTone" && p.denominator < 5 ? "Мало оценённых URL" : "Есть данные";
  if (paired) {
    $("values").append(table(["Тема","Серия","Метка UTC","Значение","Знаменатель","Парные окна","Статус"],
      points.map(p => [topicLabel(p.topic_id),p.series,dateLabel(p.time_utc),p.value,p.denominator,p.paired_slots,status(p)])));
  }
  if (!valid.length) {
    $("svg-export").disabled = true;
    $("png-export").disabled = true;
    $("chart-info").textContent = "Для выбранной темы и показателя в этом запуске нет числовых значений.";
    return;
  }
  let lowX = Infinity, highX = -Infinity, lowY = 0, highY = 0;
  for (const p of valid) {
    lowX = Math.min(lowX, p.ts);
    highX = Math.max(highX, p.ts);
    lowY = Math.min(lowY, p.v);
    highY = Math.max(highY, p.v);
  }
  const legendRows = Math.ceil(plotted.length / 2);
  const width = 900, height = 336 + legendRows * 23;
  const board = svg("svg", {width, height, viewBox:`0 0 ${width} ${height}`, "aria-label":modes[metric]});
  const x = (n) => 70 + (highX === lowX ? 390 : 800 * (n - lowX) / (highX - lowX));
  const y = (n) => 278 - (n - lowY) * 231 / (highY - lowY || 1);
  board.append(svg("rect", {width, height, fill:"#f7faf7"}), svg("text", {x:18,y:25,fill:"#162d28","font-size":15}, modes[metric]));
  for (let i=0; i<=4; i++) {
    const val = lowY + ((highY - lowY) || 1) * i / 4;
    const yy = y(val);
    board.append(svg("line",{x1:70,x2:870,y1:yy,y2:yy,stroke:"#cbd8d1"}),
      svg("text",{x:63,y:yy+4,fill:"#32404b","font-size":13,"text-anchor":"end"}, Number(val.toPrecision(3))));
    if (highX > lowX || i === 0) {
      const timestamp = lowX + (highX-lowX)*i/4;
      board.append(svg("text",{x:x(timestamp),y:302,fill:"#32404b","font-size":13,"text-anchor":"middle"},
        new Date(timestamp).toISOString().slice(0,10)));
    }
  }
  plotted.forEach(([key, data], index) => {
    const [topic, series] = key.split("\t");
    const color = colors[index % colors.length];
    const label = topicLabel(topic) + (plotted.length > 1 && series && series !== "main" ? " · " + series : "");
    const line = [];
    let previous = null;
    data.forEach((point, i) => {
      if (!Number.isFinite(point.v)) {
        previous = null;
        return;
      }
      const px=x(point.ts), py=y(point.v);
      if (!archive) line.push((previous && point.ts-previous.ts <= 1.1*point.step ? "L" : "M") + px+" "+py);
      previous=point;
      if (archive || data.length === 1 || i % Math.max(1,Math.ceil(data.length/110)) === 0) {
        const dot = svg("circle",{cx:px,cy:py,r:archive?5:3,fill:color,stroke:"#fff","stroke-width":1});
        activate(dot, label + ", " + dateLabel(point.time_utc) + ", " + point.v.toFixed(3), () => {
          drill = {topic, country:point.country_fips === "ALL" ? "" : point.country_fips,
            start:point.ts, end:point.ts+(archive?900000:byCountry?7*86400000:point.step)};
          updateDrill("Интервал " + dateLabel(point.time_utc) + " UTC. Показаны сохранённые статьи этого интервала.");
        });
        board.append(dot);
      }
    });
    if (line.length>1) board.insertBefore(svg("path",{d:line.join(" "),stroke:color,fill:"none","stroke-width":2.5}), board.children[12] || null);
    const lx = index%2 ? 470 : 72, ly=328+Math.floor(index/2)*23;
    board.append(svg("circle",{cx:lx,cy:ly-4,r:4,fill:color}),
      svg("text",{x:lx+10,y:ly,fill:"#162d28","font-size":13},label.length>55 ? label.slice(0,53)+"…" : label));
  });
  chart.append(board);
  if (!paired) $("values").append(table(["Тема","Серия","Метка UTC","Значение",extended?"Знаменатель GKG":"Глобальная норма","Глобальная доля, %"],
    points.slice(0, 400).map((p) => [topicLabel(p.topic_id),p.series,dateLabel(p.time_utc),p.value,p.denominator,
      Number.isFinite(p.global_share_pct) ? p.global_share_pct.toPrecision(5) : null])));
  if (points.length > 400) $("values").append(node("p","Показаны первые 400 точек. Полный ряд находится в пакете данных.",{class:"hint"}));
}

function updateDrill(message) {
  $("chart-info").textContent = message;
  $("clear-drill").hidden = !drill;
  visibleArticles = 40;
  renderArticles();
  if (drill) $("corpus-title").scrollIntoView({block:"start"});
}

async function renderMap() {
  const map = $("map");
  const run = currentRun;
  const geo = run.geography;
  map.replaceChildren();
  $("places").replaceChildren();
  $("map-note").textContent = geo?.features.length
    ? `Связано ${geo.joined_urls} из ${geo.corpus_urls} URL. География есть у ${geo.geocoded_urls} URL. Архивов — ${geo.archives.length}. Размер точки показывает число уникальных URL.`
    : geo?.status === "empty" ? "В подключённых архивах географических совпадений для корпуса нет."
      : (geo?.error || "Подключите архивы GKG выбранного периода. Прежний GEO API недоступен.");
  if (!geo?.features.length) return;
  landPromise ||= fetch("web/land.geojson").then((response) => response.json()).catch(() => null);
  const land = await landPromise;
  if (currentRun?.id !== run.id) return;
  const board = svg("svg",{width:900,height:460,viewBox:"0 0 900 460","aria-label":"Карта географических упоминаний"});
  board.append(svg("rect",{width:900,height:460,fill:"#eaf2ef"}));
  const xy = ([lon,lat]) => [450+lon*2.45,230-lat*2.45];
  for (const feature of land?.features || []) {
    const {type,coordinates}=feature.geometry;
    const polygons=type==="Polygon"?[coordinates]:coordinates;
    for (const polygon of polygons) {
      const path=polygon.map((ring) => "M"+ring.map((coord)=>xy(coord).map((n)=>n.toFixed(1)).join(",")).join("L")+"Z").join("");
      board.append(svg("path",{d:path,fill:"#c9d9c5",stroke:"#b5cab0","stroke-width":.6}));
    }
  }
  const markers=geo.features.slice(0,350);
  const filter = (p) => {
    drill={urls:new Set(p.article_urls)};
    updateDrill("Публикации, связанные с точкой " + p.name + ".");
  };
  for (const feature of markers) {
    const p=feature.properties;
    const [cx,cy]=xy(feature.geometry.coordinates);
    const dot=svg("circle",{cx,cy,r:Math.min(16,3+Math.sqrt(p.articles)*2),fill:"#8c341e","fill-opacity":.66,stroke:"#fcf6ef"});
    activate(dot,p.name+" — "+p.articles+" публикаций",()=>filter(p));
    board.append(dot);
  }
  map.append(board);
  $("places").append(table(["Место","Код GKG","Разрешение","Публикации","Упоминания"], geo.features.slice(0,30).map(({properties:p})=>[
    button(p.name,()=>filter(p)),p.country,p.resolution,p.articles,p.mentions
  ])));
  if (geo.features.length>30) $("places").append(node("p","Полный набор точек доступен в GeoJSON внутри пакета данных.",{class:"hint"}));
}

function refreshArticleFilters() {
  for (const [id,field] of [["article-country","sourcecountry"],["article-language","language"]]) {
    const select=$(id), previous=select.value;
    const values=[...new Set(currentRun.articles.map((a)=>a[field] || "?"))].sort();
    select.replaceChildren(node("option","Все",{value:""}),...values.map((v)=>node("option",v==="?"?"Не определено":v,{value:v})));
    if (values.includes(previous)) select.value=previous;
  }
}

function renderArticles() {
  const query=$("article-search").value.trim().toLocaleLowerCase("ru");
  const country=$("article-country").value, lang=$("article-language").value;
  const selection=currentRun.articles.filter((a)=>{
    if (country && country!==(a.sourcecountry || "?")) return false;
    if (lang && lang!==(a.language || "?")) return false;
    if (drill?.topic && (drill.topic!==a.topic_id || !a.seen_utc || Date.parse(a.seen_utc)<drill.start || Date.parse(a.seen_utc)>=drill.end)) return false;
    if (drill?.country) {
      const members = currentRun.country_groups?.[drill.country] || [drill.country];
      if (!members.includes(a.sourcecountry || "??")) return false;
    }
    if (drill?.urls && !drill.urls.has(a.normalized_url)) return false;
    return !query || [a.title,a.domain,a.url,topicLabel(a.topic_id)].join(" ").toLocaleLowerCase("ru").includes(query);
  });
  $("article-count").textContent="Записей в этом срезе — "+selection.length+". Дата относится к индексу GDELT.";
  $("articles").replaceChildren();
  if (selection.length) $("articles").append(table(["Публикация","Тема","Издание","Страна","Язык","В индексе (UTC)","Разметка"],
    selection.slice(0,visibleArticles).map((a)=>{
      const count=annotations.filter((row)=>row.id===a.id && row.topic_id===a.topic_id).length;
      return [external(a.title||a.url,a.url),topicLabel(a.topic_id),a.domain,a.sourcecountry,a.language,dateLabel(a.seen_utc),
        button(count?"Оценок — "+count:"Разметить",()=>openCoding(a))];
    })));
  $("more").hidden=selection.length<=visibleArticles;
  $("clear-drill").hidden=!drill;
}

function openCoding(article) {
  activeArticle=article;
  const form=$("coding-form");
  const prior=annotations.find((a)=>a.id===article.id && a.topic_id===article.topic_id && a.coder===form.elements.coder.value);
  for (const key of ["verdict","frame","note"]) form.elements[key].value=prior?.[key] || (key==="verdict"?"memory":"");
  $("coding-title").textContent=article.title||article.url;
  $("coding-message").textContent="";
  $("coding-dialog").showModal();
}

function download(blob, name) {
  const url=URL.createObjectURL(blob);
  const a=link("",url,{download:name});
  a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1500);
}

function exportChart(asPng) {
  const element=$("chart").querySelector("svg");
  if (!element) return;
  const data=new XMLSerializer().serializeToString(element);
  const blob=new Blob([data],{type:"image/svg+xml;charset=utf-8"});
  const filename=`gdelt-${currentRun.id}-${$("metric").value}-${$("smooth").value}`;
  if (!asPng) return download(blob,filename+".svg");
  const image=new Image(), url=URL.createObjectURL(blob);
  image.onerror=()=>{URL.revokeObjectURL(url);$("chart-info").textContent="Экспорт PNG не выполнен.";};
  image.onload=()=>{
    const canvas=node("canvas");
    canvas.width=image.naturalWidth*2;
    canvas.height=image.naturalHeight*2;
    canvas.getContext("2d").drawImage(image,0,0,canvas.width,canvas.height);
    URL.revokeObjectURL(url);
    canvas.toBlob((result)=>{if(result) download(result,filename+".png");});
  };
  image.src=url;
}

async function reportErrors(task, element = $("form-message")) {
  try { await task(); } catch (error) { element.textContent=error.message; }
}

setConfiguration();
renderTopics();
renderSelection();
$("topic-search").addEventListener("input",renderTopics);
$("open-all").addEventListener("click",()=>{$("topics").querySelectorAll("details").forEach((d)=>{d.open=true;});});
$("close-all").addEventListener("click",()=>{$("topics").querySelectorAll("details").forEach((d)=>{d.open=false;});});
$("copy-config").addEventListener("click",copyURL);
$("collection-form").addEventListener("submit",(event)=>{
  event.preventDefault();
  const data = settings();
  const span = (Date.parse(data.end) - Date.parse(data.start)) / 86400000 + 1;
  if (hosting && span > hosting.days) {
    $("form-message").textContent = "Выберите до " + hosting.days + " дней включительно.";
    return;
  }
  $("form-message").textContent="Добавляю задачу в очередь…";
  reportErrors(async()=>{
    $("collect").disabled = true;
    try {
      const run=await api("/api/runs",data);
      $("form-message").textContent=run.reused ? "Открыт запуск с такими же параметрами." : "Запуск добавлен в очередь.";
      history.replaceState(null,"",writeURL(run.id));
      await listRuns(run.id);
    } finally {
      $("collect").disabled = false;
    }
  });
});
$("reload").addEventListener("click",()=>reportErrors(()=>listRuns()));
$("run-picker").addEventListener("change",()=>reportErrors(()=>showRun($("run-picker").value)));
for(const id of ["metric","smooth","chart-topic","chart-country"]) $(id).addEventListener("change",renderChart);
for(const id of ["article-search","article-country","article-language"]) $(id).addEventListener("input",()=>{visibleArticles=40;renderArticles();});
$("more").addEventListener("click",()=>{visibleArticles+=40;renderArticles();});
$("clear-drill").addEventListener("click",()=>{drill=null;updateDrill("");});
$("svg-export").addEventListener("click",()=>exportChart(false));
$("png-export").addEventListener("click",()=>exportChart(true));
$("coding-close").addEventListener("click",()=>$("coding-dialog").close());
$("coding-form").addEventListener("submit",(event)=>{
  event.preventDefault();
  reportErrors(async()=>{
    const url="/api/runs/"+currentRun.id+"/annotations";
    await api(url,{...Object.fromEntries(new FormData(event.target)),article_id:activeArticle.id,topic_id:activeArticle.topic_id});
    annotations=await api(url);
    $("coding-dialog").close();
    renderArticles();
  },$("coding-message"));
});
$("check-known").addEventListener("click",()=>reportErrors(async()=>{
  const urls=$("known-urls").value.split(/\r?\n/).map((v)=>v.trim()).filter(Boolean);
  const result=await api("/api/runs/"+currentRun.id+"/sample",{known_urls:urls});
  const found=result.known_urls.filter((r)=>r.found).length;
  $("known-answer").textContent="В сохранённой выдаче найдено "+found+" из "+urls.length+". Страт в выборке — "+result.strata+".";
},$("known-answer")));
$("attach-geo").addEventListener("click",()=>reportErrors(async()=>{
  await api("/api/runs/"+currentRun.id+"/geography",{});
  $("map-note").textContent="Привязка поставлена в очередь. После обработки выберите «Обновить».";
},$("map-note")));
if (online) reportErrors(()=>listRuns());
else {
  $("connection").hidden=false;
  $("connection").textContent="Каталог открыт как файл. Для сохранённых запусков, сбора данных и карты запустите python server.py и откройте http://127.0.0.1:8765.";
  $("collect").disabled=true;
  $("reload").disabled=true;
  $("run-picker").disabled=true;
}
