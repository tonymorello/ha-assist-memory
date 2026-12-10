"""Character-capped memories stored IN the bank subentry.

Memories are a **list of objects**, each with a stable id, its text, and the
timestamps of creation and last change:

    [{"id": "7f3k9q", "text": "...", "created": "...", "updated": "..."}]

The list lives in the bank's config-subentry data, which Home Assistant
persists in its own config storage (so core backups cover it) — there is no
separate file. Ids are random rather than counted: nothing is derived from an
entry's position, so there is no index to keep in sync. Allocation only has to
avoid what is already stored, and it checks every bank in the config entry, so
an id stays unambiguous inside a merged prompt and survives a bank being
re-bound to another agent.

The character cap belongs to the bank and is checked on the final rendered
state of every write: an overflowing write fails and tells the caller to
consolidate. Nothing is ever silently truncated.
"""

from __future__ import annotations

import asyncio
import secrets

from homeassistant.util import dt as dt_util

from .const import (
    CONF_MAX_CHARS,
    CONF_MEMORIES,
    DEFAULT_MAX_CHARS,
    ENTRY_CREATED,
    ENTRY_ID,
    ENTRY_SEPARATOR,
    ENTRY_TEXT,
    ENTRY_UPDATED,
    EVENT_MEMORY_UPDATED,
    LEGACY_CONTENT_FIELD,
)


class MemoryStoreError(Exception):
    """Raised when a memory operation cannot be performed."""


NO_BANK_MESSAGE = (
    "No memory bank is assigned to this agent. A human can add one under "
    "Settings > Devices & Services > Assist Memory > Add memory bank."
)


