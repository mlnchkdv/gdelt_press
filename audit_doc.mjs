import { readFile } from "node:fs/promises";
import { attestMatchedRequests, collectDailyValues, compareDailyTone } from "./cloudflare/research/assets/comparison.mjs";

const required = ["ArtList", "TimelineSourceCountry", "TimelineTone", "TimelineVolRaw"];
const countries = ["Azerbaijan", "Armenia", "Belarus", "Kyrgyzstan", "Kazakhstan", "Moldova", "Tajikistan", "Turkmenistan", "Uzbekistan"];
const cis9 = "AJ,AM,BO,KG,KZ,MD,TI,TX,UZ";

function articleDays(articles, tone, paired, warnings) {
  if (!articles) return null;
  const toneByDay = new Map(
    tone?.payload.query_details?.date_resolution === "day"
      ? tone.payload.timeline[0]?.data.map(point => [point.date.slice(0, 8), point.value])
      : [],
  );
  const countByDay = new Map(paired?.map(row => [row.date.replaceAll("-", ""), row.count]));
  const byDay = new Map();
  let undated = 0;
  for (const article of articles) {
    const date = /^(\d{8})T\d{6}Z$/.exec(article.seendate)?.[1];
    if (!date) {
      undated++;
      continue;
    }
    if (!byDay.has(date)) byDay.set(date, new Set());
    byDay.get(date).add(article.url);
  }
  if (undated) warnings.push(`Не определён день наблюдения GDELT у строк ArtList: ${undated}.`);
  return [...byDay.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([stamp, urls]) => ({
    date: stamp.replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3"),
    artListUniqueUrls: urls.size,
    rawTone: toneByDay.get(stamp) ?? null,
    timelineVolRawCount: countByDay.get(stamp) ?? null,
  }));
}

async function audit(paths) {
  if (!paths.length || paths.length > required.length) throw new Error(`Укажите от одной до четырёх выгрузок JSON: ${required.join(", ")}.`);
  const results = await Promise.all(paths.map(async path => JSON.parse(await readFile(path, "utf8"))));
  const byMode = new Map(results.map(result => [result.request?.mode, result]));
  if (byMode.size !== results.length || [...byMode.keys()].some(mode => !required.includes(mode))) {
    throw new Error("Нужны исходные выгрузки разных режимов DOC. Ответы об ошибках сохраняются отдельно.");
  }
  attestMatchedRequests(results);
  if (results.some(result => result.source !== "GDELT DOC 2.0 API" || result.country !== "CIS9"
    || !Array.isArray(result.countries) || [...result.countries].sort().join(",") !== cis9 || !result.id || !result.retrievedAt)) {
    throw new Error("Для проверки нужны полные ответы DOC для СНГ без России.");
  }
  const articles = byMode.get("ArtList")?.payload.articles;
  const series = byMode.get("TimelineSourceCountry")?.payload.timeline;
  const missing = required.filter(mode => !byMode.has(mode));
  const warnings = missing.map(mode => `Нет сохранённого ответа ${mode}.`);
  if (articles && !articles.length) warnings.push("ArtList не содержит публикаций.");
  if (series && !series.some(row => row.data.some(point => Number.isFinite(point.value) && point.value > 0))) {
    warnings.push("TimelineSourceCountry не содержит положительных значений.");
  }
  for (const label of new Set([...(articles ?? []).map(article => article.sourcecountry), ...(series ?? []).map(row => row.series)])) {
    if (!countries.includes(label)) warnings.push(`Проверьте метку страны GDELT: ${label || "(пустая)"}.`);
  }
  if (byMode.get("ArtList")?.status === "capped") warnings.push("ArtList ограничен объёмом выдачи.");
  const tone = byMode.get("TimelineTone");
  const volume = byMode.get("TimelineVolRaw");
  const rows = tone && volume ? compareDailyTone(tone, volume) : null;
  const standalone = tone ?? volume;
  const availableDailyRows = !rows && standalone?.payload.query_details?.date_resolution === "day"
    ? collectDailyValues(tone, volume) : null;
  const coverage = rows && {
    days: rows.length,
    daysWithoutVolume: rows.filter(row => row.count === null).length,
    zeroVolumeDays: rows.filter(row => row.count === 0).length,
    matchedPublicationsOnReportedDays: rows.some(row => row.count !== null)
      ? rows.reduce((sum, row) => sum + (row.count ?? 0), 0) : null,
    positiveVolumeDaysWithTone: rows.filter(row => row.count > 0 && row.rawTone !== null).length,
    positiveVolumeDaysWithoutTone: rows.filter(row => row.count > 0 && row.rawTone === null).length,
    positiveVolumeDaysWithZeroTone: rows.filter(row => row.count > 0 && row.rawTone === 0).length,
    zeroVolumeDaysWithNonzeroTone: rows.filter(row => row.count === 0 && row.rawTone !== null && row.rawTone !== 0).length,
  };
  if (coverage && !coverage.positiveVolumeDaysWithTone) warnings.push("Нет дней с совпадениями и известным тоном.");
  if (coverage && (coverage.daysWithoutVolume || coverage.positiveVolumeDaysWithoutTone || coverage.zeroVolumeDaysWithNonzeroTone)) {
    warnings.push("Есть дни с пропусками или несогласованными значениями.");
  }
  const evidence = results.map(({ id, retrievedAt, cached, request }) => ({ mode: request.mode, id, retrievedAt, cached }));
  const { request, topic, profile, country } = results[0];
  return {
    query: request.query, startdatetime: request.startdatetime, enddatetime: request.enddatetime,
    topic, profile, country, evidence, missing,
    articleRows: articles?.length ?? null, countrySeries: series?.length ?? null,
    articleDays: articleDays(articles, tone, rows ?? availableDailyRows, warnings),
    tonePoints: tone?.payload.timeline.flatMap(row => row.data).length ?? null, warnings, coverage, rows, availableDailyRows,
  };
}

try {
  const result = await audit(process.argv.slice(2));
  console.log(JSON.stringify(result, null, 2));
  if (result.warnings.length) process.exitCode = 2;
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
