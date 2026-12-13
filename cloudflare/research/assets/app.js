import { compareDailyTone } from "./comparison.mjs";

const element = id => document.getElementById(id);
const form = element("research");
const message = element("message");
let registry;
let latest;
let latestSettings;
let comparison;
let busy = false;
let retryDeadline = 0;

function options(select, entries) {
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
}

function showProfiles() {
  const topic = registry.topics.find(item => item.id === element("topic").value);
  const enabled = Object.entries(registry.profiles).filter(([id]) => topic.profiles.includes(id));
  options(element("profile"), enabled);
}

function tabular(result) {
  if (result.request.mode === "ArtList") {
    return {
      columns: ["Заголовок", "Издание", "Страна источника", "Язык", "Обнаружено GDELT", "URL"],
      rows: result.payload.articles.map(item => [item.title, item.domain, item.sourcecountry, item.language, item.seendate, item.url]),
      urlColumn: 5,
    };
  }
  const label = result.request.mode === "TimelineSourceCountry"
    ? "Доля покрытия, % (GDELT)" : registry.modes[result.request.mode];
  return {
    columns: ["Ряд", "Дата UTC (GDELT)", label, "База GDELT, если передана"],
    rows: result.payload.timeline.flatMap(series => series.data.map(point => [series.series, point.date, point.value, point.norm])),
  };
}

function render(result) {
  const { columns, rows, urlColumn } = tabular(result);
  const status = {
    empty: "Нет результатов в ответе GDELT.",
    capped: "Выдача достигла предела ArtList. Для более подробной выборки сократите период.",
    ok: `Строк в ответе GDELT — ${rows.length}.`,
  };
  const retrieved = new Date(result.retrievedAt).toLocaleString("ru-RU", { timeZone: "UTC" });
  element("summary").textContent = `${status[result.status]} ${result.cached ? "Из кэша. " : ""}Получено ${retrieved} UTC.${rows.length > 250 ? " В таблице первые 250 строк, в выгрузках все." : ""}`;
  element("query").textContent = result.request.query;
  const date = value => value.replace(/^(\d{4})(\d{2})(\d{2}).*$/, "$1-$2-$3");
  const scope = result.country === "CIS9" ? "СНГ без России" : registry.countries[result.country] || "Все страны";
  element("provenance").textContent = `${result.source}. Период запроса ${date(result.request.startdatetime)} — ${date(result.request.enddatetime)} UTC. Страна источника: ${scope}.`;
  renderTable(element("data"), columns, rows, urlColumn);
  element("compare-tone").hidden = result.request.mode !== "TimelineTone";
  element("comparison").hidden = true;
  element("result").hidden = false;
}

function renderTable(table, columns, rows, urlColumn) {
  table.replaceChildren();
  const headings = table.createTHead().insertRow();
  for (const label of columns) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = label;
    headings.append(th);
  }
  const body = table.createTBody();
  for (const row of rows.slice(0, 250)) {
    const tr = body.insertRow();
    row.forEach((value, index) => {
      const cell = tr.insertCell();
      if (index === urlColumn && typeof value === "string" && /^https?:\/\//i.test(value)) {
        const link = document.createElement("a");
        link.href = value;
        link.textContent = "Публикация";
        link.rel = "noreferrer";
        cell.append(link);
      } else cell.textContent = value ?? "";
    });
  }
}

function csvCell(value) {
  const text = String(value ?? "");
  const safe = typeof value === "string" && /^[\s\uFEFF]*[=+@-]/.test(text) ? `'${text}` : text;
  return `"${safe.replaceAll('"', '""')}"`;
}

