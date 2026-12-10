"""The LLM API surface: memory injection plus write tools, one entry point.

A single API instance ("Memory Management") is registered once. Each turn the
manager resolves the calling agent (``llm_context.agent_id``) to every bank
bound to it; those banks are injected as one memory section — one labelled
sub-section each, each reporting its own character budget — and the write
tools act on the same set. An agent with no bank gets an empty prompt and
tools that explain the situation.
"""

from __future__ import annotations

from homeassistant.helpers import llm

from .memory_tools import memory_tools

_PROMPT_HEADER = (
    "# Long-term memory\n\n"
    "The following are durable facts learned in past conversations, grouped by "
    "memory bank. Treat them as known context. They remain valid unless "
    "corrected or removed with the memory tools. Keep memory to short "
    "declarative facts worth remembering across conversations — not moods, not "
    "one-off details. Each entry is addressed by the id in brackets, used with "
    "memory_update and memory_remove; memory_add takes the name of the bank to "
    "write to."
)

_EMPTY_BANK = (
    "# Long-term memory\n\n"
    "Your memory banks ({banks}) are empty. When someone states something "
    "worth keeping across conversations, store it with memory_add in the "
    "appropriate bank as a short declarative fact."
)


def bank_section(store) -> str:
    """One bank inside the merged memory section."""
    return (
        f"## Bank: {store.title}\n"
        f"{store.rendered()}\n"
        f"[Usage: {store.used()}/{store.max_chars} characters]"
    )


class MemoryAPI(llm.API):
    """An LLM API exposing the memory banks bound to the calling agent."""

    def __init__(self, hass, manager) -> None:
        super().__init__(hass=hass, id="memory", name="Memory Management")
        self._manager = manager

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        stores = self._manager.stores_for_context(llm_context)
        if not stores:
            # Memoryless agent: nothing to inject, tools that explain why.
            return llm.APIInstance(
                api=self,
                api_prompt="",
                llm_context=llm_context,
                tools=memory_tools([]),
            )

        sections = [bank_section(store) for store in stores if store.entries()]
        if sections:
            api_prompt = "\n\n".join([_PROMPT_HEADER, *sections])
        else:
            # Banks that exist but are empty still need to be explained,
            # otherwise the tools arrive with no context for using them.
            api_prompt = _EMPTY_BANK.format(
                banks=", ".join(store.title for store in stores)
            )

        return llm.APIInstance(
            api=self,
            api_prompt=api_prompt,
            llm_context=llm_context,
            tools=memory_tools(stores),
        )
