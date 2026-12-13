"""Verify and retain a content-addressed copy of a public study ZIP."""

import argparse
import hashlib
import html
import json
import re
import shutil
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZipFile

from build_site import ROOT


def verify(path):
    with ZipFile(path) as archive:
        contents = archive.read("release.json")
        manifest = json.loads(contents)
        expected = manifest["sha256"]
        if sorted(archive.namelist()) != sorted(expected.keys() | {"release.json"}):
            raise ValueError("Состав ZIP расходится с манифестом выпуска")
        for name, digest in expected.items():
            if hashlib.sha256(archive.read(name)).hexdigest() != digest:
                raise ValueError(f"Контрольный хеш файла выпуска не совпал: {name}")
    edition = manifest.get("edition") or "legacy-" + hashlib.sha256(contents).hexdigest()[:20]
    if not re.fullmatch(r"(?:legacy-)?[0-9a-f]{20}", edition):
        raise ValueError("Некорректный идентификатор выпуска")
    return edition


def retain(source, folder):
    folder.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=folder, suffix=".pending", delete=False) as handle:
        pending = Path(handle.name)
    try:
        shutil.copyfile(source, pending)
        target = folder / f"{verify(pending)}.zip"
        try:
            target.hardlink_to(pending)
        except FileExistsError:
            if pending.read_bytes() != target.read_bytes():
                raise ValueError(f"В архиве уже есть другая сборка с таким идентификатором: {target.name}")
        return target
    finally:
        pending.unlink(missing_ok=True)


def unpack_verified(source, target):
    with ZipFile(source) as archive:
        for name in archive.namelist():
            path = PurePosixPath(name)
            if (path.is_absolute() or "\\" in name or ":" in name or
                    any(segment in ("", ".", "..") for segment in name.split("/"))):
                raise ValueError(f"Недопустимый путь в выпуске: {name}")
            destination = target.joinpath(*path.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(name))


def prepare_hosting(current, previous, destination):
    if destination.exists():
        raise FileExistsError(destination)
    releases = {verify(current): current}
    for path in previous:
        releases.setdefault(verify(path), path)
    active = next(iter(releases))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / "site"
        unpack_verified(current, staged)
        history = staged / "editions"
        for edition, source in releases.items():
            unpack_verified(source, history / edition)
        links = "".join(f'<li><a href="{edition}/">{html.escape(edition)}</a></li>' for edition in releases)
        (history / "index.html").write_text(
            '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<title>Выпуски исследования</title><link rel="stylesheet" href="../assets/site.css">'
            '<main class="shell report-head"><h1>Выпуски исследования</h1>'
            f'<p>Текущий выпуск {active}</p><ul>{links}</ul><p><a href="../">Обзор проекта</a></p></main>',
            encoding="utf-8",
        )
        (history / "versions.json").write_text(json.dumps(list(releases)) + "\n", encoding="utf-8")
        staged.rename(destination)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("zip", type=Path, nargs="?", default=ROOT / "dist/GDELT_Public_Site.zip")
    cli.add_argument("--archive", type=Path, default=ROOT / "dist/release-archive")
    cli.add_argument("--web-root", type=Path, help="Prepare a new static hosting directory with permanent links")
    cli.add_argument("--previous", action="append", type=Path, default=[], help="Include this archived edition")
    args = cli.parse_args()
    print(retain(args.zip, args.archive))
    if args.web_root:
        prepare_hosting(args.zip, args.previous, args.web_root)
        print(args.web_root)
