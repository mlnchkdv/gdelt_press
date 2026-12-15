const notice = document.getElementById("collection-status");
const journal = document.getElementById("collection-download");
const pause = document.getElementById("collection-pause");
const freshness = document.getElementById("collection-freshness");
const next = document.getElementById("collection-next");
const exportStatus = document.getElementById("collection-export-status");
const statuses = {
  planned: "Запланирован", waiting: "Ожидает загрузки", partial: "Собран частично",
  incomplete: "Есть пропуски", complete: "Собран",
};
const dayFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeZone: "UTC" });
const dateTimeFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

async function loadDayCsv(url, day, published) {
  if (published) {
    if (!/^[\da-f]{64}$/.test(published.sha256)
      || published.name !== `${day}-${published.sha256.slice(0, 12)}.csv`) throw new Error();
    const response = await fetch(new URL(published.name, url), { signal: AbortSignal.timeout(12000) });
    if (!response.ok) throw new Error();
    const bytes = await response.arrayBuffer();
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const hash = [...digest].map(value => value.toString(16).padStart(2, "0")).join("");
    if (hash !== published.sha256) throw new Error();
    return { data: bytes, filename: `gdelt-gkg-${published.name}` };
  }
  const response = await fetch(url, { signal: AbortSignal.timeout(12000) });
  if (!response.ok) throw new Error();
  const data = await response.json();
  if (data.day_utc !== day || !Array.isArray(data.rows) || !/^[a-f0-9]{64}$/.test(data.inputs_sha256)) throw new Error();
  const columns = ["Источник", "День UTC", "SHA-256 входных файлов", "Полные пары", "Карточка", "Страна источника",
    "Уникальные URL в базе", "URL-кандидаты", "Доля кандидатов, %", "URL с тоном", "Средний V2Tone"];
  const values = data.rows.map(row => [data.source, day, data.inputs_sha256, data.summary.pairs, row.topic_id,
    row.country_fips, row.baseline_urls, row.matched_urls, row.share_pct, row.tone_n, row.tone_mean]);
  const escape = value => `"${String(value ?? "").replaceAll('"', '""')}"`;
  return {
    data: `\uFEFF${[columns, ...values].map(row => row.map(escape).join(",")).join("\r\n")}\r\n`,
    filename: `gdelt-gkg-${day}-${data.inputs_sha256.slice(0, 12)}.csv`,
  };
}

