"""Config flow for the Assist Memory integration.

The integration is added once, then memory banks are added as subentries:
each bank names a memory file and binds it to a specific Assist agent. The
binding stores the agent's immutable entity-registry id, so renaming the
agent, the bank, or moving it between integrations never breaks the link.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigSubentryFlow,
    ConfigFlowResult,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_AGENT_ENTITY_ID,
    CONF_BOUND_ID,
    CONF_MAX_CHARS,
    CONTENT_FIELD,
    DOMAIN,
    SUBENTRY_TYPE_BANK,
)
from .store import MemoryStoreError, _normalize_human, check_cap, resolve_max_chars

_CAP_SCHEMA = vol.All(int, vol.Range(min=200, max=200000))

_BANK_SCHEMA = vol.Schema(
    {
        vol.Required("bank_name"): str,
        vol.Required("agent"): EntitySelector(EntitySelectorConfig(domain="conversation")),
    }
)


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
        # HA's plain OptionsFlow takes no arguments: it resolves the entry
        # itself through the flow handler. Passing it raises TypeError, which
        # the UI reports as "Config flow could not be loaded: 500".
        return AssistMemoryOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Memory banks are the only subentry type."""
        return {"memory_bank": MemoryBankSubentryFlow}


class MemoryBankSubentryFlow(ConfigSubentryFlow):
    """Add or re-bind one memory bank."""

    _rebind: tuple[str, str]

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Create a bank: name + agent assignment."""
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=_BANK_SCHEMA)
        result = self._resolve(user_input)
        if isinstance(result, str):
            return self.async_show_form(
                step_id="user", data_schema=_BANK_SCHEMA, errors={"base": result}
            )
        bank_name = user_input["bank_name"].strip()
        bound_id, entity_id = result
        return self.async_create_entry(
            title=bank_name,
            data={
                CONF_BOUND_ID: bound_id,
                CONF_AGENT_ENTITY_ID: entity_id,
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Re-bind a bank, then edit its memory with the current content."""
        subentry = self._get_reconfigure_subentry()
        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self.add_suggested_values_to_schema(
                    _BANK_SCHEMA,
                    {
                        "bank_name": subentry.title,
                        "agent": subentry.data.get(CONF_AGENT_ENTITY_ID),
                    },
                ),
            )
        result = self._resolve(user_input)
        if isinstance(result, str):
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=_BANK_SCHEMA,
                errors={"base": result},
            )
        self._rebind = result
        return await self.async_step_memory()

    async def async_step_memory(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit the bank's memory, prefilled with its current content."""
        subentry = self._get_reconfigure_subentry()
        schema = vol.Schema(
            {
                vol.Optional("content"): TextSelector(
                    TextSelectorConfig(multiline=True)
                )
            }
        )
        if user_input is None:
            return self.async_show_form(
                step_id="memory",
                data_schema=self.add_suggested_values_to_schema(
                    schema, {"content": subentry.data.get(CONTENT_FIELD, "")}
                ),
            )
        # The dialog is a write path like any other: the cap applies here too,
        # otherwise an over-cap bank would break every later agent write.
        candidate = _normalize_human(user_input.get("content", ""))
        try:
            check_cap(candidate, resolve_max_chars(self._get_entry()), "edit")
        except MemoryStoreError:
            return self.async_show_form(
                step_id="memory",
                data_schema=self.add_suggested_values_to_schema(
                    schema, {"content": user_input.get("content", "")}
                ),
                errors={"base": "memory_over_cap"},
            )
        bound_id, entity_id = self._rebind
        return self.async_update_and_abort(
            self._get_entry(),
            subentry,
            data_updates={
                CONF_BOUND_ID: bound_id,
                CONF_AGENT_ENTITY_ID: entity_id,
                CONTENT_FIELD: candidate,
            },
        )

    def _resolve(self, user_input: dict[str, Any]) -> tuple[str, str] | str:
        """Return (registry id, entity id) for the picked agent, or error."""
        entity_id = user_input["agent"]
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None:
            return "unknown_agent"
        return entry.id, entity_id


class AssistMemoryOptionsFlow(OptionsFlow):
    """Reconfigure the character cap applied to every memory bank."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            # An options flow's data becomes the entry's options.
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(CONF_MAX_CHARS): _CAP_SCHEMA}),
                {CONF_MAX_CHARS: resolve_max_chars(self.config_entry)},
            ),
        )
