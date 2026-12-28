"""Family Hub: семейный календарь, рецепты, идеи и подписки."""

from __future__ import annotations

from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DATA_DIR, DB_NAME, DOMAIN, MEDIA_DIR
from .coordinator import Coordinator
from .http import async_register_views
from .hub import Hub
from .model import HubError
from .services import async_register_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type FamilyHubEntry = ConfigEntry[Coordinator]


def _open(directory: Path) -> Hub:
    media = directory / MEDIA_DIR
    media.mkdir(parents=True, exist_ok=True)
    for leftover in media.glob("*.part"):
        leftover.unlink(missing_ok=True)
    return Hub(directory, media, DB_NAME)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Зарегистрировать адреса и команды один раз за запуск."""
    async_register_views(hass)
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FamilyHubEntry) -> bool:
    """Открыть базу и запустить напоминания."""
    try:
        hub = await hass.async_add_executor_job(_open, Path(hass.config.path(DATA_DIR)))
    except HubError as err:
        raise ConfigEntryError(str(err)) from err
    coordinator = Coordinator(hass, entry, hub)
    entry.runtime_data = coordinator
    await coordinator.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FamilyHubEntry) -> bool:
    """Остановить напоминания и закрыть базу. Данные остаются на диске."""
    coordinator = entry.runtime_data
    coordinator.async_stop()
    async with coordinator.lock:
        await hass.async_add_executor_job(coordinator.hub.close)
    return True
