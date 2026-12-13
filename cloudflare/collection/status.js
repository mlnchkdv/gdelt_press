const notice = document.getElementById("collection-status");
const journal = document.getElementById("collection-download");
const pause = document.getElementById("collection-pause");
const freshness = document.getElementById("collection-freshness");
const statuses = {
  planned: "Запланирован", waiting: "Ожидает загрузки", partial: "Собран частично",
  incomplete: "Есть пропуски", complete: "Собран",
};
const dayFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeZone: "UTC" });
const dateTimeFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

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
    const deadline = Date.parse(`${today}T05:27:00Z`);
    const expected = Date.now() < deadline + 2 * 3600 * 1000 ? deadline - 86400000 : deadline;
    const launched = Date.parse(data.first_run_utc || data.last_run_utc);
    const scheduled = Date.parse(data.last_scheduled_utc || "");
    if (data.continuous || !data.pilot_finished) {
      if (launched <= expected && (!Number.isFinite(scheduled) || scheduled < expected)) {
        freshness.textContent = `Запуск по расписанию после ${dateTimeFormat.format(expected)} UTC ещё не подтверждён.`;
      } else {
        freshness.textContent = `Последний день с полным покрытием: ${data.last_complete_day ? dayFormat.format(new Date(data.last_complete_day)) : "ожидается"}.`;
      }
      freshness.hidden = false;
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
