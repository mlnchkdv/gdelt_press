"""Validate the topic registry and render its two public views."""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parent
SECTIONS = (
    "Имена истории России", "Имена национальной истории",
    "Спорные события русской истории", "Спорные события национальной истории",
)
PROFILES = {
    "mentions": "Упоминания темы",
    "memory": "Историческая память",
    "frame": "Тематическая рамка",
    "legacy": "Исходный запрос",
}
MEMORY_OPERATORS = '(commemoration OR memorial OR monument OR anniversary OR remembrance OR museum OR "historical memory")'


def load_catalog():
    return json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))


def validate_catalog(catalog):
    seen = set()
    entities = {}
    for topic in catalog["topics"]:
        topic_id = topic["id"]
        if topic_id in seen or not re.fullmatch(r"[a-z0-9-]+", topic_id):
            raise ValueError(f"Повторный или некорректный ID {topic_id}")
        seen.add(topic_id)
        if topic["section"] not in range(1, 5) or not topic["queries"]["mentions"] or not topic["queries"]["memory"]:
            raise ValueError(f"Неполная карточка {topic_id}")
        if topic["entity"] not in entities:
            entities[topic["entity"]] = topic["queries"]["mentions"]
        if entities[topic["entity"]] != topic["queries"]["mentions"]:
            raise ValueError(f"Базовый запрос расходится для сущности {topic['entity']}")
        for country in topic["countries"]:
            if country not in catalog["countries"]:
                raise ValueError(f"Неизвестный код {country}")
    if {t["section"] for t in catalog["topics"]} != set(range(1, 5)):
        raise ValueError("Ожидались четыре непустых раздела.")
    if set(entities) - seen:
        raise ValueError("Ссылка на отсутствующую каноническую карточку.")


def summary_link(query, **params):
    return "https://gdelt.github.io/#" + urlencode({"api": "doc", "query": query, **params}, quote_via=quote, safe=",")


def markdown(catalog):
    out = [
        "# Историческая память в медиа", "",
        "Исследовательские темы проекта GDELT. Для фиксированных периодов, сохранённых запусков, "
        "карт GKG и экспорта откройте локальный интерфейс по инструкции в README.md.", "",
        "Ссылки на GDELT Summary используют скользящие периоды для предварительного просмотра. "
        "Страна источника и географические упоминания — разные поля.", "",
    ]
    for index, name in enumerate(SECTIONS, 1):
        out.extend([f"## {index}. {name}", ""])
        for topic in catalog["topics"]:
            if topic["section"] != index:
                continue
            q = topic["queries"]
            out.extend([f"### {topic['title']}", "", f"- Идентификатор `{topic['id']}`, тема `{topic['entity']}`.",
                        f"- Базовый запрос `{q['mentions']}`.", f"- Историческая память `{q['memory']}`."])
            if "frame" in q:
                out.append(f"- Тематическая рамка `{q['frame']}`.")
            if q["legacy"] != q["mentions"]:
                out.append(f"- Исходный запрос `{q['legacy']}`.")
            codes = topic["countries"]
            if codes:
                out.append("- Предустановки по стране источника — " + ", ".join(catalog["countries"][c] for c in codes) + ".")
            else:
                out.append("- Страновой срез исследователь задаёт вручную.")
            for label, params in [
                ("Ряд доли", {"timelinemode": "TimelineVol", "timespan": "1y"}),
                ("Примеры публикаций", {"contentmode": "ArtList", "maxrecords": 75, "timespan": "3m"}),
                ("Средняя тональность публикаций", {"timelinemode": "TimelineTone", "timespan": "1y"}),
            ]:
                out.append(f"- [{label}]({summary_link(q['mentions'], **params)})")
            if codes:
                out.append(f"- [Страновые ряды]({summary_link(q['mentions'], sourcecountry=','.join(codes), timelinemode='TimelineSourceCountry', timespan='1y')})")
            out.append("")
    return "\n".join(out)


def build(check=False):
    catalog = load_catalog()
    validate_catalog(catalog)
    template = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    settings = catalog | {"sections": SECTIONS, "profiles": PROFILES}
    encoded = json.dumps(settings, ensure_ascii=False).replace("<", "\\u003c")
    outputs = {
        "gdelt_queries.html": template.replace("%%CATALOG%%", encoded),
        "gdelt_queries.md": markdown(catalog),
    }
    for name, content in outputs.items():
        file = ROOT / name
        if check:
            if file.read_text(encoding="utf-8") != content:
                raise SystemExit(f"{name} расходится с реестром. Выполните python catalog.py")
        else:
            file.write_text(content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    build(parser.parse_args().check)
