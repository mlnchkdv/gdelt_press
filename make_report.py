"""Generate the Russian research and grant report from the saved pilot."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image, ImageDraw, ImageFont

from catalog import ROOT, SECTIONS, load_catalog

DATA = ROOT / "data"
OUT = ROOT / "GDELT_Historical_Memory_Report.docx"
GDELT = "https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/"
GKG = "https://data.gdeltproject.org/documentation/GDELT-Global_Knowledge_Graph_Codebook-V2.1.pdf"
DATA_PORTAL = "https://gdeltproject.org/data.html"
ARCHIVE_LIST = "https://data.gdeltproject.org/gdeltv2/masterfilelist.txt"
GEO_STATUS = "https://gdeltcloud.com/gdelt-api"
NGRAMS = "https://blog.gdeltproject.org/historical-2020-present-custom-search-thematic-scanning-using-web-ngrams-3-0/"
PARTITION = "https://blog.gdeltproject.org/announcing-partitioned-gdelt-bigquery-tables/"
DATE_WINDOWS = "https://blog.gdeltproject.org/doc-2-0-updates-1-5-year-searching-and-updated-mobile-interface/"
LAND = "https://www.naturalearthdata.com/downloads/110m-physical-vectors/110m-land/"
SCROLL = "https://scroll.in/article/1095964/futile-for-indians-to-believe-they-are-aryans-how-gandhi-inspired-du-bois-to-reimagine-the-world"
ANI = "https://apnamatvchannel.com/entertainment/gandhi-jayanti-sudarsan-pattnaiks-students-pay-tribute-to-mahatma-gandhi-through-sand-art/"
HOLODOMOR = "https://novosti.ua/society/ukraintsy-samyy-mnogochislennyy-narod-perezhivshiy-genotsid-xx-veka"
HOLODOMOR_DW = "https://www.dw.com/uk/102ricnij-ukrainec-pro-perezitij-golodomor-i-vijnu-rf/a-80075948"


def local_date(value):
    month = ("января февраля марта апреля мая июня июля августа сентября октября ноября декабря").split()
    return f"{value.day} {month[value.month - 1]} {value.year} г."


def n(value):
    return f"{value:,}".replace(",", " ")


def fmt(value):
    return value.replace("T", " ")[:16] if value else "—"


def note_ref(paragraph, marker):
    paragraph.add_run(f"[[{marker}]]")


def make_document():
    doc = Document()
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = section.bottom_margin = section.left_margin = section.right_margin = Inches(1)
    for style in doc.styles:
        if style.type in (1, 2):
            style.font.name = "Times New Roman"
            style.font.color.rgb = RGBColor.from_string("000000")
            rpr = style.element.get_or_add_rPr()
            fonts = rpr.find(qn("w:rFonts"))
            if fonts is not None:
                for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
                    if qn("w:" + attr) in fonts.attrib:
                        del fonts.attrib[qn("w:" + attr)]
                for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
                    fonts.set(qn("w:" + attr), "Times New Roman")
    normal = doc.styles["Normal"]
    normal.font.size = Pt(12)
    normal.paragraph_format.line_spacing = 1.1
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(6)
    for name in ("List Bullet", "List Number"):
        doc.styles[name].font.size = Pt(12)
        doc.styles[name].paragraph_format.space_after = Pt(4)
    title = doc.styles["Title"]
    title.font.size = Pt(19)
    title.paragraph_format.space_after = Pt(6)
    for border in title.element.xpath("./w:pPr/w:pBdr/w:bottom"):
        border.set(qn("w:val"), "nil")
    for name, fontsize in (("Heading 1", 15), ("Heading 2", 13)):
        style = doc.styles[name]
        style.font.size = Pt(fontsize)
        style.font.bold = True
        style.paragraph_format.space_before = Pt(10)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.keep_with_next = True
    doc.styles["Caption"].font.size = Pt(10.5)
    doc.styles["Caption"].font.italic = False
    header = section.header.paragraphs[0]
    header.add_run("Историческая память в медиа  /  GDELT").font.size = Pt(9)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    doc.core_properties.title = "Историческая память в медиа — отчёт по данным GDELT"
    doc.core_properties.subject = "Архивный пилот, методика исследования и грантовая отчётность"
    doc.core_properties.language = "ru"
    return doc


def page(doc, heading):
    p = doc.add_heading(heading, level=1)
    p.paragraph_format.page_break_before = True
    return p


def text(doc, value, note=None):
    p = doc.add_paragraph(value)
    if note:
        note_ref(p, note)
    return p


def bullets(doc, lines):
    for line in lines:
        doc.add_paragraph(line, "List Bullet")


def numbered(doc, lines):
    numbering = doc.part.numbering_part.element
    default_id = doc.styles["List Number"].element.pPr.numPr.numId.val
    abstract_id = numbering.num_having_numId(default_id).abstractNumId.val
    num = numbering.add_num(abstract_id)
    num.add_lvlOverride(0).add_startOverride(1)
    for line in lines:
        p = doc.add_paragraph(line, "List Number")
        fields = p._p.get_or_add_pPr().get_or_add_numPr()
        fields.get_or_add_numId().val = num.numId
        fields.get_or_add_ilvl().val = 0


def table(doc, headers, rows, widths, small=10.4, numeric=()):
    obj = doc.add_table(rows=1, cols=len(headers))
    obj.style = "Table Grid"
    obj.autofit = False
    for col, width in zip(obj.columns, widths):
        col.width = Inches(width)
    props = obj._tbl.tblPr
    border = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement("w:" + edge)
        for key, value in (("val", "single"), ("sz", "5"), ("color", "D9D9D9")):
            el.set(qn("w:" + key), value)
        border.append(el)
    props.append(border)
    margin = OxmlElement("w:tblCellMar")
    for edge in ("top", "start", "bottom", "end"):
        el = OxmlElement("w:" + edge)
        el.set(qn("w:w"), "42" if edge in ("top", "bottom") else "82")
        el.set(qn("w:type"), "dxa")
        margin.append(el)
    props.append(margin)
    for index, values in enumerate([headers, *rows]):
        row = obj.rows[0] if index == 0 else obj.add_row()
        trpr = row._tr.get_or_add_trPr()
        trpr.append(OxmlElement("w:cantSplit"))
        if index == 0:
            trpr.append(OxmlElement("w:tblHeader"))
        for j, (value, width, cell) in enumerate(zip(values, widths, row.cells)):
            cell.width = Inches(width)
            cell.text = str(value) if value is not None and value != "" else "—"
            para = cell.paragraphs[0]
            para.paragraph_format.space_after = Pt(1.5)
            para.paragraph_format.line_spacing = 1.0
            if j in numeric:
                para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            for run in para.runs:
                run.font.size = Pt(small)
                run.bold = index == 0
            if index == 0:
                para.paragraph_format.keep_with_next = True
                fill = OxmlElement("w:shd")
                fill.set(qn("w:fill"), "E8EEEE")
                cell._tc.get_or_add_tcPr().append(fill)
    return obj


def hyperlink(paragraph, label, address):
    from docx.opc.constants import RELATIONSHIP_TYPE
    part = paragraph.part
    rel = part.relate_to(address, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    outer = OxmlElement("w:hyperlink")
    outer.set(qn("r:id"), rel)
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    style = OxmlElement("w:rStyle")
    style.set(qn("w:val"), "Hyperlink")
    props.append(style)
    run.append(props)
    word = OxmlElement("w:t")
    word.text = label
    run.append(word)
    outer.append(run)
    paragraph._p.append(outer)


def chart_bars(path, rows, title, caption):
    width, height = 1450, 153 + len(rows) * 55
    image = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(image)
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    if (fonts / "times.ttf").is_file() and (fonts / "timesbd.ttf").is_file():
        regular_font, bold_font = str(fonts / "times.ttf"), str(fonts / "timesbd.ttf")
    else:
        regular_font, bold_font = "DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf"
    normal = ImageFont.truetype(regular_font, 30)
    bold = ImageFont.truetype(bold_font, 39)
    note = ImageFont.truetype(regular_font, 27)
    draw.text((18, 8), title, font=bold, fill="#223832")
    highest = max(value for _, value in rows) or 1
    for i, (label, value) in enumerate(rows):
        y = 66 + i * 55
        draw.text((18, y + 3), label, font=normal, fill="#1e302b")
        draw.line((480, y + 35, 1365, y + 35), fill="#e1e9e5", width=1)
        endpoint = 480 + int(750 * value / highest)
        if value:
            draw.rectangle((480, y + 4, endpoint, y + 35), fill="#3c785d")
        draw.text((endpoint + 12, y + 1), n(value), font=normal, fill="#1e302b")
    draw.text((18, height - 52), caption, font=note, fill="#455e55")
    image.save(path)


def add_figure(doc, path, caption, alt):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = True
    shape = p.add_run().add_picture(str(path), width=Inches(6.45))
    shape._inline.docPr.set("descr", alt)
    doc.add_paragraph(caption, "Caption")


def build_report(doc, overview, pilot, manifest, attempts, temp):
    topics = load_catalog()["topics"]
    archive_rows = sum(a["rows"] for a in overview["archives"])
    valid_rows = sum(a["valid_urls"] for a in overview["archives"])
    candidates = overview["articles"]
    geo = overview["geography"]
    total_urls = len({a["normalized_url"] for a in candidates})
    counts = Counter(a["topic_id"] for a in candidates)
    positive = len(counts)
    source_domains = len({a["domain"] for a in candidates if a["domain"]})
    coded = manifest["annotations"]
    variants = Counter(a["variant"] for a in overview["archives"])
    matched_variants = {}
    for row in overview["geography_records"]:
        variant = "translated" if ".translation." in row["archive"] else "main"
        target = matched_variants.setdefault(variant, set())
        target.update((topic, row["url"]) for topic in row["matched"])
    doc.add_paragraph("Историческая память в медиа", "Title")
    doc.add_paragraph("Исследовательский и грантовый отчёт по данным GDELT", "Subtitle")
    made = datetime.fromisoformat(manifest["created_utc"]).astimezone(timezone(timedelta(hours=4)))
    text(doc, local_date(made))
    doc.add_heading("Резюме", level=1)
    text(doc, f"Архивный пилот обработал {len(overview['archives'])} официальных 15-минутных пакетов GKG. "
         f"В {n(archive_rows)} записях поиск по заголовкам и извлечённым именам дал {n(len(candidates))} пар "
         f"«карточка × URL» и {n(total_urls)} уникальных URL. Совпадения обнаружены в {positive} из {len(topics)} карточек, "
         "поэтому результаты описывают проверенный фрагмент индекса и пригодны для оценки метода.")
    text(doc, "Поиск по имени Ганди извлёк сообщения разного типа. Среди них были публикация о памятной акции, "
         "исторический очерк и заметка о расписании рынков. Примеры показывают, почему для исследования памяти "
         "нужна разметка контекста упоминания.")
    text(doc, f"Пилот по четырём разделам сопоставил Петра I, Махатму Ганди, Голодомор и Октябрьскую революцию. "
         f"В выбранных архивах кандидаты нашлись для {sum(bool(v['GKGMetadata']['records']) for v in pilot['results'].values())} "
         "из четырёх тем. Публичные материалы ко Дню памяти жертв Голодомора подтверждают, что отсутствие URL "
         "в пилоте нельзя трактовать как отсутствие освещения.")
    text(doc, f"За текущий сбор сохранено {len(attempts)} итогов запросов DOC API. Ответы с ограничением частоты "
         "учтены в журнале. Из этих ответов национальные ряды, оценки тональности и полнотекстовый корпус не рассчитаны. "
         "Таблицы, картографические точки и контрольные материалы отчёта воспроизводятся из сохранённого архивного запуска.")
    doc.add_heading("Состав отчёта", level=2)
    text(doc, "Реестр тем, происхождение данных, полнота выборки, пилот по четырём разделам, "
         "разметка контекста, карта, протокол для статьи, показатели гранта и приложение по всем карточкам.")

    page(doc, "1. Реестр исследовательских тем")
    groups = []
    for section, label in enumerate(SECTIONS, 1):
        group = [t for t in topics if t["section"] == section]
        groups.append([label, len(group), sum(bool(counts[t["id"]]) for t in group),
                       sum(counts[t["id"]] for t in group)])
    table(doc, ["Раздел", "Карточки", "С совпадением", "Кандидаты"], groups, [3.15, 1.0, 1.2, 1.15], numeric=(1, 2, 3))
    canonical = len({t["entity"] for t in topics})
    text(doc, f"Каталог содержит {len(topics)} карточек и {canonical} канонические темы. "
         "Некоторые темы входят в несколько разделов. Общий идентификатор связывает варианты карточек и позволяет "
         "сравнивать страны на одном базовом запросе. При подсчёте публикаций по проекту используется уникальный URL.")
    text(doc, "У каждой карточки сохранены исходное выражение, базовый запрос и вариант для исторической памяти. "
         "Последний добавляет признаки коммеморации, мемориалов, памятников, годовщин, музейных практик и обсуждения памяти. "
         "Расширенные варианты написания добавлены для ряда тем. Их пригодность зависит от языка, перевода и омонимии.")
    text(doc, "Выражения для конкретных рамок хранятся отдельно. В случае Голодомора базовое выражение "
         "объединяет варианты названия. Термины о признании и геноциде относятся к рамке и меняют исследуемый признак.")
    text(doc, "Для двух карточек перечень стран оставлен открытым. Профиль страны задаётся при запуске. "
         "Выбор страны определяет происхождение медиа по классификации GDELT, а не место события или язык материала.")
    doc.add_heading("Принцип сравнения", level=2)
    text(doc, "Для сравнения двух стран задаются одинаковые тема, период, критерии включения и процедура очистки. "
         "Затем меняется фильтр страны источника. Сопоставление разных запросов допустимо как сравнение рамок "
         "при условии, что их определения и опорная выборка зафиксированы.")

    page(doc, "2. Источники и рамки покрытия")
    text(doc, "Основной эмпирический источник — GKG 2.1. Каждый сохранённый ZIP хранит записи одного "
         "15-минутного окна. В архивном поиске проверялись заголовки и извлечённые имена и организации. "
         "Пакеты относятся к отдельным окнам, перечисленным ниже. Их сумма не образует непрерывный временной ряд.", "GKG")
    table(doc, ["Начало пакета, UTC", "Вариант", "Строки", "Строки с URL", "Кандидаты GKG"],
          [[fmt(r["timestamp_utc"]), r["variant"], r["rows"], r["valid_urls"], o["row_count"]]
           for r, o in zip(overview["archives"], overview["observations"])],
          [1.50, .80, 1.0, 1.0, 2.2], small=10, numeric=(2, 3, 4))
    text(doc, f"Суммарно прочитано {n(archive_rows)} строк, из них {n(valid_rows)} содержали URL "
         "с протоколом HTTP или HTTPS. Это проверка формата поля. Она не устанавливает построчную доступность "
         "страниц и не измеряет объём публикаций в прессе за весь промежуток между архивами.")
    text(doc, f"В {variants['main']} основных пакетах найдено {len(matched_variants.get('main', []))} пар "
         f"«карточка × исходный URL», в {variants['translated']} переводных — "
         f"{len(matched_variants.get('translated', []))}. Эти пакеты различаются окнами и охватом. "
         "Итог по проекту считается после нормализации URL по обеим сериям.")
    text(doc, "Имена файлов, URL загрузки и SHA-256 находятся в паспорте запуска. "
         "Архивный пилот можно повторить из сохранённых ZIP. Перечень официальных файлов публикует GDELT.", "INDEX")

    page(doc, "3. Что произошло при обращении к DOC API")
    text(doc, "Контрольные запросы использовали фиксированные параметры и одну очередь. "
         "Клиент сохраняет статус, время в UTC, параметры, результат проверки формата и служебный ответ. "
         "Защита от частых вызовов учитывает Retry-After и прекращает текущий пакет при повторяющемся ограничении.")
    outcome = {"rate_limited": "Лимит частоты", "ok": "Получены данные", "network_error": "Ошибка сети"}
    table(doc, ["Тема запроса", "Режим", "Вызовы", "HTTP", "Результат"],
          [[a["request"]["query"], a["mode"], len(a["attempts"]), a["http_status"], outcome.get(a["status"], a["status"])] for a in attempts],
          [2.4, 1.15, .7, .55, 1.7], numeric=(2, 3))
    text(doc, f"Журнал содержит {sum(len(a['attempts']) for a in attempts)} отправленных обращений с учётом повторов. "
         "Код 429 указывает на ограничение частоты. Для запросов с этим ответом число совпадений остаётся неопределённым.")
    text(doc, "ArtList возвращает ограниченную выдачу. Интерфейс делит насыщенные интервалы на меньшие, "
         "сохраняет итог каждого запроса и показывает участки, где бюджет или лимит помешал завершить загрузку. "
         "Ряды DOC и ArtList имеют различающиеся временные ограничения.", "DOCWINDOW")
    doc.add_heading("Различия между режимами", level=2)
    bullets(doc, [
        "ArtList возвращает URL, заголовки, домены, язык и страну источника при наличии метаданных. Отметка GDELT относится к индексу.",
        "TimelineVolRaw хранит количество и при наличии поле norm. Деление первого на второе даёт глобальную долю.",
        "TimelineSourceCountry сохраняется отдельно. Знаменатель для сравнительного показателя по стране документируется в исследовании.",
        "TimelineTone показывает среднюю тональность документов. Для оценки позиции по теме требуются отдельные признаки разметки.",
    ])
    text(doc, "Исходные значения ряда сохраняются без сглаживания. На графике можно включить сглаживание "
         "и выгрузить используемое представление в SVG или PNG.", "DOC")

    page(doc, "4. Пилот по одному сюжету из каждого раздела")
    table(doc, ["Карточка", "Кандидаты", "Что можно сказать"],
          [[t["title"], pilot["results"][t["id"]]["GKGMetadata"]["records"],
            "Есть архивные совпадения. Требуется проверка контекста." if pilot["results"][t["id"]]["GKGMetadata"]["records"]
            else "В заголовках и извлечённых именах этих пакетов совпадения не найдено."]
           for t in pilot["topics"]], [2.2, 1.0, 3.3], numeric=(1,))
    windows = Counter(a["timestamp_utc"][:10] for a in overview["archives"])
    day_total = Counter()
    for archive in overview["archives"]:
        day_total[archive["timestamp_utc"][:10]] += archive["rows"]
    figure = temp / "coverage.png"
    chart_bars(figure, [(key, value) for key, value in sorted(day_total.items())],
               "Записи GKG по выбранным датам", "Сумма строк только в перечисленных 15-минутных архивах.")
    add_figure(doc, figure, "Рисунок 1. Объём фактически прочитанных архивных строк. Источник — сохранённый запуск GKG.",
               "Горизонтальные столбцы показывают прочитанные строки GKG по датам пилота.")
    text(doc, "Дни различаются числом и временем наблюдений. "
         f"На одну дату приходится от {min(windows.values())} до {max(windows.values())} пакетов. "
         "Прямое сравнение дневных объёмов или вывод о росте интереса к теме на этих данных не проводится.")
    text(doc, "Пётр I и Октябрьская революция остаются отдельными проверочными случаями. "
         "Нулевая строка позволяет проверить границы метода и программную обработку пустых результатов.")
    text(doc, "Обе публикации по Голодомору появились в переводном архиве за 28 ноября в 09:00 UTC. "
         "GKG указал украинский и русский языки оригиналов. У этих двух URL совпадают карточки «Голодомор» "
         "и «Голодомор (Украина)», что учитывается при общем подсчёте уникальных материалов.")

    page(doc, "5. Ганди и различия между упоминанием и памятью")
    text(doc, f"По теме «Махатма Ганди» обзор содержит {counts['ii-16']} уникальных URL. "
         "Часть публикаций относится к культурному наследию, другие используют имя в контексте иных событий. "
         "Категория зависит от исследовательского определения и проверки самого материала.")
    table(doc, ["Проверочный пример", "Оценка", "Основание"],
          [["Материал Scroll.in о Ганди и Дюбуа", "Историческая память",
            "Исторический очерк изучает интеллектуальные связи и их современное наследие."],
           ["Сообщение ANI о песочной композиции ко дню рождения Ганди", "Историческая память",
            "Описывает публичную памятную практику. Содержание сопоставлено с перепечаткой ANI."],
           ["Сообщение о закрытии рынков", "Требуется проверка",
            "В заголовке описан торговый календарь. Контекст появления имени требует полного текста."]],
          [2.3, 1.25, 2.95])
    text(doc, "Материал о Ганди и Дюбуа опубликован в рубрике исторических очерков Scroll.in. "
         "Дата издания указана на странице. Архивная отметка сохранена отдельно.", "SCROLL")
    text(doc, "Публикация ANI описывает создание песочной композиции в Пури к Gandhi Jayanti. "
         "Проверенная перепечатка относится к тому же сюжету, что и запись в архиве GKG.", "ANI")
    story_counts = Counter(a["story_candidate"] for a in candidates if a["story_candidate"])
    groups = sum(v > 1 for v in story_counts.values())
    text(doc, f"В полном обзоре отмечено {groups} групп совпадающих нормализованных заголовков. "
         "В частности, похожий заголовок о журналисте Хью Риминтоне встречается на нескольких доменах. "
         "Записи сохраняются раздельно, а группировка служит подсказкой для проверки перепечаток.")
    text(doc, f"В пилотный пакет внесено {len(coded)} оценок одного разметчика. Это примеры применения кодов. "
         "Оценка доли релевантных материалов или согласия разметчиков требует другой процедуры и большей выборки.")

    page(doc, "6. Контрольные публикации и проверка пропусков")
    text(doc, "Отдельный список из известных URL проверяет, попал ли материал в сохранённую выборку. "
         "Адреса выбраны среди публичных текстов о коммеморации Голодомора 28 ноября 2026 г. и не использовались "
         "для расширения архивной выдачи. Совпадение проверялось после нормализации URL.")
    for row in manifest["controls"]:
        p = doc.add_paragraph(style="List Bullet")
        hyperlink(p, row["label"], row["url"])
        p.add_run(". " + ("Присутствует в сохранённой выдаче." if row["found"] else "URL не найден в сохранённой выдаче."))
    text(doc, f"Проверено {len(manifest['controls'])} внешних URL. Найдено {sum(row['found'] for row in manifest['controls'])}. "
         "Доля попаданий применима только к этому списку. Как минимум часть источников существует "
         "за пределами полученного фрагмента архива или предметного отбора по метаданным.")
    paragraph = text(doc, "Среди двух найденных другими путями архивных кандидатов один относится к современному "
                     "осмыслению Голодомора в интервью с музейным исследователем. Второй по заголовку передаёт свидетельство "
                     "пережившего Голодомор человека. Для первого прочитан доступный текст, для второго используется запись GKG.")
    paragraph = doc.add_paragraph()
    hyperlink(paragraph, "Novosti.UA", HOLODOMOR)
    paragraph.add_run(" и ")
    hyperlink(paragraph, "Deutsche Welle", HOLODOMOR_DW)
    doc.add_heading("Как проверять запрос перед статьёй", level=2)
    numbered(doc, [
        "Составить перечень известных материалов независимо от GDELT. Указать дату, издание, язык и основание включения.",
        "Зафиксировать границы наблюдения в UTC и тематику. Прогнать общий вариант и вариант с признаками памяти на одном периоде.",
        "Проверить URL и выборку найденных материалов. Отдельно записать публикации с отсутствующим языком, страной или точной датой.",
        "Запланировать независимую разметку как минимум части материалов двумя исследователями. Зафиксировать разногласия, последующие решения и метрику согласия для подходящей выборки.",
        "Разбирать пропуски по причинам. Возможны другое окно GKG, отсутствие подходящей сущности в метаданных, вариация URL или особенности перевода.",
    ])

    page(doc, "7. География упоминаний")
    points = geo["features"]
    total_mentions = sum(f["properties"]["mentions"] for f in points)
    mapped_label = f"{geo['geocoded_urls']} из {geo['corpus_urls']}"
    text(doc, f"Географические признаки GKG доступны для {mapped_label} уникальных URL обзора. "
         f"Карта содержит {len(points)} точек и {total_mentions} сохранённых геоупоминаний по заданной процедуре группировки. "
         "Один материал может указывать на несколько мест, а одно место может встречаться в тексте многократно.")
    top = [feature["properties"] for feature in points[:8]]
    table(doc, ["Метки GKG", "Код места", "Тип", "URL", "Упоминания"],
          [[p["name"], p["country"], p["resolution"], p["articles"], p["mentions"]] for p in top],
          [2.25, .75, 1.55, .7, 1.25], numeric=(3, 4))
    text(doc, "Названия мест сохраняются в том виде, в каком они получены из GKG. "
         "Варианты слов, например British и United Kingdom, могут обозначать близкую географию и оставаться "
         "раздельными точками или метками. Для сопоставления по территориям следует явно объединять их по коду и уровню.")
    text(doc, "Страну редакции на основании этой карты установить нельзя. "
         "Документ из одного государства может упоминать несколько регионов другого. Размер точки в интерфейсе "
         "отражает число уникальных URL. При выборе точки открывается список связанных материалов.")
    text(doc, "Прежний GEO API в аудите вернул 404. Рабочая карта проекта строится по полю V2Locations архивов GKG. "
         "Для DOC-корпуса карты зависят от того, удалось ли присоединить URL к локальным архивам того же периода.", "GEO")

    page(doc, "8. Корпус и показатели для научной статьи")
    numbered(doc, [
        "Задать единицу наблюдения. Для частоты по медиа использовать уникальные публикации по URL. Для распространения одного сюжета отдельно фиксировать перепечатки.",
        "Сохранить выборку и обосновать критерии включения. Зафиксировать тему, профиль поиска, страну, язык, границы UTC и дату выгрузки.",
        "Сохранить сырые ответы и журнал интервалов. Обозначить пропуски. Выполнять нормализацию и разметку воспроизводимым кодом.",
        "Сопоставлять одинаковые единицы наблюдения. Для доли использовать совпадения и совместимый знаменатель. При объединении интервалов сначала суммировать исходные числа.",
        "Привязывать графики к исходным рядам. Временная метка относится к публикации только при независимой проверке. Для пиков фиксировать размер шага и наличие сглаживания.",
        "При сравнении стран проверять исходный URL, право на воспроизведение материала и достаточность охвата. Длинные выдержки берутся по согласованному для статьи правилу цитирования.",
    ])
    doc.add_heading("Архивные исследования за более длинные периоды", level=2)
    text(doc, "Партиционированные таблицы GKG подходят для структурированных тем, имён и локаций. "
         "Связка Web News NGrams и GDELT Article List даёт отдельный маршрут архивного поиска по словам. "
         "Для него требуется свой словарь, особенно для материалов на языках оригинала. Перед крупным запуском "
         "следует оценить сканирование и полноту доступных партиций.", "NGRAMS")
    text(doc, "Даты исторического события задаются в карточке. Даты измерения определяют момент, когда медиа "
         "обращались к этому событию. Для работы с архивом полезно заранее определить целевые страны, языки, "
         "памятные даты и интервалы для сравнения.")

    page(doc, "9. Показатели для грантового отчёта")
    rows = [
        ("Каталог", len(topics), "Количество исследовательских карточек."),
        ("Канонические темы", canonical, "Уникальные идентификаторы сущностей."),
        ("Архивные пакеты GKG", len(overview["archives"]), "Отдельные 15-минутные архивы."),
        ("Строки GKG", archive_rows, "Все прочитанные записи в пакетах."),
        ("Пары «карточка × URL»", len(candidates), "Кандидаты после нормализации адресов по карточке."),
        ("Уникальные URL", total_urls, "Уникальные нормализованные адреса по всему обзору."),
        ("Домены кандидатов", source_domains, "Различные домены по полю GKG."),
        ("Геокодированные URL", geo["geocoded_urls"], "Адреса с геоупоминаниями по доступной процедуре."),
        ("Оценки разметчика", len(coded), "Документированные оценки примеров в пилоте."),
        ("Контрольные обращения DOC", len(attempts), "Число записанных итогов запросов, включая 429."),
    ]
    table(doc, ["Показатель", "Выполнено", "Определение"], [[a, n(b), c] for a, b, c in rows],
          [2.25, .9, 3.35], numeric=(1,))
    text(doc, "На отчётный период сводится таблица grant.csv. Строки scope=all показывают итог по теме, "
         "а scope=country_language раскрывают разбивку. Их используют на разных уровнях агрегирования. "
         "Страна и язык остаются неопределёнными, когда архивная запись не подтверждает эти поля.")
    text(doc, "На показатели странового распределения, тональности и репрезентативности по всему периоду "
         "этот пилот не даёт основания. Для гранта можно подтвердить реализацию инструмента, "
         "происхождение архивов, фактическое количество обработанных записей и выполненную разметку.")

    page(doc, "10. Воспроизведение и проверка проекта")
    text(doc, "Каталог генерируется из одного реестра. Локальный сервер показывает сохранённые результаты, "
         "принимает конфигурации новых запусков и сохраняет разметку. Выгрузки можно сверить с паспортом run.json "
         "и журналом coverage.csv без доступа к DOC API.")
    table(doc, ["Проверяемый блок", "Проверка"], [
        ["Реестр", "Четыре непустых раздела, уникальные ID карточек и единый базовый запрос внутри связанной темы."],
        ["Корпус", "Очистка URL, сохранение исходных ссылок, группировка возможных перепечаток."],
        ["Сбор", "Обработка ответа неправильной структуры, лимита результата, дробления окна и ограничения частоты."],
        ["География", "Подсчёт уникальных URL и упоминаний хранит разные величины, выход представлен в GeoJSON."],
        ["Пакет запуска", "Сохранённые статьи, результаты, ряды и карта совпадают с run.json в выгруженном архиве."],
    ], [1.6, 4.9])
    text(doc, "Идентификаторы запусков и контрольные суммы повторной выдачи")
    for item in manifest["packages"]:
        text(doc, item["file"] + " / " + item["run_id"])
        q = text(doc, "SHA-256 " + item["sha256"])
        q.runs[0].font.size = Pt(9.5)
    doc.add_heading("Граница проверенной готовности", level=2)
    text(doc, "Архивный сценарий завершается построением таблиц, карты и выгрузки. "
         "Для первого полноценного межстранового сравнения требуется успешный DOC-запуск или архив с проверенным "
         "страновым знаменателем. Проверка содержания на нескольких примерах не заменяет оценку качества всей выборки.")

    page(doc, "Приложение А.1. Кандидаты по карточкам")
    text(doc, "В таблице приведены все публикации, обнаруженные в архивном обзоре. "
         "Заголовок и домен относятся к сохранённой записи GKG. Ссылки и метаданные содержатся в articles.csv.")
    items = []
    for item in candidates:
        title = item["title"] or item["url"]
        if len(title) > 85:
            title = title[:82] + "…"
        items.append([item["topic_id"], title, item["domain"]])
    midpoint = (len(items) + 1) // 2
    table(doc, ["Код", "Заголовок", "Домен"], items[:midpoint], [.65, 4.4, 1.45], small=10.4)
    page(doc, "Приложение А.2. Кандидаты по карточкам")
    table(doc, ["Код", "Заголовок", "Домен"], items[midpoint:], [.65, 4.4, 1.45], small=10.4)

    for section, label in enumerate(SECTIONS, 1):
        page(doc, f"Приложение Б.{section}. {label}")
        text(doc, "Кандидаты — уникальные URL в пределах одной карточки. Ноль означает, "
             "что в заданных архивных файлах по использованным метаданным результат отсутствует.")
        values = [[t["id"], t["title"], t["entity"], counts[t["id"]]] for t in topics if t["section"] == section]
        table(doc, ["Карточка", "Тема", "Сущность", "URL"], values, [.9, 3.95, .95, .7], small=10.2, numeric=(3,))

    page(doc, "Источники и файлы исследования")
    for label, url in [
        ("GDELT Project. Описание и загрузка наборов данных", DATA_PORTAL),
        ("GDELT Project. DOC API, режимы, поля и операторы запросов", GDELT),
        ("GDELT Project. Расширение истории DOC и окна выдачи", DATE_WINDOWS),
        ("GDELT Project. Кодовая книга Global Knowledge Graph 2.1", GKG),
        ("GDELT Project. Реестр архивных файлов GDELT 2.0", ARCHIVE_LIST),
        ("GDELT Project. Исторический поиск через Web News NGrams", NGRAMS),
        ("GDELT Project. Партиционированные таблицы в BigQuery", PARTITION),
        ("GDELT Cloud. Внешняя проверка доступности GEO API", GEO_STATUS),
        ("Natural Earth. Подложка карты суши", LAND),
        ("Raju, Archishman. Исторический очерк о Ганди и Дюбуа. Scroll.in, 2 октября 2026 г.", SCROLL),
        ("ANI. О коммеморации Gandhi Jayanti. Перепечатка APNA MA TV, 2 октября 2026 г.", ANI),
    ]:
        p = doc.add_paragraph(style="List Bullet")
        hyperlink(p, label, url)
    doc.add_heading("Локальная прослеживаемость", level=2)
    bullets(doc, [
        "topics.json — реестр тем и поисковых выражений.",
        "data/pilot-manifest.json — идентификаторы запусков, контрольные URL и разметка пилота.",
        "data/pilot-doc-evidence.json — журнал контрольных обращений к DOC API.",
        "data/archives — исходные архивы GKG, указанные в паспорте.",
        "data/pilot-full-catalog.zip и data/pilot-four-sections.zip — данные, паспорта, география и таблицы для гранта.",
    ])


def notes(docx, temp, helper):
    sources = {
        "GKG": ("The GDELT Project. GDELT Global Knowledge Graph Codebook, version 2.1, разделы об enhanced locations и document metadata.", "GDELT Global Knowledge Graph Codebook", GKG),
        "INDEX": ("The GDELT Project. GDELT 2.0 master file list, официальный индекс архивов.", "GDELT 2.0 master file list", ARCHIVE_LIST),
        "DOCWINDOW": ("The GDELT Project. DOC 2.0 Updates: 1.5 Year Searching And Updated Mobile Interface. 18 мая 2018 г.", "DOC 2.0 Updates: 1.5 Year Searching And Updated Mobile Interface", DATE_WINDOWS),
        "DOC": ("The GDELT Project. GDELT DOC 2.0 API Debuts! 20 июня 2017 г., описания режимов и лимитов.", "GDELT DOC 2.0 API Debuts!", GDELT),
        "SCROLL": ("Archishman Raju. How Gandhi inspired Du Bois to reimagine the world. Scroll.in, 2 октября 2026 г.", "How Gandhi inspired Du Bois to reimagine the world", SCROLL),
        "ANI": ("Asian News International. Gandhi Jayanti: Sudarsan Pattnaik’s students pay tribute to Mahatma Gandhi through sand art. Перепечатка APNA MA TV, 2 октября 2026 г.", "Gandhi Jayanti: Sudarsan Pattnaik’s students pay tribute to Mahatma Gandhi through sand art", ANI),
        "GEO": ("GDELT Cloud. GDELT Project API Guide, проверка GEO 2.0, 13 ноября 2026 г.", "GDELT Project API Guide", GEO_STATUS),
        "NGRAMS": ("The GDELT Project. Historical 2020-Present Custom Search & Thematic Scanning Using Web NGrams 3.0. 18 января 2022 г.", "Historical 2020-Present Custom Search & Thematic Scanning Using Web NGrams 3.0", NGRAMS),
    }
    current = docx
    for i, (marker, (citation, title, url)) in enumerate(sources.items()):
        saved = temp / f"note-{i}.docx"
        subprocess.run([sys.executable, str(helper), str(current), "--kind", "footnote",
                        "--marker", "[[" + marker + "]]", "--text", citation,
                        "--link-text", title, "--link-url", url, "--out", str(saved)], check=True)
        current = saved
    return current


def main(output, note_helper):
    manifest = json.loads((DATA / "pilot-manifest.json").read_text(encoding="utf-8"))
    overview = json.loads((DATA / "runs" / (manifest["overview"] + ".json")).read_text(encoding="utf-8"))
    pilot = json.loads((DATA / "runs" / (manifest["pilot"] + ".json")).read_text(encoding="utf-8"))
    attempts = json.loads((DATA / "pilot-doc-evidence.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        doc = make_document()
        build_report(doc, overview, pilot, manifest, attempts, temp)
        draft = temp / "draft.docx"
        doc.save(draft)
        final = notes(draft, temp, note_helper)
        output.write_bytes(final.read_bytes())
    print(output)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=OUT)
    cli.add_argument("--notes-helper", type=Path, default=Path.home() / ".codex/plugins/cache/openai-primary-runtime/documents/26.1209.12334/skills/documents/scripts/insert_note.py")
    args = cli.parse_args()
    main(args.out, args.notes_helper)
