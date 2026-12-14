import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { compareDailyTone } from "../cloudflare/research/assets/comparison.mjs";

const base = { source: "GDELT DOC 2.0 API", topic: "ii-11", country: "CIS9", profile: "mentions", registryVersion: "fixture" };
const response = (mode, values) => ({
  ...base,
  request: { mode, query: "example", startdatetime: "20261201000000", enddatetime: "20261204235959" },
  payload: { query_details: { date_resolution: "day" }, timeline: [{ data: values }] },
});
const point = (day, value, norm) => ({ date: `2026120${day}T000000Z`, value, norm });

test("keeps absent days, neutral matches and zero volumes separate", () => {
  const tone = response("TimelineTone", [point(1, 0), point(2, 0), point(3, -1)]);
  const volume = response("TimelineVolRaw", [point(1, 3, 100), point(2, 0, 120), point(4, 1, 99)]);
  const rows = compareDailyTone(tone, volume);
  assert.deepEqual(rows.map(row => row.interpretableTone), [0, null, null, null]);
  assert.deepEqual(rows.map(row => row.count), [3, 0, null, 1]);
  assert.deepEqual(rows.map(row => row.status), ["Нулевой средний тон", "Нет совпадений",
    "Нет данных о числе публикаций", "Нет значения тональности"]);
  assert.equal(rows[2].rawTone, -1);
  assert.equal(rows[1].norm, 120);
});

test("rejects changed parameters, duplicate times and non-daily results", () => {
  const tone = response("TimelineTone", []);
  const volume = response("TimelineVolRaw", [point(1, 3), point(1, 3)]);
  assert.throws(() => compareDailyTone(tone, { ...volume, country: "KZ" }), /разными параметрами/);
  assert.throws(() => compareDailyTone(tone, volume), /повторную/);
  volume.payload.query_details.date_resolution = "hour";
  assert.throws(() => compareDailyTone(tone, volume), /дневным шагом/);
});

test("audit reports unqueried modes without dropping an available daily comparison", async t => {
  const output = await mkdtemp(join(tmpdir(), "gdelt-audit-fixture-"));
  t.after(() => rm(output, { recursive: true, force: true }));
  const script = fileURLToPath(new URL("../audit_doc.mjs", import.meta.url));
  const tone = response("TimelineTone", [point(1, 0), point(2, 0)]);
  const volume = response("TimelineVolRaw", [point(1, 3, 100), point(2, 0, 120)]);
  const valid = (result, id) => ({ ...result, id, retrievedAt: "2026-12-13T12:00:00Z",
    countries: ["AJ", "AM", "BO", "KG", "KZ", "MD", "TI", "TX", "UZ"] });
  const toneFile = join(output, "tone.json");
  const volumeFile = join(output, "volume.json");
  const articlesFile = join(output, "articles.json");
  await writeFile(toneFile, JSON.stringify(valid(tone, "tone-fixture")));
  await writeFile(volumeFile, JSON.stringify(valid(volume, "volume-fixture")));
  const article = { url: "https://example.org/article", sourcecountry: "Uzbekistan", seendate: "20261201T103000Z" };
  await writeFile(articlesFile, JSON.stringify(valid({
    ...response("ArtList", []), payload: { articles: [article, article] },
  }, "articles-fixture")));

  const toneOnly = spawnSync(process.execPath, [script, toneFile], { encoding: "utf8" });
  assert.equal(toneOnly.status, 2, toneOnly.stderr);
  const only = JSON.parse(toneOnly.stdout);
  assert.equal(only.tonePoints, 2);
  assert.equal(only.rows, null);
  assert.deepEqual(only.availableDailyRows.map(row => row.rawTone), [0, 0, null, null]);
  assert.ok(only.availableDailyRows.every(row => row.count === null && row.interpretableTone === null));
  assert.equal(only.countrySeries, null);
  assert.equal(only.articleRows, null);

  const paired = spawnSync(process.execPath, [script, toneFile, volumeFile], { encoding: "utf8" });
  assert.equal(paired.status, 2, paired.stderr);
  const result = JSON.parse(paired.stdout);
  assert.deepEqual(result.missing, ["ArtList", "TimelineSourceCountry"]);
  assert.equal(result.coverage.daysWithoutVolume, 2);
  assert.equal(result.coverage.matchedPublicationsOnReportedDays, 3);
  assert.equal(result.coverage.positiveVolumeDaysWithZeroTone, 1);
  assert.equal(result.availableDailyRows, null);

  const withArticles = spawnSync(process.execPath, [script, articlesFile, toneFile], { encoding: "utf8" });
  assert.equal(withArticles.status, 2, withArticles.stderr);
  assert.deepEqual(JSON.parse(withArticles.stdout).articleDays, [
    { date: "2026-12-01", artListUniqueUrls: 1, rawTone: 0, timelineVolRawCount: null },
  ]);
});
