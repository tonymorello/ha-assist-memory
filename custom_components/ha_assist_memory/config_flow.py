"""Config flow for the Assist Memory integration.

The integration is added once. It offers memory API instances named after
every conversation agent; agents choose them in their own LLM API settings.
"""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, OptionsFlowWithConfigEntry
from homeassistant.core import callback

from .const import CONF_MAX_CHARS, DEFAULT_MAX_CHARS, DOMAIN

_CAP_SCHEMA = vol.All(int, vol.Range(min=200, max=200000))


class AssistMemoryConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Assist Memory."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        """Add the single integration entry."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        if user_input is not None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="Assist Memory", data={})

        return self.async_show_form(step_id="user", data_schema=vol.Schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return AssistMemoryOptionsFlow(config_entry)


class AssistMemoryOptionsFlow(OptionsFlowWithConfigEntry):
    """Reconfigure the character cap applied to every memory scope."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_save_options(user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_MAX_CHARS,
                        default=current.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS),
                    ): _CAP_SCHEMA,
                }
            ),
        )
