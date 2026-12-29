"""Расписание: разбор ответов, запасной сервис, память."""

import pytest

from homeassistant.exceptions import ServiceValidationError

from custom_components.family_hub import transport
from custom_components.family_hub.const import API_URL

from .test_integration import (  # noqa: F401
    call,
    client_for,
    config_dir,
    entry,
    second,
)

FIRST, SPARE = transport.SERVERS
DEPARTURE = {
    "when": "2026-12-29T18:41:00+01:00",
    "plannedWhen": "2026-12-29T18:38:00+01:00",
    "delay": 180,
    "direction": "S Beispiel (Berlin)",
    "platform": None,
    "line": {"name": "27", "product": "tram"},
}
CANCELLED = {
    **DEPARTURE,
    "when": None,
    "plannedWhen": "2026-12-29T18:39:00+01:00",
    "cancelled": True,
}
ANSWER = {"departures": [DEPARTURE, CANCELLED, {"line": None}, "x"]}
PLACES = [
    {
        "type": "stop",
        "id": "900100003",
        "name": "Alexanderplatz (Berlin)",
        "products": {"suburban": True, "tram": True, "bus": False},
    },
    {"type": "location", "id": None, "name": "Адрес"},
]


def url(server, stop="900100003"):
    return f"{server}/stops/{stop}/departures"


def mock(aioclient_mock, address, **kwargs):
    import re

    aioclient_mock.get(re.compile(re.escape(address) + r"(\?.*)?$"), **kwargs)


async def test_parse_and_cache(hass, aioclient_mock):
    mock(aioclient_mock, url(FIRST), json=ANSWER)
    service = transport.Transport(hass)
    found = await service.departures("900100003", ["tram"])
    # Отменённый рейс стоит по расписанию раньше
    assert [(d["cancelled"], d["delay"]) for d in found] == [(True, 0), (False, 3)]
    assert found[1]["direction"] == "S Beispiel"
    query = aioclient_mock.mock_calls[0][1].query
    assert (query["tram"], query["bus"]) == ("true", "false")
    await service.departures("900100003", ["tram"])
    assert aioclient_mock.call_count == 1


async def test_spare_server_and_failure(hass, aioclient_mock):
    mock(aioclient_mock, url(FIRST), status=503)
    mock(aioclient_mock, url(SPARE), json=ANSWER)
    mock(aioclient_mock, url(FIRST, "900200000"), exc=TimeoutError)
    mock(aioclient_mock, url(SPARE, "900200000"), json={"departures": None})
    board = await transport.Transport(hass).board(
        [
            {"id": "a", "stop_id": "900100003", "products": ["tram"]},
            {"id": "b", "stop_id": "900200000", "products": ["tram"]},
        ]
    )
    assert (board[0]["error"], len(board[0]["departures"])) == (None, 2)
    assert "непонятный" in board[1]["error"]


async def test_api_and_services(
    hass,
    entry,  # noqa: F811
    aioclient_mock,
    hass_client,
    hass_admin_user,
    second,  # noqa: F811
):
    mock(aioclient_mock, f"{FIRST}/locations", json=PLACES)
    mock(aioclient_mock, url(FIRST), json=ANSWER)
    created = await call(
        hass, hass_admin_user, "create_station", name="alex", products=["tram"]
    )
    station = created["station"]
    assert (station["name"], station["stop_id"]) == ("Alexanderplatz", "900100003")
    found = await call(hass, second, "find", type="station")
    assert found["items"][0]["departures"][1]["line"] == "27"

    other = await client_for(hass, hass_client, second)
    board = (await (await other.get(f"{API_URL}/transport")).json())["board"]
    assert (board[0]["id"], len(board[0]["departures"])) == (station["id"], 2)
    places = await (await other.get(f"{API_URL}/transport/search?query=alex")).json()
    assert places["stations"][0]["products"] == ["suburban", "tram"]
    assert len(places["stations"]) == 1
    assert (await other.get(f"{API_URL}/transport/search")).status == 400

    body = {"home_station": station["id"], "menu": {"bottom": ["transport"]}}
    assert (await other.patch(f"{API_URL}/settings", json=body)).status == 200
    state = await (await other.get(f"{API_URL}/state")).json()
    assert state["settings"]["menu"]["bottom"] == ["transport"]
    assert state["settings"]["home_station"] == station["id"]
    assert state["stations"][0]["can_delete"] is False


async def test_station_not_found(
    hass,
    entry,  # noqa: F811
    aioclient_mock,
    hass_admin_user,
):
    mock(aioclient_mock, f"{FIRST}/locations", json=[])
    with pytest.raises(ServiceValidationError, match="не нашлась"):
        await call(hass, hass_admin_user, "create_station", name="xyz")
