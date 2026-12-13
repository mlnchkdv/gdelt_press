import {showPreviousLink, versionedURL} from "./editions.js";

const $ = (id) => document.getElementById(id);
const edition = document.querySelector('meta[name="gdelt-edition"]').content;
const tones = new Intl.NumberFormat("ru-RU", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const shares = new Intl.NumberFormat("ru-RU", {minimumFractionDigits: 0, maximumFractionDigits: 4});
const integers = new Intl.NumberFormat("ru-RU");
const dates = new Intl.DateTimeFormat("ru-RU", {day: "numeric", month: "short", timeZone: "UTC"});
const COLOR = ["#813821", "#396150"];
const metrics = {
  count: {label: "Число публикаций", note: "Уникальные URL, совпавшие с правилами карточки в выбранном срезе."},
  share: {label: "Доля публикаций", note: "Число совпадений, делённое на все URL базы в той же стране и интервале. При нулевом знаменателе доля отсутствует."},
  tone: {label: "Средняя тональность", note: "Знаменатель среднего — число URL с V2Tone. Показатель относится к документу целиком. Малые срезы чувствительны к каждому тексту."},
};
const hits = {title: "заголовок", person: "имя", organization: "организация"};
const cache = new Map();
let study, cards, countries, current, generation = 0, mapData, activePlace = null, pageSize = 10, targets = [], mapTargets = [];

function node(tag, value, options = {}) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  for (const [key, val] of Object.entries(options)) element.setAttribute(key, val);
  return element;
}

function control(label, callback) {
  const element = node("button", label, {type: "button", class: "button secondary small-button"});
  element.addEventListener("click", callback);
  return element;
}

function load(path) {
  if (!cache.has(path)) {
    cache.set(path, fetch(path).then((response) => {
      if (!response.ok) throw Error(`Не удалось загрузить данные (HTTP ${response.status}).`);
      return response.json();
    }).catch((error) => {
      cache.delete(path);
      throw error;
    }));
  }
  return cache.get(path);
}

function dateLabel(date, full = false) {
  const instant = new Date(`${date}T00:00:00Z`);
  return full ? dates.format(instant) : dates.format(instant).replace(/\.$/, "");
}

function interval(slot) {
  return slot.start === slot.end ? dateLabel(slot.start, true) : `${dateLabel(slot.start)} — ${dateLabel(slot.end, true)}`;
}

function number(metric, val) {
  if (val === null || val === undefined) return "—";
  if (metric === "tone") return tones.format(val);
  if (metric === "share") return shares.format(val) + " %";
  return integers.format(val);
}

function tbody(headers, body, label) {
  const container = node("div", undefined, {class: "table-wrap", tabindex: "0", role: "region", "aria-label": label});
  const table = node("table");
  const header = table.createTHead().insertRow();
  for (const [name, numeric] of headers) header.append(node("th", name, {scope: "col", class: numeric ? "num" : ""}));
  const rows = table.createTBody();
  for (const values of body) {
    const row = rows.insertRow();
    values.forEach((value, i) => {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
      if (headers[i][1]) cell.className = "num";
    });
  }
  container.append(table);
  return container;
}

function defaultState() {
  return {topic: cards.has("i-06") ? "i-06" : study.cards[0].id, compare: "", country: "ALL",
    metric: "count", grain: "week", window: "all"};
}

function stateFromURL(url) {
  const query = new URL(url).searchParams;
  const defaults = defaultState();
  const topic = query.get("topic"), compare = query.get("compare"), country = query.get("country");
  const metric = query.get("metric"), grain = query.get("grain"), window = query.get("window");
  const selectedTopic = cards.has(topic) ? topic : defaults.topic;
  return {
    topic: selectedTopic, compare: cards.has(compare) && compare !== selectedTopic ? compare : "",
    country: countries.has(country) ? country : defaults.country,
    metric: Object.hasOwn(metrics, metric) ? metric : defaults.metric, grain: grain === "day" ? "day" : "week",
    window: study.dates.week.some((row) => row.start === window) ? window : "all",
  };
}

function fillOptions(element, nameList, selected) {
  element.replaceChildren(...nameList.map(([key, name]) => node("option", name, {value: key})));
  element.value = selected;
}

