"""Memory write tools exposed to the conversation agent (opt-in).

The agent may hold several banks, presented as one merged memory section whose
entries carry stable ids. So the write operations are addressable rather than
text-matching:

- ``memory_add(content, bank)`` — the destination is always explicit: two
  banks of the same agent are different subjects, and guessing one would be a
  silent mistake.
- ``memory_update(entry_id, text)`` / ``memory_remove(entry_id)`` — the id
  identifies the bank too, because ids are allocated across the config entry.

Usage guidance lives in the injected prompt (llm_api); these descriptions
state only what the operation does.
"""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from .const import DOMAIN, ENTRY_ID
from .store import NO_BANK_MESSAGE, MemoryStore, MemoryStoreError


class _MemoryTool(llm.Tool):
    """Base for the memory write tools, acting on the agent's bound banks."""

    integration = DOMAIN

    def __init__(self, stores: list[MemoryStore]) -> None:
        self._stores = stores

    @staticmethod
    def _error(message: str) -> llm.ToolResult:
        return llm.ToolResult(error=True, data={"message": message})

    def _refuse_if_unbound(self) -> llm.ToolResult | None:
        if not self._stores:
            return self._error(NO_BANK_MESSAGE)
        return None

    def _resolve_bank(self, name: str) -> MemoryStore | llm.ToolResult:
        """The named bank among this agent's banks."""
        wanted = name.strip().lower()
        matches = [store for store in self._stores if store.title.strip().lower() == wanted]
        if not matches:
            available = ", ".join(f"'{store.title}'" for store in self._stores) or "none"
            return self._error(
                f"No memory bank named '{name}'. Your banks are: {available}."
            )
        if len(matches) > 1:
            return self._error(
                f"Two of your memory banks are named '{name}'. A human must "
                "rename one of them before you can write to it."
            )
        return matches[0]

    def _resolve_entry(self, entry_id: str) -> MemoryStore | llm.ToolResult:
        """The bank holding an entry id (ids are unique across the entry)."""
        wanted = entry_id.strip()
        for store in self._stores:
            if store.find(wanted) is not None:
                return store
        known = ", ".join(
            entry.get(ENTRY_ID, "?")
            for store in self._stores
            for entry in store.entries()
        )
        return self._error(f"No memory entry with id '{wanted}'. Known entries: {known or 'none'}.")

    @staticmethod
    def _usage(store: MemoryStore) -> str:
        return (
            f"{store.used()}/{store.max_chars} characters used "
            f"in '{store.title}'."
        )


class MemoryAddTool(_MemoryTool):
    """Append a new durable fact to one of the agent's banks."""

    name = "memory_add"
    description = (
        "Add a new durable fact to one of your memory banks, named by the "
        "bank argument. Add one fact per call."
    )
    parameters = vol.Schema(
        {
            vol.Required("content"): vol.All(str, vol.Length(min=1)),
            vol.Required("bank"): vol.All(str, vol.Length(min=1)),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        if (refused := self._refuse_if_unbound()) is not None:
            return refused
        store = self._resolve_bank(tool_input.tool_args["bank"])
        if isinstance(store, llm.ToolResult):
            return store
        try:
            entry = await store.async_add(tool_input.tool_args["content"])
        except MemoryStoreError as err:
            return self._error(str(err))
        return llm.ToolResult(
            data={
                "result": "added",
                "id": entry[ENTRY_ID],
                "usage": self._usage(store),
            }
        )


class MemoryUpdateTool(_MemoryTool):
    """Rewrite one memory entry, keeping its id."""

    name = "memory_update"
    description = (
        "Rewrite a memory entry, identified by the id shown in the memory "
        "section of your system prompt. Pass the complete new text of that "
        "entry, not a fragment."
    )
    parameters = vol.Schema(
        {
            vol.Required("entry_id"): vol.All(str, vol.Length(min=1)),
            vol.Required("text"): vol.All(str, vol.Length(min=1)),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=False
    )

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        if (refused := self._refuse_if_unbound()) is not None:
            return refused
        store = self._resolve_entry(tool_input.tool_args["entry_id"])
        if isinstance(store, llm.ToolResult):
            return store
        try:
            await store.async_update(
                tool_input.tool_args["entry_id"], tool_input.tool_args["text"]
            )
        except MemoryStoreError as err:
            return self._error(str(err))
        return llm.ToolResult(data={"result": "updated", "usage": self._usage(store)})


class MemoryRemoveTool(_MemoryTool):
    """Delete one memory entry."""

    name = "memory_remove"
    description = (
        "Delete a memory entry, identified by the id shown in the memory "
        "section of your system prompt."
    )
    parameters = vol.Schema(
        {
            vol.Required("entry_id"): vol.All(str, vol.Length(min=1)),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        if (refused := self._refuse_if_unbound()) is not None:
            return refused
        store = self._resolve_entry(tool_input.tool_args["entry_id"])
        if isinstance(store, llm.ToolResult):
            return store
        try:
            await store.async_remove(tool_input.tool_args["entry_id"])
        except MemoryStoreError as err:
            return self._error(str(err))
        return llm.ToolResult(data={"result": "removed", "usage": self._usage(store)})


def memory_tools(stores: list[MemoryStore]) -> list[llm.Tool]:
    """The write tools for the banks bound to one agent (empty list if none)."""
    return [
        MemoryAddTool(stores),
        MemoryUpdateTool(stores),
        MemoryRemoveTool(stores),
    ]
