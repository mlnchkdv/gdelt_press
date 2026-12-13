"""Reconcile archive URLs, linked originals and publication groups."""

import argparse
import hashlib
import json
import re
import time
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile

from gdelt_http import retry_after, utc_now, write_json
from research import normalize_url
from research_audit import EVIDENCE, read_member, table
from research_followup import DATA, order
from selection_quality import count_interval

SIZE = 40
AGGREGATOR = "yam.md"
DELAY = 2
LIMIT = 2 * 1024 * 1024
CONTROL = "moldova-link-audit.json"


class OriginalLink(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = None
        self.matches = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.active = (dict(attrs).get("href", ""), [])

    def handle_data(self, data):
        if self.active:
            self.active[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.active:
            href, text = self.active
            phrase = re.sub(r"\s+", " ", " ".join(text)).casefold().replace("ş", "ș")
            if "citește toată știrea" in phrase and href:
                self.matches.append(href)
            self.active = None


def original_link(body, page):
    parser = OriginalLink()
    parser.feed(body)
    links = set()
    for href in parser.matches:
        target = urljoin(page, href)
        parts = urlsplit(target)
        if parts.scheme in ("http", "https") and parts.hostname and not parts.username:
            if parts.hostname != AGGREGATOR and not parts.hostname.endswith("." + AGGREGATOR):
                links.add(target)
    return next(iter(links)) if len(links) == 1 else ""


def is_aggregator(url):
    domain = urlsplit(normalize_url(url)).hostname or ""
    return domain == AGGREGATOR or domain.endswith("." + AGGREGATOR)


def strata(index):
    base = [r for r in index["rows"] if r["country"] == "MD" and r["publisher"] == AGGREGATOR]
    selection = sorted(base, key=lambda a: order("yam-link-check", a["id"]))[:SIZE]
    return {"population": len(base), "rows": selection}


def probe(folder, index):
    path = folder / CONTROL
    design = strata(index)
    log = json.loads(path.read_bytes()) if path.is_file() else {"design": design, "rows": {}, "not_before": 0}
    if log["design"] != design:
        raise ValueError("Исходная выборка ссылок изменилась")
    for row in design["rows"]:
        if row["id"] in log["rows"]:
            continue
        pause = log["not_before"] - time.time()
        if pause > 60:
            break
        if pause > 0:
            time.sleep(pause)
        item = {"id": row["id"], "archive_url": row["url"], "original_url": "", "fetched_utc": utc_now()}
        cool = 0
        try:
            if not is_aggregator(row["url"]):
                raise ValueError("Выбранный архивный URL находится на другом домене")
            request = Request(row["url"], headers={"User-Agent": "Historical Memory Research"})
            with urlopen(request, timeout=14) as response:
                data = response.read(LIMIT + 1)
                if len(data) > LIMIT:
                    raise ValueError("Ограничение размера страницы")
                item.update(http=response.status, sha256=hashlib.sha256(data).hexdigest(),
                            original_url=original_link(data.decode("utf-8", "replace"), response.geturl()))
                item["status"] = "linked" if item["original_url"] else "no_link"
        except HTTPError as exc:
            cool = retry_after(exc.headers.get("Retry-After"), 120) if exc.code in (429, 503) else 0
            item.update(status="http_error", http=exc.code)
            exc.close()
        except (URLError, ValueError, TimeoutError) as exc:
            item.update(status="unavailable", http=None, error=str(exc))
        log["rows"][row["id"]] = item
        log["not_before"] = time.time() + max(DELAY, cool)
        write_json(path, log)
        if len(log["rows"]) % 8 == 1 or item["status"] != "linked":
            print(len(log["rows"]), item["status"], item.get("http"), flush=True)
        if cool:
            break


def route_rows(source, validation):
    rows = {}
    old = read_member(source, "cis-fulltext-review.json")
    focused = read_member(source, "cis-memory-search.json")
    for r in old["rows"] + focused["rows"] + validation["stability"]["text_cases"]:
        item = rows.setdefault(r["id"], {})
        item.update({k: r[k] for k in ("category", "read_url", "duplicate_of", "case_group", "published") if r.get(k)})
        if r.get("group"):
            item["case_group"] = r["group"]
    return rows


def build(folder, index, evidence, validation):
    old = route_rows(evidence, validation)
    catalog = {r["id"]: r for r in table(evidence, "articles.csv")}
    notes = {r["id"]: r for r in validation["quality"]["rows"]}
    source = json.loads((folder / CONTROL).read_bytes())
    design = strata(index)
    if design != source["design"]:
        raise ValueError("Журнал агрегатора относится к другой рамке")
    verified_links = {r["id"]: r["original_url"] for r in source["rows"].values() if r["original_url"]}
    result = []
    for row in index["rows"]:
        key, url = row["id"], row["url"]
        known = old.get(key, {})
        review = notes.get(key, {})
        links = [origin for origin in (known.get("read_url"), review.get("read_url"), verified_links.get(key))
                 if origin and normalize_url(origin) and not is_aggregator(origin)]
        if links:
            original = links[0]
            method = "reviewed" if known.get("read_url") or review.get("read_url") else "verified_outbound"
        elif not is_aggregator(url):
            original, method = url, "direct_archive"
        else:
            original, method = "", "unresolved_aggregator"
        canonical = normalize_url(original) if original else ""
        group = known.get("duplicate_of") or known.get("case_group") or validation["stability"]["story_assignment"].get(key, key)
        result.append({"id": key, "country": row["country"], "day": row["day"], "archive_url": url,
                       "archive_publisher": row["publisher"], "original_url": original, "canonical_url": canonical,
                       "original_publisher": urlsplit(canonical).hostname or "", "method": method,
                       "story": group, "manual_story": bool(known.get("duplicate_of") or known.get("case_group")),
                       "catalog": key in catalog,
                       "revised": bool(review.get("catalog") or review.get("focused") or review.get("revision"))})
    by_canonical = {}
    for row in sorted(result, key=lambda a: (not a["manual_story"], a["id"])):
        if row["canonical_url"]:
            row["story"] = by_canonical.setdefault(row["canonical_url"], row["story"])
    summaries = []
    for country in ("CIS9", *sorted({r["country"] for r in result})):
        base = [r for r in result if country == "CIS9" or r["country"] == country]
        for flag in ("catalog", "revised"):
            hits = [r for r in base if r[flag]]
            lower = len({r["canonical_url"] for r in base if r["canonical_url"]})
            unresolved = sum(not r["canonical_url"] for r in base)
            hit_orig = len({r["canonical_url"] for r in hits if r["canonical_url"]})
            hit_uncertain = sum(not r["canonical_url"] for r in hits)
            stories = len({r["story"] for r in hits})
            summaries.append({"country": country, "route": flag, "archive_candidates": len(hits), "archive_baseline": len(base),
                              "known_originals": hit_orig, "unresolved_candidates": hit_uncertain, "known_base_originals": lower,
                              "base_originals_max": lower + unresolved, "unresolved_base": unresolved,
                              "stories": stories, "stories_per_10000_archive_urls": 10000 * stories / len(base),
                              "originals_per_10000_interval": [10000 * hit_orig / (lower + unresolved),
                                                             10000 * (hit_orig + hit_uncertain) /
                                                             (lower + hit_uncertain)] if lower else None})
    draws = [source["rows"].get(r["id"], {"status": "not_fetched"}) for r in design["rows"]]
    known = sum(r["status"] == "linked" for r in draws)
    domains = Counter(urlsplit(normalize_url(r["original_url"])).hostname for r in draws if r["status"] == "linked")
    lower = count_interval(design["population"], len(draws), known, .025, False)
    uncertain = sum(r["status"] not in ("linked", "no_link") for r in draws)
    upper = count_interval(design["population"], len(draws), known + uncertain, .025, True)
    return {"run_id": index["run_id"], "summary": summaries, "rows": result,
            "moldova": {"sample": len(draws), "linked": known, "population": design["population"],
                         "known_link_population_95": [lower, upper], "linked_publishers": dict(domains),
                         "status": dict(Counter(r["status"] for r in draws)), "journal": source["rows"]}}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--index", type=Path, required=True)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    index = json.loads(args.index.read_bytes())
    if args.output:
        with ZipFile(args.data / EVIDENCE) as archive:
            write_json(args.output, build(args.data, index, archive, read_member(archive, "research-validation.json")))
    else:
        probe(args.data, index)
