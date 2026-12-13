"""Package verified public editions for Cloudflare Pages Direct Upload."""

import argparse
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from archive_release import prepare_hosting
from build_site import ROOT


FILE_LIMIT = 25 * 1024 * 1024
DASHBOARD_LIMIT = 1000
WRANGLER_LIMIT = 20000


def landing(title, description):
    return (
        '<!doctype html>\n<html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<link rel="stylesheet" href="/assets/site.css">'
        f'<title>{title} · Историческая память в медиа</title></head>'
        f'<body><main class="shell report-head"><h1>{title}</h1><p>{description}</p>'
        '<div class="actions"><a class="button primary" href="/explore">Открыть архивный инструмент</a>'
        '<a class="button secondary" href="/report">Отчёт и данные</a>'
        '<a class="text-link" href="/editions/">Выпуски исследования</a></div></main></body></html>\n'
    )


def pack(current, previous, output, web_root=None):
    limit = WRANGLER_LIMIT if web_root else DASHBOARD_LIMIT
    with TemporaryDirectory(prefix="gdelt-pages-") as work:
        site = Path(work) / "site"
        prepare_hosting(current, previous, site)
        (site / "404.html").write_text(
            landing("Страница не найдена", "Проверьте адрес или откройте материалы исследования."),
            encoding="utf-8",
        )
        (site / "research").mkdir()
        (site / "research/index.html").write_text(
            landing("Новые запросы к GDELT",
                    "На этом сайте доступна сохранённая выборка. Для запуска новых запросов нужен "
                    "отдельно размещённый исследовательский сервер."),
            encoding="utf-8",
        )
        paths = sorted(p for p in site.rglob("*") if p.is_file())
        if len(paths) > limit or any(p.stat().st_size > FILE_LIMIT for p in paths):
            raise ValueError(f"Пакет превышает предел Cloudflare Pages: {limit} файлов, 25 МиБ на файл")
        if web_root:
            if web_root.exists():
                raise FileExistsError(web_root)
            web_root.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(site, web_root)
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=output.parent, suffix=".pending", delete=False) as handle:
                staged = Path(handle.name)
            try:
                with ZipFile(staged, "w", ZIP_DEFLATED) as archive:
                    for path in paths:
                        archive.write(path, path.relative_to(site).as_posix())
                staged.replace(output)
            finally:
                staged.unlink(missing_ok=True)
        return len(paths)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--current", type=Path, default=ROOT / "dist/GDELT_Public_Site.zip")
    cli.add_argument("--previous", type=Path, action="append", default=[])
    cli.add_argument("--zip", type=Path, default=ROOT / "dist/GDELT_Cloudflare_Pages.zip")
    cli.add_argument("--web-root", type=Path, help="Prepare a directory for Wrangler instead of a dashboard ZIP")
    args = cli.parse_args()
    files = pack(args.current, args.previous, args.zip, args.web_root)
    print(f"{args.web_root or args.zip} ({files} файлов)")
