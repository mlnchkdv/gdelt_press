import { DurableObject } from "cloudflare:workers";
import { catalog, cooldownMs, endpoint, limits, settings, validatePayload } from "./doc.js";

const SECOND = 1000;
const HOUR = 3600 * SECOND;
const DAY = 24 * HOUR;
const MAX_RESPONSE = 1024 * 1024;
const FETCH_TIMEOUT = 45 * SECOND;
const ACTIVE_LEASE = FETCH_TIMEOUT + 15 * SECOND;
const CACHE_COUNT = 80;
const encoder = new TextEncoder();

function json(value, status = 200, headers = {}) {
  return Response.json(value, { status, headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", ...headers } });
}

function problem(message, status, retryAt = 0, upstream) {
  const body = upstream ? { error: message, upstream } : { error: message };
  if (!retryAt) return json(body, status);
  const seconds = Math.max(1, Math.ceil((retryAt - Date.now()) / SECOND));
  return json({ ...body, retryAt: new Date(retryAt).toISOString() }, status, { "Retry-After": String(seconds) });
}

async function boundedText(body, limit) {
  if (!body) throw new Error("Нет данных.");
  const stream = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let text = "";
  let size = 0;
  try {
    for (;;) {
      const { done, value } = await stream.read();
      if (done) return text + decoder.decode();
      size += value.byteLength;
      if (size > limit) throw new RangeError("Превышен допустимый размер ответа.");
      text += decoder.decode(value, { stream: true });
    }
  } catch (error) {
    await stream.cancel().catch(() => {});
    throw error;
  }
}

function authorized(request, secret) {
  const header = request.headers.get("Authorization") || "";
  if (!/^Bearer [a-zA-Z0-9_-]{43}$/.test(header)) return false;
  return crypto.subtle.timingSafeEqual(encoder.encode(header.slice(7)), encoder.encode(secret));
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const configured = /^[a-zA-Z0-9_-]{43}$/.test(env.GDELT_RESEARCH_KEY || "");
    if (url.pathname === "/api/healthz" && request.method === "GET") {
      return json({ ready: configured, service: "GDELT DOC 2.0", fetchTimeoutSeconds: FETCH_TIMEOUT / SECOND }, configured ? 200 : 503);
    }
    if (url.pathname === "/api/catalog" && request.method === "GET") return json(catalog());
    const checkingPause = url.pathname === "/api/doc/cooldown";
    if (url.pathname === "/api/doc" || checkingPause) {
      const method = checkingPause ? "GET" : "POST";
      if (request.method !== method) return problem(`Используйте ${method}.`, 405);
      if (!configured) return problem("Рабочая среда ещё не настроена.", 503);
      if (request.headers.has("Origin") && request.headers.get("Origin") !== url.origin) {
        return problem("Запрос разрешён только из рабочей среды.", 403);
      }
      if (!authorized(request, env.GDELT_RESEARCH_KEY)) return problem("Введите действующий ключ рабочей группы.", 401);
      if (checkingPause) return json(await env.DOC.getByName("global-doc-2").cooldownStatus());
      const type = request.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase();
      if (type !== "application/json") return problem("Ожидается application/json.", 415);
      let input;
      try {
        input = settings(JSON.parse(await boundedText(request.body, 4096)));
      } catch (error) {
        return problem(error instanceof SyntaxError ? "Параметры должны быть переданы в JSON." : error.message, 400);
      }
      // A single named object owns cache, in-flight lease, and quotas for every request.
      return env.DOC.getByName("global-doc-2").query(input);
    }
    return problem("Маршрут не найден.", 404);
  },
};

export class GdeltDoc extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.storage = ctx.storage;
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS attempts (started INTEGER PRIMARY KEY)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS gate (id INTEGER PRIMARY KEY, lease INTEGER NOT NULL, pause INTEGER NOT NULL, streak INTEGER NOT NULL)");
    this.sql.exec("INSERT OR IGNORE INTO gate (id, lease, pause, streak) VALUES (1, 0, 0, 0)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, created INTEGER NOT NULL, expires INTEGER NOT NULL, result TEXT NOT NULL)");
  }

  reserve(key, now) {
    return this.storage.transactionSync(() => {
      const cached = this.sql.exec("SELECT result FROM cache WHERE key = ? AND expires > ?", key, now).toArray()[0];
      if (cached) return { cached: JSON.parse(cached.result) };
      const gate = this.sql.exec("SELECT lease, pause, streak FROM gate WHERE id = 1").one();
      this.sql.exec("DELETE FROM attempts WHERE started <= ?", now - DAY);
      const daily = this.sql.exec("SELECT started FROM attempts ORDER BY started DESC").toArray();
      const hourly = daily.filter(row => row.started > now - HOUR);
      const ready = Math.max(gate.lease, gate.pause, (daily[0]?.started || 0) + limits.intervalSeconds * SECOND,
        daily.length >= limits.daily ? daily[limits.daily - 1].started + DAY : 0,
        hourly.length >= limits.hourly ? hourly[limits.hourly - 1].started + HOUR : 0);
      if (ready > now) return { ready };
      const lease = now + ACTIVE_LEASE;
      this.sql.exec("INSERT INTO attempts (started) VALUES (?)", now);
      this.sql.exec("UPDATE gate SET lease = ? WHERE id = 1", lease);
      return { lease, streak: gate.streak };
    });
  }

  cooldownStatus() {
    const now = Date.now();
    const { pause } = this.sql.exec("SELECT pause FROM gate WHERE id = 1").one();
    return { retryAt: pause > now ? new Date(pause).toISOString() : null,
      remainingSeconds: Math.max(0, Math.ceil((pause - now) / SECOND)) };
  }

  defer(reservation, upstream, message) {
    const streak = Math.min(reservation.streak + 1, 6);
    const now = Date.now();
    const until = now + cooldownMs(upstream.retryAfter, streak, now);
    this.sql.exec("UPDATE gate SET pause = ?, streak = ? WHERE id = 1 AND lease = ?", until, streak, reservation.lease);
    return problem(message, 429, until, upstream);
  }

  async query(input) {
    const now = Date.now();
    const key = JSON.stringify([input.topic, input.profile, input.country, input.registryVersion, input.params]);
    const reservation = this.reserve(key, now);
    if (reservation.cached) return json({ ...reservation.cached, cached: true });
    if (reservation.ready) return problem("Достигнут интервал или общий лимит запросов к GDELT.", 429, reservation.ready);
    const url = new URL(endpoint);
    url.search = new URLSearchParams(input.params).toString();
    let upstream;
    try {
      const response = await fetch(url, {
        redirect: "manual", signal: AbortSignal.timeout(FETCH_TIMEOUT), cache: "no-store",
        headers: { Accept: "application/json", "User-Agent": "Historical-Memory-Research/1.0 (+https://gdelt-press.pages.dev/)" },
      });
      upstream = { status: response.status, contentType: response.headers.get("Content-Type"), retryAfter: response.headers.get("Retry-After") };
      if (!response.ok) {
        response.body?.cancel().catch(() => {});
        if (response.status === 429 || (response.status === 503 && upstream.retryAfter)) {
          return this.defer(reservation, upstream, "GDELT попросил отложить запросы. Сервер выдержит паузу.");
        }
        return problem(`GDELT вернул HTTP ${response.status}.`, 502, 0, upstream);
      }
      const text = await boundedText(response.body, MAX_RESPONSE);
      let payload;
      try {
        payload = JSON.parse(text);
      } catch {
        const shortText = text.length <= 1500 && !/[<>]/.test(text) ? text.trim().replace(/\s+/g, " ") : "";
        if (/rate[ -]?limit|too many requests|limit requests|requests? every \d+ seconds/i.test(shortText)) {
          return this.defer(reservation, upstream, "GDELT сообщил об ограничении частоты. Сервер выдержит паузу.");
        }
        return problem("GDELT вернул ответ без JSON. Проверьте параметры запроса или повторите позже.", 502, 0, {
          ...upstream, kind: "invalid-json", description: shortText.slice(0, 240),
        });
      }
      if (!validatePayload(payload, input.mode)) return problem("GDELT вернул данные неожиданной структуры.", 502, 0, {
        ...upstream, kind: "invalid-schema", fields: Object.keys(payload ?? {}).slice(0, 10),
      });
      const count = input.mode === "ArtList" ? payload.articles.length : payload.timeline.reduce((sum, series) => sum + series.data.length, 0);
      const result = {
        id: crypto.randomUUID(), source: "GDELT DOC 2.0 API", request: input.params,
        topic: input.topic, title: input.title, profile: input.profile, country: input.country, countries: input.countries,
        registryVersion: input.registryVersion, retrievedAt: new Date().toISOString(), cached: false,
        status: !count ? "empty" : input.mode === "ArtList" && count >= limits.maxRecords ? "capped" : "ok", payload,
      };
      const finished = Date.now();
      this.storage.transactionSync(() => {
        this.sql.exec("DELETE FROM cache WHERE expires <= ?", finished);
        this.sql.exec("INSERT OR REPLACE INTO cache (key, created, expires, result) VALUES (?, ?, ?, ?)",
          key, finished, finished + (input.recent ? HOUR : 30 * DAY), JSON.stringify(result));
        this.sql.exec("DELETE FROM cache WHERE key IN (SELECT key FROM cache ORDER BY created DESC, key LIMIT -1 OFFSET ?)", CACHE_COUNT);
        this.sql.exec("UPDATE gate SET pause = 0, streak = 0 WHERE id = 1 AND lease = ?", reservation.lease);
      });
      return json(result);
    } catch (error) {
      const kind = error.name === "RangeError" ? "response-too-large" : error.name === "TimeoutError" ? "timeout" : "request-failed";
      if (kind === "timeout") {
        return problem(`GDELT не вернул полный ответ за ${FETCH_TIMEOUT / SECOND} с.`, 504, 0, { ...upstream, kind });
      }
      return problem("Не удалось получить ответ GDELT. Повторите запрос позже.", 502, 0, { ...upstream, kind });
    } finally {
      this.sql.exec("UPDATE gate SET lease = 0 WHERE id = 1 AND lease = ?", reservation.lease);
    }
  }
}
