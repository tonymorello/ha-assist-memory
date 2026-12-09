"""Config flow for the Assist Memory integration."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, OptionsFlowWithConfigEntry
from homeassistant.core import callback
from homeassistant.util import slugify

from .const import (
    CONF_EXPOSE_TOOLS,
    CONF_MAX_CHARS,
    CONF_NAME,
    CONF_SLUG,
    DEFAULT_EXPOSE_TOOLS,
    DEFAULT_MAX_CHARS,
    DOMAIN,
)

_ENTRY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): str,
        vol.Optional(
            CONF_MAX_CHARS, default=DEFAULT_MAX_CHARS
        ): vol.All(int, vol.Range(min=200, max=200000)),
        vol.Optional(CONF_EXPOSE_TOOLS, default=DEFAULT_EXPOSE_TOOLS): bool,
    }
)


def _options_schema(current: dict) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(
                CONF_MAX_CHARS,
                default=current.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS),
            ): vol.All(int, vol.Range(min=200, max=200000)),
            vol.Optional(
                CONF_EXPOSE_TOOLS,
                default=current.get(CONF_EXPOSE_TOOLS, DEFAULT_EXPOSE_TOOLS),
            ): bool,
        }
    )


class AssistMemoryConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Assist Memory."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        """Create one memory scope per agent."""
        errors: dict[str, str] = {}
        if user_input is not None:
            name = user_input[CONF_NAME].strip()
            if not name:
                errors[CONF_NAME] = "empty_name"
            else:
                slug = slugify(name)
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=name,
                    data={
                        CONF_NAME: name,
                        CONF_SLUG: slug,
                        CONF_MAX_CHARS: user_input[CONF_MAX_CHARS],
                        CONF_EXPOSE_TOOLS: user_input[CONF_EXPOSE_TOOLS],
                    },
                )

        return self.async_show_form(
            step_id="user", data_schema=_ENTRY_SCHEMA, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return AssistMemoryOptionsFlow(config_entry)


class AssistMemoryOptionsFlow(OptionsFlowWithConfigEntry):
    """Reconfigure cap and tool exposure for an existing memory scope."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_save_options(user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init", data_schema=_options_schema(current)
        )
