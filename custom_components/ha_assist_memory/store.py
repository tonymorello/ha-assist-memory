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

from .const import CONTENT_FIELD, ENTRY_SEPARATOR, EVENT_MEMORY_UPDATED


class MemoryStoreError(Exception):
    """Raised when a memory operation cannot be performed."""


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

    def __init__(self, hass, entry, subentry_id, max_chars) -> None:
        self._hass = hass
        self._entry = entry
        self._subentry_id = subentry_id
        self._max_chars = max_chars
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
            return 5000

    def _check_cap(self, candidate: str, operation: str) -> None:
        if len(candidate) > self.max_chars:
            raise MemoryStoreError(
                f"Memory is full ({len(candidate)}/{self.max_chars} characters) "
                f"after this {operation}. Consolidate in one call: remove or "
                "shorten existing entries and include the new content together."
            )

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
        self._check_cap(candidate, "set")
        async with self._lock:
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
