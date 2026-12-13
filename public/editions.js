// Find archived editions under the same site prefix on static and hosted deployments.
export async function versionedURL(url, edition) {
  const target = new URL(url, location.href);
  if (!/^(legacy-)?[0-9a-f]{20}$/.test(edition || "") || target.protocol === "file:") return null;
  const inside = /\/editions\/(?:legacy-)?[0-9a-f]{20}\//.exec(target.pathname);
  if (inside && inside[0] === `/editions/${edition}/`) return target;
  const base = inside ? target.pathname.slice(0, inside.index + 1) : target.pathname.replace(/[^/]*$/, "");
  const file = target.pathname.split("/").pop();
  try {
    const versions = await fetch(base + "editions/versions.json");
    if (!versions.ok || !(await versions.json()).includes(edition)) return null;
    target.pathname = base + `editions/${edition}/${file}`;
    return target;
  } catch {
    return null;
  }
}

export async function showPreviousLink(edition) {
  if (!edition) return;
  const url = await versionedURL(location.href, edition);
  if (!url) return;
  const link = document.getElementById("previous-edition");
  link.href = url.href;
  link.hidden = false;
}
