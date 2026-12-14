const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const { setTimeout: pause } = require("node:timers/promises");
const tools = process.env.GDELT_TEST_MODULES;
const { Miniflare } = require(tools ? path.join(tools, "miniflare") : "miniflare");
const { build } = require(tools ? path.join(tools, "esbuild") : "esbuild");

const key = "A".repeat(43);
const iso = ago => new Date(Date.now() - ago * 86_400_000).toISOString().slice(0, 10);
const input = { topic: "ii-11", profile: "mentions", mode: "TimelineTone", country: "CIS9",
  start: iso(10), end: iso(4) };
const bundle = build({
  entryPoints: [path.resolve(__dirname, "../cloudflare/research/worker.js")],
  bundle: true, write: false, format: "esm", external: ["cloudflare:workers"],
}).then(result => result.outputFiles[0].text);

async function worker(t, outboundService) {
  const mf = new Miniflare({
    cf: false,
    workers: [{
      config: {
        name: "doc-fixture", compatibilityDate: "2026-11-01",
        manifest: { mainModule: "worker.mjs", modulesRoot: process.cwd(),
          modules: { "worker.mjs": { type: "esm", contents: await bundle } } },
        env: {
          GDELT_RESEARCH_KEY: { type: "text", value: key },
          DOC: { type: "durable-object", worker: "doc-fixture", exportName: "GdeltDoc" },
        },
        exports: { GdeltDoc: { type: "durable-object", storage: "sqlite" } },
      },
      dev: { outboundService: { type: "fetcher", handler: outboundService } },
    }],
  });
  t.after(() => mf.dispose());
  const query = (data, token = key) => mf.dispatchFetch("http://local.test/api/doc", {
    method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(data),
  });
  query.cooldown = (token = key) => mf.dispatchFetch("http://local.test/api/doc/cooldown", {
    headers: { Authorization: `Bearer ${token}` },
  });
  return query;
}

test("upstream 429 pauses all uncached modes for Retry-After", async t => {
  let called = 0;
  const query = await worker(t, request => {
    const url = new URL(request.url);
    assert.equal(url.origin, "https://api.gdeltproject.org");
    assert.match(url.searchParams.get("query"), /sourcecountry:UZ/);
    assert.doesNotMatch(url.searchParams.get("query"), /sourcecountry:RS/);
    called++;
    return new Response(null, { status: 429, headers: { "Retry-After": "180" } });
  });
  assert.equal((await query(input, "B".repeat(43))).status, 401);
  assert.equal((await query.cooldown("B".repeat(43))).status, 401);
  assert.deepEqual(await (await query.cooldown()).json(), { retryAt: null, remainingSeconds: 0 });
  assert.equal((await query({ ...input, end: iso(0) })).status, 400);
  assert.equal(called, 0);
  const rejected = await query(input);
  assert.equal(rejected.status, 429);
  const body = await rejected.json();
  assert.equal(body.upstream.status, 429);
  assert.ok(Number(rejected.headers.get("Retry-After")) >= 179);
  const pending = await query({ ...input, mode: "ArtList" });
  assert.equal(pending.status, 429);
  assert.equal((await pending.json()).upstream, undefined);
  const cooldown = await (await query.cooldown()).json();
  assert.equal(cooldown.retryAt, body.retryAt);
  assert.ok(cooldown.remainingSeconds >= 179);
  assert.equal(called, 1);
});

test("accepts a provider response after the former 18-second timeout", { timeout: 28_000 }, async t => {
  const query = await worker(t, async () => {
    await pause(18_500);
    return Response.json({ articles: [{ title: "Fixture", url: "https://example.org/sample" }] });
  });
  const response = await query({ ...input, mode: "ArtList" });
  assert.equal(response.status, 200, await response.clone().text());
  assert.equal((await response.json()).payload.articles.length, 1);
});

test("the cache avoids repeated calls and the lease serializes concurrent modes", async t => {
  let called = 0;
  let started;
  let finish;
  const entered = new Promise(resolve => { started = resolve; });
  const release = new Promise(resolve => { finish = resolve; });
  const query = await worker(t, async () => {
    called++;
    started();
    await release;
    return Response.json({ query_details: { date_resolution: "day" }, timeline: [{ series: "Tone",
      data: [{ date: iso(8).replaceAll("-", "") + "T000000Z", value: -0.4 }] }] });
  });
  const first = query(input);
  await Promise.race([entered, first.then(response => { throw new Error(`Unexpected early HTTP ${response.status}`); })]);
  try {
    assert.equal((await query({ ...input, mode: "TimelineVolRaw" })).status, 429);
  } finally {
    finish();
  }
  const original = await (await first).json();
  assert.equal(original.cached, false);
  const cached = await (await query(input)).json();
  assert.equal(cached.cached, true);
  assert.equal(cached.id, original.id);
  assert.deepEqual(cached.payload, original.payload);
  assert.equal((await query({ ...input, mode: "TimelineSourceCountry" })).status, 429);
  assert.equal(called, 1);
});

test("invalid upstream JSON is a provider error rather than an empty dataset", async t => {
  const query = await worker(t, () => new Response("invalid query", { status: 200 }));
  const failed = await query(input);
  assert.equal(failed.status, 502);
  assert.equal((await failed.json()).upstream.kind, "invalid-json");
});
