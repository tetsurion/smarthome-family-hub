"""Правила: права, даты, напоминания."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.family_hub import model
from custom_components.family_hub.hub import Actor, Hub
from custom_components.family_hub.model import Forbidden, HubError, NotFound

TZ = ZoneInfo("Europe/Berlin")
ANNA = Actor("anna", True)
BORIS = Actor("boris")
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=TZ)  # понедельник


def at(day, hour=0, minute=0, month=12, year=2026):
    return datetime(year, month, day, hour, minute, tzinfo=TZ)


@pytest.fixture
def hub(tmp_path):
    result = Hub(tmp_path, tmp_path / "media", "test.db")
    result.users = {"anna": "Анна", "boris": "Борис"}
    yield result
    result.close()


def run(hub, start, end, step=1):
    """Прожить период по минутам и вернуть всё отправленное."""
    sent = []
    now = start
    while now <= end:
        for item in hub.collect(now):
            assert hub.mark_sent(item.id, now)
            sent.append((now.strftime("%d %H:%M"), item.user_id, item.title))
        hub.cleanup(now)
        now = datetime.fromtimestamp(now.timestamp() + step * 60, TZ)
    return sent


def times(sent, user="anna"):
    return [when for when, who, _ in sent if who == user]


def create(hub, now=NOW, actor=ANNA, **data):
    return hub.create_event(actor, {"title": "Дело", **data}, now)


# --- стандартные напоминания


def test_default_day_before_and_morning(hub):
    event = create(hub, date="2026-12-31", time="15:00")
    assert event["next_reminders"] == ["2026-12-30 22:00", "2026-12-31 08:00"]
    sent = run(hub, NOW, at(31, 16))
    assert times(sent) == ["30 22:00", "31 08:00"]
    assert times(sent, "boris") == []


def test_default_before_eight_only_evening(hub):
    event = create(hub, date="2026-12-31", time="07:30")
    assert event["next_reminders"] == ["2026-12-30 22:00"]
    assert len(create(hub, date="2026-12-31", time="08:00")["next_reminders"]) == 2


def test_today_without_time_at_twenty(hub):
    assert create(hub, date="2026-12-28")["next_reminders"] == ["2026-12-28 20:00"]
    late = create(hub, now=at(28, 21, 5), date="2026-12-28")
    assert late["next_reminders"] == ["2026-12-28 21:05"]


def test_today_with_time_hour_before(hub):
    assert create(hub, date="2026-12-28", time="15:00")["next_reminders"] == [
        "2026-12-28 14:00"
    ]
    soon = create(hub, date="2026-12-28", time="12:20")
    assert soon["next_reminders"] == ["2026-12-28 12:00"]


def test_tomorrow_early_created_late_still_reminds(hub):
    event = create(hub, now=at(28, 23), date="2026-12-29", time="06:00")
    assert event["next_reminders"] == ["2026-12-29 05:00"]


def test_tomorrow_created_after_22(hub):
    event = create(hub, now=at(28, 23), date="2026-12-29")
    assert event["next_reminders"] == ["2026-12-29 08:00"]


# --- свои напоминания


def test_custom_replace_default(hub):
    event = create(
        hub,
        date="2026-12-31",
        time="15:00",
        reminders=["2026-12-29 18:00", "2026-12-31 13:00", {"minutes_before": 30}],
    )
    assert event["next_reminders"] == [
        "2026-12-29 18:00",
        "2026-12-31 13:00",
        "2026-12-31 14:30",
    ]
    assert times(run(hub, NOW, at(31, 23))) == ["29 18:00", "31 13:00", "31 14:30"]


@pytest.mark.parametrize(
    "bad",
    [
        ["2026-12-28 09:00"],
        ["2027-01-02 09:00"],
        ["завтра"],
        [{"minutes_before": 10}],
        [{"days_before": -1, "time": "10:00"}],
        [{"days_before": 1}],
    ],
)
def test_bad_reminders(hub, bad):
    with pytest.raises(HubError):
        create(hub, date="2026-12-31", reminders=bad)
    assert hub.events(ANNA, NOW) == []


def test_moving_event_moves_reminders(hub):
    event = create(
        hub, date="2026-12-30", time="15:00", reminders=[{"minutes_before": 120}]
    )
    event = hub.update_event(
        ANNA, event["id"], {"date": "2026-12-31", "time": "16:00"}, NOW
    )
    assert event["next_reminders"] == ["2026-12-31 14:00"]
    event = hub.update_event(ANNA, event["id"], {"reminders": []}, NOW)
    assert event["next_reminders"] == ["2026-12-30 22:00", "2026-12-31 08:00"]


def test_clearing_time_drops_relative_reminder(hub):
    event = create(
        hub, date="2026-12-30", time="15:00", reminders=[{"minutes_before": 120}]
    )
    event = hub.update_event(ANNA, event["id"], {"time": ""}, NOW)
    assert event["time"] is None
    assert event["reminders"] is None
    assert len(event["next_reminders"]) == 2


def test_title_change_does_not_repeat_reminder(hub):
    event = create(hub, date="2026-12-29")
    assert times(run(hub, NOW, at(28, 23))) == ["28 22:00"]
    hub.update_event(
        ANNA, event["id"], {"title": "Другое", "date": "2026-12-29"}, at(28, 23)
    )
    sent = run(hub, at(28, 23), at(29, 9))
    assert sent == [("29 08:00", "anna", "Другое")]


# --- кому приходит


def test_public_goes_to_everyone(hub):
    create(hub, date="2026-12-29", visibility="all")
    sent = run(hub, NOW, at(28, 23))
    assert {who for _, who, _ in sent} == {"anna", "boris"}


def test_public_only_me(hub):
    event = create(hub, date="2026-12-29", visibility="all", notify="me")
    assert event["notify"] == "me"
    seen = hub.get_event(BORIS, event["id"], NOW)
    assert (seen["notify"], seen["notify_name"]) == ("other", "Анна")
    # Чужая правка названия не меняет получателя
    hub.update_event(BORIS, event["id"], {"title": "Х", "notify": "other"}, NOW)
    sent = run(hub, NOW, at(28, 23))
    assert {who for _, who, _ in sent} == {"anna"}


def test_became_private_before_snoozed_push(hub):
    event = create(hub, date="2026-12-29", visibility="all")
    items = hub.collect(at(28, 22))
    for item in items:
        hub.mark_sent(item.id, at(28, 22))
        assert hub.snooze(item.token, at(28, 22, 1))
    hub.update_event(ANNA, event["id"], {"visibility": "private"}, at(28, 22, 2))
    assert [i.user_id for i in hub.collect(at(28, 23, 2))] == ["anna"]


# --- удаление прошедшего


def test_removed_after_time(hub):
    create(hub, date="2026-12-28", time="15:00")
    run(hub, NOW, at(28, 14, 59))
    assert len(hub.events(ANNA, at(28, 14, 59))) == 1
    run(hub, at(28, 15), at(28, 15))
    assert hub._rows("SELECT * FROM events") == []


def test_all_day_removed_at_midnight(hub):
    create(hub, date="2026-12-28")
    run(hub, NOW, at(28, 23, 59))
    assert len(hub.events(ANNA, at(28, 23, 59))) == 1
    run(hub, at(29), at(29))
    assert hub._rows("SELECT * FROM events") == []


def test_waits_for_snoozed(hub):
    create(hub, date="2026-12-28", time="15:00", reminders=["2026-12-28 14:30"])
    (item,) = hub.collect(at(28, 14, 30))
    assert hub.mark_sent(item.id, at(28, 14, 30))
    assert not hub.mark_sent(item.id, at(28, 14, 30))
    assert hub.snooze(item.token, at(28, 14, 40))
    assert not hub.snooze(item.token, at(28, 14, 40))
    run(hub, at(28, 14, 41), at(28, 15, 39))
    assert len(hub._rows("SELECT * FROM events")) == 1
    assert times(run(hub, at(28, 15, 40), at(28, 15, 41))) == ["28 15:40"]
    assert hub._rows("SELECT * FROM events") == []


def test_snooze_works_after_event_removed(hub):
    create(hub, date="2026-12-28", time="15:00", reminders=["2026-12-28 15:00"])
    (item,) = hub.collect(at(28, 15))
    hub.mark_sent(item.id, at(28, 15))
    hub.cleanup(at(28, 15))
    assert hub._rows("SELECT * FROM events") == []
    assert hub.snooze(item.token, at(28, 15, 5))
    assert times(run(hub, at(28, 15, 6), at(28, 17))) == ["28 16:05"]


def test_done_and_delete_cancel(hub):
    event = create(hub, date="2026-12-29")
    (item,) = hub.collect(at(28, 22))
    hub.mark_sent(item.id, at(28, 22))
    hub.snooze(item.token, at(28, 22))
    assert hub.done(item.token)
    # «Готово» убирает это уведомление, утреннее остаётся
    assert times(run(hub, at(28, 22, 1), at(29, 9))) == ["29 08:00"]
    hub.delete_event(ANNA, event["id"])
    assert hub._rows("SELECT * FROM reminders") == []
    assert hub._rows("SELECT * FROM deliveries") == []


def test_old_deliveries_are_purged(hub):
    create(hub, date="2026-12-28", time="15:00")
    run(hub, NOW, at(28, 16))
    run(hub, at(31), at(31))
    assert hub._rows("SELECT * FROM deliveries") == []


# --- простой сервера


def test_missed_comes_once_after_downtime(hub):
    create(hub, date="2026-12-29", time="15:00")
    items = hub.collect(at(30, 10))
    assert len(items) == 1
    assert items[0].due == int(at(29, 8).timestamp())
    hub.mark_sent(items[0].id, at(30, 10))
    hub.cleanup(at(30, 10))
    assert hub._rows("SELECT * FROM events") == []


def test_missed_daily_comes_once(hub):
    create(hub, date="2026-12-28", time="21:00", repeat="daily")
    run(hub, NOW, at(28, 22))
    later = at(10, 12, 0, month=1, year=2027)
    items = hub.collect(later)
    assert len(items) == 1
    hub.mark_sent(items[0].id, later)
    hub.cleanup(later)
    assert hub.events(ANNA, later)[0]["date"] == "2027-01-10"
    assert times(run(hub, later, at(11, 22, month=1, year=2027))) == [
        "10 21:00",
        "11 21:00",
    ]


def test_failed_sending_retries_then_stops(hub):
    create(hub, date="2026-12-28", time="15:00")
    now = at(28, 14)
    for _ in range(60):
        (item,) = hub.collect(now)
        hub.mark_failed(item.id)
        now += timedelta(minutes=1)
    assert hub.collect(now) == []


# --- повторы


def test_daily_at_time(hub):
    create(hub, date="2026-12-28", time="21:00", repeat="daily")
    end = at(2, 12, month=1, year=2027)
    assert times(run(hub, NOW, end)) == [f"{d} 21:00" for d in (28, 29, 30, 31)] + [
        "01 21:00"
    ]
    assert hub.events(ANNA, end)[0]["date"] == "2027-01-02"


def test_weekly_laundry(hub):
    create(hub, date="2027-01-02", repeat="weekly")
    end = at(17, 12, month=1, year=2027)
    assert times(run(hub, NOW, end, step=30)) == [
        "01 22:00",
        "02 08:00",
        "08 22:00",
        "09 08:00",
        "15 22:00",
        "16 08:00",
    ]
    assert hub.events(ANNA, end)[0]["date"] == "2027-01-23"


def test_weekly_custom_far_ahead(hub):
    create(
        hub,
        date="2027-01-10",
        repeat="weekly",
        reminders=[{"days_before": 5, "time": "10:00"}],
    )
    end = at(20, 12, month=1, year=2027)
    assert times(run(hub, NOW, end, step=30)) == ["05 10:00", "12 10:00", "19 10:00"]


def test_daily_without_time_keeps_both(hub):
    create(hub, date="2026-12-29", repeat="daily")
    assert times(run(hub, NOW, at(31, 12))) == [
        "28 22:00",
        "29 08:00",
        "29 22:00",
        "30 08:00",
        "30 22:00",
        "31 08:00",
    ]


def test_daily_custom_time_already_passed_today(hub):
    create(
        hub,
        date="2026-12-28",
        repeat="daily",
        reminders=[{"days_before": 0, "time": "09:00"}],
    )
    assert times(run(hub, NOW, at(30, 12))) == ["29 09:00", "30 09:00"]


def test_repeat_until_ends(hub):
    create(
        hub, date="2026-12-28", time="21:00", repeat="daily", repeat_until="2026-12-29"
    )
    assert times(run(hub, NOW, at(31, 12))) == ["28 21:00", "29 21:00"]
    assert hub._rows("SELECT * FROM events") == []


def test_skip_only_next(hub):
    event = create(hub, date="2027-01-02", repeat="weekly")
    event = hub.skip_event(ANNA, event["id"], NOW)
    assert event["date"] == "2027-01-09"
    assert times(run(hub, NOW, at(9, 12, month=1, year=2027), step=30)) == [
        "08 22:00",
        "09 08:00",
    ]


def test_skip_daily_repeatedly(hub):
    event = create(hub, date="2026-12-28", time="21:00", repeat="daily")
    for _ in range(4):
        event = hub.skip_event(ANNA, event["id"], NOW)
    assert event["date"] == "2027-01-01"
    assert times(run(hub, NOW, at(2, 22, month=1, year=2027))) == [
        "01 21:00",
        "02 21:00",
    ]


def test_month_end_keeps_31(hub):
    event = create(hub, date="2026-12-31", repeat="monthly")
    days = hub.event_days(event["id"], date(2027, 5, 31))
    assert days == [
        "2026-12-31",
        "2027-01-31",
        "2027-02-28",
        "2027-03-31",
        "2027-04-30",
        "2027-05-31",
    ]
    later = at(1, 0, 1, month=2, year=2027)
    hub.cleanup(later)
    event = hub.update_event(ANNA, event["id"], {"time": "10:00"}, later)
    assert event["date"] == "2027-02-28"
    assert hub.event_days(event["id"], date(2027, 3, 31))[-1] == "2027-03-31"


def test_repeat_can_start_in_past(hub):
    assert create(hub, date="2026-12-05", repeat="weekly")["date"] == "2027-01-02"


def test_past_is_rejected(hub):
    for data in ({"date": "2026-12-27"}, {"date": "2026-12-28", "time": "11:00"}):
        with pytest.raises(HubError):
            create(hub, **data)


def test_dst_change(hub):
    now = at(27, 12, month=3, year=2027)
    event = create(
        hub,
        now=now,
        date="2027-03-28",
        time="04:00",
        reminders=[{"minutes_before": 180}],
    )
    # Ночью 28.03 часы переводят вперёд: 3 часа до 04:00 это 00:00
    assert event["next_reminders"] == ["2027-03-28 00:00"]


# --- права


def test_private_is_invisible(hub):
    event = create(hub, date="2026-12-31")
    assert hub.events(BORIS, NOW) == []
    for action in (
        lambda: hub.get_event(BORIS, event["id"], NOW),
        lambda: hub.update_event(BORIS, event["id"], {"title": "x"}, NOW),
        lambda: hub.delete_event(BORIS, event["id"]),
    ):
        with pytest.raises(NotFound):
            action()
    # Администратор тоже не видит чужое личное
    other = create(hub, actor=BORIS, date="2026-12-31")
    with pytest.raises(NotFound):
        hub.get_event(ANNA, other["id"], NOW)


def test_shared_edit_yes_delete_no(hub):
    event = create(hub, date="2026-12-31", visibility="all")
    changed = hub.update_event(BORIS, event["id"], {"title": "Новое"}, NOW)
    assert (changed["title"], changed["can_delete"], changed["mine"]) == (
        "Новое",
        False,
        False,
    )
    with pytest.raises(Forbidden):
        hub.delete_event(BORIS, event["id"])
    with pytest.raises(Forbidden):
        hub.update_event(BORIS, event["id"], {"visibility": "private"}, NOW)
    recipe = hub.create_recipe(ANNA, {"title": "Суп"}, NOW)
    assert recipe["visibility"] == "all"
    hub.update_recipe(BORIS, recipe["id"], {"title": "Борщ"}, NOW)
    with pytest.raises(Forbidden):
        hub.delete_recipe(BORIS, recipe["id"])
    with pytest.raises(Forbidden):
        hub.update_recipe(BORIS, recipe["id"], {"visibility": "private"}, NOW)


def test_admin_can_remove_orphan(hub):
    event = create(hub, actor=BORIS, date="2026-12-31", visibility="all")
    with pytest.raises(Forbidden):
        hub.delete_event(ANNA, event["id"])
    hub.users = {"anna": "Анна"}
    hub.delete_event(ANNA, event["id"])


def test_ideas_are_private(hub):
    idea = hub.create_idea(ANNA, {"text": "Идея"}, NOW)
    assert hub.ideas(BORIS) == []
    with pytest.raises(NotFound):
        hub.update_idea(BORIS, idea["id"], {"text": "x"}, NOW)
    with pytest.raises(NotFound):
        hub.delete_idea(BORIS, idea["id"])
    assert hub.update_idea(ANNA, idea["id"], {"text": "Да"}, NOW)["text"] == "Да"


def test_subscriptions_admin_only(hub):
    data = {"name": "Музыка", "amount": "9,99", "next_payment": "2026-12-30"}
    item = hub.create_subscription(ANNA, data, NOW)
    for action in (
        lambda: hub.subscriptions(BORIS, NOW),
        lambda: hub.create_subscription(BORIS, data, NOW),
        lambda: hub.update_subscription(BORIS, item["id"], {"name": "x"}, NOW),
        lambda: hub.delete_subscription(BORIS, item["id"]),
    ):
        with pytest.raises(Forbidden):
            action()


# --- подписки, рецепты


def test_subscription_order_and_totals(hub):
    def add(name, amount, day, period="monthly"):
        return hub.create_subscription(
            ANNA,
            {"name": name, "amount": amount, "next_payment": day, "period": period},
            NOW,
        )

    add("Год", 120, "2027-06-01", "yearly")
    add("Скоро", 9.99, "2026-12-29")
    add("Прошла", 5, "2026-12-27")
    add("Сегодня", 1, "2026-12-28")
    result = hub.subscriptions(ANNA, NOW)
    assert [(i["name"], i["next_payment"]) for i in result["items"]] == [
        ("Сегодня", "2026-12-28"),
        ("Скоро", "2026-12-29"),
        ("Прошла", "2027-01-27"),
        ("Год", "2027-06-01"),
    ]
    assert result["totals"] == [{"currency": "EUR", "month": 25.99, "year": 311.88}]
    tomorrow = hub.subscriptions(ANNA, NOW + timedelta(days=1))["items"]
    assert [i["name"] for i in tomorrow][0] == "Скоро"
    assert tomorrow[-1]["name"] == "Год"


def test_subscription_31st(hub):
    item = hub.create_subscription(
        ANNA, {"name": "А", "amount": 1, "next_payment": "2026-12-31"}, NOW
    )
    february = at(10, month=2, year=2027)
    assert hub.subscriptions(ANNA, february)["items"][0]["next_payment"] == "2027-02-28"
    hub.update_subscription(
        ANNA, item["id"], {"amount": 2, "next_payment": "2027-02-28"}, february
    )
    march = at(10, month=3, year=2027)
    assert hub.subscriptions(ANNA, march)["items"][0]["next_payment"] == "2027-03-31"


@pytest.mark.parametrize("amount", ["abc", None, -1, True, "nan", "1e99"])
def test_bad_amount(amount):
    with pytest.raises(HubError):
        model.cents(amount)


def test_recipe_fields(hub):
    recipe = hub.create_recipe(
        ANNA,
        {
            "title": " Пирог ",
            "category": "dessert",
            "ingredients": [{"name": "Мука", "amount": "200 г"}, "Соль", {"name": ""}],
            "shopping": "Mehl 1 кг\n\nSalz",
            "steps": ["Смешать", "Испечь"],
        },
        NOW,
    )
    assert recipe["title"] == "Пирог"
    assert recipe["ingredients"] == [
        {"name": "Мука", "amount": "200 г"},
        {"name": "Соль", "amount": ""},
    ]
    assert recipe["shopping"] == ["Mehl 1 кг", "Salz"]
    with pytest.raises(HubError):
        hub.create_recipe(ANNA, {"title": "x", "category": "soup"}, NOW)
    with pytest.raises(HubError):
        hub.create_recipe(ANNA, {"title": ""}, NOW)


def test_media_rights_and_files(hub, tmp_path):
    recipe = hub.create_recipe(ANNA, {"title": "x", "visibility": "private"}, NOW)
    source = tmp_path / "a.part"
    source.write_bytes(b"123")
    with pytest.raises(NotFound):
        hub.add_media(BORIS, recipe["id"], "image/png", "png", source, NOW)
    assert list(hub.media_dir.iterdir()) == []
    media = hub.add_media(ANNA, recipe["id"], "image/png", "png", source, NOW)
    path, _ = hub.media_file(ANNA, media)
    assert path.read_bytes() == b"123"
    with pytest.raises(NotFound):
        hub.media_file(BORIS, media)
    hub.delete_recipe(ANNA, recipe["id"])
    assert not path.exists()


def test_reopen_keeps_data(tmp_path):
    first = Hub(tmp_path, tmp_path / "m", "x.db")
    first.create_idea(ANNA, {"text": "Живёт"}, NOW)
    first.close()
    second = Hub(tmp_path, tmp_path / "m", "x.db")
    assert second.ideas(ANNA)[0]["text"] == "Живёт"
    second.close()


def test_failed_change_rolls_back(hub):
    event = create(hub, date="2026-12-31")
    with pytest.raises(HubError):
        hub.update_event(
            ANNA,
            event["id"],
            {"title": "Новое", "reminders": ["2026-12-28 01:00"]},
            NOW,
        )
    assert hub.get_event(ANNA, event["id"], NOW) == event


# --- покупки


def test_purchases_shared_and_private(hub):
    items = hub.create_purchase(ANNA, {"items": ["Молоко", "Хлеб", " молоко "]}, NOW)
    assert [i["title"] for i in items] == ["Молоко", "Хлеб"]
    assert items[0]["list"] == "grocery"
    # Второй человек не создаёт повтор и может отметить и убрать
    again = hub.create_purchase(BORIS, {"items": "МОЛОКО"}, NOW)
    assert again[0]["id"] == items[0]["id"]
    assert hub.update_purchase(BORIS, items[0]["id"], {"done": True}, NOW)["done"]
    assert [i["title"] for i in hub.purchases(ANNA)] == ["Хлеб", "Молоко"]
    # Купленное снова можно добавить
    assert hub.create_purchase(ANNA, {"items": ["Молоко"]}, NOW)[0]["done"] is False
    hub.delete_purchase(BORIS, items[1]["id"])

    gift = hub.create_purchase(
        ANNA, {"items": ["Подарок"], "list": "later", "visibility": "private"}, NOW
    )[0]
    assert "Подарок" not in [i["title"] for i in hub.purchases(BORIS)]
    for action in (
        lambda: hub.update_purchase(BORIS, gift["id"], {"done": True}, NOW),
        lambda: hub.delete_purchase(BORIS, gift["id"]),
    ):
        with pytest.raises(NotFound):
            action()
    # Чужое личное не выдаёт себя через проверку повторов
    other = hub.create_purchase(BORIS, {"items": ["Подарок"], "list": "later"}, NOW)
    assert other[0]["id"] != gift["id"]
    with pytest.raises(Forbidden):
        hub.update_purchase(ANNA, other[0]["id"], {"visibility": "private"}, NOW)


def test_bought_disappears(hub):
    def add(name, where):
        item = hub.create_purchase(ANNA, {"items": [name], "list": where}, NOW)[0]
        hub.update_purchase(ANNA, item["id"], {"done": True}, NOW)

    add("Хлеб", "grocery")
    add("Лампа", "later")
    hub.create_purchase(ANNA, {"items": ["Масло"]}, NOW)

    def left(now):
        hub.cleanup(now)
        return {i["title"] for i in hub.purchases(ANNA)}

    assert left(at(28, 23, 59)) == {"Хлеб", "Лампа", "Масло"}
    assert left(at(29)) == {"Лампа", "Масло"}
    assert left(at(4, 23, 59, month=1, year=2027)) == {"Лампа", "Масло"}
    assert left(at(5, month=1, year=2027)) == {"Масло"}


@pytest.mark.parametrize(
    "bad", [{}, {"items": []}, {"items": ["x"], "list": "car"}, {"items": ["x" * 201]}]
)
def test_bad_purchase(hub, bad):
    with pytest.raises(HubError):
        hub.create_purchase(ANNA, bad, NOW)
    assert hub.purchases(ANNA) == []


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_upgrade_from_old_versions(tmp_path, version):
    """Базы прежних версий получают новые разделы, записи остаются."""
    import sqlite3

    from custom_components.family_hub.hub import MIGRATIONS

    db = sqlite3.connect(tmp_path / "x.db")
    script = "".join(MIGRATIONS[:version])
    db.executescript(f"BEGIN; {script} PRAGMA user_version = {version}; COMMIT;")
    db.execute("INSERT INTO ideas VALUES ('a', 'anna', 'Старая', 1, 1)")
    db.commit()
    db.close()
    for _ in range(2):
        hub = Hub(tmp_path, tmp_path / "m", "x.db")
        assert hub.ideas(ANNA)[0]["text"] == "Старая"
        hub.create_purchase(ANNA, {"items": ["Хлеб"]}, NOW)
        assert len(hub.purchases(ANNA)) == 1
        assert hub.stations(ANNA) == []
        assert hub.films(ANNA) == []
        hub.close()


# --- станции и личные настройки


def test_stations(hub):
    data = {"stop_id": 900100003, "name": "Alex", "products": ["tram", "suburban"]}
    item = hub.create_station(ANNA, data, NOW)
    assert (item["stop_id"], item["products"]) == ("900100003", ["suburban", "tram"])
    assert hub.stations(BORIS)[0]["name"] == "Alex"
    hub.update_station(BORIS, item["id"], {"name": "Центр"}, NOW)
    with pytest.raises(Forbidden):
        hub.delete_station(BORIS, item["id"])
    hub.update_station(ANNA, item["id"], {"visibility": "private"}, NOW)
    assert hub.stations(BORIS) == []
    with pytest.raises(NotFound):
        hub.update_settings(BORIS, {"home_station": item["id"]})
    hub.update_settings(ANNA, {"home_station": item["id"]})
    assert hub.settings(ANNA)["home_station"] == item["id"]
    assert hub.settings(BORIS)["home_station"] is None
    hub.delete_station(ANNA, item["id"])


@pytest.mark.parametrize(
    "bad",
    [
        {"stop_id": "../x", "name": "A"},
        {"stop_id": "٩٠٠١٠٠", "name": "A"},
        {"name": "A"},
        {"stop_id": "900100003"},
        {"stop_id": "900100003", "name": "A", "products": []},
        {"stop_id": "900100003", "name": "A", "products": ["rocket"]},
    ],
)
def test_bad_station(hub, bad):
    with pytest.raises(HubError):
        hub.create_station(ANNA, bad, NOW)


def test_menu_is_personal(hub):
    assert hub.settings(ANNA)["menu"] is None
    mine = {
        "bottom": ["purchases", "today"],
        "more": ["recipes"],
        "hidden": ["transport", "ideas"],
    }
    saved = hub.update_settings(ANNA, {"menu": mine})["menu"]
    assert saved["bottom"] == ["purchases", "today"]
    # Не упомянутые разделы не теряются
    assert saved["more"] == ["recipes", "calendar", "films", "subscriptions"]
    assert saved["hidden"] == ["transport", "ideas"]
    assert hub.settings(BORIS)["menu"] is None
    assert hub.update_settings(ANNA, {"menu": None})["menu"] is None


def test_menu_rules():
    five = list(model.SECTIONS[:5])
    result = model.menu({"bottom": [*five, "today", "unknown"], "hidden": []})
    assert result["bottom"] == five[:4]
    assert result["more"][0] == five[4]
    assert sorted(sum(result.values(), [])) == sorted(model.SECTIONS)
    for bad in (None, {"bottom": []}, {"bottom": "today"}):
        with pytest.raises(HubError):
            model.menu(bad)


# --- кино


def test_films_are_personal(hub):
    data = {"items": ["Первый", "Второй", "ПЕРВЫЙ"], "category": "anime"}
    items = hub.create_film(ANNA, data, NOW)
    assert [i["title"] for i in items] == ["Первый", "Второй"]
    # То же название в другой категории это другая запись
    hub.create_film(ANNA, {"items": "Первый", "category": "movie"}, NOW)
    assert len(hub.films(ANNA)) == 3
    assert hub.films(BORIS) == []
    for action in (
        lambda: hub.update_film(BORIS, items[0]["id"], {"done": True}, NOW),
        lambda: hub.delete_film(BORIS, items[0]["id"]),
    ):
        with pytest.raises(NotFound):
            action()
    assert hub.update_film(ANNA, items[0]["id"], {"done": True}, NOW)["done"]
    assert hub.films(ANNA)[-1]["title"] == "Первый"
    # Просмотренное само не исчезает
    hub.cleanup(at(28, month=12, year=2027))
    assert len(hub.films(ANNA)) == 3
    hub.delete_film(ANNA, items[0]["id"])
    assert len(hub.films(ANNA)) == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"category": "movie"},
        {"items": ["x"]},
        {"items": ["x"], "category": "cartoon"},
    ],
)
def test_bad_film(hub, bad):
    with pytest.raises(HubError):
        hub.create_film(ANNA, bad, NOW)


# --- фото у шагов


def test_media_follows_steps(hub, tmp_path):
    recipe = hub.create_recipe(ANNA, {"title": "x", "steps": list("АБВГ")}, NOW)

    def add(step):
        source = tmp_path / "a.part"
        source.write_bytes(b"1")
        return hub.add_media(ANNA, recipe["id"], "image/png", "png", source, NOW, step)

    ids = {name: add(step) for name, step in (("А", 1), ("В", 3), ("Г", 4))}
    cover = add(None)

    def where():
        found = hub.get_recipe(ANNA, recipe["id"])["media"]
        steps = {item["id"]: item["step"] for item in found}
        assert steps.pop(cover) is None
        return {name: steps[item] for name, item in ids.items()}

    def edit(*steps):
        hub.update_recipe(BORIS, recipe["id"], {"steps": list(steps)}, NOW)
        return where()

    assert where() == {"А": 1, "В": 3, "Г": 4}
    assert edit("А", "новый", "Б", "В", "Г") == {"А": 1, "В": 4, "Г": 5}
    assert edit("А", "Б", "В", "Г") == {"А": 1, "В": 3, "Г": 4}
    assert edit("А", "Б", "В исправлено", "Г") == {"А": 1, "В": 3, "Г": 4}
    assert edit("Г", "А", "Б", "В исправлено") == {"А": 2, "В": 4, "Г": 1}
    assert edit("Г", "Б", "В исправлено") == {"А": None, "В": 3, "Г": 1}
    # Правка названия шаги не трогает
    hub.update_recipe(ANNA, recipe["id"], {"title": "y"}, NOW)
    assert where() == {"А": None, "В": 3, "Г": 1}
    hub.update_media(BORIS, ids["А"], {"step": "2"})
    assert where()["А"] == 2
    for bad in (0, 4, "x", True, -1):
        with pytest.raises(HubError):
            hub.update_media(ANNA, ids["А"], {"step": bad})
    hub.update_media(ANNA, ids["А"], {"step": ""})
    assert where()["А"] is None
