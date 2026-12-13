const element = id => document.getElementById(id);
const form = element("research");
const message = element("message");
let registry;
let latest;
let nextAttempt = 0;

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
  return {
    columns: ["Ряд", "Дата UTC (GDELT)", "Значение", "База GDELT, если передана"],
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
  const table = element("data");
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
  element("result").hidden = false;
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

element("export-json").addEventListener("click", () => download("json", "application/json", JSON.stringify(latest, null, 2)));
element("export-csv").addEventListener("click", () => {
  const { columns, rows } = tabular(latest);
  download("csv", "text/csv;charset=utf-8", `\uFEFF${[columns, ...rows].map(row => row.map(csvCell).join(",")).join("\r\n")}\r\n`);
});

element("topic").addEventListener("change", showProfiles);
form.addEventListener("submit", async event => {
  event.preventDefault();
  if (nextAttempt > Date.now()) {
    message.textContent = `Повторите запрос через ${Math.ceil((nextAttempt - Date.now()) / 1000)} с.`;
    return;
  }
  const data = Object.fromEntries(new FormData(form).entries());
  data.language = data.language.trim().toLowerCase();
  element("parameters").disabled = true;
  element("result").hidden = true;
  message.textContent = "Ожидается ответ GDELT…";
  try {
    const response = await fetch("/research/api/doc", {
      method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${element("access-key").value.trim()}` },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) {
      nextAttempt = response.status === 429 ? Date.parse(result.retryAt) || 0 : 0;
      const retry = nextAttempt > Date.now() ? ` Следующая попытка после ${new Date(nextAttempt).toLocaleString("ru-RU", { timeZone: "UTC" })} UTC.` : "";
      message.textContent = (result.error || `Сервер вернул HTTP ${response.status}.`) + retry;
      return;
    }
    latest = result;
    render(result);
    message.textContent = "Запрос выполнен.";
  } catch {
    message.textContent = "Связь с исследовательским сервером прервалась. Повторите позже.";
  } finally {
    element("parameters").disabled = false;
  }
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