function optionGroups(predicate) {
  return study.sections.map((title, index) => {
    const group = node("optgroup", undefined, {label: title});
    for (const card of study.cards.filter((card) => card.section === index + 1 && predicate(card))) {
      group.append(node("option", card.title, {value: card.id}));
    }
    return group;
  }).filter((group) => group.children.length);
}

function fold(value) {
  return value.trim().toLocaleLowerCase("ru").replaceAll("ё", "е");
}

function filterTopics(selected) {
  const term = fold($("topic-search").value);
  const predicate = (card) => !term || fold(card.title).includes(term) || card.id.includes(term);
  $("topic").replaceChildren(...optionGroups((card) => predicate(card) || card.id === selected));
  $("topic").value = selected;
  const count = study.cards.filter(predicate).length;
  $("topic-search-note").textContent = term ? `Подходит карточек — ${count}. Выбранная тема сохранена.` : "";
}

function fillForm(state) {
  filterTopics(state.topic);
  $("compare").replaceChildren(node("option", "Без сравнения", {value: ""}), ...optionGroups((card) => card.id !== state.topic));
  $("compare").value = state.compare === state.topic ? "" : state.compare;
  const cis = study.quality.cis;
  const members = new Set(cis.members);
  const regional = node("optgroup", undefined, {label: "Страны СНГ"});
  const others = node("optgroup", undefined, {label: "Другие страны"});
  const scopes = [];
  for (const country of study.countries) {
    const option = node("option", country.label, {value: country.code});
    if (members.has(country.code)) regional.append(option);
    else if (["ALL", "??"].includes(country.code) || study.regions[country.code]) scopes.push(option);
    else others.append(option);
  }
  $("country").replaceChildren(...scopes, regional, others);
  $("country").value = state.country;
  $("cis-filter-note").hidden = !study.regions[state.country] && !members.has(state.country);
  fillOptions($("window"), [["all", "Весь период"], ...study.dates.week.map((row) => [row.start, interval(row)])], state.window);
  $("metric").value = state.metric;
  $("filters").elements.grain.value = state.grain;
}

function selectionURL(state) {
  const url = new URL(location.href);
  url.search = "";
  const defaultValues = defaultState();
  for (const [key, value] of Object.entries(state)) if (value && value !== defaultValues[key]) url.searchParams.set(key, value);
  url.searchParams.set("edition", edition);
  return url.href;
}

function getSelection() {
  const form = Object.fromEntries(new FormData($("filters")));
  if (form.topic === form.compare) form.compare = "";
  return form;
}

async function update(state, updateAddress = true) {
  const request = ++generation;
  $("app").setAttribute("aria-busy", "true");
  $("app-status").textContent = "Загружается выбранный срез…";
  $("app-status").hidden = false;
  $("download-series").disabled = true;
  $("download-articles").disabled = true;
  $("share-view").disabled = true;
  try {
    const ids = state.compare ? [state.topic, state.compare] : [state.topic];
    const values = await Promise.all(ids.map((id) => load(`data/topics/${id}.json`)));
    if (request !== generation) return;
    const previous = current?.state;
    current = {state, topics: ids.map((id, i) => ({card: cards.get(id), data: values[i]}))};
    if (!previous || ["topic", "country", "window"].some((key) => previous[key] !== state[key])) {
      activePlace = null;
      pageSize = 10;
    }
    $("app-status").hidden = true;
    $("share-view").disabled = false;
    $("download-series").disabled = false;
    if (updateAddress) history.replaceState(null, "", selectionURL(state));
    fillForm(state);
    render();
  } catch (error) {
    if (request !== generation) return;
    $("app-status").textContent = error.message || "Не удалось загрузить этот срез.";
    if (current) {
      fillForm(current.state);
      render();
      $("share-view").disabled = false;
      $("download-series").disabled = false;
    }
  } finally {
    if (request === generation) $("app").removeAttribute("aria-busy");
  }
}

