"""Trace key research claims to an explicit unit, file and interpretation."""


def evidence_rows(statistics, quality, followup=None):
    coverage = quality["coverage"]
    cis = quality["cis"]["without_russia"]
    baseline = f"{cis['baseline']:,}".replace(",", " ")
    rows = [
        ("Объём наблюдений",
         f"{statistics['candidate_urls']} кандидатов, {coverage['paired_slots']} парных окон. "
         "archive_audit.csv и articles.csv.",
         "Охват определяется выбранными окнами. Кандидат — совпадение в метаданных."),
        ("Страны СНГ без России",
         f"{cis['candidates']} кандидатов среди {baseline} URL базы. Справочник доменов 2018 года. "
         "country_series.csv и country_baselines_2018_2021.csv.",
         "Страна — оценка источника. Географию памятной практики уточняют по прочитанным текстам."),
        ("Тональность",
         f"В базовой тематической выборке {statistics['scored_candidates']} URL с V2Tone. "
         "tone_series.csv и quality-summary.json.",
         "Измеряется тон документа целиком. Устойчивость оценивается по правилам отбора и числу текстов."),
    ]
    if followup:
        found = followup["holdout"]["routes"]["revised"]["found"]
        rows.append(("Зафиксированный поиск на контрольной неделе",
                     f"Подтверждены {found['confirmed_sample']} из {found['population']} найденных URL. "
                     "holdout-review.csv и research-followup.json.",
                     "Оценка относится к контрольной неделе. Отдельно проверялись материалы вне выдачи."))
        if followup["calendar"].get("baseline_2024"):
            rows.append(("Памятные даты 2024–2026 годов",
                         "anniversary-weekday-windows.csv содержит сравнимые часы UTC, числители и базы.",
                         "Сопоставление описывает выбранные окна. Для межгодовой оценки всей прессы нужен больший охват."))
    return rows
