"""Run a bounded phrase search over a minute of GDELT Web NGrams and Article List."""

import argparse
import gzip
import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from gdelt_http import USER_AGENT, write_json
from research import normalize_url

ROOT = "https://data.gdeltproject.org/gdeltv3"
PARTS = {"ngrams": ("webngrams", "webngrams.json.gz"), "article_list": ("gal", "gal.json.gz")}
WORD = re.compile(r"[^\W_]+", re.UNICODE)


def tokens(value):
    return WORD.findall(str(value or "").casefold().replace("ё", "е"))


def fetch(url, folder, remaining):
    path = folder / url.rsplit("/", 1)[1]
    if path.is_file():
        length = path.stat().st_size
        if length > remaining:
            raise ValueError(f"{url} — в кэше {length} байт, доступно {remaining}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return path, {"url": url, "bytes": length, "sha256": digest, "cached": True}, remaining - length
    headers = {"User-Agent": USER_AGENT}
    with urlopen(Request(url, method="HEAD", headers=headers), timeout=18) as response:
        length = int(response.headers.get("Content-Length", 0))
    if length <= 0 or length > remaining:
        raise ValueError(f"{url} — заявлено {length} байт, доступно {remaining}")
    time.sleep(5)
    digest = hashlib.sha256()
    temp = path.with_suffix(".part")
    size = 0
    try:
        with urlopen(Request(url, headers=headers), timeout=25) as response, temp.open("wb") as stream:
            for chunk in iter(lambda: response.read(1024 * 1024), b""):
                size += len(chunk)
                if size > remaining:
                    raise ValueError(f"Файл превышает лимит загрузки: {url}")
                digest.update(chunk)
                stream.write(chunk)
        if size != length:
            raise ValueError(f"Размер файла отличается от оценки: {url}")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    time.sleep(5)
    return path, {"url": url, "bytes": size, "estimated_bytes": length, "sha256": digest.hexdigest()}, remaining - size


def json_lines(path):
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            yield json.loads(line)


def search(paths, phrase_list):
    phrases = {}
    for value in phrase_list:
        words = tokens(value)
        if not 1 <= len(words) <= 5:
            raise ValueError("Укажите поисковое выражение из 1–5 слов")
        phrases.setdefault(words[0], []).append((words, value))
    hits = {}
    for item in json_lines(paths["ngrams"]):
        head = tokens(item.get("ngram"))
        if not head or head[0] not in phrases:
            continue
        trail = head + tokens(item.get("post"))
        if not (matched := {label for pattern, label in phrases[head[0]] if trail[:len(pattern)] == pattern}):
            continue
        url = normalize_url(item.get("url") or "")
        if url:
            hits.setdefault(url, set()).update(matched)
    results = {}
    for item in json_lines(paths["article_list"]):
        url = normalize_url(item.get("url") or "")
        if url in hits and url not in results:
            results[url] = {key: item.get(key, "") for key in ("url", "title", "date", "domain", "lang")}
            results[url]["matched"] = sorted(hits[url])
    return {"phrase_urls": len(hits), "joined_urls": len(results), "rows": list(results.values())}


def main(stamp, phrases, folder, output, mib):
    date = datetime.strptime(stamp, "%Y%m%d%H%M")
    if len(stamp) != 12 or date.strftime("%Y%m%d%H%M") != stamp or not 1 <= mib <= 128:
        raise ValueError("Нужны минута UTC YYYYMMDDHHMM и бюджет 1–128 МиБ")
    folder.mkdir(parents=True, exist_ok=True)
    paths, files = {}, []
    remaining = mib * 1024 * 1024
    for name, (directory, suffix) in PARTS.items():
        url = f"{ROOT}/{directory}/{stamp}00.{suffix}"
        paths[name], meta, remaining = fetch(url, folder, remaining)
        files.append(meta)
    result = {"stamp_utc": date.isoformat() + "Z", "phrases": phrases, "files": files, "network_budget_mib": mib,
              **search(paths, phrases)}
    write_json(output, result)
    print(f"{result['phrase_urls']} URLs, {result['joined_urls']} GAL records")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--minute", required=True)
    cli.add_argument("--phrase", action="append", required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--cache", type=Path, required=True)
    cli.add_argument("--max-mib", type=int, default=32)
    arg = cli.parse_args()
    main(arg.minute, arg.phrase, arg.cache, arg.output, arg.max_mib)