function rowsFor(topic, state) {
  const data = topic.data;
  const base = study.baselines[state.country][state.grain];
  const counts = data.count[state.country]?.[state.grain] || {};
  const scores = data.tone[state.country]?.[state.grain] || {};
  const chosen = study.dates.week.find((row) => row.start === state.window);
  return study.dates[state.grain].map((slot, i) => {
    const count = slot.slots ? (counts[i] ?? 0) : null;
    const norm = slot.slots ? base[i] : null;
    const score = slot.slots ? (scores[i] ?? [0, null]) : [null, null];
    const share = norm ? 100 * count / norm : null;
    const value = {count, share, tone: score[1]}[state.metric];
    return {...slot, count, norm, share, scored: score[0], tone: score[1], value};
  }).filter((slot) => !chosen || (slot.start >= chosen.start && slot.end <= chosen.end));
}

function computed(topic, state) {
  const rows = rowsFor(topic, state);
  const members = study.regions[state.country]?.members || [state.country];
  const domains = new Set(topic.data.articles.filter(article =>
      (state.country === "ALL" || members.includes(article.country))
      && rows.some(row => row.slots && article.day >= row.start && article.day <= row.end))
    .map(article => article.domain).filter(Boolean));
  return {...topic, rows, domains: domains.size};
}

function seriesStatus(row, metric) {
  if (!row.slots) return ["no_windows", "Нет наблюдений"];
  if (row.norm === 0) return ["no_baseline", "В базе нет URL"];
  if (row.count === 0) return ["no_matches", "Совпадений нет"];
  if (metric === "tone" && row.scored === 0) return ["no_tone", "Нет V2Tone"];
  if ((metric === "tone" ? row.scored : row.count) < 5) return ["small_n", "Мало публикаций"];
  return ["observed", "Есть данные"];
}

function headline(topic, metric, index) {
  const observed = topic.rows.filter((row) => row.slots);
  const candidates = observed.reduce((n, row) => n + (row.count ?? 0), 0);
  const baseline = observed.reduce((n, row) => n + (row.norm ?? 0), 0);
  const article_n = observed.reduce((n, row) => n + (row.scored ?? 0), 0);
  const weighted = article_n ? observed.reduce((n, row) => n + (row.tone ?? 0) * (row.scored ?? 0), 0)/article_n : null;
  const value = {count: observed.length ? candidates : null, share: baseline ? 100 * candidates / baseline : null, tone: weighted}[metric];
  const detail = `Совпадения / URL базы — ${observed.length ? integers.format(candidates) : "—"} / ${observed.length ? integers.format(baseline) : "—"}`;
  const element = node("div", undefined, {class: "total" + (index ? " added" : "")});
  element.append(node("span", topic.card.title), node("strong", number(metric, value)), node("span", detail));
  if (observed.length) {
    element.append(node("span", `С V2Tone — ${integers.format(article_n)}. Доменов среди совпадений — ${integers.format(topic.domains)}.`));
  }
  return element;
}

function seriesTable(items, metric) {
  const headers = [["Интервал UTC", false], ["Тема", false], [metrics[metric].label, true],
    ["Совпадения", true], ["URL базы", true], ["С V2Tone", true], ["Парные окна", true], ["Статус", false]];
  const rows = items.flatMap((item) => item.rows.map((row) => [interval(row), item.card.title, number(metric, row.value),
    number("count", row.count), number("count", row.norm), number("count", row.scored), row.slots, seriesStatus(row, metric)[1]]));
  $("series-table").replaceChildren(tbody(headers, rows, "Таблица временных рядов"));
}

function scaleCanvas(canvas) {
  const {width, height} = canvas.getBoundingClientRect();
  if (width < 1 || height < 1) return null;
  const pixelRatio = Math.min(3, window.devicePixelRatio || 1);
  canvas.width = Math.round(width * pixelRatio);
  canvas.height = Math.round(height * pixelRatio);
  const ctx = canvas.getContext("2d");
  ctx.scale(pixelRatio, pixelRatio);
  return {width, height, ctx};
}

