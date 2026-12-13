import {showPreviousLink, versionedURL} from "./editions.js";

const form = document.getElementById("review-filters");
const status = document.getElementById("review-status");
const list = document.getElementById("review-items");
const download = document.getElementById("review-download");
const count = document.getElementById("review-count");
const edition = document.querySelector('meta[name="gdelt-edition"]').content;
const alphabetical = (a, b) => a.localeCompare(b, "ru");
const fold = value => String(value || "").toLocaleLowerCase("ru").replaceAll("ё", "е");
const stanceLabels = {
  affirming: "Поддерживает или увековечивает",
  critical: "Критически оценивает",
  mixed: "Сочетает разные оценки",
  descriptive: "Описывает",
};

function node(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function choices(name, options) {
  const field = form.elements.namedItem(name);
  for (const [value, label] of options) field.add(new Option(label, value));
}

function csvCell(value) {
  const text = String(value ?? "");
  const safe = /^[=+\-@]/.test(text.trimStart()) ? "'" + text : text;
  return '"' + safe.replaceAll('"', '""') + '"';
}

function csvExport(rows, countries) {
  const fields = ["ID", "Публикация", "URL", "Дата", "Страна издателя", "Страна практики", "Практика", "Решение",
    "Этап отбора", "Основание", "Говорящий", "Чья оценка", "Объект оценки", "Оценка", "Основание оценки",
    "Архивный URL", "Оригинал", "Домен оригинала", "Сюжет", "Выпуск"];
  const lines = rows.map(row => [
    row.id, row.label, row.url, row.published, row.country_label, row.places.map(code => countries[code]).join(", "),
    row.topic, row.classification, row.scope, row.reason, row.stance?.speaker, row.stance?.speaker_kind, row.stance?.target,
    stanceLabels[row.stance?.stance], row.stance?.basis, row.archive_url, row.original_verified ? row.url : "",
    row.original_verified ? row.original_publisher : "", row.story, edition,
  ]);
  const content = "\uFEFF" + [fields, ...lines].map(row => row.map(csvCell).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([content], {type:"text/csv;charset=utf-8"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "gdelt-проверенные-тексты.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function publication(row, countries) {
  const item = document.createElement("li");
  const title = node(row.url ? "a" : "span", row.label);
  if (row.url) title.href = row.url;
  const metadata = [row.published || "Дата не подтверждена", row.country_label,
    row.original_verified ? row.original_publisher : "Оригинал не установлен", row.classification, row.topic, row.scope];
  if (row.places.length) metadata.push("Практика в " + row.places.map(code => countries[code]).join(", "));
  item.append(title, node("p", metadata.filter(Boolean).join(" · "), "source-note"), node("p", row.reason));
  if (row.archive_url && row.archive_url !== row.url) {
    const archived = node("a", "Архивный URL");
    archived.href = row.archive_url;
    item.append(archived);
  }
  if (row.stance) {
    const details = node("details", "", "details");
    const {speaker, target, stance, basis} = row.stance;
    details.append(node("summary", "Кто оценивает прошлое"),
      node("p", [speaker, target, stanceLabels[stance]].join(" · "), "source-note"), node("p", basis));
    item.append(details);
  }
  return item;
}

async function setup() {
  const requested = new URLSearchParams(location.search).get("edition");
  document.getElementById("edition-mismatch").hidden = !requested || requested === edition;
  if (requested !== edition) showPreviousLink(requested);
  const response = await fetch("data/reviewed.json");
  if (!response.ok) throw new Error(String(response.status));
  const {rows, countries} = await response.json();
  const regions = Object.entries(countries).sort((a, b) => alphabetical(a[1], b[1]));
  choices("source", [["", "Все издатели"], ...regions]);
  choices("place", [["", "Все страны"], ...regions]);
  const topics = [...new Set(rows.map(row => row.topic).filter(Boolean))].sort(alphabetical);
  choices("topic", [["", "Все практики"], ...topics.map(value => [value, value])]);
  const decisions = [...new Map(rows.map(row => [row.category, row.classification])).entries()];
  choices("decision", [["accepted", "Подтверждены в периоде"], ["all", "Все решения"], ...decisions]);
  choices("scope", [["", "Все этапы"], ...[...new Set(rows.map(row => row.scope))].map(value => [value, value])]);
  for (const [name, value] of new URLSearchParams(location.search)) {
    const field = form.elements.namedItem(name);
    if (field && (field.tagName !== "SELECT" || [...field.options].some(option => option.value === value))) {
      field.value = value;
    }
  }
  let visible = [];
  function render() {
    const filters = Object.fromEntries(new FormData(form));
    const {q, source, place, topic, decision, scope, from, through} = filters;
    visible = rows.filter(row =>
      (!source || row.country === source) && (!place || row.places.includes(place)) && (!topic || row.topic === topic)
      && (decision === "all" || (decision === "accepted" ? row.included : row.category === decision))
      && (!scope || row.scope === scope)
      && (!from || (row.published && row.published >= from))
      && (!through || (row.published && row.published <= through))
      && (!q || fold([row.label, row.url, row.original_publisher, row.reason, row.stance?.speaker, row.stance?.target]
        .join(" ")).includes(fold(q.trim()))));
    const params = new URLSearchParams(Object.entries(filters).filter(([, value]) => value));
    params.set("edition", edition);
    history.replaceState(null, "", "?" + params);
    list.replaceChildren(...visible.map(row => publication(row, countries)));
    const verified = visible.filter(row => row.included || row.category === "duplicate");
    const stories = new Set(verified.map(row => row.story)).size;
    count.textContent = visible.length ? "Записей в срезе — " + visible.length + ". Подтверждённых сюжетов — " + stories + "."
      : "Для этих фильтров нет публикаций.";
    download.disabled = !visible.length;
  }
  form.addEventListener("input", render);
  form.addEventListener("submit", event => event.preventDefault());
  document.getElementById("review-reset").addEventListener("click", () => { form.reset(); render(); });
  download.addEventListener("click", () => csvExport(visible, countries));
  document.getElementById("review-link").addEventListener("click", async () => {
    const response = document.getElementById("review-link-status");
    const url = (await versionedURL(location.href, edition))?.href || location.href;
    try {
      await navigator.clipboard.writeText(url);
      response.textContent = "Ссылка на срез скопирована.";
    } catch {
      const link = node("a", "Открыть ссылку на выбранный срез");
      link.href = url;
      response.replaceChildren(link);
    }
  });
  render();
  status.hidden = true;
  document.getElementById("review-layout").hidden = false;
}

setup().catch(() => { status.textContent = "Не удалось открыть разметку. Она доступна в отчёте и архиве данных."; });
