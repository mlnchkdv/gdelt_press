"""Rebuild the study's Word report from the finalized evidence package."""

import argparse
import csv
import io
import json
import math
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from cis_memory import REPORT_FILE, REVIEW_TYPES
from make_report import (DATA, GDELT, GKG, NGRAMS, OUT, add_figure, bullets, chart_bars, hyperlink,
                         local_date, make_document, n, numbered, page, table, text)
from quality_summary import CIS_COUNTRIES, CIS_SOURCES
from research_audit import AUDIT_FILE
from research_validation import FILE as VALIDATION_FILE
from followup_release import FILE as RESEARCH_FOLLOWUP, anniversary_totals
from report_notes import add_notes
from report_claims import evidence_rows
from study_addendum import FILE as ADDENDUM, LABELS_PERIODS
from quality_iteration import FILE as DICTIONARY_VALIDATION, SCENARIO_LABELS, STANCE_LABELS
from dictionary_revision_results import FILE as DICTIONARY_REVISION
from fulltext_holdout_results import FILE as FULLTEXT_HOLDOUT, ROUTES as FULLTEXT_ROUTES
from expanded_fulltext_results import FILE as EXPANDED_FULLTEXT
from fulltext_rules_results import FILE as FULLTEXT_RULES, ROUTES as RULES_ROUTES
from semantic_results import FILE as SEMANTIC, ROUTES as SEMANTIC_ROUTES

SOURCE_2018 = "https://blog.gdeltproject.org/mapping-the-media-a-geographic-lookup-of-gdelts-sources/"
SOURCE_2021 = "https://blog.gdeltproject.org/mapping-the-media-a-geographic-lookup-of-gdelts-sources-2015-2021/"
MASTER = "https://data.gdeltproject.org/gdeltv2/masterfilelist.txt"
ARCHIVE_DOC = "https://gdeltproject.org/data.html"
RUS_COUNTRIES = {"RS": "Россия", "UP": "Украина", "IN": "Индия", "US": "США", "UK": "Великобритания",
                 "FR": "Франция", "SP": "Испания", "CH": "Китай", "AS": "Австралия", "PL": "Польша",
                 "GM": "Германия", "CA": "Канада", "IT": "Италия", "TU": "Турция", "RO": "Румыния",
                 "BR": "Бразилия", "KZ": "Казахстан", "GG": "Грузия", "BE": "Бельгия", "AM": "Армения",
                 "GR": "Греция", "BU": "Болгария", "BG": "Бангладеш", "HK": "Гонконг", "KG": "Кыргызстан",
                 "BO": "Беларусь",
                 "??": "Не определена"}


def number(value, digits=2):
    if value is None or value == "":
        return "—"
    return f"{float(value):.{digits}f}".replace(".", ",").replace("-", "−")


def pct(part, whole, digits=1):
    return number(100 * part / whole, digits) + " %" if whole else "—"


def package(path):
    with zipfile.ZipFile(path) as evidence:
        value = {}
        for name in evidence.namelist():
            contents = evidence.read(name)
            if name.endswith(".json"):
                value[name] = json.loads(contents)
            elif name.endswith(".csv"):
                value[name] = list(csv.DictReader(io.StringIO(contents.decode("utf-8-sig"), newline="")))
    return value


def formal_notes(doc, directory, helper):
    definitions = {
        "ARCHIVE": ("The GDELT Project. Data: Querying, Analyzing and Downloading", "раздел Raw Data Files", ARCHIVE_DOC),
        "GKG": ("The GDELT Project. Global Knowledge Graph Codebook 2.1", "разделы Persons, Organizations и Tone", GKG),
        "SOURCE2018": ("The GDELT Project. Mapping the Media: A Geographic Lookup of GDELT’s Sources", "2018", SOURCE_2018),
        "SOURCE2021": ("The GDELT Project. Mapping the Media: A Geographic Lookup of GDELT’s Sources 2015–2021", "2021", SOURCE_2021),
        "DOC": ("The GDELT Project. GDELT DOC 2.0 API Debuts!", "режимы TimelineSourceCountry и TimelineTone", GDELT),
        "CIS": (CIS_SOURCES[0]["label"], "состав группы", CIS_SOURCES[0]["url"]),
        "CIS_TM": (CIS_SOURCES[1]["label"], "8 октября 2026 года", CIS_SOURCES[1]["url"]),
        "CIS_MD": (CIS_SOURCES[2]["label"], "п. 33", CIS_SOURCES[2]["url"]),
        "NGRAMS": ("The GDELT Project. Historical 2020-Present Custom Search & Thematic Scanning Using Web NGrams 3.0", "2022", NGRAMS),
    }
    citations = {}
    for marker, (title, section, url) in definitions.items():
        separator = " " if title.endswith((".", "!", "?")) else ". "
        citations[marker] = (title + separator + section + ".", title, url)
    current = directory / "draft.docx"
    if helper is None:
        add_notes(doc, citations)
        doc.save(current)
        return current
    doc.save(current)
    for i, (marker, (citation, title, url)) in enumerate(citations.items()):
        saved = directory / f"note-{i}.docx"
        subprocess.run([sys.executable, str(helper), str(current), "--kind", "footnote",
                        "--marker", "[[" + marker + "]]", "--text", citation,
                        "--link-text", title, "--link-url", url, "--out", str(saved)], check=True)
        current = saved
    return current


def checked_doc(data):
    result = []
    for entry in data["doc_api_checks.json"]:
        for record in entry["results"]:
            request = record["request"]
            series = (record["payload"] or {}).get("timeline", [])
            points = [p for s in series for p in s["data"]]
            values = [p["value"] for p in points if type(p.get("value")) in (float, int) and math.isfinite(p["value"])]
            dated = sorted({str(p["date"]) for p in points if "date" in p})
            field_range = [-100, 100] if request["mode"] == "TimelineTone" else [0, 100]
            issues = 0
            for trace in series:
                traces = [str(point["date"]) for point in trace["data"] if "date" in point]
                issues += len(traces) - len(set(traces))
            issues += sum(not field_range[0] <= v <= field_range[1] for v in values)
            result.append({
                "query": request["query"], "mode": request["mode"], "start": request["startdatetime"][:8],
                "end": request["enddatetime"][:8], "http": record.get("http_status"), "status": record["status"],
                "points": len(points), "values": len(values), "series": len(series),
                "dates": len({point[:8] for point in dated}), "min": min(values) if values else None,
                "max": max(values) if values else None, "issues": issues, "fetched_utc": record["fetched_utc"],
            })
    return sorted(result, key=lambda a: a["fetched_utc"])


