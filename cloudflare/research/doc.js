import registry from "../../topics.json";

const DAY = 86_400_000;
export const endpoint = "https://api.gdeltproject.org/api/v2/doc/doc";
export const limits = { intervalSeconds: 15, hourly: 20, daily: 100, days: 31, windowDays: 89, maxRecords: 250 };
const topics = new Map(registry.topics.map(topic => [topic.id, topic]));
const profiles = { memory: "Историческая память", mentions: "Упоминания темы", frame: "Тематическая рамка", legacy: "Исходный запрос" };
const modes = {
  ArtList: "Публикации", TimelineVolRaw: "Число публикаций",
  TimelineSourceCountry: "Ряды по странам источника", TimelineTone: "Средняя тональность",
};
const cis = ["AJ", "AM", "BO", "KG", "KZ", "MD", "TI", "TX", "UZ"];
const sorts = new Set(["DateAsc", "DateDesc", "HybridRel"]);

function dateMs(date) {
  if (typeof date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return NaN;
  const stamp = Date.parse(`${date}T00:00:00Z`);
  return Number.isFinite(stamp) && new Date(stamp).toISOString().slice(0, 10) === date ? stamp : NaN;
}

export function dates(now = Date.now()) {
  const midnight = Math.floor(now / DAY) * DAY;
  const iso = stamp => new Date(stamp).toISOString().slice(0, 10);
  return { min: iso(midnight - limits.windowDays * DAY), max: iso(midnight - DAY), suggested: iso(midnight - 7 * DAY) };
}

export function catalog() {
  return {
    dates: dates(), limits, modes, profiles, countries: registry.countries, version: registry.version,
    topics: registry.topics.map(({ id, title, queries }) => ({ id, title, profiles: Object.keys(queries) })),
  };
}

export function settings(input, now = Date.now()) {
  if (!input || typeof input !== "object" || Array.isArray(input)) throw new Error("Укажите параметры запроса.");
  const { topic: id, profile, mode, country = "", language = "", start, end, sort = "DateDesc" } = input;
  const topic = topics.get(id);
  if (!topic || !Object.hasOwn(profiles, profile) || !Object.hasOwn(topic.queries, profile)) {
    throw new Error("Выберите карточку и доступный вариант запроса.");
  }
  if (!Object.hasOwn(modes, mode) || !sorts.has(sort)) throw new Error("Проверьте режим и сортировку.");
  if (country !== "" && country !== "CIS9" && !Object.hasOwn(registry.countries, country)) throw new Error("Неизвестная страна источника.");
  if (typeof language !== "string" || (language && !/^[a-z]{3}$/.test(language))) {
    throw new Error("Укажите трёхбуквенный код языка GDELT.");
  }
  const { min, max } = dates(now);
  const from = dateMs(start);
  const through = dateMs(end);
  if (!Number.isFinite(from) || !Number.isFinite(through) || start < min || end > max || through < from || through - from >= DAY * limits.days) {
    throw new Error(`Выберите до ${limits.days} завершённых дней UTC в периоде ${min} — ${max}.`);
  }
  const countries = country === "CIS9" ? cis : country ? [country] : [];
  const scope = countries.map(code => `sourcecountry:${code}`);
  const query = [topic.queries[profile], scope.length > 1 ? `(${scope.join(" OR ")})` : scope[0], language && `sourcelang:${language}`]
    .filter(Boolean).join(" ");
  const params = {
    query, mode, format: "json", startdatetime: `${start.replaceAll("-", "")}000000`, enddatetime: `${end.replaceAll("-", "")}235959`,
  };
  if (mode === "ArtList") Object.assign(params, { sort, maxrecords: String(limits.maxRecords) });
  return {
    params, start, end, mode, profile, topic: id, title: topic.title, country, countries, language,
    registryVersion: registry.version, recent: now - through < 4 * DAY,
  };
}

export function cooldownMs(header, streak, now) {
  const fallback = Math.min(3600, 120 * 2 ** Math.min(5, streak - 1)) * 1000;
  if (!header) return fallback;
  const seconds = Number(header);
  const requested = Number.isFinite(seconds) ? seconds * 1000 : Date.parse(header) - now;
  return Math.max(fallback, Math.min(Number.isFinite(requested) ? requested : 0, 100_000_000_000_000));
}

export function validatePayload(value, mode) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  if (mode === "ArtList") {
    return Array.isArray(value.articles) && value.articles.every(row => row && typeof row.url === "string" && row.url);
  }
  return Array.isArray(value.timeline) && value.timeline.every(series => series && typeof series.series === "string"
    && Array.isArray(series.data) && series.data.every(point => point && typeof point.date === "string"
      && (point.value === null || Number.isFinite(point.value))));
}
