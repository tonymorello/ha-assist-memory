"""Character-capped markdown memory store.

One plain ``MEMORY.md`` file per memory scope. Entries are separated by the
``§`` marker (the Hermes Agent convention). The character cap is checked on
the FINAL state of every write: a write that would overflow the cap fails and
tells the caller to consolidate, it never silently truncates.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

from .const import ENTRY_SEPARATOR


class MemoryStoreError(Exception):
    """Raised when a memory operation cannot be performed."""


class MemoryStore:
    """Small file-backed memory store with a hard character budget."""

    def __init__(self, path: Path, max_chars: int) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self.max_chars = max_chars
        # Optional callback invoked after every successful mutation.
        self.on_change = None

    @property
    def path(self) -> Path:
        """Absolute path of the backing file."""
        return self._path

    def _read_sync(self) -> str:
        try:
            return self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def _write_sync(self, text: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), prefix=".mem-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp, self._path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _normalize(text: str) -> str:
        """Reflow entries: trim each entry, drop empties, single separators."""
        entries = [entry.strip() for entry in text.split(ENTRY_SEPARATOR)]
        return ENTRY_SEPARATOR.join(entry for entry in entries if entry)

    @staticmethod
    def _normalize_human(text: str) -> str:
        """Normalize human input without requiring the section marker.

        If the marker is present, it is honored as the separator. Otherwise
        each non-empty line becomes its own entry — the way people naturally
        write a list. Control characters are dropped; entries are trimmed.
        """
        cleaned = "".join(
            ch for ch in text if ch == "\n" or ch >= " "
        )
        if "§" in cleaned:
            entries = [
                entry.strip() for entry in cleaned.split("§") if entry.strip()
            ]
            return ENTRY_SEPARATOR.join(entries)
        entries = [line.strip() for line in cleaned.splitlines() if line.strip()]
        return ENTRY_SEPARATOR.join(entries)

    def _check_cap(self, candidate: str, operation: str) -> None:
        if len(candidate) > self.max_chars:
            raise MemoryStoreError(
                f"Memory is full ({len(candidate)}/{self.max_chars} characters) "
                f"after this {operation}. Consolidate in one call: remove or "
                "shorten existing entries and include the new content together."
            )

    async def async_read(self) -> str:
        """Return the full memory contents ("" when nothing is stored)."""
        async with self._lock:
            return await asyncio.to_thread(self._read_sync)

    async def async_clear(self) -> None:
        """Empty the memory file (destructive)."""
        async with self._lock:
            await asyncio.to_thread(self._write_sync, "")
        if self.on_change:
            self.on_change()

    async def async_set(self, content: str) -> None:
        """Replace the whole memory contents (human edit path)."""
        candidate = self._normalize_human(content)
        self._check_cap(candidate, "set")
        async with self._lock:
            await asyncio.to_thread(self._write_sync, candidate)
        if self.on_change:
            self.on_change()

    async def async_add(self, content: str) -> str:
        """Append a new entry. Returns the resulting memory contents."""
        entry = content.strip()
        if not entry:
            raise MemoryStoreError("Cannot add an empty memory entry.")
        async with self._lock:
            current = await asyncio.to_thread(self._read_sync)
            candidate = (
                current + ENTRY_SEPARATOR + entry if current else entry
            )
            self._check_cap(candidate, "add")
            await asyncio.to_thread(self._write_sync, candidate)
            if self.on_change:
                self.on_change()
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
            current = await asyncio.to_thread(self._read_sync)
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
            candidate = self._normalize(current.replace(old, new))
            self._check_cap(candidate, "replace")
            await asyncio.to_thread(self._write_sync, candidate)
            if self.on_change:
                self.on_change()
            return candidate

    async def async_remove(self, old_text: str) -> str:
        """Delete an exact span of memory. Returns the remaining contents."""
        old = old_text.strip()
        if not old:
            raise MemoryStoreError("old_text must not be empty.")
        async with self._lock:
            current = await asyncio.to_thread(self._read_sync)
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
            candidate = self._normalize(current.replace(old, ""))
            await asyncio.to_thread(self._write_sync, candidate)
            if self.on_change:
                self.on_change()
            return candidate
