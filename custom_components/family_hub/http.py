"""Адреса приложения: сами файлы приложения и данные."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import wraps
import json
import logging
from pathlib import Path
from typing import Any
import uuid

from aiohttp import web

from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .access import get_coordinator
from .const import API_URL, APP_URL, MAX_IMAGE_BYTES, MAX_VIDEO_BYTES, VERSION
from .coordinator import Coordinator
from .hub import Actor
from .model import HubError, NotFound, text

_LOGGER = logging.getLogger(__name__)

APP_DIR = Path(__file__).parent / "app"
APP_FILES = {
    "index.html": "text/html",
    "app.js": "text/javascript",
    "api.js": "text/javascript",
    "ui.js": "text/javascript",
    "style.css": "text/css",
    "sw.js": "text/javascript",
    "manifest.webmanifest": "application/manifest+json",
    "icon.svg": "image/svg+xml",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "icon-maskable-512.png": "image/png",
}
APP_HEADERS = {
    "Cache-Control": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; "
        "manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
CALENDAR_DAYS = 400


@callback
def async_register_views(hass: HomeAssistant) -> None:
    """Подключить все адреса."""
    for view in (
        AppRootView,
        AppView,
        StateView,
        CollectionView,
        ItemView,
        SkipView,
        UploadView,
        LinkUploadView,
        MediaView,
        SettingsView,
        BoardView,
        StationSearchView,
    ):
        hass.http.register_view(view())


class AppRootView(HomeAssistantView):
    """/family ведёт на /family/."""

    url = APP_URL.rstrip("/")
    name = "family_hub:root"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Перенаправить."""
        raise web.HTTPFound(APP_URL)


class AppView(HomeAssistantView):
    """Файлы приложения. В них нет данных, поэтому вход не нужен."""

    url = APP_URL + "{filename:.*}"
    name = "family_hub:app"
    requires_auth = False

    async def get(self, request: web.Request, filename: str) -> web.StreamResponse:
        """Отдать файл из разрешённого списка."""
        filename = filename or "index.html"
        if filename not in APP_FILES:
            raise web.HTTPNotFound
        response = web.FileResponse(APP_DIR / filename, headers=APP_HEADERS)
        response.content_type = APP_FILES[filename]
        if APP_FILES[filename].startswith("text/"):
            response.charset = "utf-8"
        return response


type Handler = Callable[..., Awaitable[web.StreamResponse]]


def hub_view(method: Handler) -> Handler:
    """Определить пользователя и превратить ошибки в понятный ответ."""

    @wraps(method)
    async def wrapper(
        self: HomeAssistantView, request: web.Request, **kwargs: Any
    ) -> web.StreamResponse:
        try:
            coordinator = get_coordinator(request.app["hass"])
            actor = await coordinator.async_actor(request[KEY_HASS_USER].id)
            return await method(self, request, coordinator, actor, **kwargs)
        except HubError as err:
            return self.json_message(str(err), err.status)

    return wrapper


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as err:
        raise HubError("Неверный формат запроса") from err
    if not isinstance(data, dict):
        raise HubError("Неверный формат запроса")
    return data


class StateView(HomeAssistantView):
    """Все данные, доступные пользователю, одним ответом."""

    url = f"{API_URL}/state"
    name = "api:family_hub:state"

    @hub_view
    async def get(
        self, request: web.Request, coordinator: Coordinator, actor: Actor
    ) -> web.Response:
        """Собрать данные для всех экранов."""
        now = dt_util.now()

        def load() -> dict[str, Any]:
            hub = coordinator.hub
            end = now.date() + timedelta(days=CALENDAR_DAYS)
            events = hub.events(actor, now)
            for event in events:
                event["days"] = hub.event_days(event["id"], end)
            result = {
                "events": events,
                "recipes": hub.recipes(actor),
                "ideas": hub.ideas(actor),
                "films": hub.films(actor),
                "purchases": hub.purchases(actor),
                "stations": hub.stations(actor),
                "settings": hub.settings(actor),
            }
            if actor.is_admin:
                result["subscriptions"] = hub.subscriptions(actor, now)
            return result

        data = await coordinator.async_call(load)
        for recipe in data["recipes"]:
            for item in recipe["media"]:
                item["url"] = async_sign_path(
                    coordinator.hass,
                    f"{API_URL}/media/{item['id']}",
                    timedelta(hours=24),
                )
        return self.json(
            {
                **data,
                "me": {
                    "name": coordinator.hub.users.get(actor.user_id, ""),
                    "admin": actor.is_admin,
                    "phone": bool(coordinator.user_phones(actor.user_id)),
                },
                "currency": coordinator.hub.currency,
                "now": now.isoformat(),
                "version": VERSION,
            },
            headers={"Cache-Control": "no-store"},
        )


