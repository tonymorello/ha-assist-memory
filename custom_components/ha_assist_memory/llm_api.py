"""The LLM API surface: memory injection plus write tools, one entry point.

A single API instance ("Memory Management") is registered once. Each turn
the manager resolves the calling agent (``llm_context.agent_id``) to its
assigned memory bank; the bank's character-capped content is injected (Home
Assistant core appends ``api_prompt`` automatically) and the write tools
mutate it. An agent with no bank assigned gets an empty prompt and tools
that explain the situation.
"""

from __future__ import annotations

from homeassistant.helpers import llm

from .memory_tools import memory_tools
from .store import UnboundStore

_PROMPT_HEADER = (
    "# Long-term memory\n\n"
    "The following are durable facts learned in past conversations. Treat "
    "them as known context. They remain valid unless corrected or removed "
    "with the memory tools. Keep memory to short declarative facts worth "
    "remembering across conversations — not moods, not one-off details."
)

_EMPTY_BANK = (
    "# Long-term memory\n\n"
    "Your memory bank is empty. When someone states something worth keeping "
    "across conversations, store it with memory_add as a short declarative "
    "fact."
)


class MemoryAPI(llm.API):
    """An LLM API exposing the assigned memory bank."""

    def __init__(self, hass, manager) -> None:
        super().__init__(hass=hass, id="memory", name="Memory Management")
        self._manager = manager

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        store = self._manager.store_for_context(llm_context)
        if store is None:
            # Memoryless agent: nothing to inject, tools that explain why.
            return llm.APIInstance(
                api=self,
                api_prompt="",
                llm_context=llm_context,
                tools=memory_tools(UnboundStore()),
            )

        content = await store.async_read()
        if content:
            api_prompt = (
                f"{_PROMPT_HEADER}\n\n{content}\n\n"
                f"[Memory usage: {len(content)}/{store.max_chars} characters]"
            )
        else:
            # A bank that exists but is empty still needs to be explained,
            # otherwise the tools arrive with no context for using them.
            api_prompt = _EMPTY_BANK

        return llm.APIInstance(
            api=self,
            api_prompt=api_prompt,
            llm_context=llm_context,
            tools=memory_tools(store),
        )