function drawChart() {
  if (!current) return;
  const metric = current.state.metric;
  const series = current.topics.map((topic) => computed(topic, current.state));
  const values = series.flatMap((topic) => topic.rows.map((value) => value.value)).filter(Number.isFinite);
  const noData = !values.length;
  $("chart-wrap").hidden = noData;
  $("chart-empty").hidden = !noData;
  $("chart-empty").textContent = noData ? "В выбранном срезе нет числовых значений для этого показателя." : "";
  $("chart-tip").hidden = true;
  targets = [];
  if (noData) return;
  const view = scaleCanvas($("chart"));
  if (!view) return;
  const {width, height, ctx} = view;
  const left = metric === "share" ? 61 : 46;
  const right = width - 18;
  const top = 14, bottom = height - 33;
  const points = series[0].rows.length;
  const lower = Math.min(0, ...values), upper = Math.max(0, ...values);
  const range = upper - lower || 1;
  const step = (metric === "count") ? Math.max(1, Math.ceil(range / 4)) : range / 4;
  const min = metric === "count" ? 0 : Math.floor(lower / step) * step;
  const max = Math.max(min + step, Math.ceil((upper - step * 1e-9) / step) * step);
  const x = (n) => points === 1 ? (right + left) / 2 : left + n * (right - left) / (points - 1);
  const y = (n) => top + (max - n) * (bottom - top) / (max - min);
  ctx.font = "11px Segoe UI, sans-serif";
  for (let tick = min, i = 0; tick <= max + step * 1e-8 && i < 9; tick += step, i += 1) {
    const pos = y(tick);
    ctx.strokeStyle = Math.abs(tick) < 1e-8 ? "#a99c8b" : "#e5ded2";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(left, pos);
    ctx.lineTo(right, pos);
    ctx.stroke();
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillStyle = "#625a4f";
    ctx.fillText(number(metric, Math.abs(tick) < 1e-8 ? 0 : tick), left - 7, pos);
  }
  const stride = Math.max(1, Math.ceil(points / Math.max(2, Math.floor((right-left) / 62))));
  const axisDates = series[0].rows;
  axisDates.forEach((row, i) => {
    if (i % stride !== 0 && i !== points - 1) return;
    if (i !== points - 1 && i > 0 && points - i <= stride / 2) return;
    ctx.textAlign = i === points - 1 && points > 1 ? "right" : i === 0 && points > 1 ? "left" : "center";
    ctx.textBaseline = "top";
    ctx.fillText(dateLabel(row.start), x(i), bottom + 9);
  });
  series.forEach((item, index) => {
    const color = COLOR[index];
    let active = false;
    ctx.setLineDash(index ? [6, 4] : []);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.25;
    ctx.beginPath();
    item.rows.forEach((row, i) => {
      if (!Number.isFinite(row.value)) {
        active = false;
        return;
      }
      const cx = x(i), cy = y(row.value);
      if (active) ctx.lineTo(cx, cy);
      else ctx.moveTo(cx, cy);
      active = true;
      targets.push({x: cx, y: cy, row, label: item.card.title});
    });
    ctx.stroke();
    ctx.setLineDash([]);
    for (const [i, row] of item.rows.entries()) {
      if (!Number.isFinite(row.value)) continue;
      const cx = x(i), cy = y(row.value);
      ctx.beginPath();
      ctx.arc(cx, cy, points > 14 ? 2.6 : 4.0, 0, Math.PI * 2);
      ctx.fillStyle = index ? "#fffdf8" : color;
      ctx.fill();
      if (index) {
        ctx.strokeStyle = color;
        ctx.stroke();
      }
    }
  });
}

function touchChart(event) {
  const tip = $("chart-tip");
  const rect = $("chart").getBoundingClientRect();
  const dx = event.clientX - rect.left, dy = event.clientY - rect.top;
  let closest, distance = 24;
  for (const point of targets) {
    const gap = Math.hypot(point.x - dx, point.y - dy);
    if (gap < distance) {
      distance = gap;
      closest = point;
    }
  }
  tip.hidden = !closest;
  if (!closest || !current) return;
  tip.textContent = `${closest.label}\n${interval(closest.row)}: ${number(current.state.metric, closest.row.value)}`;
  tip.style.left = `${Math.max(3, Math.min(dx + 10, rect.width - tip.offsetWidth - 3))}px`;
  tip.style.top = `${Math.max(2, dy - tip.offsetHeight - 8)}px`;
}

