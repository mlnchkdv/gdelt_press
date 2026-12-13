"""Verify a clean Pages build and reproduce the published tables offline."""

import argparse
import csv
import io
import json
from hashlib import sha256
from html.parser import HTMLParser
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

from build_cloudflare_site import AUDIT_FILES, build
from build_site import ROOT
from gkg_analysis import REGIONS
from reproduce_report import main as reproduce
from review_handoff import verify_packet


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = []

    def handle_starttag(self, tag, attrs):
        if tag in {"a", "link", "script"}:
            self.references.extend(value for name, value in attrs if name in {"href", "src"} and value)


def load(path):
    return json.loads(path.read_bytes())


def require(value, message):
    if not value:
        raise ValueError(message)


def check_files(folder, manifest):
    for name, digest in manifest["sha256"].items():
        target = (folder / name).resolve()
        require(target.is_relative_to(folder.resolve()) and target.is_file(), f"Отсутствует файл: {name}")
        require(sha256(target.read_bytes()).hexdigest() == digest, f"Хеш расходится: {name}")


def check_links(folder, page):
    content = page.read_text(encoding="utf-8")
    require("{{" not in content, f"Неподставленные поля шаблона: {page}")
    require('<meta charset="utf-8">' in content.lower(), f"Отсутствует кодировка UTF-8: {page}")
    parser = Links()
    parser.feed(content)
    for href in parser.references:
        url = urlsplit(href)
        if url.scheme or url.netloc or not url.path:
            continue
        path = unquote(url.path)
        target = (folder / path.lstrip("/")) if path.startswith("/") else page.parent / path
        require(target.resolve().is_relative_to(folder.resolve()), f"Ссылка выходит за пределы сайта: {href}")
        require(target.is_file() or (target / "index.html").is_file() or target.with_suffix(".html").is_file(),
                f"Не найдена страница или выгрузка: {page.name} → {href}")


def check_archive_audit(downloads, history):
    edition = "98775e3f85c3395e9747"
    with ZipFile(downloads / AUDIT_FILES[0]) as supplement:
        require(supplement.testzip() is None, "Повреждено приложение DOCX")
        document = ElementTree.fromstring(supplement.read("word/document.xml"))
        require(edition in "".join(document.itertext()), "Отсутствует выпуск, проверенный в приложении")
    audit = load(downloads / AUDIT_FILES[1])
    with ZipFile(history / edition / "downloads" / "GDELT_Extended_Evidence.zip") as evidence:
        def table(name):
            return csv.DictReader(io.StringIO(evidence.read(name).decode("utf-8-sig")))

        statistics = json.loads(evidence.read("statistics.json"))
        published = {row["filename"]: row["sha256"] for row in table("archive_audit.csv") if row["eligible"] == "True"}
        require(dict((row["name"], row["sha256"]) for row in audit["inputs"]) == published,
                "Аудит содержит другой набор архивов")
        require(audit["baseline_period_urls"] == statistics["baseline_urls"] and
                audit["candidates_period_urls"] == statistics["candidate_urls"], "Итоги аудита расходятся с выпуском")
        group = REGIONS["CIS9"]
        candidates = list(table("articles.csv"))
        require(audit["country_mapping"]["cis9_2021"] == sum(row["country_2021"] in group for row in candidates),
                "Альтернативный справочник страны расходится с выпуском")
        cis9 = [row for row in candidates if row["sourcecountry"] in group]
        require(len(cis9) == audit["country_mapping"]["cis9_2018"], "Число кандидатов СНГ в аудите расходится с выпуском")
        for domain, result in audit["cis9_sources"]["excluded_domains"].items():
            scores = [float(row["tone"]) for row in cis9 if row["domain"] != domain and row["tone"]]
            require(len(scores) == result["tone_n"] and isclose(sum(scores) / len(scores), result["tone_mean"], abs_tol=1e-8),
                    f"Результат исключения домена расходится с выпуском: {domain}")


def check_release(package, output, recalculated):
    build(package, output)
    manifest = load(output / "release.json")
    check_files(output, manifest)
    history = output / "editions"
    names = load(history / "versions.json")
    require(manifest["edition"] in names, "В архиве отсутствует текущий выпуск")
    for edition in names:
        folder = history / edition
        historical = load(folder / "release.json")
        require(historical["edition"] == edition, "Идентификатор исторического выпуска не совпадает")
        check_files(folder, historical)
    baseline_path = history / manifest["edition"] / "release.json"
    require(sha256(baseline_path.read_bytes()).hexdigest() == manifest["snapshot_manifest_sha256"],
            "Манифест исследовательского среза отличается от архивной копии")
    for page in output.rglob("*.html"):
        check_links(output, page)
    downloads = output / "downloads"
    with ZipFile(downloads / "GDELT_Historical_Memory_Report.docx") as report:
        require(report.testzip() is None, "Повреждён архив DOCX")
        document = ElementTree.fromstring(report.read("word/document.xml"))
        text = "".join(document.itertext())
        require(manifest["study"] in text, "В DOCX отсутствует идентификатор исследования")
    check_archive_audit(downloads, history)
    verify_packet(package, {})
    reproduce(downloads / "GDELT_Extended_Evidence.zip", output / "release.json", recalculated)
    print(json.dumps({"edition": manifest["edition"], "verified_archived_editions": len(names),
                      "verified_public_files": len(manifest["sha256"])}, ensure_ascii=False))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--package", type=Path, default=ROOT / "dist" / "GDELT_Cloudflare_Pages.zip")
    cli.add_argument("--keep-build", type=Path)
    args = cli.parse_args()
    with TemporaryDirectory(prefix="gdelt-pages-verify-") as directory:
        root = Path(directory)
        check_release(args.package, args.keep_build or root / "site", root / "recalculated")
