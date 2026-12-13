const notice = document.getElementById("collection-status");
const journal = document.getElementById("collection-download");
const pause = document.getElementById("collection-pause");
const statuses = {
  planned: "Запланирован", waiting: "Ожидает загрузки", partial: "Собран частично",
  incomplete: "Есть пропуски", complete: "Собран",
};
const dayFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeZone: "UTC" });
const dateTimeFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

try {
  const response = await fetch(journal.href, { signal: AbortSignal.timeout(12000), cache: "no-cache" });
  if (response.status === 404) {
    notice.textContent = "Журнал появится после первого запуска сбора.";
  } else {
    if (!response.ok) throw new Error("Журнал недоступен");
    const data = await response.json();
    if (data.schema !== 1 || !Array.isArray(data.days)) throw new Error("Неверный формат журнала");
    const title = data.pilot_finished ? "Пилот завершён" : "Пилотный сбор";
    notice.textContent = `${title}. Собрано дней без пропусков: ${data.completed_days} из ${data.days.length}. Последний запуск ${dateTimeFormat.format(new Date(data.last_run_utc))} UTC.`;
    if (data.retry_utc && Date.parse(data.retry_utc) > Date.now()) {
      pause.textContent = `Загрузка отложена до ${dateTimeFormat.format(new Date(data.retry_utc))} UTC.`;
      pause.hidden = false;
    }
    for (const day of data.days) {
      const row = document.getElementById("collection-days").insertRow();
      const cells = [dayFormat.format(new Date(day.day)), statuses[day.state], `${day.pairs} из ${data.expected_pairs}`,
        `${day.files} из ${data.expected_files}`, day.summary?.cis9_candidates ?? "—"];
      for (const value of cells) row.insertCell().textContent = value;
    }
    document.getElementById("collection-table").hidden = false;
    document.getElementById("collection-tables").hidden = !data.days.some(day => day.summary);
    journal.hidden = false;
  }
} catch {
  notice.textContent = "Журнал временно недоступен. Состояние запуска можно проверить на GitHub.";
}
