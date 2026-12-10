"""The LLM API surface: memory injection, search and write tools, one entry point.

A single API instance ("Memory Management") is registered once. Each turn the
manager resolves the calling agent (``llm_context.agent_id``) to every bank
bound to it. Every bank bound to the agent is introduced, including an empty one: a bank
the agent has never heard of is a bank it will never write to. Operational
banks are injected with their entries and their own character budget. Knowledge
banks are NOT injected — they are named, with their entry count or a note that
they are empty, and their content comes only from ``memory_search`` or
``memory_list``. The tools act on every bound bank either way. An agent with no
bank gets an empty prompt and tools that explain the situation.
"""

from __future__ import annotations

from homeassistant.helpers import llm

from .const import BANK_TYPE_KNOWLEDGE
from .memory_tools import memory_tools

_PROMPT_HEADER = (
    "# Long-term memory\n\n"
    "Your memory banks are listed below. Facts already stored are shown for the "
    "banks that hold them; treat them as known context, valid unless corrected "
    "or removed with the memory tools. Keep memory to short declarative facts "
    "worth remembering across conversations — not moods, not one-off details. "
    "Each entry is addressed by the id in brackets, used with memory_update and "
    "memory_remove; memory_add names the bank to write to, and memory_move "
    "relocates an entry between banks. A bank marked empty is yours to fill: a "
    "fact that belongs there goes there, not to the nearest bank that happens "
    "to have room."
)

# An empty bank is stated as a place to write, not merely as nothing: the point
# of listing it is that the agent can use it. How memory_add works is stated
# once in the header, not repeated per bank.
_EMPTY_BANK_SECTION = (
    "## Bank: {title} (empty)\nNothing stored yet — write facts here with "
    "memory_add."
)

# Naming a knowledge bank is the whole point: an agent that does not know a
# bank exists will neither search it nor write to it. The list states only what
# exists and how much of it; the two ways of reading it are said once below the
# list instead of repeated on every line, because the same calls apply to all
# of them.
_KNOWLEDGE_POINTER = (
    "## Knowledge banks (not shown)\n"
    "{entries}\n"
    "These hold facts worth having but not carrying in every turn. Read one "
    'bank in full with memory_list(bank="<name>"), or find specific facts '
    "with memory_search(query). The ids either returns address entries exactly "
    "as the ones above do."
)

_KNOWLEDGE_LINE = '- "{title}" ({count})'
_KNOWLEDGE_EMPTY_LINE = '- "{title}" (empty)'


def count_phrase(count: int) -> str:
    """'3 entries' / '1 entry' — an agent reads this to decide if a search is
    worth trying, and a wrong plural is a small lie about the same thing."""
    return f"{count} entries" if count != 1 else "1 entry"


def bank_section(store) -> str:
    """One bank inside the merged memory section."""
    return (
        f"## Bank: {store.title}\n"
        f"{store.rendered()}\n"
        f"[Usage: {store.used()}/{store.max_chars} characters]"
    )


def knowledge_pointer(stores) -> str:
    """One line per knowledge bank: its name, and how much it holds."""
    lines = []
    for store in stores:
        count = len(store.entries())
        lines.append(
            _KNOWLEDGE_LINE.format(title=store.title, count=count_phrase(count))
            if count
            else _KNOWLEDGE_EMPTY_LINE.format(title=store.title)
        )
    return _KNOWLEDGE_POINTER.format(entries="\n".join(lines))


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

        parts: list[str] = [_PROMPT_HEADER]
        for store in stores:
            if store.bank_type == BANK_TYPE_KNOWLEDGE:
                continue
            parts.append(
                bank_section(store)
                if store.entries()
                else _EMPTY_BANK_SECTION.format(title=store.title)
            )
        knowledge = [
            store for store in stores if store.bank_type == BANK_TYPE_KNOWLEDGE
        ]
        if knowledge:
            parts.append(knowledge_pointer(knowledge))
        api_prompt = "\n\n".join(parts)

        return llm.APIInstance(
            api=self,
            api_prompt=api_prompt,
            llm_context=llm_context,
            tools=memory_tools(stores),
        )
