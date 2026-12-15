"""Make a missing scheduled collection visible in GitHub without calling GDELT."""

import json
from datetime import datetime, timedelta, timezone
from urllib.request import urlopen


STATUS = "https://raw.githubusercontent.com/mlnchkdv/gdelt_press/gkg-collection/status.json"
SCHEDULE_UTC = ("05:29", "15:23")


def expected_run(now, schedule=SCHEDULE_UTC):
    due = now - timedelta(hours=2)
    midnight = due.replace(hour=0, minute=0, second=0, microsecond=0)
    slots = [midnight + timedelta(hours=int(slot[:2]), minutes=int(slot[3:])) for slot in schedule]
    return max(slot if slot <= due else slot - timedelta(days=1) for slot in slots)


def check(data, now):
    if data["pilot_finished"] and not data.get("continuous"):
        return "Пилот закрыт. Постоянный сбор ожидает проверки покрытия."
    expected = expected_run(now, data.get("schedule_utc") or SCHEDULE_UTC)
    launched = datetime.fromisoformat(data.get("first_run_utc") or data["last_run_utc"])
    if launched > expected:
        return "Первый плановый запуск ещё не наступил."
    scheduled = data.get("last_scheduled_utc")
    if not scheduled or datetime.fromisoformat(scheduled) < expected:
        fallback = data.get("last_fallback_run")
        if fallback and datetime.fromisoformat(fallback["fallback_for"]) == expected:
            return f"Плановый слот {expected.isoformat()} обработал резервный запуск № {fallback['run_id']}."
        raise ValueError(f"Журнал не подтверждает запуск GKG по расписанию после {expected.isoformat()}.")
    return f"Плановый запуск подтверждён. Последний полный день: {data.get('last_complete_day') or 'ожидается'}."


if __name__ == "__main__":
    with urlopen(STATUS, timeout=15) as response:
        data = json.load(response)
    try:
        print(check(data, datetime.now(timezone.utc)))
    except ValueError as error:
        raise SystemExit(str(error)) from error
