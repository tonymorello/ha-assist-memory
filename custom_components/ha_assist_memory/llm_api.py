"""The LLM API surface: memory prompt injection plus the write tools.

One instance per conversation agent, named after the agent. An agent opts in
by selecting ``memory_<agent>`` in its LLM API settings — that single
selection enables the memory (injection and tools together); not selecting it
leaves the agent untouched. Home Assistant core appends ``api_prompt`` to the
selecting agent's system prompt automatically, so memory is injected into
every turn without the conversation integration doing anything.
"""

from __future__ import annotations

from homeassistant.helpers import llm

from .const import API_ID_PREFIX, CONF_MAX_CHARS, DEFAULT_MAX_CHARS
from .memory_tools import memory_tools
from .store import MemoryStore

_PROMPT_HEADER = (
    "# Long-term memory\n\n"
    "The following are durable facts learned in past conversations. Treat "
    "them as known context. They remain valid unless corrected or removed "
    "with the memory tools."
)


def agent_slug(entity_id: str) -> str:
    """Scope slug from a conversation entity id (conversation.janet -> janet)."""
    return entity_id.partition(".")[2]


class MemoryAPI(llm.API):
    """An LLM API exposing one agent-scoped memory file (prompt + tools)."""

    def __init__(self, hass, id: str, name: str, store: MemoryStore, entry) -> None:
        super().__init__(hass=hass, id=id, name=f"Memory ({name})")
        self._store = store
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
        self._store.max_chars = max_chars

        content = await self._store.async_read()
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
            tools=memory_tools(self._store),
        )
