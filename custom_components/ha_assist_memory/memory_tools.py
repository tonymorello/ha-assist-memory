"""Memory tools exposed to the conversation agent (opt-in).

The agent may hold several banks. Operational ones are injected as one merged
memory section whose entries carry stable ids; knowledge banks are not
injected, and ``memory_search`` is how they are read. So the write operations
are addressable rather than text-matching:

- ``memory_add(content, bank)`` — the destination is always explicit: two
  banks of the same agent are different subjects, and guessing one would be a
  silent mistake.
- ``memory_update(entry_id, text)`` / ``memory_remove(entry_id)`` — the id
  identifies the bank too, because ids are unique across the config entry.
- ``memory_search(query, bank=None)`` — keyword matching over every bank the
  agent can reach. Search sees everything on purpose: a bank's type decides
  what is injected, not what exists, so re-typing a bank cannot make an entry
  unfindable.
- ``memory_list(bank=None)`` — every entry of one bank, or of all of them,
  for reviewing a bank that is not in the prompt.
- ``memory_move(entry_id, bank)`` — relocate an entry between banks, keeping
  its id. Moving a fact into an operational bank promotes it into the prompt;
  moving it out demotes it. Bank settings are nobody's tool.

Usage guidance lives in the injected prompt (llm_api); these descriptions
state only what the operation does.
"""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from .const import DOMAIN, ENTRY_ID, ENTRY_TEXT, ENTRY_UPDATED
from .store import (
    count_phrase,
    NO_BANK_MESSAGE,
    MemoryStore,
    MemoryStoreError,
    move_entry,
    search_stores,
)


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
        """Both numbers, named: how many entries the bank holds and how much of
        its space they take. Reported as `86/5000 characters`, an entry count
        beside it reads like a character count — Janet reported "1 of 5000
        characters used" from exactly that."""
        return (
            f"'{store.title}': {count_phrase(len(store.entries()))}, "
            f"{store.used()} of {store.max_chars} characters used."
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
        "Rewrite a memory entry, identified by its id — from the memory "
        "section of your system prompt or from memory_search results. Pass the "
        "complete new text of that entry, not a fragment."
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
        "Delete a memory entry, identified by its id — from the memory section "
        "of your system prompt or from memory_search results."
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


class MemorySearchTool(_MemoryTool):
    """Find memory entries by keyword, in banks that are not in the prompt."""

    name = "memory_search"
    description = (
        "Search your memory banks by keyword and return the matching entries "
        "with their ids. Knowledge banks are not shown in your prompt, so this "
        "is how you read them; search every bank by leaving bank empty. Results "
        "are ranked by how many of your words they contain and capped at a few "
        "entries — refine the query rather than asking for more. match_count "
        "is the number of entries found, not a character count."
    )
    parameters = vol.Schema(
        {
            vol.Required("query"): vol.All(str, vol.Length(min=1)),
            vol.Optional("bank"): vol.All(str, vol.Length(min=1)),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        if (refused := self._refuse_if_unbound()) is not None:
            return refused
        stores = self._stores
        if "bank" in tool_input.tool_args:
            target = self._resolve_bank(tool_input.tool_args["bank"])
            if isinstance(target, llm.ToolResult):
                return target
            stores = [target]

        found = search_stores(stores, tool_input.tool_args["query"])
        if not found:
            return llm.ToolResult(
                data={
                    "result": "searched",
                    "match_count": 0,
                    "entries": [],
                    "message": (
                        f"No memory entry matched "
                        f"'{tool_input.tool_args['query']}'. Try fewer or "
                        "different words."
                    ),
                }
            )
        return llm.ToolResult(
            data={
                "result": "searched",
                "match_count": len(found),
                "entries": found,
            }
        )


class MemoryListTool(_MemoryTool):
    """Read a whole bank: what a knowledge bank actually holds, or everything."""

    name = "memory_list"
    description = (
        "List every entry in one of your memory banks, or in all of them, with "
        "their ids. A knowledge bank is not shown in your prompt, so this is "
        "how you review what is in it before consolidating or moving things "
        "out. Read-only. entry_count is the number of entries; character usage "
        "is a separate number, reported per bank in usage as "
        "'<bank>': N entries, X of Y characters used."
    )
    parameters = vol.Schema({vol.Optional("bank"): vol.All(str, vol.Length(min=1))})
    annotations = llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        if (refused := self._refuse_if_unbound()) is not None:
            return refused
        stores = self._stores
        if "bank" in tool_input.tool_args:
            target = self._resolve_bank(tool_input.tool_args["bank"])
            if isinstance(target, llm.ToolResult):
                return target
            stores = [target]

        # One level of nesting, as memory_search reports: the bank travels with
        # each entry rather than wrapping them, which is both flatter to read
        # and what HA's tool-result payload type accepts.
        entries: list[dict] = [
            {
                "bank": store.title,
                "id": str(entry.get(ENTRY_ID) or ""),
                "text": str(entry.get(ENTRY_TEXT) or ""),
                "updated": str(entry.get(ENTRY_UPDATED) or ""),
            }
            for store in stores
            for entry in store.entries()
        ]
        # Each row carries its own bank, so there is no second structure to
        # line entries up against — the same shape memory_search reports.
        return llm.ToolResult(
            data={
                "result": "listed",
                "entry_count": len(entries),
                "usage": " ".join(self._usage(store) for store in stores),
                "entries": entries,
            }
        )


class MemoryMoveTool(_MemoryTool):
    """Move an entry to another bank — the promotion and tidying path."""

    name = "memory_move"
    description = (
        "Move one memory entry into another bank, keeping its id. Use it to "
        "promote a fact into an operational bank so it appears in every prompt, "
        "to move a fact out of the prompt when it is only worth looking up, or "
        "to hand a fact from a personal bank to a shared one. The destination's "
        "character cap applies: if it is full, consolidate there first."
    )
    parameters = vol.Schema(
        {
            vol.Required("entry_id"): vol.All(str, vol.Length(min=1)),
            vol.Required("bank"): vol.All(str, vol.Length(min=1)),
        }
    )
    annotations = llm.ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        if (refused := self._refuse_if_unbound()) is not None:
            return refused
        destination = self._resolve_bank(tool_input.tool_args["bank"])
        if isinstance(destination, llm.ToolResult):
            return destination
        try:
            from_bank, moved = await move_entry(
                self._stores, tool_input.tool_args["entry_id"], destination
            )
        except MemoryStoreError as err:
            return self._error(str(err))
        return llm.ToolResult(
            data={
                "result": "moved",
                "id": moved[ENTRY_ID],
                "from": from_bank,
                "to": destination.title,
                "usage": self._usage(destination),
            }
        )


def memory_tools(stores: list[MemoryStore]) -> list[llm.Tool]:
    """The tools for the banks bound to one agent (empty list if none)."""
    return [
        MemoryAddTool(stores),
        MemoryUpdateTool(stores),
        MemoryRemoveTool(stores),
        MemorySearchTool(stores),
        MemoryListTool(stores),
        MemoryMoveTool(stores),
    ]