function download(suffix, type, content) {
  const anchor = document.createElement("a");
  const href = URL.createObjectURL(new Blob([content], { type }));
  anchor.href = href;
  anchor.download = `gdelt-${latest.topic}-${latest.request.mode}-${latest.id}.${suffix}`;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

function downloadCsv(suffix, columns, rows) {
  download(suffix, "text/csv;charset=utf-8", `\uFEFF${[columns, ...rows].map(row => row.map(csvCell).join(",")).join("\r\n")}\r\n`);
}

element("export-json").addEventListener("click", () => download("json", "application/json", JSON.stringify(latest, null, 2)));
element("export-csv").addEventListener("click", () => {
  const { columns, rows } = tabular(latest);
  const context = ["Источник", "Начало UTC (GDELT)", "Конец UTC (GDELT)", "Страна источника (фильтр)", "Получено UTC"];
  const values = [latest.source, latest.request.startdatetime, latest.request.enddatetime, latest.country || "ALL", latest.retrievedAt];
  downloadCsv("csv", [...context, ...columns], rows.map(row => [...values, ...row]));
});

const pairedColumns = ["Дата UTC", "Публикации по запросу", "База GDELT", "Тон в ответе GDELT", "Тон при наличии совпадений", "Статус"];
element("export-paired-json").addEventListener("click", () =>
  download("paired.json", "application/json", JSON.stringify(comparison, null, 2)));
element("export-paired-csv").addEventListener("click", () =>
  downloadCsv("paired.csv", [...pairedColumns, "Источник", "ID тональности", "ID числа публикаций"],
    comparison.rows.map(row => [...Object.values(row), latest.source, latest.id, comparison.volume.id])));

function rememberRetry(response, result) {
  const header = response.headers.get("Retry-After");
  const serverNow = Date.parse(response.headers.get("Date") ?? "") || Date.now();
  const headerTime = /^\d+$/.test(header ?? "") ? serverNow + Number(header) * 1000 : Date.parse(header ?? "");
  const statedTime = Date.parse(result?.retryAt ?? "");
  const until = Math.max(headerTime || 0, statedTime || 0);
  const delay = Math.max(0, until - serverNow);
  retryDeadline = performance.now() + delay;
  return delay > 0 ? ` Следующая попытка после ${new Date(until).toLocaleString("ru-RU", { timeZone: "UTC" })} UTC.` : "";
}

async function fetchResult(data, onSuccess, waiting, done) {
  if (busy || !element("access-key").reportValidity()) return;
  const remaining = retryDeadline - performance.now();
  if (remaining > 0) {
    message.textContent = `Повторите запрос через ${Math.ceil(remaining / 1000)} с.`;
    return;
  }
  busy = true;
  element("parameters").disabled = true;
  element("compare-tone").disabled = true;
  message.textContent = waiting;
  try {
    const response = await fetch("/research/api/doc", {
      method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${element("access-key").value.trim()}` },
      body: JSON.stringify(data),
    });
    const result = await response.json().catch(() => null);
    if (!response.ok) {
      const retry = response.status === 429 ? rememberRetry(response, result) : "";
      message.textContent = (result?.error || `Сервер вернул HTTP ${response.status}.`) + retry;
      return;
    }
    if (!result) {
      message.textContent = "Исследовательский сервер вернул ответ в неожиданном формате.";
      return;
    }
    onSuccess(result);
    message.textContent = done;
  } catch {
    message.textContent = "Связь с исследовательским сервером прервалась. Повторите позже.";
  } finally {
    busy = false;
    element("parameters").disabled = false;
    element("compare-tone").disabled = false;
  }
}

element("topic").addEventListener("change", showProfiles);
form.addEventListener("submit", event => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(form).entries());
  data.language = data.language.trim().toLowerCase();
  fetchResult(data, result => {
    latestSettings = data;
    latest = result;
    render(result);
  }, "Ожидается ответ GDELT…", "Запрос выполнен.");
});

element("compare-tone").addEventListener("click", () => {
  fetchResult({ ...latestSettings, mode: "TimelineVolRaw" }, volume => {
    comparison = { tone: latest, volume, rows: null };
    element("comparison").hidden = false;
    try {
      comparison.rows = compareDailyTone(latest, volume);
      renderTable(element("comparison-data"), pairedColumns, comparison.rows.map(Object.values));
      element("comparison-note").textContent = "";
    } catch (error) {
      element("comparison-note").textContent = error.message;
      element("comparison-data").replaceChildren();
    }
    element("export-paired-csv").hidden = !comparison.rows;
  }, "Запрашивается число публикаций с параметрами сохранённой тональности…", "Ответ по числу публикаций получен.");
});

try {
  const response = await fetch("/research/api/catalog");
  if (!response.ok) throw new Error();
  registry = await response.json();
  options(element("topic"), registry.topics.map(({ id, title }) => [id, title]));
  showProfiles();
  options(element("mode"), Object.entries(registry.modes));
  options(element("country"), [["", "Все страны"], ["CIS9", "СНГ без России"], ...Object.entries(registry.countries)]);
  for (const id of ["start", "end"]) {
    const input = element(id);
    input.min = registry.dates.min;
    input.max = registry.dates.max;
    input.value = id === "start" ? registry.dates.suggested : registry.dates.max;
  }
  element("parameters").disabled = false;
  message.textContent = `Общий лимит сервера — ${registry.limits.hourly} обращений в час и ${registry.limits.daily} в сутки.`;
} catch {
  message.textContent = "Каталог тем пока недоступен. Обновите страницу позже.";
}
