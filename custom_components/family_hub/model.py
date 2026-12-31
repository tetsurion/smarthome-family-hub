"""Правила Family Hub без зависимости от Home Assistant: проверка полей и даты."""

from __future__ import annotations

import calendar
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
import re
from typing import Any

REPEATS = ("none", "daily", "weekly", "monthly", "yearly")
VISIBILITIES = ("private", "all")
CATEGORIES = ("dessert", "asian", "other")
PRODUCTS = ("suburban", "subway", "tram", "bus", "ferry", "regional", "express")
SECTIONS = (
    "today",
    "calendar",
    "purchases",
    "recipes",
    "transport",
    "films",
    "subscriptions",
    "ideas",
)
MAX_BOTTOM = 4
FILM_KINDS = ("movie", "series", "anime")
LISTS = ("grocery", "later")
PERIODS = ("weekly", "monthly", "quarterly", "yearly")

EVENING = time(22, 0)
MORNING = time(8, 0)
TODAY_EVENING = time(20, 0)
MAX_DAYS_BEFORE = 366
MAX_REMINDERS = 10


class HubError(Exception):
    """Понятная пользователю ошибка."""

    status = 400


class NotFound(HubError):
    """Записи нет или она скрыта от пользователя."""

    status = 404


class Forbidden(HubError):
    """Запись видна, но действие запрещено."""

    status = 403


# --- проверка полей ---------------------------------------------------------


def text(value: Any, field: str, limit: int, *, required: bool = False) -> str:
    """Вернуть очищенную строку."""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise HubError(f"Поле «{field}»: нужен текст")
    value = value.strip()
    if required and not value:
        raise HubError(f"Поле «{field}» не заполнено")
    if len(value) > limit:
        raise HubError(f"Поле «{field}»: не больше {limit} символов")
    return value


def choice(value: Any, field: str, allowed: tuple[str, ...]) -> str:
    """Проверить значение из списка."""
    if not isinstance(value, str) or value not in allowed:
        raise HubError(f"Поле «{field}»: допустимо {', '.join(allowed)}")
    return value


def parse_date(value: Any, field: str = "Дата") -> date:
    """Разобрать дату ГГГГ-ММ-ДД."""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        try:
            result = date.fromisoformat(value.strip())
        except ValueError:
            pass
        else:
            if 2000 <= result.year <= 2200:
                return result
    raise HubError(f"Поле «{field}»: нужна дата вида 2026-12-31")


def parse_time(value: Any, field: str = "Время") -> time | None:
    """Разобрать время ЧЧ:ММ. Пустое значение означает «без времени»."""
    if value is None or value == "":
        return None
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0, tzinfo=None)
    if isinstance(value, str) and (
        match := re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", value.strip())
    ):
        hours, minutes = int(match[1]), int(match[2])
        if hours < 24 and minutes < 60:
            return time(hours, minutes)
    raise HubError(f"Поле «{field}»: нужно время вида 15:30")


def string_list(value: Any, field: str) -> list[str]:
    """Проверить список строк. Строку делим по переводам строки."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list) or len(value) > 200:
        raise HubError(f"Поле «{field}»: нужен список, не больше 200 строк")
    return [item for raw in value if (item := text(raw, field, 4000))]


def ingredients(value: Any) -> list[dict[str, str]]:
    """Проверить ингредиенты: название и граммовка."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 200:
        raise HubError("Поле «Ингредиенты»: нужен список, не больше 200 строк")
    result = []
    for raw in value:
        if isinstance(raw, str):
            raw = {"name": raw}
        if not isinstance(raw, dict):
            raise HubError("Ингредиент: нужны поля name и amount")
        amount = raw.get("amount")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            amount = str(amount)
        name = text(raw.get("name"), "Ингредиент", 300)
        amount = text(amount, "Количество", 100)
        if name:
            result.append({"name": name, "amount": amount})
        elif amount:
            raise HubError("У ингредиента указано количество, но нет названия")
    return result


