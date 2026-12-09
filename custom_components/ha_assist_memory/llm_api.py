"""The LLM API surface: prompt injection and memory write tools, separately.

Per conversation agent the integration registers two API instances sharing one
file: ``memory_<agent>`` injects the memory into the agent's system prompt
(Home Assistant core appends ``api_prompt`` automatically) and offers no
tools; ``memory_<agent>_write`` offers the write tools and injects nothing.
Agents select either or both in their LLM API settings — the selection is the
opt-in, and composing both yields read-write memory without duplicating the
memory block.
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
    """An LLM API exposing one agent-scoped memory file (prompt, tools, or both)."""

    def __init__(
        self,
        hass,
        id: str,
        name: str,
        store: MemoryStore,
        entry,
        *,
        provide_prompt: bool = True,
        provide_tools: bool = False,
    ) -> None:
        label = "Memory write" if provide_tools else "Memory"
        super().__init__(hass=hass, id=id, name=f"{label} ({name})")
        self._store = store
        self._entry = entry
        self._provide_prompt = provide_prompt
        self._provide_tools = provide_tools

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

        api_prompt = ""
        if self._provide_prompt:
            content = await self._store.async_read()
            if content:
                api_prompt = (
                    f"{_PROMPT_HEADER}\n\n{content}\n\n"
                    f"[Memory usage: {len(content)}/{max_chars} characters]"
                )

        return llm.APIInstance(
            api=self,
            api_prompt=api_prompt,
            llm_context=llm_context,
            tools=memory_tools(self._store) if self._provide_tools else [],
        )