KINDS = "{kind:events|recipes|ideas|films|purchases|stations|subscriptions}"
SINGULAR = {
    "events": "event",
    "recipes": "recipe",
    "ideas": "idea",
    "films": "film",
    "purchases": "purchase",
    "stations": "station",
    "subscriptions": "subscription",
}


class CollectionView(HomeAssistantView):
    """Создание записей."""

    url = f"{API_URL}/{KINDS}"
    name = "api:family_hub:collection"

    @hub_view
    async def post(
        self, request: web.Request, coordinator: Coordinator, actor: Actor, kind: str
    ) -> web.Response:
        """Создать запись."""
        create = getattr(coordinator.hub, f"create_{SINGULAR[kind]}")
        return self.json(
            await coordinator.async_call(
                create, actor, await _body(request), dt_util.now()
            )
        )


class ItemView(HomeAssistantView):
    """Изменение и удаление записей."""

    url = f"{API_URL}/{KINDS}/{{record_id:[0-9a-f]{{32}}}}"
    name = "api:family_hub:item"

    @hub_view
    async def patch(
        self,
        request: web.Request,
        coordinator: Coordinator,
        actor: Actor,
        kind: str,
        record_id: str,
    ) -> web.Response:
        """Изменить указанные поля."""
        update = getattr(coordinator.hub, f"update_{SINGULAR[kind]}")
        return self.json(
            await coordinator.async_call(
                update, actor, record_id, await _body(request), dt_util.now()
            )
        )

    @hub_view
    async def delete(
        self,
        request: web.Request,
        coordinator: Coordinator,
        actor: Actor,
        kind: str,
        record_id: str,
    ) -> web.Response:
        """Удалить запись."""
        delete = getattr(coordinator.hub, f"delete_{SINGULAR[kind]}")
        await coordinator.async_call(delete, actor, record_id)
        return self.json({"deleted": True})


class SkipView(HomeAssistantView):
    """Пропуск ближайшего повторения."""

    url = f"{API_URL}/events/{{record_id:[0-9a-f]{{32}}}}/skip"
    name = "api:family_hub:skip"

    @hub_view
    async def post(
        self,
        request: web.Request,
        coordinator: Coordinator,
        actor: Actor,
        record_id: str,
    ) -> web.Response:
        """Удалить только ближайший день."""
        event = await coordinator.async_call(
            coordinator.hub.skip_event, actor, record_id, dt_util.now()
        )
        return self.json({"event": event})