def step_number(value: Any, count: int) -> int | None:
    """Номер шага, к которому относится файл. Пусто: ко всему рецепту."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= count:
        raise HubError(f"Шаг: нужен номер от 1 до {count}")
    return value


def moved_steps(old: list[str], new: list[str]) -> dict[int, int]:
    """Куда переехали шаги после правки. Удалённых шагов в ответе нет."""
    result = {}
    matcher = SequenceMatcher(a=old, b=new, autojunk=False)
    for kind, a_start, a_end, b_start, b_end in matcher.get_opcodes():
        # Исправленный на месте шаг остаётся тем же шагом
        if kind == "equal" or (
            kind == "replace" and a_end - a_start == b_end - b_start
        ):
            for offset in range(a_end - a_start):
                result[a_start + offset + 1] = b_start + offset + 1
    # Шаг могли перенести в другое место списка
    for index, text_ in enumerate(old, 1):
        if index not in result and text_ in new:
            result[index] = new.index(text_) + 1
    return result


def cents(value: Any) -> int:
    """Перевести сумму в центы."""
    if isinstance(value, bool) or value is None:
        raise HubError("Поле «Сумма» не заполнено")
    try:
        amount = Decimal(str(value).strip().replace(",", "."))
    except InvalidOperation as err:
        raise HubError("Поле «Сумма»: нужно число, например 9,99") from err
    if not amount.is_finite() or not 0 <= amount <= 1_000_000:
        raise HubError("Поле «Сумма»: нужно число от 0 до 1 000 000")
    return int((amount * 100).to_integral_value(rounding="ROUND_HALF_UP"))


def products(value: Any) -> list[str]:
    """Проверить виды транспорта и вернуть их в постоянном порядке."""
    if not isinstance(value, list) or not value:
        raise HubError("Выберите хотя бы один вид транспорта")
    for item in value:
        choice(item, "Вид транспорта", PRODUCTS)
    return [name for name in PRODUCTS if name in value]


def menu(value: Any) -> dict[str, list[str]]:
    """Проверить меню: каждый раздел внизу, в «Ещё» или скрыт.

    Неизвестные разделы отбрасываются, новые попадают в «Ещё»: так меню,
    сохранённое в одной версии, работает и в другой.
    """
    if not isinstance(value, dict):
        raise HubError("Меню: нужны списки bottom, more и hidden")
    result: dict[str, list[str]] = {}
    seen: set[str] = set()
    for place in ("bottom", "more", "hidden"):
        names = value.get(place, [])
        if not isinstance(names, list):
            raise HubError("Меню: нужны списки bottom, more и hidden")
        result[place] = []
        for name in names:
            if name in SECTIONS and name not in seen:
                seen.add(name)
                result[place].append(name)
    result["more"] = result["bottom"][MAX_BOTTOM:] + result["more"]
    result["bottom"] = result["bottom"][:MAX_BOTTOM]
    result["more"] += [name for name in SECTIONS if name not in seen]
    if not result["bottom"]:
        raise HubError("Внизу должен остаться хотя бы один раздел")
    return result


# --- повторы ----------------------------------------------------------------


def add_months(anchor: date, months: int) -> date:
    """Прибавить месяцы. 31-е число в коротком месяце становится последним."""
    index = anchor.year * 12 + anchor.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(anchor.day, calendar.monthrange(year, month)[1]))


def occurrence(anchor: date, repeat: str, interval: int, number: int) -> date:
    """Дата повторения с порядковым номером."""
    if repeat == "daily":
        return anchor + timedelta(days=interval * number)
    if repeat == "weekly":
        return anchor + timedelta(weeks=interval * number)
    if repeat == "monthly":
        return add_months(anchor, interval * number)
    if repeat == "yearly":
        return add_months(anchor, 12 * interval * number)
    return anchor


def occurrences(
    anchor: date, repeat: str, interval: int, start: date, until: date | None = None
) -> Iterator[date]:
    """Даты повторений, начиная со start."""
    if repeat == "none":
        if anchor >= start:
            yield anchor
        return
    days = max(0, (start - anchor).days)
    longest = {"daily": 1, "weekly": 7, "monthly": 31, "yearly": 366}[repeat]
    number = max(0, days // (longest * interval) - 1)
    while True:
        day = occurrence(anchor, repeat, interval, number)
        number += 1
        if until and day > until:
            return
        if day.year > 2200:
            return
        if day >= start:
            yield day


# --- напоминания ------------------------------------------------------------


def parse_reminders(
    value: Any, event_date: date, event_time: time | None
) -> list[dict[str, Any]] | None:
    """Привести напоминания к единому виду. None означает «стандартно».

    Принимаются: «ГГГГ-ММ-ДД ЧЧ:ММ», {"days_before": 1, "time": "18:00"},
    {"minutes_before": 120}.
    """
    if value is None or value == "" or value == []:
        return None
    if not isinstance(value, list):
        value = [value]
    if len(value) > MAX_REMINDERS:
        raise HubError(f"Не больше {MAX_REMINDERS} напоминаний на событие")
    result: list[dict[str, Any]] = []
    for raw in value:
        item = _parse_reminder(raw, event_date, event_time)
        if item not in result:
            result.append(item)
    return result


def _whole(value: Any, field: str, limit: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        raise HubError(f"{field}: нужно целое число от 0 до {limit}")
    return value


def _parse_reminder(
    raw: Any, event_date: date, event_time: time | None
) -> dict[str, Any]:
    if isinstance(raw, dict) and "minutes_before" in raw:
        if event_time is None:
            raise HubError("«За N минут» работает, только если у события есть время")
        return {
            "minutes_before": _whole(
                raw["minutes_before"], "minutes_before", MAX_DAYS_BEFORE * 1440
            )
        }
    if isinstance(raw, dict) and "days_before" in raw:
        days = _whole(raw["days_before"], "days_before", MAX_DAYS_BEFORE)
        moment = parse_time(raw.get("time"), "Время напоминания")
        if moment is None:
            raise HubError("У напоминания не указано время")
        return {"days_before": days, "time": moment.strftime("%H:%M")}
    if isinstance(raw, datetime):
        raw = raw.strftime("%Y-%m-%d %H:%M")
    if isinstance(raw, str) and (
        match := re.fullmatch(
            r"(\d{4}-\d{2}-\d{2})[ T](\d{1,2}:\d{2})(?::\d{2})?", raw.strip()
        )
    ):
        day = parse_date(match[1], "Дата напоминания")
        moment = parse_time(match[2], "Время напоминания")
        days = (event_date - day).days
        if days < 0:
            raise HubError("Напоминание не может быть позже дня события")
        if days > MAX_DAYS_BEFORE:
            raise HubError("Напоминание не может быть раньше чем за год")
        assert moment is not None
        return {"days_before": days, "time": moment.strftime("%H:%M")}
    raise HubError("Напоминание: нужны дата и время вида 2026-12-31 18:00")


def due_time(
    item: dict[str, Any], day: date, event_time: time | None, tz: tzinfo
) -> datetime:
    """Когда сработает напоминание для указанного дня события."""
    if "minutes_before" in item:
        start = datetime.combine(day, event_time or MORNING, tz)
        # Через UTC, чтобы «за 2 часа» было верным и при переводе часов
        return datetime.fromtimestamp(
            start.timestamp() - item["minutes_before"] * 60, tz
        )
    moment = parse_time(item["time"])
    assert moment is not None
    return datetime.combine(day - timedelta(days=item["days_before"]), moment, tz)


def default_reminders(
    day: date, event_time: time | None, repeat: str, now: datetime
) -> list[datetime]:
    """Стандартные напоминания для одного дня события."""
    tz = now.tzinfo
    assert tz is not None
    if repeat == "daily" and event_time is not None:
        return [datetime.combine(day, event_time, tz)]
    if day > now.date():
        planned = [datetime.combine(day - timedelta(days=1), EVENING, tz)]
        if event_time is None or event_time >= MORNING:
            planned.append(datetime.combine(day, MORNING, tz))
        planned = [due for due in planned if due > now]
        if planned:
            return planned
    if event_time is None:
        return [max(now, datetime.combine(day, TODAY_EVENING, tz))]
    return [max(now, datetime.combine(day, event_time, tz) - timedelta(hours=1))]


def event_end(day: date, event_time: time | None, tz: tzinfo) -> datetime:
    """Момент, после которого событие считается прошедшим."""
    if event_time is None:
        return datetime.combine(day + timedelta(days=1), time(0), tz)
    return datetime.combine(day, event_time, tz)


# --- подписки ---------------------------------------------------------------


def next_payment(anchor: date, period: str, today: date) -> date:
    """Ближайшая оплата не раньше сегодняшнего дня."""
    repeat, interval = {
        "weekly": ("weekly", 1),
        "monthly": ("monthly", 1),
        "quarterly": ("monthly", 3),
        "yearly": ("yearly", 1),
    }[period]
    return next(occurrences(anchor, repeat, interval, max(anchor, today)))


def yearly_cents(amount: int, period: str) -> int:
    """Сколько подписка стоит за год."""
    return amount * {"weekly": 52, "monthly": 12, "quarterly": 4, "yearly": 1}[period]
