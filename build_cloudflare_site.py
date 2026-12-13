"""Add the research interface to the Cloudflare Pages package."""

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from archive_release import unpack_verified
from build_site import ROOT, json_bytes

AUDIT_FILES = ("GDELT_GKG_Robustness_2026-12-13.docx", "gkg-audit-2026-12-13.json")


def hosted_about(page):
    source = (ROOT / "public" / "about.html").read_bytes()
    for section in (b"corrections", b"privacy"):
        match = re.compile(rb'<section id="' + section + rb'">.*?</section>', re.DOTALL)
        replacement = match.search(source)
        if replacement is None:
            raise ValueError("Отсутствует актуальный раздел «О проекте»")
        page, count = match.subn(lambda _: replacement.group(), page)
        if count != 1:
            raise ValueError("Раздел «О проекте» в статическом выпуске отсутствует или повторяется")
    return page


def build(package, output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="gdelt-build-", dir=output.parent) as temp:
        staged = Path(temp) / "site"
        unpack_verified(package, staged)
        manifest = staged / "release.json"
        baseline = manifest.read_bytes()
        release = json.loads(baseline)
        for name, digest in release["sha256"].items():
            path = (staged / name).resolve()
            if not path.is_relative_to(staged.resolve()) or not path.is_file():
                raise ValueError(f"Отсутствует файл опубликованного выпуска: {name}")
            original = path.read_bytes()
            if hashlib.sha256(original).hexdigest() != digest:
                raise ValueError(f"Неверная контрольная сумма: {name}")
            if path.suffix != ".html":
                continue
            content = original.replace(b"<!-- hosted-navigation -->", (
                '<a href="/research/">Новый запрос</a><a href="/collection/">Накопление данных</a>'
            ).encode())
            content = content.replace(b"<!-- hosted-explore -->", (
                '<p><a class="button secondary" href="/research/">Запустить новый запрос к GDELT</a></p>'
            ).encode())
            if name == "about.html":
                content = hosted_about(content)
            if name == "report.html":
                audit_section = (ROOT / "cloudflare" / "report-gkg-audit.html").read_bytes()
                content = content.replace(b'<section id="coverage">', audit_section + b'\n    <section id="coverage">', 1)
                content = content.replace(b'<a href="#coverage">', (
                    '<a href="#gkg-robustness">Проверка устойчивости архивных результатов</a>\n      <a href="#coverage">'
                ).encode(), 1)
            if content != original:
                path.write_bytes(content)
                release["sha256"][name] = hashlib.sha256(content).hexdigest()

        sections = {"research": ROOT / "cloudflare" / "research" / "assets", "collection": ROOT / "cloudflare" / "collection"}
        for section, directory in sections.items():
            for asset in sorted(directory.iterdir()):
                name = f"{section}/{asset.name}"
                target = staged / name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(asset, target)
                release["sha256"][name] = hashlib.sha256(target.read_bytes()).hexdigest()
        for asset in AUDIT_FILES:
            name = f"downloads/{asset}"
            target = staged / name
            shutil.copyfile(ROOT / "protocol" / asset, target)
            release["sha256"][name] = hashlib.sha256(target.read_bytes()).hexdigest()
        manifest.write_bytes(json_bytes(release | {
            "profile": "pages-research", "snapshot_manifest_sha256": hashlib.sha256(baseline).hexdigest(),
        }))
        (staged / "_routes.json").write_text(json.dumps({
            "version": 1, "include": ["/research/api/*"], "exclude": [],
        }) + "\n", encoding="utf-8")
        routes_headers = """/research/*
  Content-Security-Policy: default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'
  Referrer-Policy: no-referrer
  X-Content-Type-Options: nosniff
/collection/*
  Content-Security-Policy: default-src 'self'; connect-src 'self' https://raw.githubusercontent.com; base-uri 'none'; frame-ancestors 'none'
  X-Content-Type-Options: nosniff
"""
        with (staged / "_headers").open("a", encoding="utf-8") as handle:
            handle.write("\n" + routes_headers)
        staged.rename(output)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--package", type=Path, default=ROOT / "dist" / "GDELT_Cloudflare_Pages.zip")
    cli.add_argument("--output", type=Path, default=ROOT / "cloudflare-site")
    args = cli.parse_args()
    build(args.package, args.output)
