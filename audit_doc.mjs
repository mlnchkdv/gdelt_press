import { readFile } from "node:fs/promises";
import { attestMatchedRequests, compareDailyTone } from "./cloudflare/research/assets/comparison.mjs";

const required = ["ArtList", "TimelineSourceCountry", "TimelineTone", "TimelineVolRaw"];
const countries = ["Azerbaijan", "Armenia", "Belarus", "Kyrgyzstan", "Kazakhstan", "Moldova", "Tajikistan", "Turkmenistan", "Uzbekistan"];
const cis9 = "AJ,AM,BO,KG,KZ,MD,TI,TX,UZ";

async function audit(paths) {
  if (paths.length !== required.length) throw new Error(`Укажите четыре выгрузки JSON: ${required.join(", ")}.`);
  const results = await Promise.all(paths.map(async path => JSON.parse(await readFile(path, "utf8"))));
  const byMode = new Map(results.map(result => [result.request?.mode, result]));
  if (required.some(mode => !byMode.has(mode))) throw new Error("Выгрузки должны охватывать все четыре режима DOC.");
  attestMatchedRequests(results);
  if (results.some(result => result.source !== "GDELT DOC 2.0 API" || result.country !== "CIS9"
    || !Array.isArray(result.countries) || [...result.countries].sort().join(",") !== cis9 || !result.id || !result.retrievedAt)) {
    throw new Error("Для проверки нужны полные ответы DOC для СНГ без России.");
  }
  const articles = byMode.get("ArtList").payload.articles;
  const series = byMode.get("TimelineSourceCountry").payload.timeline;
  const warnings = [];
  if (!articles.length) warnings.push("ArtList не содержит публикаций.");
  if (!series.some(row => row.data.some(point => Number.isFinite(point.value) && point.value > 0))) {
    warnings.push("TimelineSourceCountry не содержит положительных значений.");
  }
  for (const label of new Set([...articles.map(article => article.sourcecountry), ...series.map(row => row.series)])) {
    if (!countries.includes(label)) warnings.push(`Проверьте метку страны GDELT: ${label || "(пустая)"}.`);
  }
  if (byMode.get("ArtList").status === "capped") warnings.push("ArtList ограничен объёмом выдачи.");
  const rows = compareDailyTone(byMode.get("TimelineTone"), byMode.get("TimelineVolRaw"));
  if (!rows.some(row => row.count > 0 && row.rawTone !== null)) warnings.push("Нет дней с совпадениями и известным тоном.");
  if (rows.some(row => row.count === null || (row.count > 0 && row.rawTone === null)
    || (row.count === 0 && row.rawTone !== null && row.rawTone !== 0))) warnings.push("Есть дни с пропусками или несогласованными значениями.");
  const evidence = results.map(({ id, retrievedAt, cached, request }) => ({ mode: request.mode, id, retrievedAt, cached }));
  return { query: results[0].request.query, evidence, articleRows: articles.length, countrySeries: series.length, warnings, rows };
}

try {
  const result = await audit(process.argv.slice(2));
  console.log(JSON.stringify(result, null, 2));
  if (result.warnings.length) process.exitCode = 2;
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
