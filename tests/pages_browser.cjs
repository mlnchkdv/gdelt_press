const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const fs = require("node:fs/promises");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const base = new URL(process.argv[2] || "http://127.0.0.1:8765");
const start = "2026-11-16";
const end = "2026-12-12";
const countries = { KZ: "Казахстан", UZ: "Узбекистан" };
const modes = { ArtList: "Публикации", TimelineSourceCountry: "Ряды по странам источника",
  TimelineVolRaw: "Число публикаций", TimelineTone: "Средняя тональность" };
const catalog = {
  topics: [{ id: "ii-11", title: "Ислам Каримов", profiles: ["mentions"] }],
  profiles: { mentions: "Упоминания темы" }, countries, modes,
  limits: { hourly: 20, daily: 100 }, dates: { min: start, max: end, suggested: start },
};

function fixture(input, resultIndex) {
  const point = (day, value, norm) => ({ date: `202611${day}T000000Z`, value, norm });
  const timeline = (series, data) => ({ query_details: { date_resolution: "day" }, timeline: [{ series, data }] });
  const payloads = {
    ArtList: { articles: [{ title: "Контрольная публикация", url: "https://example.org/article", domain: "example.org",
      sourcecountry: "Uzbekistan", language: "Russian", seendate: "20261116T000000Z" }] },
    TimelineSourceCountry: timeline("Uzbekistan", [point(16, 1.5)]),
    TimelineTone: timeline("Tone", [point(16, 0), point(17, 0)]),
    TimelineVolRaw: timeline("Volume Intensity", [point(16, 2, 120), point(17, 0, 118)]),
  };
  return {
    source: "GDELT DOC 2.0 API", status: "ok", id: "test-" + resultIndex,
    retrievedAt: "2026-12-13T12:00:00Z", cached: true, country: input.country, topic: input.topic,
    profile: input.profile, request: { mode: input.mode, query: "fixture same query",
      startdatetime: input.start.replaceAll("-", "") + "000000", enddatetime: input.end.replaceAll("-", "") + "235959" },
    registryVersion: "fixture", payload: payloads[input.mode],
  };
}

async function downloaded(page, selector) {
  const [file] = await Promise.all([page.waitForEvent("download"), page.locator(selector).click()]);
  return fs.readFile(await file.path(), "utf8");
}

async function checkWidth(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
}

async function checkCollection(page) {
  const date = "2026-12-11";
  const summary = { pairs: 8, cis9_candidates: 3 };
  const content = "\uFEFFДата,Карточка,Страна,База,Совпадения,Доля,Тон n,Тон\r\n"
    + `${date},ii-11,CIS9,399,3,0.75,3,-0.01\r\n`;
  const sha256 = createHash("sha256").update(content).digest("hex");
  const name = `${date}-${sha256.slice(0, 12)}.csv`;
  const routes = {
    "/mlnchkdv/gdelt_press/gkg-collection/status.json": {
      schema: 1, days: [], completed_days: 0, continuous: true,
      last_complete_day: date, last_run_utc: date + "T05:27:00Z", last_scheduled_utc: date + "T05:27:00Z",
      expected_pairs: 8, expected_files: 16,
      extra_days: [{ day: date, pairs: 8, files: 16, state: "complete", summary, csv: { name, sha256 } }],
    },
    [`/mlnchkdv/gdelt_press/gkg-collection/days/${date}.json`]: {
      source: "GDELT GKG 2.1", day_utc: date, summary, inputs_sha256: "a".repeat(64),
      rows: [{ topic_id: "ii-11", country_fips: "CIS9", baseline_urls: 399, matched_urls: 3,
        share_pct: .75, tone_n: 3, tone_mean: -.01 }],
    },
  };
  let published = false;
  await page.route("https://raw.githubusercontent.com/**", route => {
    const url = new URL(route.request().url()).pathname;
    if (url === `/mlnchkdv/gdelt_press/gkg-collection/days/${name}`) {
      published = true;
      return route.fulfill({ contentType: "text/csv;charset=utf-8", headers: { "Access-Control-Allow-Origin": "*" }, body: content });
    }
    const json = routes[url];
    return json ? route.fulfill({ headers: { "Access-Control-Allow-Origin": "*" }, json }) : route.abort();
  });
  await page.goto(new URL("/collection/", base).href);
  const csv = await downloaded(page, "#collection-days button");
  assert.equal(csv, content);
  assert.equal(published, true);
  assert.ok(await page.getByRole("link", { name: `JSON за ${date}` }).isVisible());
  await checkWidth(page);
}

