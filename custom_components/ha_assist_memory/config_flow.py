"""Config flow for the Assist Memory integration.

The integration is added once, then memory banks are added as subentries: each
bank has a name, an assignment to a specific Assist agent, and a character cap
of its own. The assignment stores the agent's immutable entity-registry id, so
renaming the agent, the bank, or moving it between integrations never breaks
the link.

There are no entry-level options: a bank is where the settings live. Editing
memory is not part of these dialogs — entries are written by the agent's tools
or by the ``set`` service.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
)

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigSubentryFlow,
    ConfigFlowResult,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from .const import (
    BANK_TYPE_KNOWLEDGE,
    BANK_TYPE_OPERATIONAL,
    CONF_AGENT_ENTITY_ID,
    CONF_BANK_TYPE,
    CONF_BOUND_ID,
    CONF_DESCRIPTION,
    CONF_MAX_CHARS,
    MAX_BANK_DESCRIPTION,
    DEFAULT_BANK_TYPE,
    DEFAULT_MAX_CHARS,
    DOMAIN,
    SUBENTRY_TYPE_BANK,
)
from .store import bank_description, bank_max_chars, bank_type

_CAP_SCHEMA = vol.All(int, vol.Range(min=200, max=200000))

# A bank's description is a routing hint paid for on every prompt, so it is
# capped. The cap cannot be expressed in the form schema: Home Assistant 2026.12
# serializes the form for the frontend with probatio's field codec, and a
# validator chain (`All(str, Length(max=…))`, or even `cv.string`) is not
# serializable there — it fails the request with a 500, "unable to serialize
# schema". So the field is plain text, like the bank's name, and the limit is
# checked in the step, which is where the name-uniqueness rule is enforced too.

# The labels are written out rather than translated because the choice is the
# behaviour, not a value: a form that says "knowledge" without saying what it
# does is a form nobody can answer.
_BANK_TYPE_CHOICES = [
    {"value": BANK_TYPE_OPERATIONAL, "label": "Operational — shown in every prompt"},
    {"value": BANK_TYPE_KNOWLEDGE, "label": "Knowledge — searched on demand"},
]

_BANK_SCHEMA = vol.Schema(
    {
        vol.Required("bank_name"): str,
        vol.Required("agent"): EntitySelector(EntitySelectorConfig(domain="conversation")),
        vol.Required(CONF_BANK_TYPE, default=DEFAULT_BANK_TYPE): SelectSelector(
            SelectSelectorConfig(options=_BANK_TYPE_CHOICES)
        ),
        vol.Required(CONF_MAX_CHARS, default=DEFAULT_MAX_CHARS): _CAP_SCHEMA,
        vol.Optional(CONF_DESCRIPTION, default=""): str,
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

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Memory banks are the only subentry type."""
        return {"memory_bank": MemoryBankSubentryFlow}


class MemoryBankSubentryFlow(ConfigSubentryFlow):
    """Add, rename, re-assign, or re-cap one memory bank."""

    def _resolve(self, user_input: dict[str, Any]) -> tuple[str, str] | str:
        """Return (registry id, entity id) for the picked agent, or error."""
        entity_id = user_input["agent"]
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None:
            return "unknown_agent"
        return entry.id, entity_id

    def _name_taken(self, name: str, *, exclude_id: str | None = None) -> bool:
        """Whether another bank of this entry already answers to the name.

        A bank's name is what the agent passes to ``memory_add``, so two
        banks sharing a name would make that argument ambiguous — and a model
        choosing silently between them is worse than a form refusing it.
        """
        wanted = name.strip().lower()
        return any(
            subentry.subentry_type == SUBENTRY_TYPE_BANK
            and subentry.subentry_id != exclude_id
            and subentry.title.strip().lower() == wanted
            for subentry in self._get_entry().subentries.values()
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Create a bank: name, agent assignment, type, and its own cap."""
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=_BANK_SCHEMA)
        if self._name_taken(user_input["bank_name"]):
            return self.async_show_form(
                step_id="user",
                data_schema=self.add_suggested_values_to_schema(_BANK_SCHEMA, user_input),
                errors={"base": "bank_name_taken"},
            )
        if len(user_input.get(CONF_DESCRIPTION, "").strip()) > MAX_BANK_DESCRIPTION:
            return self.async_show_form(
                step_id="user",
                data_schema=self.add_suggested_values_to_schema(_BANK_SCHEMA, user_input),
                errors={"base": "description_too_long"},
            )
        result = self._resolve(user_input)
        if isinstance(result, str):
            return self.async_show_form(
                step_id="user",
                data_schema=self.add_suggested_values_to_schema(_BANK_SCHEMA, user_input),
                errors={"base": result},
            )
        bound_id, entity_id = result
        return self.async_create_entry(
            title=user_input["bank_name"].strip(),
            data={
                CONF_BOUND_ID: bound_id,
                CONF_AGENT_ENTITY_ID: entity_id,
                CONF_BANK_TYPE: user_input[CONF_BANK_TYPE],
                CONF_MAX_CHARS: user_input[CONF_MAX_CHARS],
                CONF_DESCRIPTION: user_input.get(CONF_DESCRIPTION, "").strip(),
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Rename, re-assign, re-type, or re-cap a bank."""
        subentry = self._get_reconfigure_subentry()
        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self.add_suggested_values_to_schema(
                    _BANK_SCHEMA,
                    {
                        "bank_name": subentry.title,
                        "agent": subentry.data.get(CONF_AGENT_ENTITY_ID),
                        CONF_BANK_TYPE: bank_type(subentry),
                        CONF_MAX_CHARS: bank_max_chars(subentry),
                        CONF_DESCRIPTION: bank_description(subentry),
                    },
                ),
            )
        name = user_input["bank_name"].strip()
        if self._name_taken(name, exclude_id=subentry.subentry_id):
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self.add_suggested_values_to_schema(_BANK_SCHEMA, user_input),
                errors={"base": "bank_name_taken"},
            )
        if len(user_input.get(CONF_DESCRIPTION, "").strip()) > MAX_BANK_DESCRIPTION:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self.add_suggested_values_to_schema(_BANK_SCHEMA, user_input),
                errors={"base": "description_too_long"},
            )
        result = self._resolve(user_input)
        if isinstance(result, str):
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self.add_suggested_values_to_schema(_BANK_SCHEMA, user_input),
                errors={"base": result},
            )
        bound_id, entity_id = result
        return self.async_update_and_abort(
            self._get_entry(),
            subentry,
            title=name,
            data_updates={
                CONF_BOUND_ID: bound_id,
                CONF_AGENT_ENTITY_ID: entity_id,
                CONF_BANK_TYPE: user_input[CONF_BANK_TYPE],
                CONF_MAX_CHARS: user_input[CONF_MAX_CHARS],
                CONF_DESCRIPTION: user_input.get(CONF_DESCRIPTION, "").strip(),
            },
        )
