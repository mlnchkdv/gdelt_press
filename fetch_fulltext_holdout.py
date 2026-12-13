"""Cache openly accessible publisher text for the registered review, one request per URL."""

import argparse
import concurrent.futures
import hashlib
import json
import re
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from gdelt_http import utc_now, write_json


CONTENT = ("[itemprop=articleBody]", ".entry-content", ".article-body", ".article__body", ".article_text",
           ".post-content", ".news-content", ".article-content", ".article__text", ".news_text",
           ".single-content", ".text-content", ".articleText", ".single-news-content", "article", "main")
EXCLUDED = ("header,footer,nav,aside,script,style,noscript,form,.related,.related-posts,.recommended,"
            ".advertisement,.social,.share,.share-buttons,.social-share,.comments,.comment-list,"
            ".sidebar,.recommended-posts,.read-also,.breadcrumbs,.newsletter,.ad")


def clean(value):
    return " ".join(str(value or "").split())


def extract(markup):
    soup = BeautifulSoup(markup, "lxml")
    title = clean(soup.h1.get_text(" ", strip=True)) if soup.h1 else ""
    dates = []
    for element in soup.select("meta[property*=published],meta[itemprop*=Published],meta[name*=date],time"):
        stamp = element.get("content") or element.get("datetime") or element.get_text(" ", strip=True)
        if stamp and stamp not in dates:
            dates.append(stamp)
    candidates = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            value = json.loads(script.string or "")
        except ValueError:
            continue
        nodes = value if isinstance(value, list) else value.get("@graph", [value]) if isinstance(value, dict) else []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("datePublished") and node["datePublished"] not in dates:
                dates.insert(0, node["datePublished"])
            body = node.get("articleBody")
            if isinstance(body, str) and body.strip():
                pieces = [clean(piece) for piece in re.split(r"\n+", body) if clean(piece)]
                candidates.append({"selector": "jsonld", "paragraphs": pieces})
    for node in soup.select(EXCLUDED):
        node.decompose()
    seen = {tuple(row["paragraphs"]) for row in candidates}
    for selector in (*CONTENT, "body"):
        for index, container in enumerate(soup.select(selector)[:4]):
            pieces = paragraphs(container)
            if pieces and tuple(pieces) not in seen:
                seen.add(tuple(pieces))
                candidates.append({"selector": f"{selector}/{index}", "paragraphs": pieces})
    return {"title": title, "date_candidates": dates, "candidates": candidates}


def paragraphs(container):
    points = {}
    for node in container.find_all(("p", "blockquote", "h2", "h3")):
        if node.find(("p", "blockquote", "h2", "h3")):
            continue
        idea = clean(node.get_text(" ", strip=True))
        if len(idea) < 22:
            continue
        links = sum(len(clean(anchor.get_text(" ", strip=True))) for anchor in node.find_all("a"))
        if links * 2 > len(idea):
            continue
        points.setdefault(idea)
    return list(points)


def fetch(row):
    url = row["url"]
    record = {"id": row["id"], "requested_url": url, "checked_utc": utc_now()}
    if urlsplit(url).scheme not in {"https", "http"}:
        raise ValueError(f"Недоступная схема URL: {row['id']}")
    try:
        with requests.get(url, headers={"User-Agent": "Historical Memory Research Project"}, timeout=(8, 22),
                          stream=True) as response:
            parts = bytearray()
            for block in response.iter_content(chunk_size=65536):
                parts.extend(block)
                if len(parts) > 5_000_000:
                    return record | {"http_status": response.status_code, "final_url": response.url, "limit_exceeded": True}
            status = response.status_code
            data = record | {"http_status": status, "final_url": response.url,
                             "response_sha256": hashlib.sha256(parts).hexdigest()}
            if status == 200 and "html" in response.headers.get("Content-Type", "").lower():
                data.update(extract(bytes(parts)))
            return data
    except requests.RequestException as error:
        return record | {"error": type(error).__name__}


def collect(rows, cache):
    cache.mkdir(parents=True, exist_ok=True)
    groups = defaultdict(list)
    for row in rows:
        groups[urlsplit(row["url"]).hostname].append(row)

    def publisher(items):
        for row in items:
            path = cache / f"{row['id']}.json"
            if path.exists():
                continue
            record = fetch(row)
            write_json(path, record)
            print(row["id"], record.get("http_status", record.get("error")), len(record.get("candidates", [])), flush=True)
            if record.get("http_status") in (429, 503):
                break
            time.sleep(1.25)

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(publisher, groups.values()))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("plan", type=Path, help="JSON with an array called sample containing id and url")
    cli.add_argument("--cache", type=Path, required=True)
    args = cli.parse_args()
    items = json.loads(args.plan.read_bytes())["sample"]
    if any(not re.fullmatch(r"[a-f0-9]{24}", row["id"]) for row in items):
        cli.error("ID должен быть 24-символьным шестнадцатеричным идентификатором")
    collect(sorted(items, key=lambda a: a["id"]), args.cache)