async function checkArchive(page) {
  await page.goto(new URL("/explore.html", base).href);
  await page.locator("#app").waitFor();
  const ready = () => page.waitForFunction(() => !document.querySelector("#download-series").disabled
    && document.querySelector("#app").getAttribute("aria-busy") !== "true");
  await ready();
  await page.locator("#country").selectOption("CIS9");
  await ready();
  await page.locator("#metric").selectOption("tone");
  await ready();
  await page.locator("#download-series").focus();
  const [file] = await Promise.all([page.waitForEvent("download"), page.keyboard.press("Enter")]);
  const csv = await fs.readFile(await file.path(), "utf8");
  assert.ok(csv.length > 150 && csv.includes("CIS9"));
  assert.equal(new URL(page.url()).searchParams.get("country"), "CIS9");
  await checkWidth(page);
  await page.goto(new URL("/about.html#cite", base).href);
  await page.locator("#cite").waitFor();
  await page.getByRole("link", { name: "Скачать текст для цитирования" }).focus();
  const [citation] = await Promise.all([page.waitForEvent("download"), page.keyboard.press("Enter")]);
  const manifest = await (await page.request.get(new URL("/release.json", base).href)).json();
  assert.match(await fs.readFile(await citation.path(), "utf8"), new RegExp(manifest.edition));
  await page.goto(new URL("/report.html", base).href);
  await page.locator("#method").waitFor();
  const report = await page.request.get(new URL("/downloads/GDELT_Historical_Memory_Report.docx", base).href);
  assert.equal(report.status(), 200);
  assert.equal((await report.body()).subarray(0, 2).toString(), "PK");
}

async function checkResearch(page) {
  const inputs = [];
  let blocked = false;
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base.origin) return route.abort();
    if (url.pathname === "/research/api/catalog") return route.fulfill({ json: catalog });
    if (url.pathname !== "/research/api/doc") return route.continue();
    const input = route.request().postDataJSON();
    inputs.push(input);
    if (blocked) return route.fulfill({ status: 429, headers: {
      "Retry-After": "120", Date: new Date(Date.now() - 240_000).toUTCString(),
    }, json: { error: "Пауза GDELT.", retryAt: new Date(Date.now() - 120_000).toISOString() } });
    return route.fulfill({ json: fixture(input, inputs.length) });
  });
  await page.goto(new URL("/research/", base).href);
  await page.locator("#country").selectOption("CIS9");
  await page.locator("#access-key").fill("fixture-access-key");
  assert.equal(inputs.length, 0);
  const submit = page.getByRole("button", { name: "Запустить запрос" });
  for (const mode of ["ArtList", "TimelineSourceCountry", "TimelineTone"]) {
    await page.locator("#mode").selectOption(mode);
    await submit.focus();
    await page.keyboard.press("Enter");
    await page.waitForFunction(wanted => document.querySelector("#provenance").textContent.includes("СНГ без России")
      && document.querySelector("#data").textContent.includes(wanted),
    { ArtList: "Контрольная публикация", TimelineSourceCountry: "Uzbekistan", TimelineTone: "Tone" }[mode]);
    await checkWidth(page);
  }
  await page.locator("#country").selectOption("UZ");
  await page.locator("#start").fill("");
  await page.locator("#compare-tone").focus();
  await page.keyboard.press("Enter");
  await page.locator("#comparison-data").getByText("Нулевой средний тон", { exact: true }).waitFor();
  await page.locator("#comparison-data").getByText("Нет данных о числе публикаций", { exact: true }).first().waitFor();
  assert.deepEqual(inputs[3], { ...inputs[2], mode: "TimelineVolRaw" });
  const pairedCsv = await downloaded(page, "#export-paired-csv");
  const pairedJson = await downloaded(page, "#export-paired-json");
  assert.match(pairedCsv, /Число публикаций|Публикации по запросу/);
  assert.equal(JSON.parse(pairedJson).rows[0].interpretableTone, 0);
  assert.ok(!pairedCsv.includes("fixture-access-key") && !pairedJson.includes("fixture-access-key"));
  await page.locator("#start").fill(start);
  blocked = true;
  await submit.click();
  await page.getByText(/Пауза GDELT/).waitFor();
  assert.equal(await page.locator("#comparison").isVisible(), true);
  await submit.click();
  await page.getByText(/Повторите запрос через/).waitFor();
  assert.equal(inputs.length, 5);
}

(async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 }, acceptDownloads: true });
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      await checkArchive(page);
      await checkCollection(page);
      await checkResearch(page);
      assert.deepEqual(errors, []);
      await page.close();
      console.log(`Pages browser flow passed at ${width}px`);
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
