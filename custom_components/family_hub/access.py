"""Доступ к работающей интеграции."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import Coordinator
from .model import HubError


class NotReady(HubError):
    """Интеграция не настроена или выключена."""

    status = 503


def get_coordinator(hass: HomeAssistant) -> Coordinator:
    """Вернуть работающую интеграцию."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise NotReady("Family Hub не настроен в Home Assistant")