def sniff(head: bytes) -> tuple[str, str] | None:
    """Определить тип по содержимому, а не по имени файла."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "webp"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm", "webm"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand[:3] in (b"hei", b"hev", b"mif", b"msf", b"avi"):
            return None
        if brand == b"qt  ":
            return "video/quicktime", "mov"
        if brand[:3] == b"3gp":
            return "video/3gpp", "3gp"
        return "video/mp4", "mp4"
    return None


class UploadView(HomeAssistantView):
    """Загрузка фото и видео к рецепту."""

    url = f"{API_URL}/recipes/{{record_id:[0-9a-f]{{32}}}}/media"
    name = "api:family_hub:upload"
    max_body_size = MAX_VIDEO_BYTES + 1024

    @hub_view
    async def post(
        self,
        request: web.Request,
        coordinator: Coordinator,
        actor: Actor,
        record_id: str,
    ) -> web.Response:
        """Принять файл из приложения."""
        return self.json(await _receive(request, coordinator, actor, record_id))


class LinkUploadView(HomeAssistantView):
    """Загрузка по временной ссылке, которую выдаёт команда для Claude.

    Ссылка позволяет только добавлять файлы в один рецепт и ничего не читает.
    """

    url = f"{API_URL}/upload/{{token:[0-9A-Za-z_-]{{43}}}}"
    name = "api:family_hub:link_upload"
    requires_auth = False
    max_body_size = MAX_VIDEO_BYTES + 1024

    async def post(self, request: web.Request, token: str) -> web.Response:
        """Принять файл."""
        try:
            coordinator = get_coordinator(request.app["hass"])
            link = coordinator.use_link(token)
            actor = await coordinator.async_actor(link.user_id)
            return self.json(
                await _receive(request, coordinator, actor, link.recipe_id)
            )
        except HubError as err:
            return self.json_message(str(err), err.status)


async def _receive(
    request: web.Request, coordinator: Coordinator, actor: Actor, recipe_id: str
) -> dict[str, Any]:
    """Принять файл по частям, не загружая его целиком в память."""
    hub = coordinator.hub
    step = await coordinator.async_call(
        hub.check_step, actor, recipe_id, request.query.get("step")
    )
    if (request.content_length or 0) > MAX_VIDEO_BYTES:
        raise HubError("Файл больше 50 МБ")
    part = hub.media_dir / f"{uuid.uuid4().hex}.part"
    kind: tuple[str, str] | None = None
    size = 0
    limit = MAX_VIDEO_BYTES
    target = await coordinator.async_call(part.open, "wb")
    try:
        try:
            buffer = b""
            async for chunk in request.content.iter_chunked(256 * 1024):
                buffer += chunk
                size += len(chunk)
                if kind is None and len(buffer) >= 16:
                    if (kind := sniff(buffer[:16])) is None:
                        raise HubError(
                            "Подходят фото JPEG, PNG, WebP и видео MP4, WebM"
                        )
                    if kind[0].startswith("image/"):
                        limit = MAX_IMAGE_BYTES
                if size > limit:
                    raise HubError(f"Файл больше {limit // 1024 // 1024} МБ")
                if len(buffer) >= 1024 * 1024:
                    await coordinator.async_call(target.write, buffer)
                    buffer = b""
            if kind is None:
                raise HubError("Файл пустой или повреждён")
            await coordinator.async_call(target.write, buffer)
        finally:
            await coordinator.async_call(target.close)
        media_id = await coordinator.async_call(
            hub.add_media, actor, recipe_id, *kind, part, dt_util.now(), step
        )
    finally:
        await coordinator.async_call(lambda: part.unlink(missing_ok=True))
    return {"id": media_id, "step": step}


class MediaView(HomeAssistantView):
    """Просмотр и удаление файла."""

    url = f"{API_URL}/media/{{media_id:[0-9a-f]{{32}}}}"
    name = "api:family_hub:media"

    @hub_view
    async def get(
        self,
        request: web.Request,
        coordinator: Coordinator,
        actor: Actor,
        media_id: str,
    ) -> web.StreamResponse:
        """Отдать файл, если рецепт доступен."""
        path, mime = await coordinator.async_call(
            coordinator.hub.media_file, actor, media_id
        )
        if not await coordinator.async_call(path.is_file):
            raise NotFound("Файл не найден")
        response = web.FileResponse(
            path,
            headers={
                "Cache-Control": "private, max-age=86400",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "X-Content-Type-Options": "nosniff",
            },
        )
        response.content_type = mime
        return response

    @hub_view
    async def patch(
        self,
        request: web.Request,
        coordinator: Coordinator,
        actor: Actor,
        media_id: str,
    ) -> web.Response:
        """Отнести файл к другому шагу."""
        return self.json(
            await coordinator.async_call(
                coordinator.hub.update_media, actor, media_id, await _body(request)
            )
        )

    @hub_view
    async def delete(
        self,
        request: web.Request,
        coordinator: Coordinator,
        actor: Actor,
        media_id: str,
    ) -> web.Response:
        """Удалить файл."""
        await coordinator.async_call(coordinator.hub.delete_media, actor, media_id)
        return self.json({"deleted": True})


class SettingsView(HomeAssistantView):
    """Личные настройки: меню и любимая станция."""

    url = f"{API_URL}/settings"
    name = "api:family_hub:settings"

    @hub_view
    async def patch(
        self, request: web.Request, coordinator: Coordinator, actor: Actor
    ) -> web.Response:
        """Сохранить указанные настройки."""
        return self.json(
            await coordinator.async_call(
                coordinator.hub.update_settings, actor, await _body(request)
            )
        )


class BoardView(HomeAssistantView):
    """Табло отправлений по станциям пользователя."""

    url = f"{API_URL}/transport"
    name = "api:family_hub:transport"

    @hub_view
    async def get(
        self, request: web.Request, coordinator: Coordinator, actor: Actor
    ) -> web.Response:
        """Спросить расписание."""
        stations = await coordinator.async_call(coordinator.hub.stations, actor)
        return self.json(
            {"board": await coordinator.transport.board(stations)},
            headers={"Cache-Control": "no-store"},
        )


class StationSearchView(HomeAssistantView):
    """Поиск станции по названию."""

    url = f"{API_URL}/transport/search"
    name = "api:family_hub:station_search"

    @hub_view
    async def get(
        self, request: web.Request, coordinator: Coordinator, actor: Actor
    ) -> web.Response:
        """Найти станции."""
        query = text(request.query.get("query"), "Станция", 100, required=True)
        return self.json({"stations": await coordinator.transport.search(query)})