function baseArticles() {
  const state = current.state;
  const chosen = study.dates.week.find((row) => row.start === state.window);
  const region = study.regions[state.country];
  const regional = region ? new Set(region.members) : null;
  return current.topics[0].data.articles.filter((item) => (
    (state.country === "ALL" || item.country === state.country || regional?.has(item.country)) &&
    (!chosen || (item.day >= chosen.start && item.day <= chosen.end))
  ));
}

function filteredArticles() {
  const term = fold($("article-search").value);
  return baseArticles().filter((item) => (!activePlace || activePlace.ids.has(item.id)) &&
    (!term || fold([`${item.title}`, item.domain, item.language].join(" ")).includes(term)));
}

function renderArticles() {
  const {state, topics} = current;
  const rows = filteredArticles();
  $("articles-intro").textContent = `${topics[0].card.title} · ${countries.get(state.country).label}. Дата UTC указывает первое наблюдение URL в выборке.`;
  $("article-status").replaceChildren(document.createTextNode(`Найдено в текущем срезе — ${integers.format(rows.length)}.`));
  if (activePlace) {
    $("article-status").append(document.createTextNode(` Место — ${activePlace.name}. `),
      control("Снять фильтр места", () => {activePlace = null; renderArticles(); drawMap(); $("article-search").focus();}));
  }
  $("article-table").replaceChildren();
  if (rows.length === 0) {
    $("article-table").append(node("p", "Публикации по этим условиям не найдены.", {class: "small"}));
  } else {
    const title = (item) => item.url ? node("a", item.title || "Открыть публикацию",
      {href: item.url, target: "_blank", rel: "noopener noreferrer"}) : (item.title || item.domain);
    $("article-table").append(tbody(
      [["Публикация", false], ["Домены и страны", false], ["Дата UTC", false], ["Поле совпадения", false]],
      rows.slice(0, pageSize).map((item) => [
        title(item), `${item.domain} · ${countries.get(item.country)?.label || item.country}`,
        dateLabel(item.day, true), item.fields.map((field) => hits[field] || field).join(", "),
      ]), "Публикации текущего среза",
    ));
  }
  $("download-articles").disabled = rows.length === 0;
  $("show-more").hidden = rows.length <= pageSize;
}

function render() {
  const state = current.state;
  const series = current.topics.map((topic) => computed(topic, state));
  $("series-title").textContent = metrics[state.metric].label;
  $("totals").replaceChildren(...series.map((item, index) => headline(item, state.metric, index)));
  const duplicate = series.length === 2 && series[0].card.entity === series[1].card.entity;
  $("metric-note").textContent = metrics[state.metric].note + (duplicate ? " Выбраны две карточки одной исторической темы." : "");
  const rows = series[0].rows;
  const allWindows = rows.reduce((total, row) => total + row.slots, 0);
  $("window-note").textContent = `${countries.get(state.country).label} · ${integers.format(allWindows)} парных окон. Интервалов с наблюдениями — ${rows.filter(row => row.slots).length} из ${rows.length}. Таблица показывает статус каждого интервала.`;
  const legend = series.map(({card}, index) => {
    const element = node("span", undefined, {class: index ? "added" : ""});
    element.append(node("i", undefined, {"aria-hidden": "true"}), document.createTextNode(card.title));
    return element;
  });
  $("legend").replaceChildren(...legend);
  seriesTable(series, state.metric);
  drawChart();
  renderArticles();
  if ($("map-panel").open) prepareMap();
}

async function prepareMap() {
  if (mapData) {
    drawMap();
    return;
  }
  $("map-status").textContent = "Загружается подложка и географические упоминания…";
  try {
    const [points, land] = await Promise.all([load("data/places.json"), load("data/land.geojson")]);
    mapData = {points, land};
    if ($("map-panel").open) drawMap();
  } catch {
    $("map-status").textContent = "Не удалось загрузить данные карты.";
  }
}

