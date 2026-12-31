"""Проверка внутри Home Assistant: установка, команды, адреса, уведомления."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockUser,
    async_mock_service,
)

from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.family_hub.const import API_URL, DOMAIN

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 5000
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 300_000


@pytest.fixture
def config_dir(hass, tmp_path):
    """Каждому тесту своя папка."""
    hass.config.config_dir = str(tmp_path)
    return tmp_path


@pytest.fixture
async def second(hass):
    """Второй человек без прав администратора."""
    return MockUser(name="Второй", groups=[]).add_to_hass(hass)


@pytest.fixture
async def entry(hass, config_dir, hass_admin_user, second):
    await hass.config.async_set_time_zone("Europe/Berlin")
    assert await async_setup_component(hass, "http", {})
    result = MockConfigEntry(domain=DOMAIN, title="Family Hub")
    result.add_to_hass(hass)
    assert await hass.config_entries.async_setup(result.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


def day(offset):
    return (dt_util.now().date() + timedelta(days=offset)).isoformat()


async def call(hass, user, service, **data):
    return await hass.services.async_call(
        DOMAIN,
        service,
        data,
        blocking=True,
        context=Context(user_id=user.id if user else None),
        return_response=True,
    )


async def client_for(hass, hass_client, user):
    token = await hass.auth.async_create_refresh_token(user, "http://localhost/")
    return await hass_client(hass.auth.async_create_access_token(token))


async def test_config_flow(hass, config_dir):
    await async_setup_component(hass, "http", {})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert (config_dir / "family_hub" / "family_hub.db").exists()
    again = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert again["reason"] == "single_instance_allowed"


async def test_no_entities_and_reload(hass, entry):
    assert not [s for s in hass.states.async_entity_ids() if "family" in s]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError, match="не настроен"):
        await call(hass, None, "find", type="event")


async def test_services_follow_user(hass, entry, hass_admin_user, second):
    created = await call(
        hass, hass_admin_user, "create_event", title="Врач", date=day(3), time="15:00"
    )
    event = created["event"]
    assert event["visibility"] == "private"
    found = await call(hass, hass_admin_user, "find", type="event", search="врач")
    assert found["count"] == 1
    assert (await call(hass, second, "find", type="event"))["count"] == 0
    with pytest.raises(ServiceValidationError, match="не найдена"):
        await call(hass, second, "delete", type="event", id=event["id"])
    changed = await call(
        hass, hass_admin_user, "update_event", id=event["id"], time="16:00"
    )
    assert changed["event"]["time"] == "16:00"
    await call(hass, hass_admin_user, "delete", type="event", id=event["id"])
    assert (await call(hass, hass_admin_user, "find", type="event"))["count"] == 0


async def test_services_need_user(hass, entry):
    with pytest.raises(ServiceValidationError, match="пользователя"):
        await call(hass, None, "create_idea", text="x")


async def test_subscriptions_admin_only(hass, entry, hass_admin_user, second):
    data = {"name": "Музыка", "amount": 9.99, "next_payment": day(5)}
    await call(hass, hass_admin_user, "create_subscription", **data)
    found = await call(hass, hass_admin_user, "find", type="subscription")
    assert found["totals"][0]["month"] == 9.99
    for service, values in (
        ("create_subscription", data),
        ("find", {"type": "subscription"}),
    ):
        with pytest.raises(ServiceValidationError, match="администратору"):
            await call(hass, second, service, **values)


async def test_purchases(hass, entry, hass_client, hass_admin_user, second):
    created = await call(
        hass, hass_admin_user, "create_purchase", items=["Молоко", "Хлеб"]
    )
    item = created["purchase"][0]
    await call(hass, second, "update_purchase", id=item["id"], done=True)
    found = await call(hass, second, "find", type="purchase", list="grocery")
    assert [(i["title"], i["done"]) for i in found["items"]] == [
        ("Хлеб", False),
        ("Молоко", True),
    ]
    assert (await call(hass, second, "find", type="purchase", list="later"))[
        "count"
    ] == 0
    other = await client_for(hass, hass_client, second)
    body = {"items": ["Лампа"], "list": "later"}
    assert (await other.post(f"{API_URL}/purchases", json=body)).status == 200
    state = await (await other.get(f"{API_URL}/state")).json()
    assert len(state["purchases"]) == 3
    assert (await other.delete(f"{API_URL}/purchases/{item['id']}")).status == 200


async def test_films(hass, entry, hass_client, hass_admin_user, second):
    created = await call(
        hass, hass_admin_user, "create_film", items=["А", "Б"], category="series"
    )
    item = created["film"][0]
    await call(hass, hass_admin_user, "update_film", id=item["id"], done=True)
    found = await call(hass, hass_admin_user, "find", type="film", category="series")
    assert [(i["title"], i["done"]) for i in found["items"]] == [
        ("Б", False),
        ("А", True),
    ]
    assert (await call(hass, second, "find", type="film"))["count"] == 0
    other = await client_for(hass, hass_client, second)
    body = {"items": ["В"], "category": "movie"}
    assert (await other.post(f"{API_URL}/films", json=body)).status == 200
    state = await (await other.get(f"{API_URL}/state")).json()
    assert [i["title"] for i in state["films"]] == ["В"]
    assert (await other.delete(f"{API_URL}/films/{item['id']}")).status == 404


async def test_find_range_and_skip(hass, entry, hass_admin_user):
    event = (
        await call(
            hass,
            hass_admin_user,
            "create_event",
            title="Стирка",
            date=day(2),
            repeat="weekly",
        )
    )["event"]
    found = await call(
        hass, hass_admin_user, "find", type="event", **{"from": day(8), "to": day(20)}
    )
    assert found["items"][0]["days"] == [day(9), day(16)]
    found = await call(hass, hass_admin_user, "find", type="event", to=day(1))
    assert found["count"] == 0
    result = await call(
        hass, hass_admin_user, "delete", type="event", id=event["id"], only_next=True
    )
    assert result["event"]["date"] == day(9)


async def test_recipes_list_is_short(hass, entry, hass_admin_user, second):
    for number in range(7):
        recipe = await call(
            hass,
            hass_admin_user,
            "create_recipe",
            title=f"Суп {number}",
            steps=["Варить"],
            ingredients=[{"name": "Свёкла", "amount": "300 г"}],
        )
    found = await call(hass, second, "find", type="recipe", search="свекла")
    assert found["count"] == 7
    assert "steps" not in found["items"][0]
    one = await call(hass, second, "find", type="recipe", id=recipe["recipe"]["id"])
    assert one["items"][0]["steps"] == ["Варить"]


async def test_service_descriptions(hass, entry):
    from homeassistant.helpers.service import async_get_all_descriptions

    described = (await async_get_all_descriptions(hass))[DOMAIN]
    registered = hass.services.async_services_for_domain(DOMAIN)
    assert set(described) == set(registered)
    for name, item in described.items():
        known = {str(key) for key in registered[name].schema.schema}
        assert set(item["fields"]) == known, name
        assert item["description"]


async def test_app_is_public_but_data_is_not(hass, entry, hass_client_no_auth):
    client = await hass_client_no_auth()
    page = await client.get("/family", allow_redirects=False)
    assert page.headers["Location"] == "/family/"
    page = await client.get("/family/")
    assert page.status == 200
    assert "script-src 'self'" in page.headers["Content-Security-Policy"]
    for path in ("/family/../http.py", "/family/%2e%2e/hub.py", "/family/hub.py"):
        assert (await client.get(path)).status == 404
    assert (await client.get(f"{API_URL}/state")).status == 401
    assert (await client.post(f"{API_URL}/ideas", json={"text": "x"})).status == 401


async def test_state_and_rights(hass, entry, hass_client, hass_admin_user, second):
    admin = await client_for(hass, hass_client, hass_admin_user)
    other = await client_for(hass, hass_client, second)
    for data in (
        {"title": "Личное", "date": day(1)},
        {"title": "Общее", "date": day(1), "visibility": "all"},
    ):
        assert (await admin.post(f"{API_URL}/events", json=data)).status == 200
    mine = await (await admin.get(f"{API_URL}/state")).json()
    theirs = await (await other.get(f"{API_URL}/state")).json()
    assert len(mine["events"]) == 2
    assert [e["title"] for e in theirs["events"]] == ["Общее"]
    assert "subscriptions" in mine and "subscriptions" not in theirs
    assert theirs["me"] == {"name": "Второй", "admin": False, "phone": False}
    event = theirs["events"][0]
    url = f"{API_URL}/events/{event['id']}"
    assert (await other.patch(url, json={"title": "Новое"})).status == 200
    response = await other.delete(url)
    assert response.status == 403
    assert "автор" in (await response.json())["message"]
    assert (await other.post(f"{API_URL}/subscriptions", json={})).status == 403
    assert (await admin.post(f"{API_URL}/events", data=b"{")).status == 400
    assert (await admin.delete(url)).status == 200


async def test_media(
    hass, entry, hass_client, hass_client_no_auth, hass_admin_user, second, config_dir
):
    admin = await client_for(hass, hass_client, hass_admin_user)
    other = await client_for(hass, hass_client, second)
    recipe = await (
        await admin.post(
            f"{API_URL}/recipes", json={"title": "x", "visibility": "private"}
        )
    ).json()
    upload = f"{API_URL}/recipes/{recipe['id']}/media"
    folder = config_dir / "family_hub" / "media"

    assert (await other.post(upload, data=JPEG)).status == 404
    assert (await admin.post(upload, data=b"<svg onload=alert(1)>....")).status == 400
    assert (await admin.post(upload, data=b"")).status == 400
    with patch("custom_components.family_hub.http.MAX_IMAGE_BYTES", 1000):
        assert (await admin.post(upload, data=JPEG)).status == 400
    assert list(folder.iterdir()) == []

    photo = (await (await admin.post(upload, data=JPEG)).json())["id"]
    video = (await (await admin.post(upload, data=MP4)).json())["id"]
    state = await (await admin.get(f"{API_URL}/state")).json()
    media = state["recipes"][0]["media"]
    assert [m["kind"] for m in media] == ["image", "video"]

    # Подписанная ссылка работает в <img> без заголовков
    anonymous = await hass_client_no_auth()
    response = await anonymous.get(media[0]["url"])
    assert (response.status, await response.read()) == (200, JPEG)
    part = await anonymous.get(media[1]["url"], headers={"Range": "bytes=0-9"})
    assert (part.status, await part.read()) == (206, MP4[:10])
    assert (await anonymous.get(f"{API_URL}/media/{photo}")).status == 401
    assert (await other.get(f"{API_URL}/media/{photo}")).status == 404

    assert (await admin.delete(f"{API_URL}/media/{photo}")).status == 200
    assert len(list(folder.iterdir())) == 1
    assert (await admin.delete(f"{API_URL}/recipes/{recipe['id']}")).status == 200
    assert list(folder.iterdir()) == []
    assert video


async def tick(hass, entry, now):
    with patch(
        "custom_components.family_hub.coordinator.dt_util.now", return_value=now
    ):
        await entry.runtime_data.async_tick()
        await hass.async_block_till_done()


async def test_push_and_buttons(hass, entry, hass_admin_user, second):
    first = async_mock_service(hass, "notify", "mobile_app_one")
    other = async_mock_service(hass, "notify", "mobile_app_two")
    hass.config_entries.async_update_entry(
        entry,
        options={
            "phones": {
                hass_admin_user.id: ["mobile_app_one"],
                second.id: ["mobile_app_two"],
            }
        },
    )
    when = datetime.combine(
        dt_util.now().date() + timedelta(days=3),
        datetime.min.time(),
        dt_util.get_default_time_zone(),
    )
    await call(
        hass,
        hass_admin_user,
        "create_event",
        title="Врач",
        date=day(3),
        time="15:00",
        visibility="all",
        reminders=[{"minutes_before": 60}],
    )
    await tick(hass, entry, when.replace(hour=13, minute=59))
    assert (len(first), len(other)) == (0, 0)
    due = when.replace(hour=14)
    await tick(hass, entry, due)
    await tick(hass, entry, due + timedelta(minutes=1))
    assert (len(first), len(other)) == (1, 1)
    data = first[0].data
    assert data["title"] == "Врач"
    assert data["message"].startswith("Сегодня,")
    assert data["message"].endswith("в 15:00")
    done, snooze = data["data"]["actions"]

    with patch(
        "custom_components.family_hub.coordinator.dt_util.now",
        return_value=due + timedelta(minutes=2),
    ):
        hass.bus.async_fire(
            "mobile_app_notification_action", {"action": snooze["action"]}
        )
        hass.bus.async_fire(
            "mobile_app_notification_action",
            {"action": other[0].data["data"]["actions"][0]["action"]},
        )
        await hass.async_block_till_done()
    await tick(hass, entry, due + timedelta(minutes=61))
    assert len(first) == 1
    await tick(hass, entry, due + timedelta(minutes=62))
    assert (len(first), len(other)) == (2, 1)
    assert "Пропущено" not in first[1].data["message"]
    assert done["title"] == "Готово"


async def test_missed_note_and_retry(hass, entry, hass_admin_user):
    hass.config_entries.async_update_entry(
        entry, options={"phones": {hass_admin_user.id: ["mobile_app_one"]}}
    )
    await call(hass, hass_admin_user, "create_event", title="Стирка", date=day(2))
    morning = datetime.combine(
        dt_util.now().date() + timedelta(days=2),
        datetime.min.time(),
        dt_util.get_default_time_zone(),
    ).replace(hour=10)
    # Телефон ещё не подключился: напоминание ждёт
    await tick(hass, entry, morning)
    calls = async_mock_service(hass, "notify", "mobile_app_one")
    await tick(hass, entry, morning + timedelta(minutes=1))
    await tick(hass, entry, morning + timedelta(minutes=2))
    assert len(calls) == 1
    assert "Пропущено в 08:00" in calls[0].data["message"]


async def test_failed_push_is_retried(hass, entry, hass_admin_user):
    hass.config_entries.async_update_entry(
        entry, options={"phones": {hass_admin_user.id: ["mobile_app_one"]}}
    )
    attempts = []

    async def flaky(call_):
        attempts.append(call_)
        if len(attempts) == 1:
            raise HomeAssistantError("нет связи")

    hass.services.async_register("notify", "mobile_app_one", flaky)
    await call(hass, hass_admin_user, "create_event", title="А", date=day(2))
    evening = datetime.combine(
        dt_util.now().date() + timedelta(days=1),
        datetime.min.time(),
        dt_util.get_default_time_zone(),
    ).replace(hour=22)
    for minute in range(3):
        await tick(hass, entry, evening + timedelta(minutes=minute))
    assert len(attempts) == 2


async def test_no_internet_waits(hass, entry, hass_admin_user):
    MockConfigEntry(
        domain="mobile_app",
        data={
            "device_name": "One",
            "user_id": hass_admin_user.id,
            "app_data": {"push_url": "https://push.invalid/send"},
        },
    ).add_to_hass(hass)
    calls = async_mock_service(hass, "notify", "mobile_app_one")
    # Телефон найден сам: настройки пустые
    assert entry.runtime_data.user_phones(hass_admin_user.id) == ["mobile_app_one"]
    await call(hass, hass_admin_user, "create_event", title="А", date=day(2))
    evening = datetime.combine(
        dt_util.now().date() + timedelta(days=1),
        datetime.min.time(),
        dt_util.get_default_time_zone(),
    ).replace(hour=22)
    target = "custom_components.family_hub.coordinator.asyncio.open_connection"
    with patch(target, side_effect=OSError):
        await tick(hass, entry, evening)
    assert calls == []
    from unittest.mock import AsyncMock, Mock

    with patch(target, AsyncMock(return_value=(Mock(), Mock()))):
        await tick(hass, entry, evening + timedelta(minutes=1))
    assert len(calls) == 1


async def test_options(hass, entry, hass_admin_user, second):
    async_mock_service(hass, "notify", "mobile_app_one")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    labels = [str(key) for key in result["data_schema"].schema]
    assert "Второй" in labels
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"Второй": ["mobile_app_one"]}
    )
    assert result["type"] == "create_entry"
    assert entry.runtime_data.user_phones(second.id) == ["mobile_app_one"]


async def test_upload_link(hass, entry, hass_client_no_auth, hass_admin_user, second):
    await hass.config.async_update(external_url="https://example.com")
    recipe = (
        await call(
            hass,
            hass_admin_user,
            "create_recipe",
            title="x",
            steps=["А", "Б"],
            visibility="private",
        )
    )["recipe"]
    with pytest.raises(ServiceValidationError, match="не найдена"):
        await call(hass, second, "create_upload_link", id=recipe["id"])
    link = await call(hass, hass_admin_user, "create_upload_link", id=recipe["id"])
    assert link["url"].startswith("https://example.com/api/family_hub/upload/")
    path = link["url"].removeprefix("https://example.com")
    client = await hass_client_no_auth()
    assert (await client.post(path, data=JPEG)).status == 200
    second_step = await client.post(f"{path}?step=2", data=JPEG)
    assert (await second_step.json())["step"] == 2
    assert (await client.post(f"{path}?step=3", data=JPEG)).status == 400
    assert (await client.post(path, data=b"<svg>" * 9)).status == 400
    # Ссылка ничего не показывает, а чужая не подходит
    assert (await client.get(path)).status == 405
    assert (await client.post(path[:-1] + "!", data=JPEG)).status == 404
    assert (await client.post(f"{path[:-43]}{'a' * 43}", data=JPEG)).status == 404
    found = await call(hass, hass_admin_user, "find", type="recipe", id=recipe["id"])
    media = found["items"][0]["media"]
    assert [item["step"] for item in media] == [None, 2]
    await call(hass, hass_admin_user, "update_media", id=media[0]["id"], step=1)
    await call(hass, hass_admin_user, "delete", type="media", id=media[1]["id"])
    found = await call(hass, hass_admin_user, "find", type="recipe", id=recipe["id"])
    assert [item["step"] for item in found["items"][0]["media"]] == [1]

    for change in ({"expires": 0}, {"left": 0}):
        link = await call(hass, hass_admin_user, "create_upload_link", id=recipe["id"])
        path = link["url"].removeprefix("https://example.com")
        saved = entry.runtime_data._links[path.rsplit("/", 1)[1]]
        for name, value in change.items():
            setattr(saved, name, value)
        assert (await client.post(path, data=JPEG)).status == 404
    # Рецепт удалили, пока ссылка действовала
    link = await call(hass, hass_admin_user, "create_upload_link", id=recipe["id"])
    await call(hass, hass_admin_user, "delete", type="recipe", id=recipe["id"])
    path = link["url"].removeprefix("https://example.com")
    assert (await client.post(path, data=JPEG)).status == 404
