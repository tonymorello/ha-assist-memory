"""The LLM API surface: prompt injection plus optional memory tools.

Registered as an ``llm.API`` per config entry. Only a conversation agent that
selects this API instance (by id, in its own LLM API settings) ever sees this
memory — scoping is structural, not enforced at runtime. Home Assistant core
appends ``api_prompt`` to the agent's system prompt automatically, so memory
is injected into every turn without the conversation integration doing
anything.
"""

from __future__ import annotations

from homeassistant.helpers import llm

from .const import (
    API_ID_PREFIX,
    CONF_MAX_CHARS,
    CONF_EXPOSE_TOOLS,
    DEFAULT_EXPOSE_TOOLS,
    DEFAULT_MAX_CHARS,
)
from .memory_tools import memory_tools
from .store import MemoryStore

_PROMPT_HEADER = (
    "# Long-term memory\n\n"
    "The following are durable facts learned in past conversations. Treat "
    "them as known context. They remain valid unless corrected or removed "
    "with the memory tools."
)


class MemoryAPI(llm.API):
    """An LLM API exposing one agent-scoped memory file."""

    def __init__(
        self,
        hass,
        id: str,
        name: str,
        store: MemoryStore,
        entry,
    ) -> None:
        super().__init__(hass=hass, id=id, name=f"Memory ({name})")
        self._store = store
        self._entry = entry

    @property
    def api_id(self) -> str:
        """The API instance id used in agent LLM API settings."""
        return self.id

    @staticmethod
    def instance_id(slug: str) -> str:
        """Predictable API id for an entry slug."""
        return f"{API_ID_PREFIX}{slug}"

    def _settings(self) -> tuple[int, bool]:
        data = {**self._entry.data, **self._entry.options}
        try:
            max_chars = int(data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
        except (TypeError, ValueError):
            max_chars = DEFAULT_MAX_CHARS
        expose = bool(data.get(CONF_EXPOSE_TOOLS, DEFAULT_EXPOSE_TOOLS))
        return max_chars, expose

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        max_chars, expose_tools = self._settings()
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
            tools=memory_tools(self._store) if expose_tools else [],
        )