function drawMap() {
  if (!current || !mapData || !$("map-panel").open) return;
  const {points, land} = mapData;
  const ids = new Set(baseArticles().map((item) => item.id));
  const subset = points.map(([name, code, lon, lat, field], key) => ({key, name, code, lon, lat, ids: new Set(field.filter((id) => ids.has(id)))}))
    .filter((point) => point.ids.size).sort((a, b) => b.ids.size - a.ids.size || a.name.localeCompare(b.name, "ru"));
  const mapFrame = $("map").parentElement;
  mapFrame.hidden = subset.length === 0;
  $("map-status").textContent = subset.length ? `Мест в срезе — ${integers.format(subset.length)}. Размер точки соответствует числу связанных URL.`
    : "В выбранном срезе нет сохранённых географических упоминаний.";
  const pointToFocus = document.activeElement?.dataset.placeKey;
  const top = subset.slice(0, 12).map((point) => {
    const button = control(`${point.name} · ${point.ids.size}`, () => selectPlace(point));
    button.dataset.placeKey = point.key;
    button.setAttribute("aria-pressed", activePlace?.key === point.key ? "true" : "false");
    return button;
  });
  $("places").replaceChildren(...top);
  $("all-places").hidden = subset.length <= top.length;
  const dropdown = $("place-select");
  dropdown.replaceChildren(node("option", "Все публикации", {value: ""}), ...subset.map((point) =>
    node("option", `${point.name} · ${point.ids.size}`, {value: point.key})));
  dropdown.value = activePlace?.key ?? "";
  dropdown.onchange = () => {
    const point = subset.find((item) => String(item.key) === dropdown.value);
    if (point) selectPlace(point);
    else if (activePlace) selectPlace(activePlace);
  };
  if (pointToFocus !== undefined) top.find((button) => button.dataset.placeKey === pointToFocus)?.focus({preventScroll: true});
  mapTargets = [];
  const view = scaleCanvas($("map"));
  if (!view) return;
  const {ctx, width, height} = view;
  const globe = Math.min(width / 360, height / 180);
  const xy = ([lon, lat]) => [width / 2 + lon * globe, height / 2 - lat * globe];
  ctx.fillStyle = "#dae4d5";
  ctx.strokeStyle = "#b1c2a8";
  ctx.lineWidth = .65;
  for (const feature of land.features) {
    const geom = feature.geometry;
    const list = geom.type === "Polygon" ? [geom.coordinates] : geom.coordinates;
    for (const polygon of list) {
      ctx.beginPath();
      for (const ring of polygon) {
        ring.forEach((coord, index) => {
          const [px, py] = xy(coord);
          if (index === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.closePath();
      }
      ctx.fill("evenodd");
      ctx.stroke();
    }
  }
  for (const point of [...subset].reverse()) {
    ctx.beginPath();
    const [cx, cy] = xy([point.lon, point.lat]);
    const radius = Math.min(13, 2.3 + Math.sqrt(point.ids.size) * 2.15);
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.fillStyle = activePlace?.key === point.key ? "#396150" : "rgba(129,56,33,.69)";
    ctx.fill();
    mapTargets.push({point, cx, cy, radius});
  }
}

function selectPlace(point) {
  activePlace = activePlace?.key === point.key ? null : point;
  pageSize = 10;
  renderArticles();
  drawMap();
}

function mapTarget(event) {
  const box = $("map").getBoundingClientRect();
  let closest, gap = Infinity;
  for (const target of mapTargets) {
    const distance = Math.hypot(event.clientX - box.left - target.cx, event.clientY - box.top - target.cy);
    if (distance < gap && distance <= target.radius + 3) {
      closest = target.point;
      gap = distance;
    }
  }
  return closest;
}

function csvCell(value) {
  const safe = typeof value === "string" && /^[\s]*[=+@-]/.test(value) ? "'" + value : value;
  return '"' + String(safe ?? "").replaceAll('"', '""') + '"';
}

function download(rows, file) {
  const contents = rows.map((row) => row.map(csvCell).join(",")).join("\r\n") + "\r\n";
  const url = URL.createObjectURL(new Blob(["\ufeff", contents], {type: "text/csv;charset=utf-8"}));
  const anchor = node("a", undefined, {href: url, download: file});
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1200);
}

function seriesDownload() {
  const {state, topics} = current;
  const rows = [["run_id", "topic_id", "topic", "country_code", "step", "start_utc", "end_utc",
    "metric", "value", "matched_urls", "baseline_urls", "tone_n", "paired_windows", "edition", "availability"]];
  for (const {card, data} of topics) for (const row of rowsFor({data}, state)) {
    rows.push([study.version, card.id, card.title, state.country, state.grain, row.start, row.end, state.metric,
      row.value, row.count, row.norm, row.scored, row.slots, edition, seriesStatus(row, state.metric)[0]]);
  }
  download(rows, `gdelt-${state.topic}-${state.country}-${state.metric}-${state.grain}.csv`);
}

function articlesDownload() {
  const {state} = current;
  const rows = [["run_id", "topic_id", "id", "title", "url", "domain", "country_code", "language",
    "first_observed_utc_day", "v2tone", "match_fields", "edition"]];
  for (const item of filteredArticles()) rows.push([study.version, state.topic, item.id, item.title, item.url,
    item.domain, item.country, item.language, item.day, item.tone, item.fields.join(","), edition]);
  download(rows, `gdelt-${state.topic}-${state.country}-articles.csv`);
}

async function copyLink() {
  const selection = selectionURL(current.state);
  const url = (await versionedURL(selection, edition))?.href || selection;
  try {
    await navigator.clipboard.writeText(url);
    $("link-status").textContent = "Ссылка на срез скопирована.";
  } catch {
    $("link-status").replaceChildren(node("a", "Открыть ссылку на выбранный срез", {href: url}));
  }
}

async function setup() {
  const requested = new URLSearchParams(location.search).get("edition");
  $("edition-mismatch").hidden = !requested || requested === edition;
  if (requested !== edition) showPreviousLink(requested);
  if (location.protocol === "file:") {
    $("app-status").textContent = "Откройте инструмент через локальный веб-сервер или хостинг. Отчёт доступен по ссылке в меню.";
    return;
  }
  try {
    study = await load("data/study.json");
    cards = new Map(study.cards.map((card) => [card.id, card]));
    countries = new Map(study.countries.map((country) => [country.code, country]));
    const state = stateFromURL(location.href);
    fillForm(state);
    $("app").hidden = false;
    $("filters").addEventListener("submit", (event) => event.preventDefault());
    $("filters").addEventListener("change", (event) => {
      if (event.target.id !== "topic-search") {
        $("link-status").textContent = "";
        update(getSelection());
      }
    });
    $("topic-search").addEventListener("input", () => filterTopics($("topic").value));
    $("article-search").addEventListener("input", () => {if (current) {pageSize = 10; renderArticles();}});
    $("reset").addEventListener("click", () => {
      $("topic-search").value = "";
      $("article-search").value = "";
      $("link-status").textContent = "";
      activePlace = null;
      const defaults = defaultState();
      fillForm(defaults);
      update(defaults);
    });
    $("show-more").addEventListener("click", () => {pageSize += 10; renderArticles();});
    $("share-view").addEventListener("click", copyLink);
    $("download-series").addEventListener("click", seriesDownload);
    $("download-articles").addEventListener("click", articlesDownload);
    $("map-panel").addEventListener("toggle", () => {if (current && $("map-panel").open) prepareMap();});
    $("map").addEventListener("pointermove", (event) => {
      const target = mapTarget(event);
      $("map").style.cursor = target ? "pointer" : "";
      $("map").title = target ? target.name : "";
    });
    $("map").addEventListener("click", (event) => {
      const target = mapTarget(event);
      if (target) selectPlace(target);
    });
    $("chart").addEventListener("pointermove", touchChart);
    $("chart").addEventListener("pointerleave", () => {$("chart-tip").hidden = true;});
    new ResizeObserver(drawChart).observe($("chart-wrap"));
    new ResizeObserver(drawMap).observe($("map").parentElement);
    window.addEventListener("popstate", () => {
      const state = stateFromURL(location.href);
      fillForm(state);
      update(state, false);
    });
    await update(state, false);
  } catch (error) {
    $("app-status").textContent = error.message || "Не удалось прочитать паспорт исследования.";
  }
}

setup();
