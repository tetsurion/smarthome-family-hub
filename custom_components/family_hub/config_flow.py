"""Установка интеграции и выбор телефонов."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import CONF_PHONES, DOMAIN
from .coordinator import async_users, own_phones, phones


class FamilyHubConfigFlow(ConfigFlow, domain=DOMAIN):
    """Добавление интеграции."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Достаточно одного подтверждения."""
        if user_input is not None:
            return self.async_create_entry(title="Family Hub", data={})
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Настройки телефонов."""
        return FamilyHubOptionsFlow()


class FamilyHubOptionsFlow(OptionsFlow):
    """Кому на какой телефон слать напоминания."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Одно поле на человека. Имя человека служит подписью поля."""
        fields: dict[str, str] = {}
        for user_id, name in (await async_users(self.hass)).items():
            label = name if name not in fields else f"{name} ({user_id[:4]})"
            fields[label] = user_id

        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_PHONES: {
                        user_id: user_input.get(label, [])
                        for label, user_id in fields.items()
                    }
                }
            )

        saved = self.config_entry.options.get(CONF_PHONES, {})
        chosen = {
            user_id: saved.get(user_id, own_phones(self.hass, user_id))
            for user_id in fields.values()
        }
        names = sorted(
            {*phones(self.hass), *(name for names in saved.values() for name in names)}
        )
        selector = SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(
                        value=name,
                        label=name.removeprefix("mobile_app_").replace("_", " "),
                    )
                    for name in names
                ],
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(label, default=chosen[user_id]): selector
                    for label, user_id in fields.items()
                }
            ),
        )