def bank_max_chars(subentry) -> int:
    """The bank's own cap; a bank that never set one gets the default."""
    try:
        return int(subentry.data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_CHARS


def check_cap(rendered: str, max_chars: int, operation: str) -> None:
    """Raise unless the rendered memory fits the cap.

    The only cap enforcer: the agent's tools, the service, and any human edit
    all pass through here, so no write path can disagree about the limit.
    """
    if len(rendered) > max_chars:
        raise MemoryStoreError(
            f"Memory is full ({len(rendered)}/{max_chars} characters) "
            f"after this {operation}. Consolidate in one call: remove or "
            "shorten existing entries and include the new content together."
        )


def render(entries: list[dict]) -> str:
    """The prompt and sensor view of a memory list: ``- [id] text``."""
    return "\n".join(
        f"- [{entry.get(ENTRY_ID, '?')}] {entry.get(ENTRY_TEXT, '')}"
        for entry in entries
    )


def budget(entries: list[dict]) -> str:
    """The text a cap is measured against.

    The cap budgets the memory itself, not our rendering of it: the ``- [id]``
    prefixes and timestamps are bookkeeping we add, and charging them to the
    user's stated limit would make a bank hold less than it says it does.
    """
    return "\n".join(entry.get(ENTRY_TEXT, "") for entry in entries)


def texts_from_input(text: str) -> list[str]:
    """Split text supplied by a human or an automation into entry texts.

    The section marker is honored when present; otherwise each non-empty line
    becomes its own entry — the way people naturally write a list. Control
    characters are dropped and entries are trimmed.
    """
    cleaned = "".join(ch for ch in text if ch == "\n" or ch >= " ")
    if ENTRY_SEPARATOR in cleaned:
        parts = cleaned.split(ENTRY_SEPARATOR)
    else:
        parts = cleaned.splitlines()
    return [part.strip() for part in parts if part.strip()]


def _now() -> str:
    return dt_util.utcnow().isoformat()


# Short, random, and legible: 0/o, 1/i/l and uppercase are excluded because an
# id gets read aloud and typed back by a model that has seen the text beside it.
_ID_ALPHABET = "234567abcdefghjkmnpqrstuvwxyz"
_ID_LENGTH = 6


def new_ids(entry, count: int) -> list[str]:
    """``count`` fresh ids, unique across the whole config entry.

    Random ids have no sequence to track, so the only state that matters is
    what is already stored: the candidate is rejected if any bank in the entry
    already uses it. Two batches drawn before either is written still differ,
    because ids drawn in this call are reserved against the same set.
    """
    taken = {
        memory.get(ENTRY_ID, "")
        for subentry in entry.subentries.values()
        for memory in subentry.data.get(CONF_MEMORIES, [])
    }
    ids: list[str] = []
    while len(ids) < count:
        candidate = "".join(
            secrets.choice(_ID_ALPHABET) for _ in range(_ID_LENGTH)
        )
        if candidate not in taken:
            taken.add(candidate)
            ids.append(candidate)
    return ids


def make_entries(entry, texts: list[str]) -> list[dict]:
    """New memory objects with fresh, distinct ids and creation timestamps."""
    stamp = _now()
    return [
        {
            ENTRY_ID: entry_id,
            ENTRY_TEXT: text.strip(),
            ENTRY_CREATED: stamp,
            ENTRY_UPDATED: stamp,
        }
        for entry_id, text in zip(new_ids(entry, len(texts)), texts)
    ]


def upgrade_bank(hass, entry, subentry) -> None:
    """One-time upgrade of a bank written before memories were structured.

    Flat ``content`` text becomes a list of entries, and the retired
    entry-level cap becomes the bank's own cap. Returns without touching
    storage when there is nothing to upgrade, so it is safe on every setup.
    """
    legacy_text = subentry.data.get(LEGACY_CONTENT_FIELD)
    legacy_cap = entry.options.get(CONF_MAX_CHARS)
    if legacy_text is None and legacy_cap is None:
        return

    memories = subentry.data.get(CONF_MEMORIES)
    if memories is None:
        memories = make_entries(entry, texts_from_input(legacy_text or ""))

    data = {
        key: value
        for key, value in subentry.data.items()
        if key != LEGACY_CONTENT_FIELD
    }
    data[CONF_MEMORIES] = memories
    if legacy_cap is not None and CONF_MAX_CHARS not in data:
        data[CONF_MAX_CHARS] = int(legacy_cap)
    hass.config_entries.async_update_subentry(entry, subentry, data=data)


def upgrade_entry_options(hass, entry) -> None:
    """Drop the retired entry-level cap once every bank was upgraded."""
    if entry.options:
        hass.config_entries.async_update_entry(entry, options={})


class MemoryStore:
    """One bank's memories, under a character budget of its own."""

    def __init__(self, hass, entry, subentry_id) -> None:
        self._hass = hass
        self._entry = entry
        self._subentry_id = subentry_id
        self._lock = asyncio.Lock()

    @property
    def bank_id(self) -> str:
        return self._subentry_id

    @property
    def _subentry(self):
        subentry = self._entry.subentries.get(self._subentry_id)
        if subentry is None:
            raise MemoryStoreError("This memory bank no longer exists.")
        return subentry

    @property
    def title(self) -> str:
        return self._subentry.title

    @property
    def max_chars(self) -> int:
        return bank_max_chars(self._subentry)

    def entries(self) -> list[dict]:
        """Copies of the memory list, so callers cannot mutate storage."""
        return [dict(memory) for memory in self._subentry.data.get(CONF_MEMORIES, [])]

    def rendered(self) -> str:
        """The bank's memories as ``- [m1] text`` lines."""
        return render(self.entries())

    def used(self) -> int:
        """Characters of memory this bank holds, against its own cap."""
        return len(budget(self.entries()))

    def find(self, entry_id: str) -> dict | None:
        """The memory with this id, or None."""
        wanted = entry_id.strip()
        for memory in self.entries():
            if memory.get(ENTRY_ID) == wanted:
                return memory
        return None

    def _write(self, memories: list[dict]) -> None:
        subentry = self._subentry
        self._hass.config_entries.async_update_subentry(
            self._entry, subentry, data={**subentry.data, CONF_MEMORIES: memories}
        )
        self._hass.bus.async_fire(EVENT_MEMORY_UPDATED, {"bank": self._subentry_id})

    async def async_add(self, text: str) -> dict:
        """Append a memory. Returns the new entry, id included."""
        body = text.strip()
        if not body:
            raise MemoryStoreError("Cannot add an empty memory entry.")
        async with self._lock:
            memories = self.entries()
            new = make_entries(self._entry, [body])[0]
            check_cap(budget([*memories, new]), self.max_chars, "add")
            memories.append(new)
            self._write(memories)
            return new

    async def async_update(self, entry_id: str, text: str) -> dict:
        """Replace one memory's text, keeping its id and creation timestamp."""
        wanted = entry_id.strip()
        body = text.strip()
        if not body:
            raise MemoryStoreError("text must not be empty; remove the entry instead.")
        async with self._lock:
            memories = self.entries()
            index = next(
                (
                    i
                    for i, memory in enumerate(memories)
                    if memory.get(ENTRY_ID) == wanted
                ),
                None,
            )
            if index is None:
                raise MemoryStoreError(
                    f"No memory entry with id '{wanted}'. Use the ids shown in "
                    "the memory section of your system prompt."
                )
            candidate = list(memories)
            candidate[index] = {
                **memories[index],
                ENTRY_TEXT: body,
                ENTRY_UPDATED: _now(),
            }
            check_cap(budget(candidate), self.max_chars, "update")
            self._write(candidate)
            return candidate[index]

    async def async_remove(self, entry_id: str) -> list[dict]:
        """Delete one memory. Returns the remaining list."""
        wanted = entry_id.strip()
        async with self._lock:
            memories = self.entries()
            kept = [memory for memory in memories if memory.get(ENTRY_ID) != wanted]
            if len(kept) == len(memories):
                raise MemoryStoreError(
                    f"No memory entry with id '{wanted}'. Use the ids shown in "
                    "the memory section of your system prompt."
                )
            self._write(kept)
            return kept

    async def async_replace_all(self, text: str) -> list[dict]:
        """Replace the whole bank with the entries found in ``text``.

        The path for humans and automations: ids are allocated fresh, because
        this is a rewrite rather than an edit of individual entries.
        """
        async with self._lock:
            memories = make_entries(self._entry, texts_from_input(text))
            check_cap(budget(memories), self.max_chars, "set")
            self._write(memories)
            return memories
