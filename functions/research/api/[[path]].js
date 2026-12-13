export async function onRequest({ request, env }) {
  if (!env.GDELT_RESEARCH) {
    return Response.json({ error: "Исследовательский сервер временно недоступен." }, {
      status: 503, headers: { "Cache-Control": "no-store" },
    });
  }
  const downstream = new URL(request.url);
  downstream.pathname = downstream.pathname.slice("/research".length);
  return env.GDELT_RESEARCH.fetch(new Request(downstream, request));
}
