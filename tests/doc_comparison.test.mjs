import test from "node:test";
import assert from "node:assert/strict";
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
