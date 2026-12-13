"""Import complete, checksum-verified GKG pairs into the server archive mount."""

import argparse
import hashlib
import json
import re
import shutil
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from collect_extended import MAX_BYTES
from gdelt_http import utc_now, write_json
from gkg import archive_info, matching_archives, read_gkg
from research import day_bounds

STAMPS = re.compile(r"[0-9]{14}")
MAX_MEMBER = 500 * 1024 * 1024


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def names_for(stamp):
    if not STAMPS.fullmatch(stamp):
        raise ValueError(f"Ожидается время UTC в формате YYYYMMDDHHMMSS: {stamp}")
    names = (f"{stamp}.gkg.csv.zip", f"{stamp}.translation.gkg.csv.zip")
    archive_info(names[0])
    return names


def inspect_zip(path):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"Превышен размер ZIP: {path.name}")
    with ZipFile(path) as archive:
        members = archive.infolist()
        if (len(members) != 1 or members[0].file_size > MAX_MEMBER or
                not members[0].filename.lower().endswith(".csv") or archive.testzip() is not None):
            raise ValueError(f"Некорректное содержимое ZIP: {path.name}")
    with closing(read_gkg(path)) as first:
        row = next(first, None)
    if row is not None and len(row) != 27:
        raise ValueError(f"Первая строка не соответствует GKG 2.1: {path.name}")


def read_pair(folder):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    names = names_for(folder.name)
    if manifest["timestamp_utc"] != archive_info(names[0])["timestamp_utc"] or set(manifest["files"]) != set(names):
        raise ValueError(f"Манифест пары не соответствует имени: {folder.name}")
    result = {}
    for name in names:
        path = folder / name
        item = manifest["files"][name]
        if path.stat().st_size != item["bytes"] or checksum(path) != item["sha256"]:
            raise ValueError(f"Архив повреждён после импорта: {name}")
        result[name] = path, item["sha256"]
    return result


def ingest(root, source, stamp):
    managed = root / "managed"
    managed.mkdir(parents=True, exist_ok=True)
    final = managed / stamp
    names = names_for(stamp)
    with TemporaryDirectory(prefix=".staging-", dir=managed) as temp:
        stage = Path(temp) / stamp
        stage.mkdir()
        file_info = {}
        for name in names:
            path = stage / name
            shutil.copyfile(source / name, path)
            inspect_zip(path)
            file_info[name] = {"sha256": checksum(path), "bytes": path.stat().st_size}
            existing = root / name
            if existing.is_file() and checksum(existing) != file_info[name]["sha256"]:
                raise ValueError(f"Локальный архив с тем же именем имеет другой хеш: {name}")
        manifest = {"timestamp_utc": archive_info(names[0])["timestamp_utc"],
                    "imported_utc": utc_now(), "files": file_info}
        write_json(stage / "manifest.json", manifest)
        try:
            stage.rename(final)
        except OSError:
            if not final.is_dir():
                raise
            existing = read_pair(final)
            if any(existing[name][1] != file_info[name]["sha256"] for name in names):
                raise ValueError(f"В хранилище уже есть другая пара за {stamp}")
        return final


def archives_for(root, run):
    paths = {path.name: path for path in matching_archives(root, run, root)}
    low, high = day_bounds(run["settings"]["start"], run["settings"]["end"])
    for folder in (root / "managed").glob("[0-9]*"):
        if not folder.is_dir() or not STAMPS.fullmatch(folder.name):
            continue
        timestamp = datetime.fromisoformat(archive_info(names_for(folder.name)[0])["timestamp_utc"])
        if not low <= timestamp < high:
            continue
        for name, (path, expected) in read_pair(folder).items():
            if name in paths and checksum(paths[name]) != expected:
                raise ValueError(f"Две версии файла в серверном хранилище: {name}")
            paths[name] = path
    return [paths[name] for name in sorted(paths)]


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True, help="Archive folder mounted by the server")
    cli.add_argument("--from-dir", type=Path, required=True, help="Local verified GKG files waiting to be imported")
    cli.add_argument("timestamps", nargs="+", help="UTC quarter-hours in YYYYMMDDHHMMSS format")
    args = cli.parse_args()
    for timestamp in dict.fromkeys(args.timestamps):
        print(ingest(args.root, args.from_dir, timestamp))
