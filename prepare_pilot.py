"""Rebuild the four-section and full-catalog archive runs and their export bundles."""

import hashlib
import json
import zipfile
from pathlib import Path

from catalog import ROOT, load_catalog
from exports import bundle
from gdelt_http import utc_now, write_json
from gkg import gkg_run
from research import annotation_sample

DATA = ROOT / "data"
PILOT_TOPICS = ["i-01", "ii-16", "iii-15", "iv-20"]
CONTROLS = [
    {"topic_id": "iii-15", "label": "Ukrinform, сообщение о Дне памяти",
     "url": "https://www.ukrinform.net/rubric-society/4189479-ukraine-commemorates-victims-of-holodomor-famines.html"},
    {"topic_id": "iii-15", "label": "МИД Украины, заявление ко Дню памяти",
     "url": "https://www.kmu.gov.ua/en/news/zaiava-mzs-z-nahody-dnia-pamiati-zhertv-holodomoriv"},
    {"topic_id": "iii-15", "label": "Президент Украины, описание церемонии",
     "url": "https://www.president.gov.ua/en/news/prezident-i-persha-ledi-vshanuvali-pamyat-zhertv-golodomoru-107557"},
]
CODING = {
    "https://scroll.in/article/1095964/futile-for-indians-to-believe-they-are-aryans-how-gandhi-inspired-du-bois-to-reimagine-the-world":
        ("memory", "переосмысление", "Прочитана статья Scroll.in. Исторический очерк связывает Ганди и Дюбуа и рассматривает современное наследие их идей."),
    "https://britainnews.net/news/279346855/gandhi-jayanti-sudarsan-pattnaik-students-pay-tribute-to-mahatma-gandhi-through-sand-art":
        ("memory", "коммеморация", "Заголовок и архивная сущность совпадают с проверенной публикацией ANI об акции ко дню рождения Ганди на APNA MA TV."),
    "https://investinglive.com/stock-market-update/reminder-india-and-mainland-china-markets-shut-friday-as-hong-kong-reopens-without-stock-connect/":
        ("uncertain", "календарный контекст", "По заголовку материал сообщает о закрытии рынков. Полный текст этого архивного URL не подтверждён."),
    "https://novosti.ua/society/ukraintsy-samyy-mnogochislennyy-narod-perezhivshiy-genotsid-xx-veka":
        ("memory", "геноцид и его современная интерпретация", "Прочитан текст Novosti.UA. Присутствуют высказывания музейного исследователя о современных интерпретациях и политике памяти."),
}


def build():
    files = sorted((DATA / "archives").glob("*.gkg.csv.zip"))
    if not files:
        raise SystemExit("Требуются архивы GKG в data/archives.")
    catalog = load_catalog()
    signature = hashlib.sha256(catalog["version"].encode())
    for path in files:
        with path.open("rb") as stream:
            signature.update(path.name.encode() + hashlib.file_digest(stream, "sha256").digest())
    overview = gkg_run(DATA, files, [t["id"] for t in catalog["topics"]], "Архивный обзор 96 карточек",
                       run_id=signature.copy().hexdigest()[:32])
    signature.update(b"four-sections")
    pilot = gkg_run(DATA, files, PILOT_TOPICS, "Пилот по четырём разделам", run_id=signature.hexdigest()[:32])
    annotations = []
    for row in pilot["articles"]:
        values = CODING.get(row["normalized_url"])
        if values:
            verdict, frame, note = values
            annotations.append({k: row[k] for k in ("topic_id", "id", "url", "title", "sourcecountry", "language", "seen_utc")}
                               | {"verdict": verdict, "frame": frame, "note": note, "coder": "pilot-01", "edited_utc": utc_now()})
    for run in (overview, pilot):
        destination = DATA / "annotations" / (run["id"] + ".json")
        previous = json.loads(destination.read_text(encoding="utf-8")) if destination.is_file() else []
        present = {(a["id"], a["topic_id"], a["coder"]) for a in previous}
        merged = previous + [a for a in annotations if (a["id"], a["topic_id"], a["coder"]) not in present]
        write_json(destination, merged)
    sample = annotation_sample(pilot, known_urls=[row["url"] for row in CONTROLS])
    controls = [meta | {"found": check["found"]} for meta, check in zip(CONTROLS, sample["known_urls"])]
    package_files = []
    for name, run in [("pilot-full-catalog.zip", overview), ("pilot-four-sections.zip", pilot)]:
        destination = DATA / name
        codes = json.loads((DATA / "annotations" / (run["id"] + ".json")).read_text(encoding="utf-8"))
        destination.write_bytes(bundle(run, codes))
        with zipfile.ZipFile(destination) as archive:
            if archive.testzip() is not None:
                raise ValueError(f"Ошибка проверки {name}")
            preserved = json.loads(archive.read("run.json"))
            for key in ["articles", "timeline", "results", "geography"]:
                if preserved[key] != run[key]:
                    raise ValueError(f"В {name} расходятся данные раздела {key}")
        package_files.append({"file": name, "run_id": run["id"],
                              "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()})
    manifest = {"overview": overview["id"], "pilot": pilot["id"], "packages": package_files,
                "controls": controls, "annotations": annotations, "created_utc": utc_now()}
    write_json(DATA / "pilot-manifest.json", manifest)
    print(overview["id"], pilot["id"], len(overview["articles"]), len(pilot["articles"]), len(annotations), flush=True)


if __name__ == "__main__":
    build()
