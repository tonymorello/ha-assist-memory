"""Memory write tools exposed to the conversation agent (opt-in)."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from .const import DOMAIN
from .store import MemoryStore, MemoryStoreError

_USAGE_NOTE = (
    "Memory is permanent and is injected into your system prompt in every "
    "future conversation. Store only durable facts worth remembering across "
    "conversations, as short declarative statements."
)


class _MemoryTool(llm.Tool):
    """Base for the memory write tools."""

    integration = DOMAIN

    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    async def _call(self, operation) -> llm.ToolResult:
        try:
            result = await operation()
        except MemoryStoreError as err:
            return llm.ToolResult(error=True, data={"message": str(err)})
        return llm.ToolResult(
            data={
                "result": "ok",
                "usage": f"{len(result)}/{self._store.max_chars} characters",
            }
        )


class MemoryAddTool(_MemoryTool):
    """Append a new durable fact to long-term memory."""

    name = "memory_add"
    description = (
        "Add a new durable fact to your long-term memory. " + _USAGE_NOTE
    )
    parameters = vol.Schema(
        {
            vol.Required("content"): vol.All(str, vol.Length(min=1)),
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
        return await self._call(
            lambda: self._store.async_add(tool_input.tool_args["content"])
        )


class MemoryReplaceTool(_MemoryTool):
    """Replace an existing memory entry."""

    name = "memory_replace"
    description = (
        "Replace an existing entry in your long-term memory. old_text must "
        "match the existing memory exactly (copy it from the memory section "
        "of your system prompt); it must identify exactly one entry. "
        + _USAGE_NOTE
    )
    parameters = vol.Schema(
        {
            vol.Required("old_text"): vol.All(str, vol.Length(min=1)),
            vol.Required("new_text"): vol.All(str, vol.Length(min=1)),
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
        return await self._call(
            lambda: self._store.async_replace(
                tool_input.tool_args["old_text"],
                tool_input.tool_args["new_text"],
            )
        )


class MemoryRemoveTool(_MemoryTool):
    """Delete an existing memory entry."""

    name = "memory_remove"
    description = (
        "Delete an entry from your long-term memory. old_text must match the "
        "existing entry exactly (copy it from the memory section of your "
        "system prompt); it must identify exactly one entry."
    )
    parameters = vol.Schema(
        {
            vol.Required("old_text"): vol.All(str, vol.Length(min=1)),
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
        return await self._call(
            lambda: self._store.async_remove(tool_input.tool_args["old_text"])
        )


def memory_tools(store: MemoryStore) -> list[llm.Tool]:
    """All write tools for a store."""
    return [
        MemoryAddTool(store),
        MemoryReplaceTool(store),
        MemoryRemoveTool(store),
    ]
