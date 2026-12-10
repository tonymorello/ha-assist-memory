"""The LLM API surface: memory injection plus write tools, one entry point.

A single API instance ("Memory Management") is registered once. Each turn
the manager resolves the calling agent to its assigned memory bank; the
bank's character-capped file is injected (Home Assistant core appends
``api_prompt`` automatically) and the write tools mutate it. An agent with
no bank assigned gets an empty prompt and tools that explain the situation.
"""

from __future__ import annotations

from homeassistant.helpers import llm

from .const import CONF_MAX_CHARS, DEFAULT_MAX_CHARS
from .memory_tools import memory_tools
from .store import MemoryStoreError

_NO_BANK = (
    "No memory bank is assigned to this agent. A human can add one under "
    "Settings > Devices & Services > Assist Memory > Add memory bank."
)

_PROMPT_HEADER = (
    "# Long-term memory\n\n"
    "The following are durable facts learned in past conversations. Treat "
    "them as known context. They remain valid unless corrected or removed "
    "with the memory tools."
)


class _UnboundStore:
    """Stand-in store for agents without a bank: every operation explains."""

    async def async_read(self) -> str:
        raise MemoryStoreError(_NO_BANK)

    async def async_add(self, content: str) -> str:
        raise MemoryStoreError(_NO_BANK)

    async def async_replace(self, old_text: str, new_text: str) -> str:
        raise MemoryStoreError(_NO_BANK)

    async def async_remove(self, old_text: str) -> str:
        raise MemoryStoreError(_NO_BANK)


class MemoryAPI(llm.API):
    """An LLM API exposing the assigned memory bank."""

    def __init__(self, hass, manager, entry) -> None:
        super().__init__(hass=hass, id="memory", name="Memory Management")
        self._manager = manager
        self._entry = entry

    def _max_chars(self) -> int:
        data = {**self._entry.data, **self._entry.options}
        try:
            return int(data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
        except (TypeError, ValueError):
            return DEFAULT_MAX_CHARS

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        store = self._manager.store_for_call(llm_context.platform)

        api_prompt = ""
        max_chars = self._max_chars()
        if store is not None:
            content = await store.async_read()
            if content:
                api_prompt = (
                    f"{_PROMPT_HEADER}\n\n{content}\n\n"
                    f"[Memory usage: {len(content)}/{max_chars} characters]"
                )

        return llm.APIInstance(
            api=self,
            api_prompt=api_prompt,
            llm_context=llm_context,
            tools=memory_tools(store if store is not None else _UnboundStore()),
        )
