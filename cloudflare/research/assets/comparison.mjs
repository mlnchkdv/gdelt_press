const day = 86_400_000;

export function attestMatchedRequests(results) {
  const [first, ...others] = results;
  const fields = ["query", "startdatetime", "enddatetime"];
  if (others.some(result => result.source !== first.source || result.topic !== first.topic
    || result.profile !== first.profile || result.country !== first.country
    || result.registryVersion !== first.registryVersion || fields.some(key => result.request[key] !== first.request[key]))) {
    throw new Error("Ответы получены с разными параметрами запроса.");
  }
}

function points(result) {
  if (result.payload.timeline.length > 1) throw new Error("В ответе несколько рядов для одного показателя.");
  const map = new Map();
  for (const point of result.payload.timeline[0]?.data ?? []) {
    if (!/^\d{8}T000000Z$/.test(point.date) || map.has(point.date)) {
      throw new Error("Ряд содержит повторную или недневную дату.");
    }
    map.set(point.date, point);
  }
  return map;
}

function bounds(request) {
  return ["startdatetime", "enddatetime"].map(field => {
    const value = request[field];
    if (!/^\d{14}$/.test(value)) throw new Error("В ответе отсутствует период запроса.");
    return Date.parse(value.replace(/^(\d{4})(\d{2})(\d{2}).*$/, "$1-$2-$3T00:00:00Z"));
  });
}

export function compareDailyTone(tone, volume) {
  attestMatchedRequests([tone, volume]);
  if (tone.request.mode !== "TimelineTone" || volume.request.mode !== "TimelineVolRaw") {
    throw new Error("Для сверки нужны ответы с тональностью и числом публикаций.");
  }
  if ([tone, volume].some(result => result.payload.query_details?.date_resolution !== "day")) {
    throw new Error("GDELT не вернул оба ряда с дневным шагом. Попробуйте более длительный период.");
  }
  return collectDailyValues(tone, volume);
}

export function collectDailyValues(tone, volume) {
  const [start, end] = bounds((tone ?? volume).request);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start || end - start >= 31 * day) {
    throw new Error("В ответе неверно указан период.");
  }
  const tones = tone ? points(tone) : new Map();
  const volumes = volume ? points(volume) : new Map();
  const rows = [];
  for (let stamp = start; stamp <= end; stamp += day) {
    const date = new Date(stamp).toISOString().slice(0, 10);
    const key = date.replaceAll("-", "") + "T000000Z";
    const rawTone = tones.get(key)?.value ?? null;
    const count = volumes.get(key)?.value ?? null;
    const norm = volumes.get(key)?.norm ?? null;
    if (count !== null && (!Number.isSafeInteger(count) || count < 0)) {
      throw new Error("Ряд числа публикаций содержит недопустимое значение.");
    }
    let status = "Тон для дня с публикациями";
    if (count === null) status = "Нет данных о числе публикаций";
    else if (count === 0 && rawTone !== null && rawTone !== 0) status = "Несогласованные ответы GDELT";
    else if (count === 0) status = "Нет совпадений";
    else if (rawTone === null) status = "Нет значения тональности";
    else if (rawTone === 0) status = "Нулевой средний тон";
    rows.push({ date, count, norm, rawTone, interpretableTone: count > 0 ? rawTone : null, status });
    tones.delete(key);
    volumes.delete(key);
  }
  if (tones.size || volumes.size) throw new Error("Ответ содержит даты за пределами запрошенного периода.");
  return rows;
}
