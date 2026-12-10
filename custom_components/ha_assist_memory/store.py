"""Character-capped memory stored IN the bank subentry.

The content lives in the bank's config-subentry data, which HA persists in
its own config storage (backed up by core backups) — there is no separate
file. Entries are separated by the ``§`` marker (the Hermes Agent
convention). The character cap is checked on the FINAL state of every
write: a write that would overflow the cap fails and tells the caller to
consolidate, it never silently truncates.
"""

from __future__ import annotations

import asyncio

from .const import (
    CONF_MAX_CHARS,
    CONTENT_FIELD,
    DEFAULT_MAX_CHARS,
    ENTRY_SEPARATOR,
    EVENT_MEMORY_UPDATED,
)


class MemoryStoreError(Exception):
    """Raised when a memory operation cannot be performed."""


NO_BANK_MESSAGE = (
    "No memory bank is assigned to this agent. A human can add one under "
    "Settings > Devices & Services > Assist Memory > Add memory bank."
)


class UnboundStore:
    """The store an agent without a bank gets.

    Same shape as MemoryStore, including ``max_chars``, so the write tools
    always hold a real store rather than a partial duck type: reading yields
    nothing and every write explains why.
    """

    bank_id = None
    max_chars = 0

    async def async_read(self) -> str:
        return ""

    async def async_set(self, content: str) -> None:
        raise MemoryStoreError(NO_BANK_MESSAGE)

    async def async_add(self, content: str) -> str:
        raise MemoryStoreError(NO_BANK_MESSAGE)

    async def async_replace(self, old_text: str, new_text: str) -> str:
        raise MemoryStoreError(NO_BANK_MESSAGE)

    async def async_remove(self, old_text: str) -> str:
        raise MemoryStoreError(NO_BANK_MESSAGE)


def resolve_max_chars(entry) -> int:
    """The character cap every bank shares: entry options override entry data."""
    data = {**entry.data, **entry.options}
    try:
        return int(data.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_CHARS


def check_cap(candidate: str, max_chars: int, operation: str) -> None:
    """Raise unless ``candidate`` fits the cap.

    The only cap enforcer: the agent's tools, the service, and the bank's
    settings dialog all pass through here, so no write path can skip it.
    """
    if len(candidate) > max_chars:
        raise MemoryStoreError(
            f"Memory is full ({len(candidate)}/{max_chars} characters) "
            f"after this {operation}. Consolidate in one call: remove or "
            "shorten existing entries and include the new content together."
        )


def _normalize(text: str) -> str:
    """Reflow entries: trim each entry, drop empties, single separators."""
    entries = [entry.strip() for entry in text.split(ENTRY_SEPARATOR)]
    return ENTRY_SEPARATOR.join(entry for entry in entries if entry)


def _normalize_human(text: str) -> str:
    """Normalize human input without requiring the section marker.

    If the marker is present, it is honored as the separator. Otherwise
    each non-empty line becomes its own entry — the way people naturally
    write a list. Control characters are dropped; entries are trimmed.
    """
    cleaned = "".join(ch for ch in text if ch == "\n" or ch >= " ")
    if "§" in cleaned:
        entries = [
            entry.strip() for entry in cleaned.split("§") if entry.strip()
        ]
        return ENTRY_SEPARATOR.join(entries)
    entries = [line.strip() for line in cleaned.splitlines() if line.strip()]
    return ENTRY_SEPARATOR.join(entries)


class MemoryStore:
    """The memory content of one bank subentry, with a hard character budget."""

    def __init__(self, hass, entry, subentry_id, max_chars=None) -> None:
        self._hass = hass
        self._entry = entry
        self._subentry_id = subentry_id
        # Defaults to the entry's configured cap; callers may pass a getter.
        self._max_chars = (
            max_chars if max_chars is not None else lambda: resolve_max_chars(entry)
        )
        self._lock = asyncio.Lock()

    @property
    def bank_id(self) -> str:
        return self._subentry_id

    @property
    def max_chars(self) -> int:
        getter = self._max_chars
        value = getter() if callable(getter) else getter
        try:
            return int(value)
        except (TypeError, ValueError):
            return DEFAULT_MAX_CHARS

    def _check_cap(self, candidate: str, operation: str) -> None:
        check_cap(candidate, self.max_chars, operation)

    async def async_read(self) -> str:
        """Return the full memory contents ("" when nothing is stored)."""
        subentry = self._entry.subentries.get(self._subentry_id)
        if subentry is None:
            return ""
        return subentry.data.get(CONTENT_FIELD, "")

    async def async_clear(self) -> None:
        """Empty the bank memory (destructive)."""
        async with self._lock:
            self._write("")

    async def async_set(self, content: str) -> None:
        """Replace the whole memory contents (human edit path)."""
        candidate = _normalize_human(content)
        async with self._lock:
            self._check_cap(candidate, "set")
            self._write(candidate)

    async def async_add(self, content: str) -> str:
        """Append a new entry. Returns the resulting memory contents."""
        entry = _normalize_human(content)
        if not entry:
            raise MemoryStoreError("Cannot add an empty memory entry.")
        async with self._lock:
            current = await self.async_read()
            candidate = (
                current + ENTRY_SEPARATOR + entry if current else entry
            )
            self._check_cap(candidate, "add")
            self._write(candidate)
            return candidate

    async def async_replace(self, old_text: str, new_text: str) -> str:
        """Replace an exact span of existing memory. Returns the contents."""
        old = old_text.strip()
        new = new_text.strip()
        if not old:
            raise MemoryStoreError("old_text must not be empty.")
        if not new:
            raise MemoryStoreError(
                "new_text must not be empty; use the remove operation instead."
            )
        async with self._lock:
            current = await self.async_read()
            count = current.count(old)
            if count == 0:
                raise MemoryStoreError(
                    "old_text was not found in memory. Copy the exact entry "
                    "from the memory section of your system prompt."
                )
            if count > 1:
                raise MemoryStoreError(
                    "old_text matches multiple entries; pass a longer span "
                    "that identifies exactly one."
                )
            candidate = _normalize(current.replace(old, new))
            self._check_cap(candidate, "replace")
            self._write(candidate)
            return candidate

    async def async_remove(self, old_text: str) -> str:
        """Delete an exact span of memory. Returns the remaining contents."""
        old = old_text.strip()
        if not old:
            raise MemoryStoreError("old_text must not be empty.")
        async with self._lock:
            current = await self.async_read()
            count = current.count(old)
            if count == 0:
                raise MemoryStoreError(
                    "old_text was not found in memory. Copy the exact entry "
                    "from the memory section of your system prompt."
                )
            if count > 1:
                raise MemoryStoreError(
                    "old_text matches multiple entries; pass a longer span "
                    "that identifies exactly one."
                )
            candidate = _normalize(current.replace(old, ""))
            self._write(candidate)
            return candidate

    def _write(self, content: str) -> None:
        subentry = self._entry.subentries.get(self._subentry_id)
        if subentry is None:
            raise MemoryStoreError("This memory bank no longer exists.")
        self._hass.config_entries.async_update_subentry(
            self._entry, subentry, data={**subentry.data, CONTENT_FIELD: content}
        )
        self._hass.bus.async_fire(EVENT_MEMORY_UPDATED, {"bank": self._subentry_id})
