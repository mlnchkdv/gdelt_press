const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { setTimeout: pause } = require("node:timers/promises");

const site = "https://gdelt-press.pages.dev";
const modes = ["TimelineSourceCountry", "ArtList", "TimelineTone", "TimelineVolRaw"];
const expected = ["AJ", "AM", "BO", "KG", "KZ", "MD", "TI", "TX", "UZ"];
const topic = "ii-11";
const profile = "mentions";
const originPath = "/research/api/doc";

async function waitUntil(deadline) {
  while (Date.now() < deadline) {
    await pause(Math.min(deadline - Date.now(), 30_000));
  }
}

async function saveDownload(page, selector, target) {
  const [file] = await Promise.all([
    page.waitForEvent("download"), page.locator(selector).click(),
  ]);
  await file.saveAs(target);
}

async function waitForServerPause(page, key, journal, saveJournal) {
  for (;;) {
    const cooldown = await page.evaluate(async access => {
      const result = await fetch("/research/api/doc/cooldown", { headers: { Authorization: `Bearer ${access}` } });
      return { status: result.status, body: await result.json().catch(() => null) };
    }, key);
    if (cooldown.status === 404) return;
    if (cooldown.status !== 200 || !Number.isSafeInteger(cooldown.body?.remainingSeconds)
      || cooldown.body.remainingSeconds < 0) throw new Error("Не удалось проверить паузу исследовательского сервера.");
    journal.cooldown = cooldown.body;
    await saveJournal();
    if (!cooldown.body.remainingSeconds) return;
    console.log(`Пауза DOC до ${cooldown.body.retryAt}.`);
    await waitUntil(Date.now() + (cooldown.body.remainingSeconds + 1) * 1000);
  }
}

function observation(response, body, mode) {
  return {
    mode, observedAt: new Date().toISOString(), responseDate: response.headers().date ?? null,
    httpStatus: response.status(), retryAfterSeconds: Number(response.headers()["retry-after"]) || null,
    retryAt: body?.retryAt ?? null, upstream: body?.upstream ?? null,
    cached: body?.cached ?? null, resultId: body?.id ?? null, retrievedAt: body?.retrievedAt ?? null,
    articleRows: body?.payload?.articles?.length ?? null,
    timelines: body?.payload?.timeline?.length ?? null,
    timelinePoints: body?.payload?.timeline?.reduce((sum, row) => sum + row.data.length, 0) ?? null,
  };
}

function checkExtraction(body, mode, start, end) {
  assert.equal(body?.source, "GDELT DOC 2.0 API");
  assert.equal(body.country, "CIS9");
  assert.deepEqual([...body.countries].sort(), expected);
  assert.equal(body.topic, topic);
  assert.equal(body.profile, profile);
  assert.equal(body.request.mode, mode);
  assert.equal(body.request.startdatetime, start.replaceAll("-", "") + "000000");
  assert.equal(body.request.enddatetime, end.replaceAll("-", "") + "235959");
}

async function main() {
  const [start, end, output, after] = process.argv.slice(2);
  const firstMode = process.env.GDELT_AUDIT_FIRST_MODE || modes[0];
  if (!modes.includes(firstMode)) throw new Error("Неизвестный режим GDELT_AUDIT_FIRST_MODE.");
  const skipped = (process.env.GDELT_AUDIT_SKIP_MODES || "").split(",").map(mode => mode.trim()).filter(Boolean);
  if (skipped.some(mode => !modes.includes(mode)) || skipped.includes(firstMode)) {
    throw new Error("GDELT_AUDIT_SKIP_MODES должен содержать названия остальных режимов DOC через запятую.");
  }
  const order = [firstMode, ...modes.filter(mode => mode !== firstMode && !skipped.includes(mode))];
  const date = /^\d{4}-\d{2}-\d{2}$/;
  if (!date.test(start ?? "") || !date.test(end ?? "") || start > end || !output
    || (after && (!after.endsWith("Z") || !Number.isFinite(Date.parse(after))))) {
    throw new Error("Укажите начало и конец в формате YYYY-MM-DD, новый каталог и при необходимости срок паузы в UTC.");
  }
  const key = process.env.GDELT_RESEARCH_KEY;
  if (!/^[a-zA-Z0-9_-]{43}$/.test(key ?? "")) throw new Error("Для запуска нужен GDELT_RESEARCH_KEY.");
  const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
  await fs.mkdir(output);
  const journal = { site, topic, profile, country: "CIS9", start, end, order, notBefore: after ?? null, observations: [] };
  const saveJournal = () => fs.writeFile(path.join(output, "journal.json"), JSON.stringify(journal, null, 2) + "\n");
  await saveJournal();
  if (after) await waitUntil(Date.parse(after));
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage({ acceptDownloads: true });
    await page.goto(site + "/research/");
    assert.equal(new URL(page.url()).origin, site);
    await waitForServerPause(page, key, journal, saveJournal);
    await page.waitForFunction(() => document.getElementById("topic").options.length === 96);
    await page.locator("#access-key").fill(key);
    await page.locator("#topic").selectOption(topic);
    await page.locator("#profile").selectOption(profile);
    await page.locator("#country").selectOption("CIS9");
    await page.locator("#start").fill(start);
    await page.locator("#end").fill(end);
    let toneReady = false;
    for (const mode of order) {
      if (journal.observations.length) await pause(35_000);
      const pair = mode === "TimelineVolRaw" && toneReady;
      if (!pair) await page.locator("#mode").selectOption(mode);
      const button = pair ? page.locator("#compare-tone") : page.getByRole("button", { name: "Запустить запрос" });
      const [response] = await Promise.all([
        page.waitForResponse(response => response.url() === site + originPath
          && response.request().method() === "POST", { timeout: 65_000 }),
        button.click(),
      ]);
      const body = await response.json().catch(() => null);
      const entry = observation(response, body, mode);
      journal.observations.push(entry);
      await saveJournal();
      console.log(JSON.stringify(entry));
      if (!response.ok()) {
        await fs.writeFile(path.join(output, mode + ".error.json"), JSON.stringify({ ...entry, error: body?.error ?? null }, null, 2));
        process.exitCode = 2;
        if (entry.httpStatus === 429 || entry.httpStatus === 503 || entry.retryAfterSeconds) return;
        continue;
      }
      checkExtraction(body, mode, start, end);
      await page.waitForFunction(() => !document.getElementById("parameters").disabled);
      const result = path.join(output, mode + ".json");
      if (pair) {
        const combined = path.join(output, "tone-by-day.json");
        await saveDownload(page, "#export-paired-json", combined);
        const extracted = JSON.parse(await fs.readFile(combined, "utf8"));
        assert.deepEqual(extracted.volume, body);
        await fs.writeFile(result, JSON.stringify(body, null, 2) + "\n");
        if (extracted.rows) await saveDownload(page, "#export-paired-csv", path.join(output, "tone-by-day.csv"));
        else process.exitCode = 2;
      } else {
        await saveDownload(page, "#export-json", result);
        assert.deepEqual(JSON.parse(await fs.readFile(result, "utf8")), body);
        await saveDownload(page, "#export-csv", path.join(output, mode + ".csv"));
        if (mode === "TimelineTone") toneReady = true;
      }
    }
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  const key = process.env.GDELT_RESEARCH_KEY;
  const message = String(error.message);
  console.error(key ? message.replaceAll(key, "[redacted]") : message);
  process.exitCode = 1;
});
