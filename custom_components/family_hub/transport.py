"""Отправления городского транспорта Берлина и Бранденбурга.

Данные берутся из открытых сервисов transport.rest. Запросы идут с сервера:
телефонам не нужен доступ к чужим сайтам, а ответ на полминуты общий для всех.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
from time import monotonic
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .model import PRODUCTS, HubError

_LOGGER = logging.getLogger(__name__)

# Второй сервис отвечает в том же виде и выручает, если первый недоступен
SERVERS = ("https://v6.bvg.transport.rest", "https://v6.vbb.transport.rest")
HEADERS = {
    "User-Agent": "family-hub (github.com/tetsurion/smarthome-family-hub)",
    "Accept": "application/json",
}
TIMEOUT = ClientTimeout(total=8)
CACHE_SECONDS = 30
DEPARTURES = 10


class TransportError(HubError):
    """Сервис расписания не ответил."""

    status = 502


def short_name(name: str) -> str:
    """Убрать «(Berlin)» из названия станции."""
    return name.removesuffix(" (Berlin)").strip()


def _time(value: Any) -> datetime | None:
    try:
        result = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return result if result.tzinfo else None


def parse_departure(raw: Any) -> dict[str, Any] | None:
    """Оставить от записи только нужное. Непонятную запись пропустить."""
    if not isinstance(raw, dict) or not isinstance(line := raw.get("line"), dict):
        return None
    planned = _time(raw.get("plannedWhen"))
    actual = _time(raw.get("when"))
    when = actual or planned
    if when is None:
        return None
    delay = round((actual - planned).total_seconds() / 60) if actual and planned else 0
    return {
        "line": str(line.get("name") or ""),
        "product": str(line.get("product") or ""),
        "direction": short_name(str(raw.get("direction") or "")),
        "when": when.isoformat(),
        "delay": delay,
        "platform": str(raw.get("platform") or ""),
        "cancelled": raw.get("cancelled") is True,
    }


class Transport:
    """Запросы к сервису с общей памятью на полминуты."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Подготовить память ответов."""
        self._hass = hass
        self._cache: dict[tuple[str, ...], tuple[float, list[dict[str, Any]]]] = {}
        self._locks: dict[tuple[str, ...], asyncio.Lock] = {}

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        session: ClientSession = async_get_clientsession(self._hass)
        for server in SERVERS:
            try:
                async with session.get(
                    server + path, params=params, headers=HEADERS, timeout=TIMEOUT
                ) as response:
                    if response.status == 200:
                        return await response.json(content_type=None)
                    _LOGGER.debug("%s ответил %s", server, response.status)
            except (ClientError, TimeoutError, ValueError) as err:
                _LOGGER.debug("%s недоступен: %s", server, err)
        raise TransportError("Сервис расписания сейчас не отвечает")

    async def departures(
        self, stop_id: str, products: list[str]
    ) -> list[dict[str, Any]]:
        """Ближайшие отправления со станции."""
        key = (stop_id, *products)
        async with self._locks.setdefault(key, asyncio.Lock()):
            saved = self._cache.get(key)
            if saved and monotonic() - saved[0] < CACHE_SECONDS:
                return saved[1]
            answer = await self._get(
                f"/stops/{stop_id}/departures",
                {
                    "duration": "90",
                    "results": str(DEPARTURES),
                    "remarks": "false",
                    "language": "de",
                    "pretty": "false",
                    **{name: str(name in products).lower() for name in PRODUCTS},
                },
            )
            items = answer.get("departures") if isinstance(answer, dict) else answer
            if not isinstance(items, list):
                raise TransportError("Сервис расписания прислал непонятный ответ")
            result = [item for raw in items if (item := parse_departure(raw))]
            result.sort(key=lambda item: datetime.fromisoformat(item["when"]))
            self._cache[key] = (monotonic(), result)
            return result

    async def board(self, stations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Отправления по всем станциям сразу. Сбой одной не мешает другим."""

        async def load(station: dict[str, Any]) -> dict[str, Any]:
            try:
                found = await self.departures(station["stop_id"], station["products"])
            except TransportError as err:
                return {"id": station["id"], "error": str(err), "departures": []}
            return {"id": station["id"], "error": None, "departures": found}

        return list(await asyncio.gather(*(load(station) for station in stations)))

    async def search(self, query: str) -> list[dict[str, Any]]:
        """Найти станции по названию."""
        answer = await self._get(
            "/locations",
            {
                "query": query,
                "results": "8",
                "stops": "true",
                "addresses": "false",
                "poi": "false",
                "language": "de",
                "pretty": "false",
            },
        )
        result = []
        for raw in answer if isinstance(answer, list) else []:
            if not isinstance(raw, dict) or not str(raw.get("id") or "").isdigit():
                continue
            offered = raw.get("products")
            offered = offered if isinstance(offered, dict) else {}
            result.append(
                {
                    "stop_id": str(raw["id"]),
                    "name": short_name(str(raw.get("name") or "")),
                    "products": [name for name in PRODUCTS if offered.get(name)]
                    or list(PRODUCTS),
                }
            )
        return result