async function exportDay(url, day, button, published) {
  button.disabled = true;
  exportStatus.textContent = "";
  try {
    const { data, filename } = await loadDayCsv(url, day, published);
    const href = URL.createObjectURL(new Blob([data], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = href;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  } catch {
    exportStatus.textContent = `Выгрузка за ${day} пока недоступна. Повторите позже.`;
  } finally {
    button.disabled = false;
  }
}

function addDay(day, totals, today) {
  const row = document.getElementById("collection-days").insertRow();
  const state = day.state === "planned" && day.day < today ? "waiting" : day.state;
  for (const value of [dayFormat.format(new Date(day.day)), statuses[state] || state,
    `${day.pairs} из ${totals.expected_pairs}`, `${day.files} из ${totals.expected_files}`]) row.insertCell().textContent = value;
  const gaps = row.insertCell();
  if (state === "planned") gaps.textContent = "—";
  else if (!day.missing_files?.length) gaps.textContent = day.files === totals.expected_files ? "0" : "—";
  else {
    const detail = document.createElement("details");
    const title = document.createElement("summary");
    title.textContent = `${day.missing_files.length} файлов`;
    const list = document.createElement("ul");
    for (const name of day.missing_files) {
      const item = document.createElement("li");
      const attempt = day.last_attempts?.[name];
      const problem = {
        http_error: attempt?.http_status ? `HTTP ${attempt.http_status}` : "ошибка источника",
        invalid_archive: "повреждённый ZIP", integrity_error: "расходится контрольная сумма",
        network_error: "ошибка связи"
      }[attempt?.status];
      item.textContent = problem ? `${name} — ${problem}` : name;
      list.append(item);
    }
    detail.append(title, list);
    gaps.append(detail);
  }
  row.insertCell().textContent = day.summary?.cis9_candidates ?? "—";
  const files = row.insertCell();
  files.textContent = "—";
  if (day.summary && /^\d{4}-\d{2}-\d{2}$/.test(day.day)) {
    const url = new URL(`days/${day.day}.json`, journal.href);
    const json = document.createElement("a");
    json.href = url;
    json.textContent = "JSON";
    json.setAttribute("aria-label", `JSON за ${day.day}`);
    const csv = document.createElement("button");
    csv.type = "button";
    csv.className = "text-button";
    csv.textContent = "CSV";
    csv.setAttribute("aria-label", `Скачать CSV за ${day.day}`);
    csv.addEventListener("click", () => exportDay(url, day.day, csv, day.csv));
    files.replaceChildren(json, " · ", csv);
  }
}

try {
  const response = await fetch(journal.href, { signal: AbortSignal.timeout(12000), cache: "no-cache" });
  if (response.status === 404) {
    notice.textContent = "Журнал появится после первого запуска сбора.";
  } else {
    if (!response.ok) throw new Error("Журнал недоступен");
    const data = await response.json();
    if (data.schema !== 1 || !Array.isArray(data.days)) throw new Error("Неверный формат журнала");
    const today = new Date().toISOString().slice(0, 10);
    const title = data.continuous ? "Ежедневный сбор" : data.pilot_finished ? "Пилот завершён" : "Пилотный сбор";
    notice.textContent = `${title}. Собрано дней без пропусков: ${data.completed_days} из ${data.days.length}. Последний запуск ${dateTimeFormat.format(new Date(data.last_run_utc))} UTC.`;
    const now = Date.now();
    const schedule = data.schedule_utc?.length ? data.schedule_utc : ["05:29", "15:23"];
    const windows = schedule.map(time => Date.parse(`${today}T${time}:00Z`)).sort((a, b) => a - b);
    const expected = Math.max(...windows.map(time => now >= time + 2 * 3600 * 1000 ? time : time - 86400000));
    const launched = Date.parse(data.first_run_utc || data.last_run_utc);
    const scheduled = Date.parse(data.last_scheduled_utc || "");
    if (data.continuous || !data.pilot_finished) {
      if (launched <= expected && (!Number.isFinite(scheduled) || scheduled < expected)) {
        const fallback = data.last_fallback_run;
        freshness.textContent = fallback && Date.parse(fallback.fallback_for) === expected
          ? `Плановый слот ${dateTimeFormat.format(expected)} UTC обработал резервный запуск № ${fallback.run_id}.`
          : `Запуск по расписанию после ${dateTimeFormat.format(expected)} UTC ещё не подтверждён.`;
      } else {
        freshness.textContent = `Последний день с полным покрытием: ${data.last_complete_day ? dayFormat.format(new Date(data.last_complete_day)) : "ожидается"}.`;
      }
      freshness.hidden = false;
      const clock = Math.max(now, Date.parse(data.retry_utc || "") || 0);
      const planned = Math.min(...windows.map(time => time + Math.max(0, Math.floor((clock - time) / 86400000) + 1) * 86400000));
      next.textContent = `Ближайшее плановое окно сбора — ${dateTimeFormat.format(planned)} UTC.`;
      next.hidden = false;
    }
    if (data.retry_utc && Date.parse(data.retry_utc) > Date.now()) {
      const reason = data.retry_http_status ? ` после HTTP ${data.retry_http_status}` : "";
      pause.textContent = `Загрузка отложена${reason} до ${dateTimeFormat.format(new Date(data.retry_utc))} UTC.`;
      pause.hidden = false;
    }
    const shown = [...data.days, ...(data.extra_days || [])].sort((a, b) => a.day.localeCompare(b.day));
    for (const day of shown) addDay(day, data, today);
    document.getElementById("collection-table").hidden = false;
    document.getElementById("collection-tables").hidden = !shown.some(day => day.summary);
    journal.hidden = false;
  }
} catch {
  notice.textContent = "Журнал временно недоступен. Состояние запуска можно проверить на GitHub.";
}
