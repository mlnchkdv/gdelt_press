"""Check a restored copy of the daily collection ledger and published country panels."""

import argparse
import hashlib
import json
from collections import defaultdict
from datetime import date
from math import isclose
from pathlib import Path

from archive_ingest import checksum
from catalog import ROOT, load_catalog
from daily_gkg import CODES, METHOD_FILES, archive_plan, daily_csv, read_json
from gkg_analysis import REGIONS


def require(value, reason):
    if not value:
        raise ValueError(reason)


def check_panel(rows, day):
    grouped = defaultdict(dict)
    for row in rows:
        group = grouped[row["topic_id"]]
        country = row["country_fips"]
        require(country not in group, f"{day}: повтор строки {row['topic_id']} / {country}")
        group[country] = row
    require(set(grouped) == {topic["id"] for topic in load_catalog()["topics"]}, f"{day}: неполный набор карточек")
    for group in grouped.values():
        require(set(group) == CODES, f"{day}: неполный набор стран")
        local = [group[code] for code in REGIONS["CIS9"]]
        region = group["CIS9"]
        for field in ("baseline_urls", "matched_urls", "tone_n"):
            require(sum(row[field] for row in local) == region[field], f"{day}: неверный итог СНГ / {field}")
        n = region["tone_n"]
        if n:
            weighted = sum(row["tone_mean"] * row["tone_n"] for row in local if row["tone_n"]) / n
            require(isclose(weighted, region["tone_mean"], rel_tol=0, abs_tol=1.1e-8), f"{day}: неверный средний тон")
        else:
            require(region["tone_mean"] is None, f"{day}: средний тон указан без наблюдений")


def verify(folder, *, require_csv=False):
    ledger = read_json(folder / "ledger.json", {})
    status = read_json(folder / "status.json", {})
    require(ledger.get("schema") == status.get("schema") == 1, "Версия состояния не поддерживается")
    require(ledger["method_sha256"] == {name: checksum(ROOT / name) for name in METHOD_FILES},
            "Для восстановления требуется ревизия проекта с исходными файлами расчёта")
    days = ledger["days"]
    complete = sorted(day for day, state in days.items() if state["state"] == "complete")
    require(bool(complete), "Журнал не содержит полных дней сбора")
    require(complete[-1] == ledger["last_complete_day"] == status["last_complete_day"], "Последний полный день расходится")
    public_days = {row["day"]: row for row in status["days"] + status.get("extra_days", [])}
    require(status["completed_days"] == sum(row["day"] in complete for row in status["days"]),
            "Число полных дней пилота расходится")
    archive_count = 0
    csv_count = 0
    for day in complete:
        data = read_json(folder / "days" / f"{day}.json", {})
        expected = {item["filename"] for item in archive_plan(date.fromisoformat(day))}
        verified = {name: row["sha256"] for name, row in days[day]["files"].items() if row["status"] == "ok"}
        pairs = [(row["name"], row["sha256"]) for row in data["archives"]]
        require(len(verified) == len(pairs) == len(expected) and set(verified) == expected and dict(pairs) == verified,
                f"{day}: план архивов или контрольные суммы расходятся")
        require(data["inputs_sha256"] == hashlib.sha256(json.dumps(pairs).encode()).hexdigest(),
                f"{day}: идентификатор входных данных расходится")
        if day in public_days:
            public = public_days[day]
            require(public["state"] == "complete" and public["summary"] == data["summary"]
                    and public["files"] == len(expected) and not public["missing_files"], f"{day}: публичный журнал расходится")
            published = public.get("csv")
            if published or require_csv:
                content = daily_csv(data)
                digest = hashlib.sha256(content).hexdigest()
                name = f"{day}-{digest[:12]}.csv"
                require(published == {"name": name, "sha256": digest}, f"{day}: отсутствует или неверна запись CSV")
                require((folder / "days" / name).read_bytes() == content, f"{day}: CSV расходится с дневной таблицей")
                csv_count += 1
        check_panel(data["rows"], day)
        archive_count += len(pairs)
    return {"complete_days": complete, "archive_pins_verified": archive_count, "csv_files_verified": csv_count}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("state", type=Path)
    cli.add_argument("--require-csv", action="store_true")
    args = cli.parse_args()
    print(json.dumps(verify(args.state, require_csv=args.require_csv), ensure_ascii=False))
