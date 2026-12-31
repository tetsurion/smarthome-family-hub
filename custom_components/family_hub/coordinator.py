"""Связь базы с Home Assistant: пользователи, телефоны и отправка напоминаний."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
import secrets
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util, slugify

from .const import (
    ACTION_DONE,
    ACTION_SNOOZE,
    APP_URL,
    CONF_PHONES,
    LINK_FILES,
    LINK_SECONDS,
)
from .hub import Actor, Delivery, Hub
from .model import Forbidden, NotFound
from .transport import Transport

_LOGGER = logging.getLogger(__name__)

NOTIFY = "notify"
MOBILE_APP = "mobile_app"
EVENT_ACTION = "mobile_app_notification_action"
MISSED_AFTER_SECONDS = 5 * 60

MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def message_for(delivery: Delivery, now: datetime) -> str:
    """Текст уведомления: когда событие и было ли напоминание пропущено."""
    days = (delivery.day - now.date()).days
    when = {-1: "Вчера", 0: "Сегодня", 1: "Завтра"}.get(days)
    label = f"{delivery.day.day} {MONTHS[delivery.day.month - 1]}"
    when = f"{when}, {label}" if when else label
    if delivery.time:
        when += f" в {delivery.time:%H:%M}"
    if now.timestamp() - delivery.due > MISSED_AFTER_SECONDS:
        due = datetime.fromtimestamp(delivery.due, now.tzinfo)
        missed = f"{due:%H:%M}"
        if due.date() != now.date():
            missed = f"{due.day} {MONTHS[due.month - 1]} в {missed}"
        else:
            missed = f"в {missed}"
        when += f"\nПропущено {missed}: сервер был недоступен"
    return when


async def async_users(hass: HomeAssistant) -> dict[str, str]:
    """Люди в этом Home Assistant без служебных учётных записей."""
    return {
        user.id: user.name or "Без имени"
        for user in await hass.auth.async_get_users()
        if user.is_active and not user.system_generated
    }


def phones(hass: HomeAssistant) -> list[str]:
    """Имена команд отправки для всех телефонов с приложением HA."""
    return sorted(
        name
        for name in hass.services.async_services_for_domain(NOTIFY)
        if name.startswith(f"{MOBILE_APP}_")
    )


def own_phones(hass: HomeAssistant, user_id: str) -> list[str]:
    """Телефоны, на которых приложение HA открыто под этим пользователем."""
    available = set(phones(hass))
    names = {
        slugify(f"{MOBILE_APP}_{entry.data.get('device_name', '')}")
        for entry in hass.config_entries.async_entries(MOBILE_APP)
        if entry.data.get("user_id") == user_id
    }
    return sorted(names & available)


@dataclass
class UploadLink:
    """Временное право добавлять файлы в один рецепт."""

    user_id: str
    recipe_id: str
    expires: float
    left: int


class Coordinator:
    """Раз в минуту проверяет базу и рассылает напоминания."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, hub: Hub) -> None:
        """Запомнить настройки."""
        self.hass = hass
        self.entry = entry
        self.hub = hub
        self.transport = Transport(hass)
        self.lock = asyncio.Lock()
        self._links: dict[str, UploadLink] = {}
        self._unsubscribe: list[CALLBACK_TYPE] = []

    async def async_start(self) -> None:
        """Подписаться на таймер и кнопки уведомлений."""
        await self.async_refresh_users()
        self._unsubscribe.append(
            self.hass.bus.async_listen(EVENT_ACTION, self._async_action)
        )
        self._unsubscribe.append(
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._async_shutdown)
        )
        self._unsubscribe.append(async_at_started(self.hass, self._async_started))

    @callback
    def _async_shutdown(self, _: Event) -> None:
        self.async_stop()

    @callback
    def _async_started(self, _: HomeAssistant) -> None:
        """Начать, когда HA полностью запущен и телефоны доступны."""
        self._unsubscribe.append(
            async_track_time_change(self.hass, self._async_minute, second=0)
        )
        self.entry.async_create_background_task(
            self.hass, self.async_tick(), "family_hub_start"
        )

    @callback
    def async_stop(self) -> None:
        """Отписаться от всего."""
        while self._unsubscribe:
            self._unsubscribe.pop()()

    async def _async_minute(self, _: datetime) -> None:
        await self.async_tick()

    async def async_refresh_users(self) -> None:
        """Обновить список людей для имён и общих уведомлений."""
        self.hub.users = await async_users(self.hass)
        self.hub.currency = self.hass.config.currency

    async def async_actor(self, user_id: str | None) -> Actor:
        """Определить, от чьего имени идёт запрос."""
        user = await self.hass.auth.async_get_user(user_id) if user_id else None
        if user is None or not user.is_active or user.system_generated:
            raise Forbidden("Не удалось определить пользователя Home Assistant")
        if user.id not in self.hub.users:
            await self.async_refresh_users()
        return Actor(user.id, user.is_admin)

    async def async_call(self, method: Callable[..., Any], *args: Any) -> Any:
        """Выполнить операцию с базой вне главного потока."""
        return await self.hass.async_add_executor_job(method, *args)

    def create_link(self, actor: Actor, recipe_id: str) -> str:
        """Выдать секрет для загрузки. Хранится только в памяти."""
        now = monotonic()
        self._links = {k: v for k, v in self._links.items() if v.expires > now}
        token = secrets.token_urlsafe(32)
        self._links[token] = UploadLink(
            actor.user_id, recipe_id, now + LINK_SECONDS, LINK_FILES
        )
        return token

    def use_link(self, token: str) -> UploadLink:
        """Проверить секрет и списать одну загрузку."""
        link = self._links.get(token)
        if link is None or link.expires <= monotonic() or link.left <= 0:
            self._links.pop(token, None)
            raise NotFound("Ссылка не найдена или уже не действует")
        link.left -= 1
        return link

    def user_phones(self, user_id: str) -> list[str]:
        """Куда слать уведомления: выбор из настроек или свой телефон."""
        chosen = self.entry.options.get(CONF_PHONES, {})
        if user_id in chosen:
            return list(chosen[user_id])
        return own_phones(self.hass, user_id)

    async def async_tick(self) -> None:
        """Отправить всё, чему пора уйти, и убрать прошедшее."""
        if self.lock.locked():
            return
        async with self.lock:
            await self.async_refresh_users()
            for delivery in await self.async_call(self.hub.collect, dt_util.now()):
                await self._async_deliver(delivery)
            await self.async_call(self.hub.cleanup, dt_util.now())

    async def _async_deliver(self, delivery: Delivery) -> None:
        targets = self.user_phones(delivery.user_id)
        if not targets:
            _LOGGER.warning(
                "Напоминание не отправлено: для пользователя не выбран телефон. "
                "Выберите его в настройках интеграции Family Hub"
            )
            await self.async_call(self.hub.drop_delivery, delivery.id)
            return
        available = [name for name in targets if name in phones(self.hass)]
        if not available or not await self._async_reachable():
            await self.async_call(self.hub.mark_failed, delivery.id)
            return

        # Отмечаем заранее: лучше не отправить второй раз, чем прислать дважды
        if not await self.async_call(self.hub.mark_sent, delivery.id, dt_util.now()):
            return
        payload = self._payload(delivery)
        delivered = False
        for name in available:
            try:
                await self.hass.services.async_call(
                    NOTIFY, name, payload, blocking=True
                )
                delivered = True
            except HomeAssistantError as err:
                _LOGGER.warning("Телефон %s не принял напоминание: %s", name, err)
        if not delivered:
            await self.async_call(self.hub.mark_failed, delivery.id)

    def _payload(self, delivery: Delivery) -> dict[str, Any]:
        data: dict[str, Any] = {
            "tag": f"family_hub_{delivery.id}",
            "channel": "Family Hub",
            "importance": "high",
            "priority": "high",
            "actions": [
                {"action": f"{ACTION_DONE}{delivery.token}", "title": "Готово"},
                {
                    "action": f"{ACTION_SNOOZE}{delivery.token}",
                    "title": "Отложить на час",
                },
            ],
        }
        try:
            data["clickAction"] = (
                get_url(self.hass, prefer_external=True, allow_ip=True) + APP_URL
            )
        except NoURLAvailableError:
            pass
        return {
            "title": delivery.title,
            "message": message_for(delivery, dt_util.now()),
            "data": data,
        }

    async def _async_reachable(self) -> bool:
        """Есть ли интернет до сервера push.

        Приложение HA не сообщает об ошибке отправки, поэтому без этой проверки
        напоминание во время обрыва интернета пропало бы молча.
        """
        servers = set()
        for entry in self.hass.config_entries.async_entries(MOBILE_APP):
            url = urlsplit((entry.data.get("app_data") or {}).get("push_url") or "")
            if url.hostname:
                default = 80 if url.scheme == "http" else 443
                servers.add((url.hostname, url.port or default))
        for host, port in servers:
            try:
                async with asyncio.timeout(5):
                    _, writer = await asyncio.open_connection(host, port)
                writer.close()
            except (OSError, TimeoutError):
                continue
            return True
        return not servers

    async def _async_action(self, event: Event) -> None:
        """Обработать кнопку в уведомлении."""
        action = event.data.get("action")
        if not isinstance(action, str):
            return
        if action.startswith(ACTION_DONE):
            await self.async_call(self.hub.done, action.removeprefix(ACTION_DONE))
        elif action.startswith(ACTION_SNOOZE):
            await self.async_call(
                self.hub.snooze, action.removeprefix(ACTION_SNOOZE), dt_util.now()
            )
