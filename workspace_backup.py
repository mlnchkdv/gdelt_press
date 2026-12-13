"""Back up a stopped hosted workspace and verify restoration into a new directory."""

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from server import workspace_lock

MANIFEST = "workspace-backup.json"
LIMITER = "doc-rate.sqlite3"
STATE = re.compile(r"(?:runs|annotations)/[0-9a-f]{32}\.json|cache/doc/[0-9a-f]{64}\.json|doc-rate\.sqlite3")


def check_sqlite(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError(f"Повреждена база ограничителя: {path.name}")
        db.execute("SELECT ready FROM schedule WHERE id=1").fetchone()


def backup(workspace, destination):
    if not workspace.is_dir() or not (workspace / LIMITER).is_file():
        raise ValueError("Укажите рабочий каталог сервера с базой ограничителя DOC")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(destination)
    with NamedTemporaryFile(dir=destination.parent, suffix=".pending", delete=False) as handle:
        pending = Path(handle.name)
    try:
        with workspace_lock(workspace), TemporaryDirectory(dir=destination.parent) as temp:
            limiter = Path(temp) / LIMITER
            with closing(sqlite3.connect(workspace / LIMITER)) as source, closing(sqlite3.connect(limiter)) as target:
                source.backup(target)
            check_sqlite(limiter)
            files = sorted(path for pattern in ("runs/*.json", "annotations/*.json", "cache/doc/*.json")
                           for path in workspace.glob(pattern))
            root = workspace.resolve()
            digests = {}
            with ZipFile(pending, "w", ZIP_DEFLATED) as archive:
                for path in [*files, limiter]:
                    name = path.relative_to(workspace).as_posix() if path != limiter else LIMITER
                    if not STATE.fullmatch(name) or (path != limiter and not path.resolve().is_relative_to(root)):
                        raise ValueError(f"Неподдерживаемый путь рабочего файла: {name}")
                    data = path.read_bytes()
                    digests[name] = hashlib.sha256(data).hexdigest()
                    archive.writestr(name, data)
                archive.writestr(MANIFEST, json.dumps({"format": 1, "sha256": digests}, sort_keys=True))
            destination.hardlink_to(pending)
    finally:
        pending.unlink(missing_ok=True)


def restore(source, workspace):
    if workspace.exists():
        raise FileExistsError(workspace)
    workspace.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(source) as archive, TemporaryDirectory(dir=workspace.parent) as temp:
        manifest = json.loads(archive.read(MANIFEST))
        digests = manifest["sha256"]
        if (manifest["format"] != 1 or LIMITER not in digests or
                sorted(archive.namelist()) != sorted(digests.keys() | {MANIFEST}) or
                any(not STATE.fullmatch(name) for name in digests)):
            raise ValueError("Состав резервной копии не соответствует формату")
        restored = Path(temp) / "data"
        restored.mkdir()
        for name, digest in digests.items():
            path = restored / name
            data = archive.read(name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"Контрольный хеш резервной копии не совпал: {name}")
            if path.suffix == ".json":
                json.loads(data)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        check_sqlite(restored / LIMITER)
        if workspace.exists():
            raise FileExistsError(workspace)
        restored.rename(workspace)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("backup", "restore"))
    cli.add_argument("workspace", type=Path)
    cli.add_argument("zip", type=Path)
    args = cli.parse_args()
    if args.action == "backup":
        backup(args.workspace, args.zip)
    else:
        restore(args.zip, args.workspace)
    print(f"{args.action}: {args.workspace} / {args.zip}")
