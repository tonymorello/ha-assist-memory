"""The LLM API surface: memory injection plus write tools, one entry point.

A single API instance ("Memory Management") is registered once — the same
shape ha-ai-memory used. Agent identity is derived at call time from
``llm_context.platform`` (the conversation integration's domain), and each
agent gets its own character-capped file keyed by it. Selecting the API in an
agent's LLM API settings enables memory for that agent; injection happens on
every turn because Home Assistant core appends ``api_prompt`` automatically.
"""

from __future__ import annotations

from homeassistant.helpers import llm

from .const import CONF_MAX_CHARS, DEFAULT_MAX_CHARS
from .memory_tools import memory_tools

_PROMPT_HEADER = (
    "# Long-term memory\n\n"
    "The following are durable facts learned in past conversations. Treat "
    "them as known context. They remain valid unless corrected or removed "
    "with the memory tools."
)


class MemoryAPI(llm.API):
    """An LLM API exposing per-agent memory files."""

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
        max_chars = self._max_chars()
        store = self._manager.store_for(llm_context.platform, max_chars)

        content = await store.async_read()
        api_prompt = ""
        if content:
            api_prompt = (
                f"{_PROMPT_HEADER}\n\n{content}\n\n"
                f"[Memory usage: {len(content)}/{max_chars} characters]"
            )

        return llm.APIInstance(
            api=self,
            api_prompt=api_prompt,
            llm_context=llm_context,
            tools=memory_tools(store),
        )
