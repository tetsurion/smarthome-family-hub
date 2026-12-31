"""Команды Home Assistant, через которые записями управляет Claude."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import voluptuous as vol

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.util import dt as dt_util

from .access import get_coordinator
from .const import API_URL, DOMAIN, LINK_FILES, LINK_SECONDS
from .coordinator import Coordinator
from .hub import Actor
from .model import HubError, parse_date, text

EVENT_FIELDS = (
    "title",
    "date",
    "time",
    "notes",
    "visibility",
    "notify",
    "reminders",
    "repeat",
    "repeat_interval",
    "repeat_until",
)
RECIPE_FIELDS = (
    "title",
    "category",
    "ingredients",
    "shopping",
    "steps",
    "notes",
    "visibility",
)
IDEA_FIELDS = ("text",)
FILM_FIELDS = ("title", "category", "notes", "done")
PURCHASE_FIELDS = ("title", "list", "notes", "visibility", "done")
PURCHASE_CREATE_FIELDS = ("items", "list", "notes", "visibility")
STATION_FIELDS = ("name", "products", "visibility")
SUBSCRIPTION_FIELDS = (
    "name",
    "amount",
    "currency",
    "period",
    "next_payment",
    "notes",
)
KINDS = {
    "event": EVENT_FIELDS,
    "recipe": RECIPE_FIELDS,
    "idea": IDEA_FIELDS,
    "film": FILM_FIELDS,
    "purchase": PURCHASE_FIELDS,
    "station": STATION_FIELDS,
    "subscription": SUBSCRIPTION_FIELDS,
}


CREATE_FIELDS = {
    "film": ("items", "category", "notes"),
    "purchase": PURCHASE_CREATE_FIELDS,
    "station": ("name", "stop_id", "products", "visibility"),
}


def _schema(fields: tuple[str, ...], *required: str) -> vol.Schema:
    return vol.Schema(
        {
            (vol.Required if name in required else vol.Optional)(name): object
            for name in (*required, *(f for f in fields if f not in required))
        }
    )


type Work = Callable[[Coordinator, Actor, dict[str, Any]], Awaitable[dict[str, Any]]]


async def _create(
    kind: str, coordinator: Coordinator, actor: Actor, data: dict[str, Any]
) -> dict[str, Any]:
    if kind == "station" and not data.get("stop_id"):
        # Номер станции никто не помнит: ищем по названию
        found = await coordinator.transport.search(
            text(data.get("name"), "Название", 100, required=True)
        )
        if not found:
            raise HubError("Станция с таким названием не нашлась")
        data = {**found[0], **{k: v for k, v in data.items() if k != "name"}}
    method = getattr(coordinator.hub, f"create_{kind}")
    return {kind: await coordinator.async_call(method, actor, data, dt_util.now())}


async def _update(
    kind: str, coordinator: Coordinator, actor: Actor, data: dict[str, Any]
) -> dict[str, Any]:
    record_id = data.pop("id")
    if not data:
        raise HubError("Не указано, что изменить")
    method = getattr(coordinator.hub, f"update_{kind}")
    return {
        kind: await coordinator.async_call(
            method, actor, record_id, data, dt_util.now()
        )
    }


async def _delete(
    coordinator: Coordinator, actor: Actor, data: dict[str, Any]
) -> dict[str, Any]:
    hub, kind = coordinator.hub, data["type"]
    if data.get("only_next"):
        if kind != "event":
            raise HubError("only_next работает только для событий")
        event = await coordinator.async_call(
            hub.skip_event, actor, data["id"], dt_util.now()
        )
        return {"skipped": True, "event": event}
    await coordinator.async_call(getattr(hub, f"delete_{kind}"), actor, data["id"])
    return {"deleted": True}


async def _update_media(
    coordinator: Coordinator, actor: Actor, data: dict[str, Any]
) -> dict[str, Any]:
    media_id = data.pop("id")
    return {
        "recipe": await coordinator.async_call(
            coordinator.hub.update_media, actor, media_id, data
        )
    }


async def _upload_link(
    coordinator: Coordinator, actor: Actor, data: dict[str, Any]
) -> dict[str, Any]:
    recipe = await coordinator.async_call(coordinator.hub.get_recipe, actor, data["id"])
    try:
        base = get_url(
            coordinator.hass,
            allow_internal=False,
            prefer_external=True,
            prefer_cloud=True,
        )
    except NoURLAvailableError as err:
        raise HubError("У Home Assistant нет адреса для доступа снаружи") from err
    token = coordinator.create_link(actor, recipe["id"])
    return {
        "url": f"{base}{API_URL}/upload/{token}",
        "expires_in_seconds": LINK_SECONDS,
        "max_files": LINK_FILES,
        "steps": len(recipe["steps"]),
        "how": (
            "Отправить каждый файл отдельным запросом POST, в теле только сам файл. "
            "К шагу: добавить ?step=номер, счёт с 1. Без step файл относится ко всему "
            "рецепту, первое такое фото служит обложкой. Порядок как при загрузке."
        ),
    }


def _matches(item: dict[str, Any], words: list[str]) -> bool:
    parts: list[str] = [
        str(item.get(key) or "") for key in ("title", "name", "text", "notes")
    ]
    parts += [entry["name"] for entry in item.get("ingredients", ())]
    haystack = " ".join(parts).casefold().replace("ё", "е")
    return all(word in haystack for word in words)


async def _find(
    coordinator: Coordinator, actor: Actor, data: dict[str, Any]
) -> dict[str, Any]:
    hub, kind = coordinator.hub, data["type"]
    now = dt_util.now()
    start = parse_date(data["from"], "from") if data.get("from") else now.date()
    end = parse_date(data["to"], "to") if data.get("to") else None

    def load() -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if kind == "event":
            items = hub.events(actor, now)
            if end or data.get("from"):
                last = end or start.replace(year=start.year + 1, day=1)
                chosen = []
                for item in items:
                    days = [
                        day
                        for day in hub.event_days(item["id"], last)
                        if day >= start.isoformat()
                    ]
                    if days:
                        chosen.append({**item, "days": days[:60]})
                items = sorted(
                    chosen, key=lambda item: (item["days"][0], item["time"] or "")
                )
        elif kind == "recipe":
            items = hub.recipes(actor)
            if data.get("category"):
                items = [i for i in items if i["category"] == data["category"]]
        elif kind == "idea":
            items = hub.ideas(actor)
        elif kind == "film":
            items = hub.films(actor)
            if data.get("category"):
                items = [i for i in items if i["category"] == data["category"]]
        elif kind == "purchase":
            items = hub.purchases(actor)
            if data.get("list"):
                items = [i for i in items if i["list"] == data["list"]]
        elif kind == "station":
            items = hub.stations(actor)
        else:
            found = hub.subscriptions(actor, now)
            items = found["items"]
            extra["totals"] = found["totals"]
        if data.get("id"):
            items = [item for item in items if item["id"] == data["id"]]
        words = str(data.get("search") or "").casefold().replace("ё", "е").split()
        if words:
            items = [item for item in items if _matches(item, words)]
        short = kind == "recipe" and len(items) > 5
        if short:
            # Много рецептов: только список, полный текст по id
            items = [
                {key: item[key] for key in ("id", "title", "category")}
                for item in items
            ]
            extra["hint"] = "Полный рецепт: вызови find с его id"
        return {"count": len(items), "items": items[:200], **extra}

    result = await coordinator.async_call(load)
    if kind == "station":
        board = await coordinator.transport.board(result["items"])
        for item, live in zip(result["items"], board, strict=True):
            item["departures"] = live["departures"]
            item["error"] = live["error"]
    return result


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Зарегистрировать команды."""

    def register(name: str, work: Work, schema: vol.Schema, *, reads: bool) -> None:
        async def handler(call: ServiceCall) -> ServiceResponse:
            try:
                coordinator = get_coordinator(hass)
                actor = await coordinator.async_actor(call.context.user_id)
                return await work(coordinator, actor, dict(call.data))
            except HubError as err:
                raise ServiceValidationError(str(err)) from err

        hass.services.async_register(
            DOMAIN,
            name,
            handler,
            schema=schema,
            supports_response=(
                SupportsResponse.ONLY if reads else SupportsResponse.OPTIONAL
            ),
        )

    def bind(action: Callable[..., Any], kind: str) -> Work:
        async def work(
            coordinator: Coordinator, actor: Actor, data: dict[str, Any]
        ) -> dict[str, Any]:
            return await action(kind, coordinator, actor, data)

        return work

    needed = {
        "event": ("title", "date"),
        "recipe": ("title",),
        "idea": ("text",),
        "film": ("items", "category"),
        "purchase": ("items",),
        "station": ("name",),
        "subscription": ("name", "amount", "next_payment"),
    }
    for kind, fields in KINDS.items():
        register(
            f"create_{kind}",
            bind(_create, kind),
            _schema(
                CREATE_FIELDS.get(kind, fields),
                *needed[kind],
            ),
            reads=False,
        )
        register(
            f"update_{kind}", bind(_update, kind), _schema(fields, "id"), reads=False
        )
    kinds = vol.In(list(KINDS))
    register(
        "find",
        _find,
        vol.Schema(
            {
                vol.Required("type"): kinds,
                **{
                    vol.Optional(name): object
                    for name in ("search", "from", "to", "category", "list", "id")
                },
            }
        ),
        reads=True,
    )
    register(
        "update_media",
        _update_media,
        vol.Schema({vol.Required("id"): object, vol.Required("step"): object}),
        reads=False,
    )
    register(
        "create_upload_link",
        _upload_link,
        vol.Schema({vol.Required("id"): object}),
        reads=True,
    )
    register(
        "delete",
        _delete,
        vol.Schema(
            {
                vol.Required("type"): vol.In([*KINDS, "media"]),
                vol.Required("id"): object,
                vol.Optional("only_next", default=False): bool,
            }
        ),
        reads=False,
    )