def build(doc, data, temporary, check_path):
    stats = data["statistics.json"]
    checks = checked_doc(data)
    names = {r["fips"]: r["label_2018"] for r in data["country_labels.csv"]} | RUS_COUNTRIES
    cards = data["cards.csv"]
    titles = {r["topic_id"]: r["title"] for r in cards}
    by_id = {r["topic_id"]: r for r in cards}
    articles = data["articles.csv"]
    qa = stats["qa"]
    baseline = stats["baseline_urls"]
    candidates = stats["candidate_urls"]
    top = sorted(cards, key=lambda row: (-int(row["articles"]), row["topic_id"]))[:10]
    primary = Counter(row["sourcecountry"] or "??" for row in articles)
    alt = Counter(r["country_2021"] or "??" for r in articles)
    baselines = {r["country_fips"]: (int(r["baseline_2018"]), int(r["baseline_2021"]))
                 for r in data["country_baselines_2018_2021.csv"] if r["grain"] == "all"}
    tone_ok = [r for r in checks if r["mode"] == "TimelineTone" and r["values"]]
    country_ok = [r for r in checks if r["mode"] == "TimelineSourceCountry" and r["values"]]
    attempts429 = sum(r["http"] == 429 for r in checks)
    doc.add_paragraph("Историческая память в медиа", "Title")
    doc.add_paragraph("Расширенное исследование GDELT по 96 карточкам", "Subtitle")
    text(doc, local_date(datetime.fromisoformat(stats["produced_utc"]).astimezone(timezone(timedelta(hours=4)))))
    doc.add_heading("Резюме", level=1)
    text(doc, f"За {stats['period_start_utc']} — {stats['period_end_utc']} UTC обработано {stats['used_archives']} файлов GKG "
         f"и {n(stats['input_rows'])} строк. После отбора веб-источников и очистки URL в базовой выборке осталось "
         f"{n(baseline)} уникальных адресов. Тематический поиск выявил {n(candidates)} уникальных URL и "
         f"{n(stats['pairs'])} связей «карточка × URL». Совпадения есть в {stats['positive_cards']} из 96 карточек.")
    text(doc, f"Рассчитаны дневные и недельные доли по оценочной стране источника и ряды тематических совпадений. "
         f"Страна присвоена {n(qa['mapping_2018_candidates'])} из {n(candidates)} тематических URL. "
         f"Проверенное значение V2Tone есть у {n(stats['scored_candidates'])} материалов.")
    text(doc, f"Сохранённые проверки DOC API дали числовые точки в {len(tone_ok)} запросах тональности "
         f"и {len(country_ok)} запросах страновых рядов. Ответ HTTP 429 зафиксирован {attempts429} раз. "
         "Показатели DOC и архивные показатели GKG приводятся с собственными определениями и знаменателями.")
    quality = data["quality-summary.json"]
    coverage, selection, sensitivity = (quality[key] for key in ("coverage", "selection", "tone"))
    focus = quality["cis"]["without_russia"]
    text(doc, f"В девяти странах СНГ без России найдено {focus['candidates']} кандидатов среди "
         f"{n(focus['baseline'])} URL базы. Средняя тональность целых документов {number(focus['tone'])} "
         f"рассчитана по {focus['tone_n']} URL.")
    text(doc, f"Наблюдения охватывают {pct(coverage['paired_slots'], coverage['calendar_slots'], 2)} времени периода. "
         f"У {selection['headline_urls']} из {candidates} кандидатов правило сработало в заголовке. "
         f"Средний тон всех кандидатов равен {number(sensitivity['url_mean'])}, а в срезе заголовков "
         f"он составляет {number(sensitivity['headline_mean'])}. Интерпретация исторической памяти опирается "
         "на ручную проверку контекста.")
    if audit := data.get("cis-fulltext-review.json"):
        summary = audit["summary"]
        core = next(row for row in summary["categories"] if row["code"] == "memory_core")
        text(doc, f"Прочитан полный текст по всем {summary['reviewed']} кандидатам СНГ без России. "
             f"Историческая память составляет основную тему у {core['count']}. "
             f"В исследуемом периоде опубликованы {core['in_period']} из этих материалов.")
    if focused := data.get(REPORT_FILE):
        counts = focused["summary"]
        text(doc, f"Целевой поиск по памятным практикам дал ещё {counts['included']} подтверждённых "
             f"публикаций за период. С учётом первичной проверки корпус содержит "
             f"{counts['all_in_period']} полнотекстово подтверждённых материалов за период.")
        if counts.get("targeted_included"):
            text(doc, f"Дополнительные архивы GKG дали {counts['targeted_included']} публикации из Туркменистана. "
                 f"Подтверждённые публикации теперь представляют источники {counts['source_countries']} стран.")
        if (diversity := focused.get("turkmen_diversity")) and not diversity["publishers_added"]:
            text(doc, "В проверенных ответах и файлах GDELT не найдено новых подходящих публикаций других "
                 "изданий о Туркменистане. Полные тексты из других изданий рассмотрены в отдельном разделе.")
    if validation := data.get(VALIDATION_FILE):
        routes = validation["quality"]["routes"]
        added = sum(row["review_origin"] == "new" and not row["focused"] and row["outcome"] == "yes"
                    for row in validation["quality"]["rows"])
        text(doc, f"Вероятностная проверка дала ещё {added} случая за пределами проверяемой выдачи. "
             f"Доля подтверждённых в расширенной выдаче выросла с {pct(routes['catalog']['precision'][0], 1)} "
             f"до {pct(routes['combined']['precision'][0], 1)}. Результаты чувствительны к неделе и составу источников.")
    elif quality_audit := data.get(AUDIT_FILE):
        text(doc, f"Проверка пропусков и уточнённые правила расширили выборку. Новых подтверждённых "
             f"публикаций — {len(quality_audit['audit_findings'])}. Они доступны в веб-выпуске с отметкой об этапе отбора. "
             "В отчёт добавлены охват издателей, коды языков и отдельная разметка высказываний о прошлом.")

    page(doc, "1. План наблюдений и полнота загрузки")
    windows = stats.get("windows_per_stratum", 1)
    window_text = "по два 15-минутных слота" if windows == 2 else "по одному 15-минутному слоту"
    text(doc, "Период включает четыре последовательные недели. Каждый день UTC разделён на четыре шестичасовые страты. "
         f"В каждой заранее выбрано {window_text} по SHA-256 от даты, номера страты и опубликованного ключа. "
         "Для каждого слота запрашивались основной и переводной потоки GKG.", "ARCHIVE")
    if windows == 2:
        text(doc, "Первое окно каждой страты сохранено. Второе заранее выбрано из оставшихся 23 независимо от содержания. "
             "Архивы загружены последовательно с интервалом между стартами не менее 2,5 с. "
             "Расширение выполнили по исходным файлам GKG без новых обращений к DOC API.")
    counts = defaultdict(lambda: [0, 0, 0])
    for row in data["archive_coverage.csv"]:
        v = counts[row["stream"]]
        v[0] += 1
        v[1] += row["status"] == "ok"
        v[2] += row["eligible"] == "True"
    table(doc, ["Поток", "Запланировано ZIP", "Получено", "Включено"],
          [[{"main": "Основной", "translation": "Переводной"}[key], *vals] for key, vals in sorted(counts.items())],
          [2.95, 1.35, 1.1, 1.1], numeric=(1, 2, 3))
    text(doc, f"Включено {stats['paired_slots']} из {stats['planned_slots']} парных слотов на {stats['used_days']} датах. "
         "Для единообразия в основной корпус входят только слоты с обоими потоками. "
         f"В полном дне плана это {windows * 4} четвертей часа наблюдения в разных частях суток.")
    missing = [row for row in data["archive_coverage.csv"] if row["status"] != "ok"]
    if missing:
        text(doc, "Вне парной выборки остались интервалы с недоступными файлами. Точные отметки и статусы сохранены в журнале.")
        table(doc, ["Начало UTC", "Поток", "Последний статус"],
              [[r["start_utc"][:16].replace("T", " "), r["stream"], r["http_status"] or r["status"]] for r in missing[:8]],
              [2.25, 1.6, 2.65])
    text(doc, "Результаты описывают реализованную выборку. У повторно индексируемых URL вероятность попадания "
         "зависит от числа появлений, поэтому простое умножение уникальных наблюдений на 24 исказило бы объём корпуса. "
         "Каждый файл в журнале связан с URL и контрольной суммой.")

    page(doc, "2. Построение корпуса и словарь")
    text(doc, "Из GKG отобраны строки веб-источников с нормализуемым HTTP(S)-URL. Нормализация удаляет "
         "маркеры кампаний и фрагменты, унифицирует схему и www, сохраняя содержательные параметры. "
         "URL закрепляется за первым наблюдаемым в выбранных окнах архивом. Публикационная дата требует отдельного подтверждения.")
    table(doc, ["Стадия", "Количество", "Единица"],
          [["Прочитано", n(stats["input_rows"]), "строки GKG"],
           ["Прошли фильтры веб-источника", n(stats["eligible_row_occurrences"]), "наблюдения URL в файлах"],
           ["Свернуто как повтор по URL", n(stats["duplicates_removed"]), "повторные наблюдения"],
           ["Базовая выборка", n(baseline), "уникальные нормализованные URL"],
           ["Тематические кандидаты", n(candidates), "уникальные нормализованные URL"],
           ["Связи с карточками каталога", n(stats["pairs"]), "пары «карточка × URL»"]],
          [2.8, 1.05, 2.65], numeric=(1,))
    text(doc, "Искались последовательности токенов в заголовке, списке имён и списке организаций. "
         "Проверялись исходные выражения, русские названия, транслитерации и отдельные варианты на языках оригиналов. "
         "Для неоднозначных случаев заданы контекстные условия. Состав правила и сработавшее поле сохранены в выгрузке.", "GKG")
    text(doc, "Например, общее выражение об аннексии Крыма в карточке 1783 года требует признака эпохи. "
         "Для связанных карточек применены одинаковые тематические правила. Итоги по уникальным материалам "
         "и по связанным карточкам представлены отдельно.")
    text(doc, "Различие между пилотом и текущим исследованием отражает другой период, структуру выборки "
         "и правила отбора. Эти изменения учитываются при сравнении объёма найденных материалов.")

    page(doc, "3. Покрытие каталога и распределение тем")
    table(doc, ["Раздел", "Карточки", "С находками", "Связи", "URL в разделе"],
          [[r["title"], r["cards"], r["positive_cards"], n(r["pairs"]), n(r["unique_urls"])] for r in stats["sections"]],
          [2.78, .76, .9, .8, 1.26], numeric=(1, 2, 3, 4))
    text(doc, f"Без совпадений осталось {96 - stats['positive_cards']} карточек. Такой результат относится "
         "к конкретному словарю и выборке. Редкие темы и упоминания, отсутствующие в заголовке или распознанных именах, "
         "могли не попасть в поиск.")
    table(doc, ["Код", "Карточки с наибольшим объёмом", "URL", "Есть страна", "Есть тон"],
          [[r["topic_id"], r["title"], r["articles"], r["country_known"], r["tone_n"]] for r in top],
          [.65, 3.0, .7, 1.05, 1.1], numeric=(2, 3, 4))
    text(doc, f"Тематические URL относятся к {len({row['domain'] for row in articles})} доменам и составляют "
         f"{pct(candidates, baseline, 3)} базовой выборки. Итоги разделов перекрываются. "
         "Для итоговой частоты по каталогу применяется дедупликация по всем разделам.")

    page(doc, "4. Недельные объёмы и пригодность к сравнению")
    weeks = defaultdict(lambda: [0, 0, 0])
    for i, row in enumerate(stats["by_day"]):
        begin = stats["by_day"][i // 7 * 7]["day"]
        weeks[begin][0] += row["baseline_urls"]
        weeks[begin][1] += row["paired_slots"]
        weeks[begin][2] += row["candidate_urls"]
    table(doc, ["Неделя с UTC", "Парные слоты", "Все URL", "Кандидаты", "Доля, %"],
          [[start, slots, n(total), n(count), number(100 * count / total, 4) if total else "—"]
           for start, (total, slots, count) in weeks.items()], [1.35, 1.2, 1.2, 1.2, 1.55], numeric=(1, 2, 3, 4))
    figure = temporary / "weeks.png"
    chart_bars(figure, [(start, count) for start, (_, _, count) in weeks.items()], "Тематические кандидаты по неделям",
               "Уникальные URL всех карточек. Неделя первого индекса в выборке.")
    add_figure(doc, figure, "Рисунок 1. Недельное распределение тематических кандидатов GKG.",
               "Четыре недельных столбца отображают число уникальных тематических URL.")
    text(doc, "Для сравнения недель наряду с числом кандидатов используется доля от наблюдаемой базовой выборки. "
         "Колебания доли сами по себе не устанавливают причину изменения внимания к исторической теме.")
    text(doc, f"В заголовках {stats['title_cues']} уникальных кандидатов есть слова из словаря памяти. "
         "При чтении статьи нужно проверить, к какой части материала относится мемориальная рамка.")

    build_metrics(doc, data, stats, checks, names, by_id, top, primary, alt, baselines, check_path)


def build_metrics(doc, data, stats, checks, names, by_id, top, primary, alt, baselines, check_path):
    qa = stats["qa"]
    baseline = stats["baseline_urls"]
    candidate_count = stats["candidate_urls"]
    page(doc, "5. Страновые ряды и знаменатели")
    text(doc, f"Страна поставщика материала оценена по справочнику доменов GDELT 2018. "
         f"Он сопоставил {n(qa['mapping_2018_baseline'])} из {n(baseline)} URL базы и "
         f"{n(qa['mapping_2018_candidates'])} из {n(candidate_count)} тематических URL. "
         "Для неизвестных доменов сохраняется отдельная категория.", "SOURCE2018")
    selected = [(code, count) for code, count in primary.most_common() if code != "??"][:9]
    table(doc, ["Оценочная страна", "Код", "Кандидаты", "Все URL", "Доля, %"],
          [[names.get(code, code), code, n(count), n(baselines[code][0]), number(100 * count / baselines[code][0], 4)]
           for code, count in selected] + [[names["??"], "??", n(primary["??"]), n(baselines["??"][0]),
            number(100 * primary["??"] / baselines["??"][0], 4) if baselines["??"][0] else "—"]],
          [2.2, .65, 1.15, 1.05, 1.45], numeric=(2, 3, 4))
    text(doc, "Доля карточки — количество уникальных совпадений по оценочной стране и периоду, делённое на "
         "все наблюдаемые URL этой же страны и периода, умноженное на 100. В таблице раздела числитель объединён "
         "по всем темам с повторной дедупликацией URL. Числитель и знаменатель доступны для каждой карточки.")
    text(doc, "При ненулевом знаменателе нулевая доля означает отсутствие совпадений в наблюдаемых архивах. "
         "Пустая ячейка означает отсутствующий знаменатель или отсутствие наблюдений. "
         "Страна источника и место, упомянутое в тексте, хранятся в разных полях.")

    page(doc, "6. Чувствительность географии источников")
    comparable = qa["mapping_both_candidates"]
    agreement = qa["mapping_equal_candidates"]
    text(doc, f"Альтернативный справочник GDELT 2015–2021 указывает страну, которую домен чаще всего освещал. "
         f"По двум справочникам одновременно сопоставлены {comparable} тематических URL. "
         f"Код совпал у {agreement} из них ({pct(agreement, comparable)}). Географический фокус издания может "
         "отличаться от редакционной принадлежности.", "SOURCE2021")
    codes = [c for c, _ in selected[:8]]
    table(doc, ["Страна", "2018, URL", "2015–2021, URL", "Разница"],
          [[names.get(c, c), primary[c], alt[c], alt[c]-primary[c]] for c in (*codes, "??")],
          [2.5, 1.2, 1.5, 1.3], numeric=(1, 2, 3))
    combos = sorted([r for r in data["country_lookup_comparison.csv"] if r["country_2018"] != r["country_2021"]
                     and "??" not in (r["country_2018"], r["country_2021"])],
                    key=lambda r: int(r["candidate_urls"]), reverse=True)[:5]
    if combos:
        text(doc, "Наиболее частые расхождения среди URL, для которых определены оба кода")
        table(doc, ["Справочник 2018", "Справочник 2015–2021", "URL"],
              [[names.get(r["country_2018"], r["country_2018"]), names.get(r["country_2021"], r["country_2021"]),
                r["candidate_urls"]] for r in combos], [2.6, 2.8, 1.1], numeric=(2,))
    text(doc, "Обе классификации происходят из GDELT и не являются независимой проверкой места редакции. "
         "Например, совпадение двух классификаций для международной организации может описывать фокус её материалов. "
         "Динамику отдельных стран следует читать рядом с полнотой и неоднозначностью сопоставления доменов.")

    page(doc, "7. Архивная тональность и числовой контроль")
    text(doc, "V2Tone относится к документу целиком. Значение проверено на допустимый диапазон "
         "от −100 до +100 и равенство разности положительной и отрицательной долей в пределах допуска округления.")
    totals = stats["tones"]
    table(doc, ["Числовой контроль", "Значение"],
          [["Корректные наблюдения на уровне архивных строк", n(qa.get("tone_ok", 0))],
           ["Отсутствующее значение V2Tone", n(qa.get("tone_missing", 0))],
           ["Некорректный диапазон или формат", n(qa.get("tone_invalid", 0))],
           ["Несогласованность компонента и суммы", n(qa.get("tone_inconsistent", 0))],
           ["Уникальные тематические URL с тоном", n(totals["tone_n"])],
           ["Среднее / медиана по уникальным тематическим URL", number(totals["tone_mean"]) + " / " + number(totals["tone_median"])],
           ["Минимум / максимум", number(totals["tone_low"]) + " / " + number(totals["tone_high"])]],
          [4.25, 2.25])
    table(doc, ["Карточка", "N", "Среднее", "Медиана"],
          [[r["title"], r["tone_n"], number(r["tone_mean"]), number(r["tone_median"])] for r in top[:8]],
          [3.65, .85, 1.0, 1.0], numeric=(1, 2, 3))
    text(doc, "В выгрузке для каждой карточки сохранены число оценок, среднее, медиана и диапазон. "
         "Значения с числом оценок меньше пяти помечены как малые срезы. На среднее влияют языки, "
         "состав источников и содержание публикаций за пределами контекста исследуемой фигуры.")

    page(doc, "8. Что подтверждено прямым запросом DOC API")
    text(doc, "Проверки отправлялись через одну очередь с паузой, сохранением ответа и дополнительной отсрочкой после HTTP 429. "
         "Контрольные запросы проверяют способность API вернуть числовой ряд, его структуру и диапазон значений.", "DOC")
    human = {"ok": "получено", "rate_limited": "лимит 429", "network_error": "сбой сети",
             "service_error": "ошибка API", "invalid_response": "неверный ответ"}
    table(doc, ["Тема запроса", "Режим", "Окно UTC", "Ответ", "Серии / точки"],
          [[r["query"], "Страна" if r["mode"] == "TimelineSourceCountry" else "Тональность",
            r["start"][6:] + "." + r["start"][4:6] + " — " + r["end"][6:] + "." + r["end"][4:6],
            human.get(r["status"], r["status"]), f"{r['series']} / {r['points']}" if r["points"] else "—"]
           for r in checks], [1.55, .95, 1.25, 1.40, 1.35], small=10)
    verified = [[r["query"], "Страна" if r["mode"] == "TimelineSourceCountry" else "Тональность",
                 r["dates"], number(r["min"]) + " … " + number(r["max"]), r["issues"]] for r in checks if r["values"]]
    if verified:
        table(doc, ["Тема", "Режим", "Даты с метками", "Диапазон", "Ошибки проверки"],
              verified, [1.45, .95, 1.15, 1.35, 1.60], small=10.2, numeric=(2, 4))
    text(doc, "Даты с метками считаются по реально возвращённым точкам. Проверка ошибок включает повтор даты внутри "
         "серии и выход из допустимого диапазона. Исходные ответы, даты и контрольные суммы находятся в пакете. "
         "Неполученные ответы оставлены пропусками.")
    text(doc, "Ряд DOC основан на полнотекстовом поиске и собственной схеме нормирования. Ряд GKG основан "
         "на метаданных и отношениях внутри наблюдаемых архивов. Эти ряды используются как отдельные измерения.")

    build_review(doc, data, stats, by_id, check_path)


def build_review(doc, data, stats, by_id, check_path):
    page(doc, "9. Историческая память и ручная проверка")
    reviewed = [r for r in data["review.csv"] if r["decision"]]
    choices = {"memory": "Явное обращение к памяти", "historical": "Историческое изложение",
               "incidental": "Побочное упоминание", "uncertain": "Контекст неясен по заголовку"}
    text(doc, f"Для ручной проверки отобрано {stats['review_selected']} кандидатов, с равным верхним пределом "
         f"по разделам и исключением повторных URL. Проверено {len(reviewed)} записей. Это чтение заголовков "
         "и метаданных одним разметчиком. Оно проверяет риски словаря на конкретных примерах.")
    if stats.get("review_run_id"):
        text(doc, "Эти решения относятся к заголовкам первого выпуска. Полные тексты кандидатов слоя СНГ без России рассмотрены отдельно.")
    if reviewed:
        breakdown = Counter(r["decision"] for r in reviewed)
        table(doc, ["Решение по заголовку", "URL"],
              [[desc, breakdown[key]] for key, desc in choices.items()], [5.1, 1.4], numeric=(1,))
        illustrations = []
        for label in choices:
            row = next((r for r in reviewed if r["decision"] == label), None)
            if row:
                illustrations.append([by_id[row["topic_id"]]["title"], choices[label], row["note"]])
        table(doc, ["Карточка", "Решение", "Основание"], illustrations, [2.0, 1.7, 2.8], small=10.3)
    exemplars = ("i-01", "ii-16", "iii-15", "iv-20")
    table(doc, ["Карточка прежнего пилота", "Совпадения", "По заголовку", "Слова памяти"],
          [[by_id[tid]["title"], by_id[tid]["articles"], by_id[tid]["title_matches"], by_id[tid]["title_cues"]] for tid in exemplars],
          [2.8, .9, 1.35, 1.45], small=10.3, numeric=(1, 2, 3))
    text(doc, "Для публикационного корпуса требуется вторая независимая разметка и протокол разногласий. "
         "Упоминание в современном контексте, пересказ исторического события и памятная практика учитываются отдельно.")

    page(doc, "10. Устойчивость выводов")
    quality = data["quality-summary.json"]
    coverage, selection, countries, sensitivity = (quality[key] for key in ("coverage", "selection", "countries", "tone"))
    text(doc, f"Получены все запланированные пары архивов. Они охватывают "
         f"{pct(coverage['paired_slots'], coverage['calendar_slots'], 2)} календарного времени исследования. "
         f"Совпадения отмечены в {coverage['positive_event_cards']} из {coverage['event_cards']} карточек событий.")
    text(doc, f"У {selection['headline_urls']} из {stats['candidate_urls']} URL правило сработало в заголовке "
         f"хотя бы одной карточки. У {selection['metadata_only_urls']} URL совпадение найдено в именах или организациях. "
         f"Заголовочный список слов сработал в {selection['reviewed_memory_with_title_cue']} из "
         f"{selection['reviewed_memory']} размеченных случаев обращения к памяти. Это результат проверки отобранных примеров.")
    doc.add_heading("Средняя тональность при разных правилах отбора", level=2)
    table(doc, ["Срез", "Единиц", "Средний V2Tone"],
          [["Все URL", sensitivity["url_count"], number(sensitivity["url_mean"])],
           ["Группы совпадающих заголовков", sensitivity["title_groups"], number(sensitivity["title_weighted_mean"])],
           ["Есть совпадение в заголовке", selection["headline_urls"], number(sensitivity["headline_mean"])],
           ["Совпадение в именах или организациях", selection["metadata_only_urls"], number(sensitivity["metadata_only_mean"])]],
          [4.1, .9, 1.5], numeric=(1, 2), small=10.4)
    text(doc, f"При исключении по одной неделе среднее лежит между {number(sensitivity['leave_week_out_min'])} "
         f"и {number(sensitivity['leave_week_out_max'])}. Для проверки повторов равный вес присвоен группам "
         "совпадающих заголовков после нормализации. Короткие заголовки до 19 знаков учтены по одному URL. "
         "V2Tone измеряет тон всего материала.")
    doc.add_heading("Смена географического справочника", level=2)
    comparison = [[RUS_COUNTRIES[row["code"]],
                   f"{n(row['n_2018'])} / {n(row['base_2018'])}", pct(row["n_2018"], row["base_2018"], 4),
                   f"{n(row['n_2021'])} / {n(row['base_2021'])}", pct(row["n_2021"], row["base_2021"], 4)]
                  for row in countries["rows"] if row["code"] in {"US", "RS", "IN", "UP"}]
    table(doc, ["Страна", "URL 2018", "Доля 2018", "URL 2021", "Доля 2021"], comparison,
          [1.32, 1.38, 1.21, 1.38, 1.21], numeric=(1, 2, 3, 4), small=10.2)
    text(doc, f"Пересчитаны оба числа дроби. Для {countries['different_both']} URL с двумя присвоенными кодами "
         "страны различаются. Справочник 2015–2021 отражает географический фокус издания. "
         "Методы обоих справочников описаны в разделе о страновом сопоставлении.")

    page(doc, "11. Страны СНГ")
    cis = quality["cis"]
    total = cis["total"]
    text(doc, f"В десяти странах группы найдено {total['candidates']} кандидатов среди "
         f"{n(total['baseline'])} уникальных URL. Доля составляет {pct(total['candidates'], total['baseline'], 4)}. "
         "Состав группы зафиксирован для изучаемого периода.", "CIS")
    text(doc, "Туркменистан включён как ассоциированный участник.", "CIS_TM")
    text(doc, "Молдова включена с учётом срока завершения выхода 8 апреля 2027 года.", "CIS_MD")
    focus = cis["without_russia"]
    comparison = cis.get("reference")
    prior_counts = ({row["code"]: row["candidates"] for row in comparison["countries"]}
                    | {"CIS": comparison["total"]["candidates"], "CIS9": comparison["without_russia"]["candidates"]}) if comparison else {}
    if comparison:
        text(doc, "Стрелка показывает изменение числа кандидатов между выпусками. Остальные показатели относятся к расширенной выборке.")
    rows = [{"code": "CIS9", "label": "СНГ без России"} | focus,
            {"code": "CIS", "label": "СНГ в целом"} | total, *cis["countries"]]
    table(doc, ["Оценочная страна", "Кандидаты", "База URL", "Доля, %", "С V2Tone", "Ср. тон"],
          [[row["label"],
            (f"{n(prior_counts[row['code']])} → " if row["code"] in prior_counts else "") + n(row["candidates"]), n(row["baseline"]),
            number(100 * row["candidates"] / row["baseline"], 4) if row["baseline"] else "—",
            n(row["tone_n"]), number(row["tone"])] for row in rows],
          [1.86, 1.05, 1.0, .9, .88, .81], small=10.4, numeric=(1, 2, 3, 4, 5))
    russia = next(row for row in cis["countries"] if row["code"] == "RS")
    rest = cis["without_russia"]
    text(doc, f"На Россию приходится {russia['candidates']} из {total['candidates']} кандидатов. "
         f"После исключения России средний тон составляет {number(rest['tone'])} по {rest['tone_n']} URL. "
         "Доли и средние в малых срезах чувствительны к каждому материалу.")
    text(doc, "Слой использует оценочную страну источника по справочнику доменов 2018 года. "
         "Региональная доля получена из суммы числителей и знаменателей стран. "
         "Средний тон рассчитан по отдельным публикациям с V2Tone.")

    page(doc, "12. Расширенная выборка по девяти странам СНГ")
    if old := comparison:
        base = old["without_russia"]
        text(doc, "Первый и расширенный выпуски относятся к одним датам. Разница показывает эффект дополнительного "
             "архивного покрытия внутри периода.")
        table(doc, ["Версия", "Парные окна", "Кандидаты", "База URL", "Доля, %", "Ср. тон"],
              [["Первый выпуск", old["paired_slots"], base["candidates"], n(base["baseline"]),
                number(base["share_pct"], 4), number(base["tone"])],
               ["Расширенный выпуск", stats["paired_slots"], focus["candidates"], n(focus["baseline"]),
                number(focus["share_pct"], 4), number(focus["tone"])]],
              [1.73, 1.0, 1.05, 1.0, .9, .82], small=10.4, numeric=(1, 2, 3, 4, 5))
    doc.add_heading("Недельные ряды СНГ без России", level=2)
    table(doc, ["Неделя с UTC", "Кандидаты", "База URL", "Доля, %", "С V2Tone", "Ср. тон"],
          [[row["from"], row["candidates"], n(row["baseline"]), number(row["share_pct"], 4), row["tone_n"], number(row["tone"])]
           for row in cis["without_russia_weekly"]],
          [1.85, 1.05, 1.0, .9, .88, .82], small=10.4, numeric=(1, 2, 3, 4, 5))
    affinity = cis["without_russia_affinity_2021"]
    text(doc, f"Справочник географического фокуса 2015–2021 даёт {affinity['candidates']} кандидатов "
         f"при базе {n(affinity['baseline'])} URL и доле {pct(affinity['candidates'], affinity['baseline'], 4)}. "
         "В этом сопоставлении одновременно перераспределены кандидаты и знаменатели.")
    text(doc, "Числа за неделю объединяют совпадения всех карточек с дедупликацией по URL. "
         "Для сравнения конкретных тем используйте дневные или недельные ряды по каждой карточке.")
    text(doc, f"Автоматическое правило для заголовков сработало у {focus['headline_matches']} "
         f"из {focus['candidates']} кандидатов группы." +
         (" Итоги чтения полных текстов приведены в следующем разделе." if "cis-fulltext-review.json" in data else ""))
    if "positive_cards" in focus:
        text(doc, f"Совпадения есть в {focus['positive_countries']} из девяти стран и в "
             f"{focus['positive_cards']} из 96 карточек. Карточек событий с совпадениями "
             f"в этом срезе {focus['positive_event_cards']} из {coverage['event_cards']}.")

    audit = data.get("cis-fulltext-review.json")
    if audit:
        build_fulltext_review(doc, audit)
    grant_section = 13 + bool(audit)
    if focused := data.get(REPORT_FILE):
        build_focused_search(doc, focused, grant_section)
        grant_section += 1
    if quality := data.get(AUDIT_FILE):
        build_research_audit(doc, quality, grant_section)
        grant_section += 1
    if validation := data.get(VALIDATION_FILE):
        build_validation(doc, validation, grant_section)
        grant_section += 1
    if followup := data.get(RESEARCH_FOLLOWUP):
        build_followup(doc, followup, data.get(VALIDATION_FILE), grant_section)
        grant_section += 1
    if addendum := data.get(ADDENDUM):
        build_addendum(doc, addendum, grant_section)
        grant_section += 1
    if iteration := data.get(DICTIONARY_VALIDATION):
        build_dictionary_validation(doc, iteration, data["cis9-sensitivity.csv"], grant_section)
        grant_section += 1
    if revision := data.get(DICTIONARY_REVISION):
        build_dictionary_revision(doc, revision, grant_section)
        grant_section += 1
    if fulltext_trial := data.get(FULLTEXT_HOLDOUT):
        build_fulltext_holdout(doc, fulltext_trial, grant_section)
        grant_section += 1
    if expanded := data.get(EXPANDED_FULLTEXT):
        build_expanded_fulltext(doc, expanded, grant_section)
        grant_section += 1
    if revised_rules := data.get(FULLTEXT_RULES):
        build_fulltext_rules(doc, revised_rules, grant_section)
        grant_section += 1
    if semantic := data.get(SEMANTIC):
        build_semantic(doc, semantic, grant_section)
        grant_section += 1
    page(doc, f"{grant_section}. Показатели гранта и правила использования")
    table(doc, ["Показатель", "Передаётся в отчёт", "Проверяемое основание"],
          [["Охват каталога", "96 карточек", "cards.csv содержит строку каждой карточки."],
           ["Окна наблюдений", f"{stats['paired_slots']} парных слотов", "archive_manifest.json и archive_audit.csv."],
           ["Базовая выборка", n(stats["baseline_urls"]) + " URL", "country_baselines_2018_2021.csv, ALL за период."],
           ["Тематическая выборка", n(stats["candidate_urls"]) + " URL", "articles.csv после очистки и дедупликации."],
           ["Связи по карточкам", n(stats["pairs"]), "matches.csv, одна строка на пару."],
           ["Наблюдаемая тональность", n(stats["scored_candidates"]) + " URL", "Поле tone и файл tone_series.csv."],
           ["Разметка риска отбора", str(stats["review_completed"]) + " URL", "review.csv и опубликованные правила."]] +
          ([["Полнотекстовая проверка СНГ без России", str(audit["summary"]["reviewed"]) + " URL",
             "cis-fulltext-review.csv с решениями и основаниями."]] if audit else []) +
          ([["Дополнительные подтверждённые публикации", str(focused["summary"]["included"]) + " URL",
             "cis-memory-search.csv с датами, ссылками и решениями."]] if focused else []),
          [2.0, 1.55, 2.95], small=10.3)
    doc.add_heading("Для статьи", level=2)
    bullets(doc, [
        "Указывать точные даты UTC, схему отбора окон, источники и единицу анализа.",
        "Сопоставлять доли при одинаковом знаменателе, публиковать размеры срезов и статистику пропусков.",
        "Различать совпадение, заголовочный признак памяти и вручную подтверждённую интерпретацию.",
        "Страну редакции и контекст эмоционального высказывания проверять отдельно для ключевых выводов.",
    ])
    text(doc, "Для исследования с полным текстом на большем диапазоне дат пригоден отдельный маршрут "
         "через Web News NGrams и GDELT Article List. Потребуются утверждённые словари для языков, "
         "проверка доступных партиций и оценка стоимости вычислений.", "NGRAMS")

    page(doc, "Выводы, основания и границы интерпретации")
    table(doc, ["Что измерено", "Наблюдения и файлы", "Границы интерпретации"],
          evidence_rows(stats, data["quality-summary.json"], followup),
          [1.50, 2.67, 2.33], small=10.4)

    page(doc, f"{grant_section + 1}. Аудит и воспроизведение")
    text(doc, f"Идентификатор расширенного запуска {stats['run_id']}. Данные можно повторно собрать из файлов "
         "без обращения к DOC API. Проект хранит ключ выборки, версию словаря, два справочника доменов и хеши архивов.")
    numbered(doc, [
        "Проверить archive_manifest.json и archive_coverage.csv. Воспроизвести выбранные слоты по collect_extended.py.",
        "Запустить analyze_extended.py с той же версией topics.json и extended_aliases.json.",
        "Из country_series.csv выбрать агрегаты day, week или all. ALL объединяет известные и неизвестные страны.",
        "Сверить числители со строками matches.csv, а знаменатели — с country_baselines_2018_2021.csv.",
        "Выполнить verify_extended.py и quality_summary.py --embed для обновления аудита и проверок устойчивости.",
        "Для отчёта Word выполнить make_extended_report.py после арбитража разметки и проверки исходных файлов.",
    ])
    if check_path.exists():
        validation = json.loads(check_path.read_text(encoding="utf-8"))
        text(doc, f"Независимая сверка пересчитала {n(validation['country_rows'])} страновых строк и "
             f"{n(validation['tone_rows'])} строк тональности из выгруженных наблюдений. "
             f"Проверено {validation['archives_verified']} контрольных сумм входных файлов. Границы выборки "
             f"и два справочника сверены с исходными данными. Для {validation['candidate_raw_tones_verified']} "
             "кандидатов оценки тональности сопоставлены с исходным GKG.")
    text(doc, "При сравнении DOC и GKG проверяются окно, единица наблюдения, состав источников и знаменатель. "
         "Для архивного ряда исходные файлы позволяют восстановить каждый шаг измерения.")
    for section, row in enumerate(stats["sections"], 1):
        page(doc, f"Приложение {section}. {row['title']}")
        values = [[r["topic_id"], r["title"], r["articles"], r["country_known"], r["tone_n"], number(r["tone_mean"])]
                  for r in data["cards.csv"] if int(r["section"]) == section]
        text(doc, "URL — тематические кандидаты в метаданных GKG. Колонки «Страна» и «Тон» показывают "
             "число URL с доступным признаком. Среднее относится к полному тексту по шкале GDELT.")
        table(doc, ["Код", "Карточка", "URL", "Страна", "Тон", "Ср. тон"], values,
              [.65, 3.1, .63, .73, .58, .81], small=9.9, numeric=(2, 3, 4, 5))

    page(doc, "Источники и комплект доказательств")
    for label, url in [
        ("GDELT Project. Raw Data Files и документация", ARCHIVE_DOC),
        ("GDELT Project. Индекс архивов 2.0", MASTER),
        ("GDELT Project. GKG 2.1 Codebook, включая Tone и локации", GKG),
        ("GDELT Project. Страновой справочник доменов 2018", SOURCE_2018),
        ("GDELT Project. Справочник географического фокуса 2015–2021", SOURCE_2021),
        ("GDELT Project. DOC API, режимы и параметры", GDELT),
        ("GDELT Project. Ретроспективный поиск по NGrams", NGRAMS),
    ]:
        p = doc.add_paragraph(style="List Bullet")
        hyperlink(p, label, url)
    doc.add_heading("Файлы для передачи и повторного анализа", level=2)
    bullets(doc, [
        "GDELT_Extended_Evidence.zip — таблицы кандидатов, статистика, словарь, ряды, журналы и GeoJSON.",
        "archive_manifest.json — первичный список архивов и статус каждой загрузки.",
        "doc_api_checks.json — прямые проверки API с исходными ответами и датами.",
        "cards.csv — 96 строк каталога. matches.csv — доказательства совпадения на уровне карточки и URL.",
        "country_series.csv и tone_series.csv — вычисленные ряды. review.csv — выборка и решения первичной разметки.",
        "quality-summary.json — проверки устойчивости отбора, страновых долей и средней тональности.",
    ] + (["cis-fulltext-review.csv — полнотекстовая разметка кандидатов СНГ без России."] if audit else []) +
            (["cis-memory-search.csv и cis-memory-candidates.csv — полный журнал решений и заголовочных совпадений "
              "целевого поиска."] if focused else []))
    doc.add_heading("Цитирование и статус проверки", level=2)
    text(doc, "Для цитирования веб-выпуска используйте идентификатор из release.json и текст citation.txt. "
         "В статье укажите период UTC, показатель, параметры среза и соответствующий CSV. "
         "Источник данных — The GDELT Project, Global Knowledge Graph 2.1.")
    if followup and not followup["holdout"]["agreement"]:
        text(doc, "Для основного периода и контрольной недели подготовлены слепые ведомости. "
             "В контрольной неделе доступен один набор решений. Статус независимой разметки фиксируется при обновлении выпуска.")


def build_fulltext_review(doc, audit):
    summary, rows = audit["summary"], audit["rows"]
    core = next(row for row in summary["categories"] if row["code"] == "memory_core")
    page(doc, "13. Полнотекстовая проверка СНГ без России")
    text(doc, f"Прочитан полный текст по всем {summary['reviewed']} кандидатам. "
         f"Историческая память составляет основную тему у {core['count']}. "
         f"В исследуемом периоде вышли {core['in_period']} из них и {summary['published_in_period']} материалов в целом. "
         "Даты публикации взяты у издателей. Для новости в агрегаторе прочитан текст, на который ведёт ссылка на источник.")
    table(doc, ["Решение", "Все тексты", "В периоде", "Критерий"],
          [[row["label"], row["count"], row["in_period"], row["rule"]] for row in summary["categories"]],
          [2.05, .72, .76, 2.97], numeric=(1, 2), small=10.4)
    doc.add_heading("Материалы с исторической памятью в центре текста", level=2)
    for row in (item for item in rows if item["category"] == "memory_core"):
        paragraph = doc.add_paragraph(style="List Bullet")
        hyperlink(paragraph, row["label"], row["read_url"])
        paragraph.add_run(f" ({row['published']}). {row['reason']}")
    text(doc, "Автоматическое совпадение в заголовке зависит от словаря. Заголовок NewsMaker содержит имя "
         "Махатмы Ганди в косвенном падеже. Разметка отражает решения Codex по текстам кандидатов. "
         "Средние значения V2Tone в страновых рядах относятся к полным документам исходного набора.")
    for offset in range(0, len(rows), 11):
        subset = rows[offset:offset + 11]
        page(doc, f"Полнотекстовая разметка. Публикации {offset + 1}–{offset + len(subset)}")
        listing = table(doc, ["№", "Источник и дата издания", "Решение и основание"],
                        [[offset + i, f"{row['country_label']} · {row['published']}",
                          f"{row['classification']}. {row['reason']}"] for i, row in enumerate(subset, 1)],
                        [.34, 1.86, 4.3], small=10.0, numeric=(0,))
        for cell, row in zip((entry.cells[1] for entry in listing.rows[1:]), subset):
            para = cell.paragraphs[0]
            para.add_run().add_break()
            hyperlink(para, row["label"], row["read_url"])


def build_focused_search(doc, focused, section):
    s = focused["summary"]
    old_hits = focused["prior_hits"]
    old_core = sum(row["category"] == "memory_core" and row["in_period"] for row in old_hits)
    page(doc, f"{section}. Целевой поиск исторической памяти")
    text(doc, f"Поиск {focused['version']} обработал заголовки {n(focused['with_title'])} из "
         f"{n(focused['scanned'])} URL девяти стран в {focused['archives']} локальных архивах GKG. "
         f"В этих архивах выявлено {focused.get('balanced_hits', s['hits'])} совпадений. "
         "Поиск учитывал явную коммеморацию, действия с памятниками или историческими документами, публичное "
         "представление наследия и памятные даты.")
    text(doc, f"Новые правила нашли {len(old_hits)} из {focused['prior_reviewed']} ранее проверенных URL, "
         f"включая {old_core} из {focused['prior_core_in_period']} подтверждённых публикаций за период. "
         f"С учётом добора по Туркменистану решение принято по всем {s['reviewed']} новым кандидатам. "
         f"Прочитано {s['read']} полных текстов. "
         f"В корпус вошли {s['included']} новых публикаций, датированных самим издателем внутри периода "
         "и посвящённых памятной практике, связанной хотя бы с одной страной группы.")
    table(doc, ["Страна", "База URL", "Кандидаты", "Отобрано", "Прочитано", "В корпусе", "Практика"],
          [[row["label"], n(row["baseline"]),
            f"{row['hits']-row.get('targeted_hits', 0)} + {row['targeted_hits']}" if row.get("targeted_hits") else row["hits"],
            row["reviewed"], row["read"],
            row["included"], row["placements"]] for row in focused["countries"]],
          [1.50, .79, .92, .8, .91, .82, .76], numeric=(1, 2, 3, 4, 5, 6), small=9.9)
    text(doc, "Первые пять числовых колонок группируют URL по оценочной стране издателя. Последняя показывает "
         "географию памятной практики по прочитанному тексту. Одна публикация может относиться к нескольким странам.")
    if focused.get("extra_archives"):
        text(doc, "Числа после плюса в столбце «Кандидаты» получены в дополнительных окнах Туркменистана. "
             "База URL относится к исходному плану архивных наблюдений.")
    text(doc, f"Выборка целевая. Полученные числа показывают состав проверенного корпуса. Страновые ряды по "
         f"каталогу сохраняют прежний знаменатель. Средний GKG V2Tone по {s['tone_n']} новым включённым статьям "
         f"составляет {number(s['tone_mean'])} и описывает тон целых документов.")
    text(doc, f"Разметка {focused['reviewer']}, {focused['reviewed_on']}. "
         f"Идентификатор слоя {focused['release_id']}.")

    page(doc, "Что добавил целевой поиск")
    if s["practices"]:
        text(doc, "Основная практика в каждом включённом материале. " + ". ".join(
            f"{label} — {count}" for label, count in sorted(s["practices"].items(), key=lambda item: (-item[1], item[0]))
        ) + ".")
    for label, count in s["related_cases"].items():
        text(doc, f"{label} фигурирует в {count} разных текстах. Единица счёта — публикация.")
    text(doc, f"Всего за период подтверждено {s['all_in_period']} публикаций с учётом "
         f"{focused['prior_core_in_period']} материалов первого прохода. "
         f"Новые публикации представляют источники {s['source_countries']} стран и памятные практики "
         f"в {s['practice_countries']} странах. Для статьи доступны первичные ссылки, основания включения "
         "и журнал всех решений. Для грантового отчёта это показатель подтверждённого корпуса.")
    doc.add_heading("Решения по новым кандидатам", level=2)
    table(doc, ["Решение по основному содержанию", "URL"],
          [[REVIEW_TYPES[category], count] for category, count in s["categories"].items()],
          [5.50, 1.0], numeric=(1,), small=10.4)
    text(doc, f"Основная тема памяти установлена у {s['core']} текстов. "
         "Дата оригинала и география проверялись отдельно. Кодирование выполнено одним аналитиком. "
         "Заголовочный отбор может пропускать материалы с признаком только в основном тексте. "
         "Для повторного расчёта используется cis_memory.py.")
    if focused.get("extra_archives"):
        doc.add_heading("Туркменистан. Дополнительные окна GKG", level=2)
        text(doc, f"Запросов DOC ArtList — {focused['doc_api_requests']}, ответов HTTP 429 — {focused['doc_http_429']}. "
             f"Поиск продолжен по опубликованным "
             f"ZIP GKG. По времени выхода потенциальных публикаций выбрали дополнительные 15-минутные окна. "
             f"Проверено {focused['extra_archives']} дополнительных файлов. По полному тексту и дате "
             f"в основной корпус включено {s['targeted_included']} публикаций. Номера записей и хеши ZIP "
             "приведены в turkmenistan-gkg-audit.json, ответы DOC — в turkmenistan-doc-search.json.")
        if focused.get("turkmen_reviewed_on"):
            text(doc, f"Проверка полных текстов завершена {local_date(date.fromisoformat(focused['turkmen_reviewed_on']))}")
    if extra := focused.get("external_case"):
        doc.add_heading("Туркменистан. Проверка пробела в архивном отборе", level=2)
        p = doc.add_paragraph()
        hyperlink(p, extra["label"], extra["url"])
        p.add_run(f" ({extra['published']}). {extra['reason']} Внешний пример вне подсчётов GKG. ")
        hyperlink(p, "Список ЮНЕСКО", extra["reference"])

    if review := focused.get("turkmen_diversity"):
        page(doc, "Туркменистан. Проверка других изданий")
        text(doc, f"Искали публикации других редакций о музейной работе, сохранении памятников, "
             f"рукописях и коммеморации за тот же период. Проверено {review['gkg_checked']} архивных файлов GKG "
             f"и {review['gal_checked']} файлов GDELT Article List. Проверено {review['frontpages_checked']} "
             f"снимков ссылок с главных страниц, из них {review['frontpages_empty']} оказались пустыми. "
             f"Из {review['doc_attempts']} новых обращений "
             f"к DOC API {review['doc_throttled']} вернули HTTP 429. Ответов с HTTP 200 и без списка статей — "
             f"{review['doc_unusable']}. Ответы и контрольные суммы файлов приведены в пакете доказательств.")
        if scan := review.get("title_scan"):
            text(doc, f"Отдельная сверка заголовков охватила {scan['archives']} локальных файлов GKG. "
                 "Искали публикации о Туркменистане в изданиях других стран, за исключением России, "
                 "и в местных изданиях помимо News Central Asia. "
                 f"Совпадений по сочетанию тематических и географических признаков — {len(scan['matches'])}.")
        if review["publishers_added"]:
            text(doc, f"В корпусе Туркменистана {review['period_count']} публикаций. Дополнительный поиск "
                 f"расширил его на {review['publishers_added']} других изданий.")
        else:
            text(doc, f"В проверенных ответах и файлах GDELT записи по новым подходящим публикациям "
                 f"других изданий не найдены. Корпус Туркменистана по-прежнему включает "
                 f"{review['period_count']} текста News Central Asia об одной традиции. "
                 "Обобщения о разнообразии туркменских медиа по нему не делаются.")
        if review["external_cases"]:
            doc.add_heading("Публикации, проверенные по оригиналам", level=2)
            text(doc, "Для включения этих материалов в основной корпус требуется запись GDELT. "
                 "Ссылки приведены для качественного сопоставления сюжетов.")
            for case in review["external_cases"]:
                p = doc.add_paragraph(style="List Bullet")
                hyperlink(p, case["label"], case["url"])
                p.add_run(f" ({case['outlet']}, {case['published']}). {case['reason']}")

    included = [row for row in focused["rows"] if row["included"]]
    for offset in range(0, len(included), 9):
        subset = included[offset:offset + 9]
        page(doc, f"Новые подтверждённые тексты. Публикации {offset + 1}–{offset + len(subset)}")
        for row in subset:
            p = doc.add_paragraph(style="List Bullet")
            hyperlink(p, row["label"], row["read_url"])
            p.add_run(f" ({row['published']}, {row['country_label']}). {row['reason']}")
            if row.get("route") == "targeted_gkg":
                p.add_run(f" Архив GKG {row['title_archive']}.")


def build_research_audit(doc, audit, section):
    page(doc, f"{section}. Проверка охвата и полноты поиска")
    text(doc, f"Идентификатор проверки {audit['audit_id']}. Источники и языки сверены в тех же парных "
         "15-минутных архивах. Страна источника и объединение поддоменов заданы справочником GDELT 2018.")
    rows = []
    for row in audit["sources"]:
        languages = ", ".join(f"{key} {n(value)}" for key, value in list(row["languages"].items())[:3])
        rows.append([row["label"], n(row["urls"]), row["publishers"], row["days_with_source"],
                     row["dominant_publisher"] + " · " + pct(row["dominant_urls"], row["urls"]),
                     n(row["language_known"]), languages])
    table(doc, ["Страна", "URL", "Домены", "Дни", "Первый домен и доля", "Язык задан", "Частые коды"],
          rows, [.95, .53, .65, .42, 1.65, .70, 1.6], small=9.4, numeric=(1, 2, 3, 5))
    text(doc, "Язык оригинала взят из поля srclc. Английский или любой другой язык без кода не подставлялся. "
         "Дни считаются по времени архивного наблюдения, а поддомены могут объединяться справочником. "
         "Известное место памятной практики кодировалось по полному тексту.")
    tm = next(row for row in audit["sources"] if row["country"] == "TX")
    text(doc, f"Для Туркменистана доступны {tm['urls']} URL от {tm['publishers']} доменов за "
         f"{tm['days_with_source']} из 28 дней. На {tm['dominant_publisher']} приходится {tm['dominant_urls']} URL, "
         f"код языка есть у {tm['language_known']}. Два подтверждённых материала остаются у одного издания "
         "и относятся к одной традиции. Страновые ряды характеризуют это покрытие наблюдения.")
    page(doc, "Слепая ведомость и повторный поиск")
    text(doc, f"Сформирована ведомость на {audit['sample_total']} URL. В неё входят {len(audit['stance'])} ранее "
         f"подтверждённых и {len(audit['misses'])} URL вне прежней выдачи. Для каждой страны брались два URL "
         "по фиксированному хешу и, при наличии, один дополнительный заголовок с близкой тематикой.")
    text(doc, f"Из URL вне выдачи прочитано {audit['reviewed_misses']}. Для {audit['found_core_misses']} "
         "текстов подтверждены памятные практики. Стратифицированный отбор описывает причины пропусков. "
         "Оценка полноты корпуса потребует вероятностной выборки с известными весами по всей рамке.")
    if audit["agreement"]:
        for item in audit["agreement"]:
            text(doc, f"Согласие {' / '.join(item['coders'])}: {pct(item['agreement'], 1)} на {item['n']} общих "
                 f"решениях, каппа Коэна {number(item['kappa'])}.")
    else:
        text(doc, f"Разметчиков с решениями — {audit['reviewer_count']}. Для расчёта согласия и каппы Коэна "
             "нужна независимая разметка общих URL. Пустая ведомость и правила включены в комплект.")
    followup = audit["followup"]
    new = [row for row in followup["rows"] if not row["in_prior_search"]]
    text(doc, f"В профиле {followup['version']} добавлены армянские словоформы исторической памяти, "
         "варианты названия Спитакского землетрясения в окне 5–9 декабря и сочетания для местных музеев "
         f"художников. На исходной рамке получено {len(followup['rows'])} совпадений, из них {len(new)} новых "
         "для прежнего поиска. Все новые совпадения прочитаны.")
    for item in audit["audit_findings"]:
        par = text(doc, f"{item['published']} · {item['label']}. {item['reason']} ")
        hyperlink(par, "Источник", item["url"])
    text(doc, "В таблицах основного полнотекстового корпуса остаются 20 публикаций. Дополнительные "
         "подтверждённые случаи доступны в веб-инструменте с указанием этапа поиска.")
    page(doc, "Оценки прошлого и поиск в содержании")
    scores = audit["stance_counts"]
    text(doc, f"Для {len(audit['stance'])} публикаций основного корпуса указаны говорящий, объект высказывания "
         f"и основание показа оценки. Поддержка сохранения или увековечения отмечена в {scores.get('affirming', 0)}, "
         f"описательная подача в {scores.get('descriptive', 0)}, критическая оценка в {scores.get('critical', 0)}, "
         f"смешанная подача в {scores.get('mixed', 0)}.")
    text(doc, "GKG V2Tone измеряет тональность документа целиком. Ручная оценка относится к конкретному "
         "высказыванию и его объекту. Например, в материале ОНТ критика направлена на публичное оправдание "
         "нацизма, а в репортаже APA выступающие поддерживают память о жертвах репрессий.")
    if pilot := audit.get("ngram_pilot"):
        size = sum(item["bytes"] for item in pilot["files"]) / (1024 * 1024)
        text(doc, f"Поиск Web NGrams с соединением с GAL апробирован на минуте {pilot['stamp_utc'][:16]} UTC. "
             f"Проверено {len(pilot['phrases'])} выражения. Скачано {number(size, 1)} МиБ при бюджете "
             f"{pilot['network_budget_mib']} МиБ. Сопоставлено {pilot['joined_urls']} из {pilot['phrase_urls']} "
             "URL с фразовыми совпадениями.")
        text(doc, f"При объёме тестовой минуты 28 суток непрерывного сканирования дали бы около "
             f"{number(size * 28 * 1440 / (1024 * 1024), 2)} ТиБ сжатых данных. Это оценка порядка объёма "
             "по одной минуте. Набор за минуту содержит глобальные публикации, а календарная дата в GAL "
             "может отличаться от времени наблюдения архива.")
    text(doc, "Пакет содержит страновые знаменатели, слепую ведомость, протокол решений, ручную разметку "
         "высказываний и журнал повторного поиска. Версия и контрольные суммы доступны в веб-выпуске.")


def build_validation(doc, evidence, section):
    verification = evidence["quality"]
    stability = evidence["stability"]
    comparison = evidence["comparison"]
    controls = evidence["controls"]
    page(doc, f"{section}. Качество отбора и устойчивость выводов")
    text(doc, f"Идентификатор проверки {evidence['validation_id']}. Единица анализа — уникальный архивный URL. "
         "Проверяется, является ли историческая память центральной темой и опубликован ли материал в периоде. "
         "Варианты одного текста учитываются как отдельные URL на этом этапе.")
    strata = verification["strata"]
    names = {"catalog": "Исходный каталог", "focused": "Дополнительная выдача", "revision": "Уточнённые правила",
             "prior_outside": "Ранее прочитанное вне выдачи", "near": "Близкие заголовки вне выдачи",
             "other": "Остальные заголовки вне выдачи", "no_title": "Архивы без заголовка"}
    table(doc, ["Страта", "URL в базе", "В проверке", "Вес"],
          [[names[key], n(values["population"]), n(values["sampled"]),
            number(values["population"] / values["sampled"])] for key, values in strata.items()],
          [3.3, .95, .95, 1.3], small=10.4, numeric=(1, 2, 3))
    text(doc, f"Из {n(sum(x['population'] for x in strata.values()))} URL проверка охватила "
         f"{len(verification['rows'])} адресов, из них {sum(verification['new_review_counts'].values())} "
         "прочитаны или проверены впервые. Для прочих URL сохранены прежние решения. "
         "Случайные адреса внутри страт выбраны по заранее фиксированному хешу.")
    routes = verification["routes"]
    labels = {"catalog": "Каталог", "combined": "Каталог и целевой поиск", "revised": "С уточнёнными правилами"}
    table(doc, ["Выдача", "URL", "Да", "Неясно", "Доля релевантных", "95% интервал полноты"],
          [[labels[key], values["inside"]["population"], values["inside"]["confirmed_sample"],
            values["inside"]["unresolved_sample"], " – ".join(pct(v, 1) for v in values["precision"]),
            " – ".join(pct(v, 1) for v in values["recall_95"])] for key, values in routes.items()],
          [1.71, .47, .44, .65, 1.3, 1.93], small=9.7, numeric=(1, 2, 3))
    text(doc, "Для полноты использованы точные гипергеометрические границы по случайным стратам "
         "с поправкой Бонферрони. Нижняя и верхняя границы учитывают неизвестные исходы. Ширина интервала "
         "в основном связана с малой выборкой из большой страты обычных заголовков.")
    if verification["agreement"]:
        first = verification["agreement"][0]
        text(doc, f"Доля согласия между разметчиками {pct(first['agreement'], 1)} на {first['n']} общих решениях. "
             f"Каппа Коэна {number(first['kappa'])}.")
    else:
        text(doc, "Для согласия между разметчиками подготовлена слепая ведомость. "
             "Доступен один набор решений.")

    page(doc, "Недели, издатели и повторяющиеся сюжеты")
    table(doc, ["Срез", "Начало UTC", "База URL", "Кандидаты", "На 10 тыс.", "V2Tone"],
          [[r["region"], r["start"], n(r["baseline"]), r["matched_urls"], number(r["per_10000_urls"]),
            number(r["tone_url"])] for r in stability["week"]], [1.08, 1.35, 1.1, .95, .95, 1.07],
          small=10.2, numeric=(2, 3, 4, 5))
    def country_rate(region, field):
        return number(next(row[field]["per_10000_urls"] for row in stability["country"] if row["region"] == region))

    text(doc, f"При исключении ведущего домена из числителя и знаменателя в СНГ без России показатель меняется "
         f"с {country_rate('CIS9', 'with_all')} до {country_rate('CIS9', 'without_leader')} на 10 тыс. URL. "
         f"В Молдове показатель меняется с {country_rate('MD', 'with_all')} до "
         f"{country_rate('MD', 'without_leader')}. Домены определяются справочником GDELT 2018.")
    text(doc, f"Группировка {stability['catalog_url_count']} кандидатов по заголовкам дала "
         f"{stability['archive_story_count']} групп. Правило требует точный нормализованный заголовок "
         "или сходство множеств слов не ниже 0,82 при шести общих словах и интервале до двух суток. "
         "В полнотекстовой проверке отдельно учтены разные публикации об одной практике. "
         f"{len(stability['text_cases'])} подтверждённых публикаций проверки образуют "
         f"{stability['text_story_count']} сюжетов при совместном учёте одной традиции и материалов одной годовщины.")
    text(doc, "Две версии молдавского интервью о защите исторических зданий связаны с той же уже известной "
         "практикой и учтены в проверке точности по URL. При содержательном подсчёте это один сюжет.")

    page(doc, "Годовщины в сопоставимых окнах 2025 и 2026 годов")
    good = sum(row["paired_years"] for row in comparison["coverage"])
    downloaded = sum(row["status"] == "ok" for row in comparison["archive_log"].values())
    text(doc, f"Сопоставлено {good} из {len(comparison['coverage'])} парных 15-минутных окон между годами. "
         f"За 2025 год получено {downloaded} файлов GKG с интервалом между стартами не менее "
         f"{comparison['interval_seconds']} секунд. Для каждого смещения совпадают часы UTC и набор потоков. "
         "Выбор часов зафиксирован хешем до разбора материалов 2025 года.")
    for event in comparison["events"].values():
        par = text(doc, f"{event['title']}. Опорные даты {event['2025']} и {event['2026']}. ")
        hyperlink(par, "Календарная привязка", event["source"])
    selected = [r for r in comparison["comparison"] if r["offsets"] in ([-7], [-1, 0, 1])]
    table(doc, ["Событие", "Год", "Окно", "Пары", "Мировая база", "Совпадения", "По стране"],
          [[("Голодомор" if r["event"] == "holodomor" else "Спитак"), r["year"],
            "−7 дней" if r["offsets"] == [-7] else "−1…+1", r["pairs"], n(r["baseline_urls"]),
            r["matched_urls"], f"{r['local_hits']} / {n(r['local_baseline'])}"] for r in selected],
          [1.11, .65, .83, .55, 1.22, 1.01, 1.13], small=10.3, numeric=(1, 3, 4, 5, 6))
    for key, name in (("holodomor", "Голодомор"), ("spitak", "Спитакское землетрясение")):
        near = [r for r in selected if r["event"] == key and r["offsets"] == [-1, 0, 1]]
        counts = " и ".join(str(r["matched_urls"]) for r in near)
        text(doc, f"{name}. В трёхдневном окне вокруг даты найдено {counts} URL соответственно в 2025 и 2026 годах.")
    text(doc, "Мировая база состоит из уникальных URL двух потоков. Последняя колонка показывает совпадения "
         "и базу Украины или Армении по стране источника. Применён одинаковый заголовочный словарь в обоих годах. "
         "Межгодовой результат относится к выбранным архивным окнам. Небольшие числители ограничивают оценку "
         "размера эффекта для всей прессы.")

    page(doc, "Контрольные источники и формулировки для публикации")
    missed = [row for row in verification["rows"] if row["review_origin"] == "new"
              and not row["focused"] and row["outcome"] == "yes"]
    text(doc, f"Новые подтверждённые случаи вне выдачи — {len(missed)}.")
    for row in missed:
        par = text(doc, row["reason"] + " ")
        hyperlink(par, "Полный текст", row["read_url"])
    text(doc, f"Точные адреса {len(controls['rows'])} прочитанных туркменских материалов сверены в "
         f"{controls['archives']} сохранённых ZIP за {len(controls['days'])} дней. Для каждого адреса проверены "
         "дата публикации и соседние дни в пределах архива исследования.")
    for case in controls["rows"]:
        prefix = f"{case['outlet']}, {case['published']}. {case['label']}. "
        status = f"Совпадений в ZIP — {len(case['matched_archives'])}. "
        par = text(doc, prefix + status)
        hyperlink(par, "Полный текст", case["url"])
    bullets(doc, [
        "Для статьи приводить точность выдачи с указанием, что единицей был URL. Сюжеты анализировать по полнотекстовой разметке.",
        "При сравнении стран прикладывать исходный и пересчитанный знаменатели после исключения ведущего домена.",
        "Измерения вокруг годовщин публиковать с числом архивных окон, мировым и страновым знаменателями и календарными датами.",
        "Точные адреса контрольных туркменских публикаций показывают ограничения архивного охвата. Дата, домен и текст позволяют повторить проверку.",
    ])
    text(doc, "В пакет включены решения и веса выборки, слепая ведомость, недельный и страновой пересчёт, "
         "контрольные источники и журнал межгодового сравнения с SHA-256.")


def build_followup(doc, checks, prior, section):
    holdout = checks["holdout"]
    lineage = checks["lineage"]
    calendar = checks["calendar"]
    local = checks["controls"]
    page(doc, f"{section}. Проверка зафиксированного поиска на новом периоде")
    text(doc, f"Идентификатор проверки {checks['followup_id']}. Контрольный период {holdout['start']} — "
         f"{holdout['end']} UTC предшествует основному периоду. Словарь, файлы справочников и расписание "
         "зафиксированы до чтения новой выдачи. Контрольные суммы включены в протокол.")
    text(doc, f"Охвачено {holdout['available_slots']} из {holdout['planned_slots']} парных 15-минутных окон. "
         f"В наблюдениях за девятью странами СНГ без России {n(holdout['population'])} URL. "
         f"Исключено совпадающих адресов из исходного периода — {holdout['shared_urls_excluded']}. "
         f"По вероятностному плану проверено {len(holdout['rows'])} адресов, в том числе "
         f"{holdout['strata'].get('other', {}).get('sampled', 0)} случайных обычных заголовков вне выдачи.")
    labels = {"catalog": "Исходный каталог", "combined": "Каталог и целевой поиск", "revised": "С уточнёнными правилами"}
    table(doc, ["Версия поиска", "URL", "Да", "Неясно", "Доля подтверждённых", "95% интервал полноты"],
          [[labels[name], row["found"]["population"], row["found"]["confirmed_sample"], row["found"]["unresolved_sample"],
            " – ".join(pct(v, 1) if v is not None else "—" for v in row["precision"]),
            " – ".join(pct(v, 1) if v is not None else "—" for v in row["recall_95"])]
           for name, row in holdout["routes"].items()], [1.73, .45, .45, .62, 1.53, 1.72], small=10,
          numeric=(1, 2, 3))
    revised = holdout["routes"]["revised"]
    outside = [r for r in holdout["rows"] if r["outcome"] == "yes" and r["stratum"] in ("near", "other", "no_title")]
    text(doc, f"В проверенной части вне выдачи найдено {len(outside)} релевантных URL. "
         f"В выдаче неясных решений — {revised['found']['unresolved_sample']}. "
         "Сопоставление Panorama.am и Aravot показывает, что две статьи могут описывать одно решение о памятниках. "
         "Границы полноты рассчитаны по стратам с учётом их весов и недоступных текстов.")
    if holdout.get("agreement"):
        measurement = holdout["agreement"][0]
        text(doc, f"Независимые решения совпали в {pct(measurement['agreement'], 1)} случаев "
             f"из {measurement['n']}. Каппа Коэна {number(measurement['kappa'])}.")
    else:
        text(doc, "Для второго разметчика подготовлена ведомость, из которой убраны результаты поиска и первого чтения. "
             "Доступен один набор решений, поэтому межэкспертное согласие пока не рассчитано.")

    page(doc, "Архивный URL, оригинальная публикация и сюжет")
    moldova = lineage["moldova"]
    text(doc, f"При случайной проверке {moldova['sample']} страниц yam.md обнаружено {moldova['linked']} "
         f"однозначных ссылок на оригиналы на {len(moldova['linked_publishers'])} доменах. "
         "Для каждой установленной связи сохранены исходный и оригинальный URL. Неустановленные связи оставлены в базе.")
    subset = [r for r in lineage["summary"] if r["country"] in ("CIS9", "MD")]
    table(doc, ["Срез", "Поиск", "Кандидаты / архивная база", "Известные оригиналы", "Сюжеты", "База оригиналов"],
          [[r["country"], "Каталог" if r["route"] == "catalog" else "Уточнённый",
            f"{r['archive_candidates']} / {n(r['archive_baseline'])}", r["known_originals"], r["stories"],
            f"{n(r['known_base_originals'])} – {n(r['base_originals_max'])}"] for r in subset],
          [.74, 1.06, 1.52, .97, .68, 1.53], small=10, numeric=(2, 3, 4))
    text(doc, "Страна в пересчёте берётся из исходной привязки GDELT. Сопоставление URL выявляет точные дубли "
         "и известные версии оригинала. Сюжеты объединены по редакционным связям, ручной проверке и сходству заголовков. "
         "Для базы оригиналов нижняя граница равна числу известных адресов. Верхняя предполагает, что каждый "
         "неразрешённый адрес ведёт к отдельному оригиналу.")
    if prior:
        rows = prior["stability"]["text_cases"]
        text(doc, f"Веб-раздел «Проверенные тексты» и его CSV включают {len(rows)} подтверждённых публикаций "
             f"основного периода, сгруппированных в {prior['stability']['text_story_count']} сюжетов. "
             "Три случая, найденные при вероятностной проверке, имеют отдельную метку этапа. "
             "Новая контрольная неделя доступна в своей ведомости.")

    page(doc, "Расширенные окна и контроли по дням недели")
    text(doc, "День памяти сопоставлен с датами за одну и две недели до него. День недели совпадает внутри года. "
         "Для каждого события и каждого года взяты одни и те же часы UTC и два потока GKG. "
         "Показаны совпадения по заголовкам и все уникальные URL в тех же окнах.")
    baseline = calendar.get("baseline_2024")
    if baseline:
        log = baseline["archive_log"]
        count = sum(row["used"] for row in baseline["coverage"])
        requests = [item for row in log.values() for item in row["attempts"]]
        text(doc, f"Для 2024 года подтверждено {count} из {len(baseline['coverage'])} парных окон. "
             f"Загружено {sum(row['status'] == 'ok' for row in log.values())} ZIP, обращений {len(requests)}, "
             f"ответов 429 — {sum(row['http_status'] == 429 for row in requests)}. "
             f"Интервал между стартами составил не менее {baseline['plan']['minimum_interval_seconds']} секунд.")
    names = {"holodomor": "Голодомор", "spitak": "Спитак"}
    matched = defaultdict(dict)
    for row in calendar["series"]:
        if row["kind"] == "same_clock":
            matched[row["event"], row["year"]][row["offsets"][0]] = f"{row['matched_urls']} / {n(row['baseline_urls'])}"
    table(doc, ["Событие", "Год", "За 14 дней", "За 7 дней", "В день памяти"],
          [[names[event], year, *(values.get(day, "—") for day in (-14, -7, 0))]
           for (event, year), values in matched.items()], [1.55, .66, 1.37, 1.37, 1.55], numeric=(1, 2, 3, 4))
    if baseline and all(row["used"] for row in baseline["coverage"]):
        totals = anniversary_totals(calendar)
        text(doc, f"В дни памяти по теме Голодомора найдено {totals['holodomor'][1]} URL в 2024, 2025 и 2026 годах "
             f"соответственно. По Спитаку — {totals['spitak'][1]}. В контрольных окнах по обеим темам совпадений нет.")
    doc.add_heading("Трёхдневные срезы за 2025 и 2026 годы", level=2)
    near = [r for r in calendar["series"] if r["kind"] == "near" and len(r["offsets"]) == 3]
    table(doc, ["Событие", "Год", "Парные окна", "Все URL", "Совпадения"],
          [[names[r["event"]], r["year"], r["pairs"], n(r["baseline_urls"]), r["matched_urls"]] for r in near],
          [1.55, .66, 1.37, 1.37, 1.55], small=9.6, numeric=(1, 2, 3, 4))
    text(doc, "Знаменатели меняются по датам и годам. Числа описывают два набора окон GKG и пригодны для сравнения "
         "наблюдаемых совпадений. Частота освещения в прессе требует более широкого календарного покрытия.")

    if baseline and (review := baseline.get("fulltext")):
        page(doc, "Проверка текстов календарного контроля 2024 года")
        for row in review["hits"]:
            paragraph = text(doc, row["note"] + f" Дата прочитанного текста {row['published']}. ")
            hyperlink(paragraph, "Прочитанный материал", row["checked_url"])
            if row["url"] != row["checked_url"]:
                paragraph.add_run(" · ")
                hyperlink(paragraph, "Архивный URL", row["url"])
        paragraph = text(doc, "Для Спитака правило не сработало в сопоставляемых окнах 2024 года. "
                         "Подтверждена публикация о памятной церемонии по прямому источнику. ")
        hyperlink(paragraph, "Арменпресс", review["spitak_news"])
        text(doc, "Значения по архиву отражают совпадения заголовков. Подтверждение центральной памятной темы "
             "и проверка дат сохранены отдельно в протоколе. Эти два случая относятся к контрольному периоду.")
        paragraph = text(doc, "Официальные подтверждения дат. ")
        for event, details in baseline["plan"]["events"].items():
            if event != "holodomor":
                paragraph.add_run(" · ")
            hyperlink(paragraph, f"{names[event]}, {details['day']}", details["source"])

    page(doc, "Туркменский язык и контрольные источники")
    total = sum(bool(r["observations"]) for r in local["rows"])
    turkmen = [r for r in local["rows"] if r["lang"] == "tk"]
    text(doc, f"Составлен целевой список из {len(local['rows'])} опубликованных текстов местных изданий "
         "и учреждений. Для музейных сообщений без видимой даты публикации отдельно указана дата события. "
         f"При сверке {local['archive_count']} ZIP найдено {total} совпадающих адресов из списка.")
    text(doc, f"В зафиксированном словаре сработали заголовки {sum(bool(r['frozen_title_rules']) for r in turkmen)} "
         f"из {len(turkmen)} туркменоязычных текстов. Пробные правила дали "
         f"{sum(bool(r['turkmen_title_rules']) for r in turkmen)} совпадений на этом наборе. "
         "Это подборка известных релевантных материалов из прямых источников. Для оценки ложных "
         "срабатываний потребуется независимая подборка на туркменском языке.")
    for row in [r for r in local["rows"] if r["lang"] == "tk"]:
        suffix = "Сработало пробное правило. " if row["turkmen_title_rules"] else "Требуется расширить правило. "
        par = text(doc, f"{row['label']}. {suffix}")
        hyperlink(par, row["outlet"], row["url"])
    if local.get("positive_controls"):
        positives = sum(bool(row["found"]) for row in local["positive_controls"])
        text(doc, f"В ранее загруженных целевых файлах отдельно обнаружены {positives} из "
             f"{len(local['positive_controls'])} ожидавшихся публикаций. Это положительный контроль поиска по URL.")
    archives = checks["archive_log"]
    ok = sum(r["status"] == "ok" for r in archives.values())
    calls = sum(len(r["attempts"]) for r in archives.values())
    rejected = sum(a["http_status"] == 429 for r in archives.values() for a in r["attempts"])
    text(doc, f"Для нового периода и календарных контролей получено {ok} файлов через {calls} обращений. "
         f"Интервал между стартами — от {checks['plan']['minimum_interval_seconds']} секунд. Ответов 429 — {rejected}. "
         "Журнал и слепая ведомость включены в пакет доказательств.")


def build_addendum(doc, addendum, section):
    collection, panel = addendum["multiweek"], addendum["panel"]
    page(doc, f"{section}. Повторная проверка отбора в трёх неделях")
    text(doc, f"Идентификатор проверки {addendum['addendum_id']}. Даты, расписание и словарь "
         "зафиксированы до загрузки. Одна пара архивов за день; часы для соответствующих дней недели "
         "совпадают во всех периодах. Казахстанский День Республики приходится на 25 октября.")
    event = text(doc, "Дата подтверждается официальным календарём Казахстана. ")
    hyperlink(event, "Официальный календарь", collection["plan"]["anniversary"]["source"])
    attempts = [attempt for row in collection["archive_log"].values() for attempt in row["attempts"]]
    text(doc, f"Проверено {collection['verified_archives']} ZIP. Записано {len(attempts)} обращений, "
         f"из них 429 — {sum(a['http_status'] == 429 for a in attempts)}. "
         f"Исключено {collection['prior_urls_excluded']} совпадающих адресов из сохранённых выборок.")
    table(doc, ["Неделя", "Период UTC", "Окна", "URL", "Выдача", "На разметку"],
          [[LABELS_PERIODS[row["id"]], f"{row['start']} — {row['end']}", row["windows"],
            row["population"], row["retrieved"], row["selected"]] for row in collection["summary"]],
          [1.50, 1.75, .59, .69, .79, 1.18], numeric=(2, 3, 4, 5))
    text(doc, "В выдаче отобраны все найденные URL. Вне выдачи использован детерминированный случайный "
         "отбор внутри недели, оценочной страны, группы языка и близости заголовка к теме. "
         "Вес каждой строки указан в multiweek-frame.csv. Страна источника и язык определяются по "
         "доступным архивным признакам.")
    text(doc, f"Первично разобрано {len(addendum['primary_reading'])} адресов, "
         f"у {addendum['primary_counts'].get('unavailable', 0)} полный текст недоступен. "
         f"Подтверждено {addendum['primary_core_in_period']} URL о памяти в соответствующих неделях, "
         f"они представляют {addendum['primary_core_stories']} сюжетов. "
         f"Вне выдачи обнаружено {addendum['primary_core_outside']} подтверждённых URL.")
    if estimates := addendum["initial_estimates"]:
        low, high = estimates["all"]["recall_95"]
        span = " — ".join(pct(value, 1, 2) if value is not None else "—" for value in (low, high))
        text(doc, f"Расчётный 95-процентный интервал полноты в наблюдаемых архивах составил {span}. "
             "В расчёте учтены вероятности отбора и недоступные тексты. Результат опирается на один "
             "раунд разметки, редкие совпадения и узкое покрытие дат.")
    text(doc, "Для отдельной сверки говорящего, объекта и позиции подготовлено "
         f"{addendum['stance_assigned']} прежних случаев.")

    page(doc, "Панель местных изданий и повторение расчёта")
    table(doc, ["Издание", "Положительные контроли", "Прочитано всего"],
          [[row["name"], sum(item["outlet"] == row["name"] and item["label"] == "core" for item in panel["rows"]),
            sum(item["outlet"] == row["name"] for item in panel["rows"])] for row in panel["plan"]["outlets"]],
          [2.78, 1.93, 1.79], numeric=(1, 2))
    hits = panel["counts_core"]
    text(doc, f"Сверка охватила {panel['archives']['primary']} файлов основной выборки и "
         f"{panel['archives']['additional']} дополнительных файлов. По публикациям о памяти результат "
         f"распределился так. В основных окнах с совпадением правила — {hits.get('primary_rule', 0)}, "
         f"без совпадения — {hits.get('primary_no_rule', 0)}, в дополнительных окнах — "
         f"{hits.get('outside_primary', 0)}, вне доступных наблюдений — {hits.get('not_observed', 0)}.")
    text(doc, "Панель составлена из целевых положительных и отрицательных контролей по прямым страницам "
         "пяти издателей. Для найденных URL сохраняются имя архива и сработавшие правила. По ненайденным "
         "адресам архивная причина остаётся неизвестной. Дата публикации и время наблюдения GDELT "
         "используются как разные признаки.")
    doc.add_heading("Независимый пересчёт таблицы СНГ без России", level=2)
    text(doc, f"Скрипт сверяет хеш выпуска и восстанавливает {addendum['reproduced_table_rows']} строк из "
         "articles.csv и country_baselines_2018_2021.csv. Публикуются числитель, знаменатель, "
         "доля, число значений V2Tone и среднее. Результат сравнивается со значениями отчёта. "
         "Команда и необходимые пути приведены в reproduce-table.zip.")


def build_dictionary_validation(doc, report, scenarios, section):
    collection = report["collection"]
    attempts = [attempt for row in collection["archive_log"].values() for attempt in row["attempts"]]
    dates = " и ".join(f"{row['start']} — {row['end']}" for row in collection["plan"]["periods"])
    page(doc, f"{section}. Проверка нового словаря на отдельных неделях")
    text(doc, f"Идентификатор проверки {report['id']}. Периоды UTC — {dates}. Для каждого дня проверена "
         "пара архивов, часы совпадают для соответствующих дней недели. Словарь и расписание зафиксированы "
         "до загрузки. Уточнение пути к списку ранее известных URL отражено в журнале протокола.")
    text(doc, f"Получено {collection['verified_archives']} ZIP за {len(attempts)} обращений. "
         f"Ответов 429 — {sum(row['http_status'] == 429 for row in attempts)}. "
         f"После исключения ранее известных URL осталось {collection['population']} адресов в "
         f"{len(collection['countries'])} страновых группах. Для ручной проверки отобрано "
         f"{report['primary_reviewed']} адресов, у {report['primary_counts'].get('unavailable', 0)} "
         "полный текст недоступен. Для слабо представленных стран отдельно отбирались материалы на местных языках.")
    table(doc, ["Версия", "Выдача", "О памяти", "Прочие в выдаче", "О памяти вне выдачи"],
          [[name, row["retrieved"], row["confirmed"], row["other_retrieved"], row["known_missed"]]
           for name, row in zip(("Действующие правила", "С дополнением"), report["versions"].values())],
          [2.05, .75, .85, 1.15, 1.7], numeric=(1, 2, 3, 4))
    text(doc, "Дополнение включало сочетания признаков выставки и юбилея, архивной перепубликации, реставрации наследия, "
         "исторических музейных коллекций и юбилейных конференций. В контрольных архивах выдача обеих версий "
         "совпала. Среди прочитанных текстов пропущены, в частности, кино как способ обращения к военному прошлому "
         "и публичное обсуждение наследия советской экологической политики.")
    cases = text(doc, "Примеры пропусков. ")
    hyperlink(cases, "Премьера фильма в Баку", "https://www.trend.az/azerbaijan/4233944.html")
    cases.add_run(" · ")
    hyperlink(cases, "Обсуждение книги в Кишинёве", "https://platzforma.md/arhive/396083")
    text(doc, "Сравнение относится к обследованным архивным окнам. Подтверждённые случаи образуют отдельную "
         "контрольную выборку. Действующий словарь основного корпуса пока сохраняется. Межэкспертное согласие "
         "для этой проверки и повторной разметки позиции ожидает второй независимой ведомости.")

    page(doc, "Устойчивость страновых рядов СНГ без России")
    pooled = [row for row in report["sensitivity"] if row["scope"] == "period"]
    table(doc, ["Привязка или фильтр", "Все URL", "Кандидаты", "На 10 тыс.", "V2Tone, N", "Среднее"],
          [[SCENARIO_LABELS[row["scenario"]] + (f" ({row['excluded_publisher']})" if row.get("excluded_publisher") else ""),
            n(row["baseline_urls"]), row["matched_urls"], number(row["per_10000_urls"]),
            row["tone_n"], number(row["tone_url"])] for row in pooled],
          [2.2, .75, .85, .95, .9, .85], numeric=(1, 2, 3, 4, 5))
    text(doc, "В каждом сценарии меняются состав источников и соответствующий знаменатель. Без ведущего "
         "домена в сводной выборке выросла наблюдаемая доля совпадений, а при привязке по географическому "
         "фокусу она снизилась. Оба справочника GDELT дают оценочную географию, а не место памятной практики.")
    week_rows = [row for row in report["sensitivity"] if row["scope"] == "week"]
    text(doc, "Недельные средние V2Tone по сводному срезу составили " + ", ".join(
        f"{number(row['tone_url'])} (N={row['tone_n']})" for row in week_rows) + ". "
         "Знак меняется между неделями. Последняя оценка основана на одном документе.")
    by_country = {(row["country"], row["scenario"]): row for row in scenarios if row["scope"] == "period"}
    flips = [code for code, scenario in by_country if scenario == "domain_2018" and code != "CIS9"
             and by_country[(code, scenario)]["tone_url"] and
             float(by_country[(code, scenario)]["tone_url"]) *
             float(by_country.get((code, "without_leading_outlet"), {}).get("tone_url") or 0) < 0]
    if flips:
        changed = ", ".join(RUS_COUNTRIES.get(code, code) for code in flips)
        text(doc, "После исключения ведущего домена знак среднего меняется для следующих стран — "
             + changed + ". Числа наблюдений приведены в CSV. Страновые ранги чувствительны к составу изданий.")
    text(doc, f"В сводном срезе {pooled[0]['matched_urls']} URL соответствуют {pooled[0]['story_groups']} "
         "группам похожих заголовков. Среднее с одинаковым весом групп совпадает с оценкой по URL. "
         "Такая группировка может не свести разные заголовки и переводы одного сюжета.")
    doc.add_heading("Позиция в прочитанном тексте", level=2)
    stance = report["stance_primary_counts"]
    text(doc, f"Отдельная первичная разметка охватывает {sum(stance.values())} целевых случаев. "
         + ", ".join(f"{label if idx == 0 else label.lower()} — {stance.get(code, 0)}"
                     for idx, (code, label) in enumerate(STANCE_LABELS.items())) + ". "
         "Эти решения характеризуют оценку конкретного говорящего по конкретному объекту. V2Tone относится к документу целиком.")
    text(doc, f"Пакет reproduce-report.zip воспроизводит {report['sensitivity_rows']} строк сценариев, "
         "таблицу СНГ, недельный график и сводку по 96 карточкам. Скрипт также сверяет страновые ряды и V2Tone "
         "по данным выпущенного корпуса без обращения к GDELT.")


def build_dictionary_revision(doc, report, section):
    collection = report["collection"]
    attempts = [attempt for row in collection["archive_log"].values() for attempt in row["attempts"]]
    dates = " и ".join(f"{row['start']} — {row['end']}" for row in collection["plan"]["periods"])
    page(doc, f"{section}. Повторная проверка после разбора четырёх пропусков")
    text(doc, f"Идентификатор проверки {report['id']}. Периоды UTC — {dates}. Правила и часы "
         "зафиксированы до загрузки. Четыре учебных примера относятся к прошлой проверке и исключены "
         "из контрольной выборки. Заголовки четырёх примеров сработали по одному из новых правил.")
    text(doc, "Добавлены признаки годовщинного осмысления политических событий, фильмов и книг о прошлом, "
         "церемоний основания государства и названий известных культурных серий. Название серии "
         "служит поводом проверить текст. Оно само по себе мало говорит о содержании публикации.")
    text(doc, f"Собрано {collection['verified_archives']} ZIP в {len(collection['paired_days'])} парных окнах. "
         f"Обращений к GDELT — {len(attempts)}, ответов 429 — {sum(a['http_status'] == 429 for a in attempts)}. "
         f"Наблюдалось {collection['population']} новых адресов. На чтение включены вся выдача обеих версий "
         f"и стратифицированный контроль вне выдачи. Всего проверено {report['reviewed']} URL. Недоступных полных текстов — "
         f"{report['primary_counts'].get('unavailable', 0)}.")
    versions = report["versions"]
    table(doc, ["Версия словаря", "В выдаче", "О памяти", "Прочие", "Неясный итог", "О памяти вне выдачи"],
          [[name, row["retrieved"], row["confirmed"], row["not_confirmed"], row["unresolved"], row["known_missed"]]
           for name, row in (("Прежняя", versions["previous"]), ("Доработанная", versions["revised"]))],
          [1.50, .78, .82, .76, .94, 1.7], numeric=(1, 2, 3, 4, 5))
    additional = versions["revised"]["confirmed"] - versions["previous"]["confirmed"]
    text(doc, f"Новых кандидатов — {report['added_urls']}. Новых подтверждений — {additional}.")
    if report["other_additions"]:
        example = report["other_additions"][0]
        note = text(doc, example["reason"] + " ")
        hyperlink(note, "Проверенная публикация", example["read_url"])
    for version, label in (("previous", "прежней"), ("revised", "доработанной")):
        row = versions[version]
        precision = " — ".join(pct(value, 1, 2) for value in row["precision_range"])
        recall = " — ".join(pct(value, 1, 2) for value in row["recall_95"])
        text(doc, f"Для {label} версии доля подтверждённых в выдаче составила {precision}, "
             f"расчётный 95-процентный интервал полноты в обследованных окнах составил {recall}.")
    examples = report["recovered"] or report["still_missed"]
    if examples:
        title = "Примеры вновь найденных материалов. " if report["recovered"] else "Примеры оставшихся пропусков. "
        refs = text(doc, title)
        for i, row in enumerate(examples[:3], 1):
            if i > 1:
                refs.add_run(" · ")
            label = row["reason"].split(". ")[0].rstrip(".")
            hyperlink(refs, label, row["read_url"])
    text(doc, "Интервал полноты учитывает выборочный отбор вне выдачи. Границы показателей учитывают недоступные тексты. "
         "Разметку выполнил один оценщик. В рабочих рядах по 96 карточкам используется зафиксированный словарь.")


def build_fulltext_holdout(doc, report, section):
    collection = report["collection"]
    dates = " и ".join(f"{row['start']} — {row['end']}" for row in collection["plan"]["periods"])
    attempts = [attempt for row in collection["archive_log"].values() for attempt in row["attempts"]]
    page(doc, f"{section}. Полнотекстовый поиск по публикациям СНГ без России")
    text(doc, f"Идентификатор проверки {report['id']}. Периоды UTC — {dates}. Три известные публикации "
         "использованы для настройки правил. Их адреса исключены из контрольной выборки.")
    for row in report["development"]:
        match = "Сработал заголовок." if row["heading_match"] else "Сработал текст статьи."
        note = text(doc, f"{row['cause']} {match} ")
        hyperlink(note, "Источник", row["read_url"])
    text(doc, "Для архивного сравнения использованы заголовки и распознанные сущности GKG. "
         "Для полнотекстового сравнения те же URL открыты на сайтах издателей. Поиск выполнялся локально "
         "по заголовку и соседним абзацам статьи. Меню, навигация и связанные новости исключались. "
         "Для отделения эффекта новых выражений от эффекта доступа к статье те же правила проверены только по заголовкам.")
    text(doc, f"Из {collection['population']} новых архивных адресов проверено {report['reviewed']}. "
         f"Получено {collection['verified_archives']} ZIP в {len(attempts)} последовательных обращениях, "
         f"ответов 429 — {sum(row['http_status'] == 429 for row in attempts)}. "
         f"Интервал от {collection['plan']['minimum_interval_seconds']} секунд.")
    paired = report["results"]
    text(doc, f"Сопоставимая часть включает {paired['paired_readable']} URL и {paired['confirmed']} подтверждённых "
         "публикаций об исторической памяти. Для этой части зафиксированы следующие результаты.")
    table(doc, ["Способ поиска", "Выдача", "О памяти", "Прочие", "Пропуски"],
          [[label, row["retrieved"], row["true_positive"], row["false_positive"], row["missed_known"]]
           for code, label in FULLTEXT_ROUTES.items() for row in (paired["routes"][code],)],
          [3.0, .8, .9, .8, 1.0], numeric=(1, 2, 3, 4))
    text(doc, f"Полный текст доступен для {report['body_available']} адресов. На контрольных URL "
         "использованы решения одного разметчика. Сравнение относится к проверенному срезу, "
         "поскольку выдача и близкие заголовки были включены в выборку с разными вероятностями.")
    if report["added"]:
        note = text(doc, "Пример совпадения полного текста вне рабочей выдачи. ")
        hyperlink(note, report["added"][0]["reason"].split(". ")[0].rstrip("."), report["added"][0]["read_url"])
    if report["still_missed"]:
        note = text(doc, "Пример оставшегося пропуска. ")
        hyperlink(note, report["still_missed"][0]["reason"].split(". ")[0].rstrip("."),
                  report["still_missed"][0]["read_url"])
    if report["false_fulltext"]:
        note = text(doc, "Пример нерелевантного полнотекстового совпадения. ")
        hyperlink(note, report["false_fulltext"][0]["reason"].split(". ")[0].rstrip("."), report["false_fulltext"][0]["read_url"])


def build_expanded_fulltext(doc, report, section):
    collection, result, overlap = report["collection"], report["results"], report["match_overlap"]
    plan = collection["plan"]
    page(doc, f"{section}. Расширенный контроль полнотекстового поиска по СНГ без России")
    text(doc, f"Идентификатор проверки {report['id']}. Повторно обработано {len(plan['archives'])} локальных "
         f"архивов GKG с проверкой SHA-256. Новых обращений к GDELT — {plan['gkg_requests']}. "
         f"После исключения уже оценённых адресов в рамке {n(collection['population'])} URL. "
         f"Заголовки доступны у {n(collection['titled_population'])} из них.")
    text(doc, f"Для чтения отобрано {report['reviewed']} URL. Внутри стран отбор учитывал выраженность памятных "
         "признаков в заголовках и включал тематические, близкие и фоновые заголовки при их наличии. "
         "Применён одинаковый набор URL для всех методов.")
    text(doc, f"Сопоставимы {result['paired_readable']} публикаций. Историческая память подтверждена у "
         f"{result['confirmed']} из них. Группа объединяет {report['story_count']} сюжетов. "
         "Коды сюжетов учитывают прочитанные версии одного события. Для отдельных стран приведены размеры срезов.")
    table(doc, ["Способ поиска", "Выдача", "О памяти", "Прочие", "Пропуски"],
          [[label, row["retrieved"], row["true_positive"], row["false_positive"], row["missed_known"]]
           for code, label in FULLTEXT_ROUTES.items() for row in (result["routes"][code],)],
          [3.0, .8, .9, .8, 1.0], numeric=(1, 2, 3, 4))
    text(doc, f"Среди тематических URL оба способа нашли {overlap['both']}. Только рабочий словарь нашёл "
         f"{overlap['only_current']}, только полнотекстовый поиск — {overlap['only_fulltext']}. "
         f"Обе выдачи пропустили {overlap['neither']}. Из новых полнотекстовых находок "
         f"{len(report['gained_by_body'])} появились лишь при просмотре тела статьи.")
    original = report.get("original_results")
    if original:
        text(doc, f"При учёте только оригинальных страниц сопоставимы {original['paired_readable']} текстов, "
             f"из них {original['confirmed']} тематические. В этом срезе словарь нашёл "
             f"{original['routes']['current']['true_positive']}, полнотекстовый поиск — "
             f"{original['routes']['fulltext']['true_positive']}, объединение — "
             f"{original['routes']['combined']['true_positive']}.")
    text(doc, "Ручную проверку выполнил один разметчик. Заголовки с памятными признаками отбирались чаще. "
         "Результаты описывают сопоставимый срез и не дают оценки полноты по всему потоку новостей.")

    page(doc, "Расширенный контроль по странам и группам отбора")
    table(doc, ["Страна источника", "Прочитано", "О памяти", "Словарь", "Полный текст"],
          [[CIS_COUNTRIES[code], row["paired_readable"], row["confirmed"],
            row["routes"]["current"]["true_positive"], row["routes"]["fulltext"]["true_positive"]]
           for code, row in report["by_country"].items()],
          [2.28, 1.0, 1.04, 1.0, 1.18], numeric=(1, 2, 3, 4))
    labels = {"marked": "Явные памятные признаки в заголовке", "near": "Близкие заголовки", "background": "Фоновые заголовки"}
    table(doc, ["Группа отбора", "Прочитано", "О памяти", "Словарь", "Полный текст"],
          [[labels[label], row["paired_readable"], row["confirmed"], row["routes"]["current"]["true_positive"],
            row["routes"]["fulltext"]["true_positive"]] for label, row in report["by_grade"].items()],
          [2.28, 1.0, 1.04, 1.0, 1.18], numeric=(1, 2, 3, 4))
    availability = f"Доступные полные тексты — {report['body_available']}."
    if original:
        matched = report["body_available"] - original["paired_readable"]
        availability += f" По совпадающим публикациям прочитано {matched} текстов."
    text(doc, f"{availability} Тематические публикации вне "
         f"допустимого периода по дате издателя — {report['core_out_of_window']}. "
         "Допустимое отклонение даты составляет от трёх дней до наблюдения GKG до одного дня после него.")
    for label, examples in (("Совпадение только по полному тексту", report["added"]),
                            ("Совпадение только по рабочему словарю", report["current_only"])):
        if examples:
            note = text(doc, label + ". ")
            row = examples[0]
            hyperlink(note, row["reason"].split(". ")[0].rstrip("."), row["read_url"])
    text(doc, "Решения по каждому URL, страна источника, сработавшие признаки и хеши прочитанных текстов "
         "доступны в expanded-fulltext-review.csv. Полные тексты обрабатывались локально.")


def build_fulltext_rules(doc, report, section):
    observed = report["test"]
    old, new = (observed["routes"][key] for key in ("old_union", "new_union"))
    page(doc, f"{section}. Проверка доработанных правил полнотекстового поиска по СНГ без России")
    text(doc, f"Идентификатор проверки {report['id']}. На {observed['readable']} одинаковых текстах подтверждено "
         f"{observed['confirmed']} тематических публикаций. Вместе со словарём прежние правила нашли {old['hits']}, "
         f"новые — {new['hits']}. Нетематических совпадений по {new['false']} у обоих объединений. "
         f"Новые правила оставили {new['missed']} подтверждённых пропусков.")
    text(doc, f"Отобрано {report['selected']} новых URL источников из {len(report['by_country'])} стран. "
         f"Основная ступень включала {report['selected'] - sum(row['selected'] for row in report['supplement']['strata'].values())} "
         "адресов по признакам заголовка и фоновые материалы. Остальные адреса отобраны по более широкому перечню "
         f"памятных признаков до подсчёта результатов. Исключено {report['absorbed_prior']} повторов прежних "
         f"сюжетов. По {report['labels'].get('unavailable', 0)} URL полного текста получить не удалось.")
    text(doc, f"Использованы {len(report['draw']['plan']['archives'])} сохранённых архивов GKG. "
         "Новых запросов к GDELT — 0. Одному разметчику при чтении показали адрес, заголовок и текст. "
         "Поисковые совпадения рассчитаны после разметки.")
    table(doc, ["Способ поиска", "О памяти", "Прочие", "Пропуски"],
          [[label, row["hits"], row["false"], row["missed"]] for code, label in RULES_ROUTES.items()
           for row in (observed["routes"][code],)], [3.65, .95, .9, 1.0], numeric=(1, 2, 3))
    if case := report["boundary_case"]:
        sensitivity = report["boundary_as_context"]
        counts = sensitivity["routes"]
        note = text(doc, "Единственное дополнительное совпадение в объединённой выдаче. ")
        hyperlink(note, "Выставка кукол в Костанае", case["read_url"])
        text(doc, f"Текст связывает выставку с историей театра и хранением кукол. Слово «юбилей» относится к предыдущей выставке. "
             f"При контекстной разметке этого случая оба объединения дают {counts['new_union']['hits']} из "
             f"{sensitivity['confirmed']}. У новых правил тогда {counts['new_union']['false']} нетематических "
             f"совпадения, у прежних — {counts['old_union']['false']}.")
    original = report["original"]
    text(doc, f"На оригинальных страницах из {original['confirmed']} тематических публикаций старое объединение нашло "
         f"{original['routes']['old_union']['hits']}, новое — {original['routes']['new_union']['hits']}. "
         "Для общей оценки по потоку GKG нужна выборка без обогащения тематическими заголовками и независимая разметка.")

    page(doc, "Разбор 13 пропусков, использованных при доработке")
    text(doc, "Добавлены семь групп признаков. В них сочетаются слова о памятном действии, его объекте "
         "или способе сохранения. Совпадение ищется в заголовке либо в пределах двух соседних абзацев. "
         f"На материалах настройки сработало {sum(item['recovered'] for item in report['development'])} из "
         f"{len(report['development'])}. Результаты новой выборки приведены на предыдущей странице.")
    table(doc, ["Публикация", "Причина пропуска"], [[row["case"], row["cause"]] for row in report["development"]],
          [2.26, 4.24], small=10.4)
    text(doc, "Ссылки на источники, признаки и решения доступны в fulltext-rules-validation-misses.csv "
         "и fulltext-rules-validation-review.csv. Полные тексты остались в локальном кэше.")

    page(doc, "Результаты по странам источников и оставшиеся пропуски")
    table(doc, ["Страна источника", "Прочитано", "О памяти", "Прежние с GKG", "Новые с GKG"],
          [[CIS_COUNTRIES[code], row["readable"], row["confirmed"], row["routes"]["old_union"]["hits"],
            row["routes"]["new_union"]["hits"]] for code, row in report["by_country"].items()],
          [2.25, .95, .9, 1.25, 1.15], numeric=(1, 2, 3, 4))
    doc.add_heading("Пропуски после объединения словаря и новых правил", level=2)
    for row in report["still_missed"]:
        note = text(doc, "")
        hyperlink(note, row["reason"].rstrip("."), row["read_url"])


def build_semantic(doc, report, section):
    observed, strict = report["test"], report["strict"]
    routes = observed["routes"]
    development = report["development"]
    page(doc, f"{section}. Семантический поиск по материалам СНГ без России")
    text(doc, f"Идентификатор проверки {report['id']}. Отобрано {report['selected']} новых URL источников из "
         f"{len(report['by_country'])} стран. Для парного сравнения доступны {observed['readable']} публикаций. "
         f"Тема исторической памяти подтверждена в {observed['confirmed']} материалах. "
         f"Из основного расчёта исключены {report['labels'].get('prior_story', 0)} повтора ранее проверенных сюжетов "
         f"и {report['labels'].get('unavailable', 0)} адресов без полного текста.")
    text(doc, f"Объём выдачи каждого метода в основном сравнении составил {report['equal_budget']}. "
         "Семантический поиск отбирал верхние позиции рейтинга. Тематических совпадений у текущих правил — "
         f"{routes['rules']['hits']}, у семантического поиска — {routes['semantic_budget']['hits']}.")
    table(doc, ["Способ поиска", "Выдача", "О памяти", "Прочие", "Пропуски"],
          [[label, row["yield"], row["hits"], row["false"], row["missed"]] for code, label in SEMANTIC_ROUTES.items()
           for row in (routes[code],)], [3.25, .75, .85, .75, .9], numeric=(1, 2, 3, 4))
    text(doc, f"При более строгой разметке спорных сюжетов тематических материалов {strict['confirmed']}. "
         f"При равной выдаче правила нашли {strict['routes']['rules']['hits']}, "
         f"семантический поиск — {strict['routes']['semantic_budget']['hits']}. Пересмотрены материалы о показе "
         "ремёсел во время визита, личном воспоминании о стройбате и анонсе исторической передачи.")
    model = report["model"]
    note = text(doc, "Для локального расчёта использована модель ")
    hyperlink(note, "multilingual-e5-small", f"https://huggingface.co/{model['model']['model']}/tree/{model['model']['revision']}")
    text(doc, f"Порог {number(model['threshold'], 5)} зафиксирован по предыдущему контролю "
         f"({model['calibration_size']} текст, {model['calibration_yield']} совпадений у текущих правил). "
         "Балл статьи — лучшая разность сходства отрывка с тематическим и фоновым запросом. Поиск выполнялся локально.")
    text(doc, f"Новых запросов к GDELT — 0. Для отбора использованы {len(report['draw']['plan']['archives'])} сохранённых архивов. "
         "Памятные заголовки отбирались чаще. Разметку выполнил один разметчик до расчёта совпадений.")

    page(doc, "Разбор шести пропусков предыдущего контроля")
    text(doc, f"При фиксированном пороге семантический поиск нашёл "
         f"{sum(row['semantic_fixed'] for row in development)} из {len(development)} прежних пропусков. "
         "Эти случаи входят в предыдущий контроль, по которому зафиксирован порог.")
    table(doc, ["Публикация", "Что пропустили правила", "Семантика"],
          [[row["case"], row["cause"], "Да" if row["semantic_fixed"] else "Нет"] for row in development],
          [1.71, 3.92, .87], small=10.4)
    if report["new_budget"]:
        example = report["new_budget"][0]
        note = text(doc, "Пример дополнительной находки на новой выборке при равной выдаче. ")
        hyperlink(note, example["reason"].rstrip("."), example["read_url"])
    if report["semantic_false"]:
        example = report["semantic_false"][0]
        note = text(doc, "Пример нетематического совпадения при фиксированном пороге. ")
        hyperlink(note, example["reason"].rstrip("."), example["read_url"])
    text(doc, "Ведомость semantic-control-review.csv содержит ранги, баллы, совпадения и решения о теме. "
         "В semantic-control-misses.csv приведены ссылки и причины шести предыдущих пропусков.")

    page(doc, "Семантический поиск по странам источников")
    table(doc, ["Страна источника", "Прочитано", "О памяти", "Правила", "Семантика", "Вместе"],
          [[CIS_COUNTRIES[code], row["readable"], row["confirmed"], row["routes"]["rules"]["hits"],
            row["routes"]["semantic_budget"]["hits"], row["routes"]["union"]["hits"]]
           for code, row in report["by_country"].items()],
          [2.05, .86, .9, .8, 1.0, .89], numeric=(1, 2, 3, 4, 5))
    text(doc, "Семантическая колонка использует общий рейтинг по всем странам и единый объём выдачи. "
         "В последней колонке объединены правила и семантический поиск при фиксированном пороге.")
    original = report["original"]
    text(doc, f"На оригинальных страницах прочитано {original['readable']} текстов, из них "
         f"{original['confirmed']} тематических. Тематических совпадений на верхних позициях рейтинга — "
         f"{original['routes']['semantic_budget']['hits']}, в выдаче текущих правил — {original['routes']['rules']['hits']}.")


def main(folder, output, helper=None):
    data = package(folder / "GDELT_Extended_Evidence.zip")
    with tempfile.TemporaryDirectory() as path:
        temporary = Path(path)
        doc = make_document()
        doc.core_properties.title = "Историческая память в медиа — расширенное исследование GDELT"
        build(doc, data, temporary, folder / "independent-checks.json")
        result = formal_notes(doc, temporary, helper)
        output.write_bytes(result.read_bytes())
    print(output, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=DATA / "extended")
    cli.add_argument("--out", type=Path, default=OUT)
    cli.add_argument("--notes-helper", type=Path, help="Optional external footnote builder")
    args = cli.parse_args()
    main(args.data, args.out, args.notes_helper)
