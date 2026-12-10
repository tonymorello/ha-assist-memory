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

A bank is either operational (injected into every prompt) or knowledge (not
injected, searched on demand). That distinction lives in the prompt assembly
(llm_api), not here: the store answers the same for both, so re-typing a bank
changes what is shown and never what is stored or how it is edited.
"""

from __future__ import annotations

import asyncio
import re
import secrets

from homeassistant.util import dt as dt_util

from .const import (
    BANK_TYPE_KNOWLEDGE,
    BANK_TYPE_OPERATIONAL,
    CONF_BANK_TYPE,
    CONF_DESCRIPTION,
    CONF_MAX_CHARS,
    CONF_MEMORIES,
    DEFAULT_BANK_TYPE,
    DEFAULT_MAX_CHARS,
    SEARCH_RESULT_LIMIT,
    SEARCH_TOKEN_MIN,
    ENTRY_CREATED,
    ENTRY_ID,
    ENTRY_SEPARATOR,
    ENTRY_TEXT,
    ENTRY_UPDATED,
    EVENT_MEMORY_UPDATED,
    LEGACY_CONTENT_FIELD,
)


def count_phrase(count: int) -> str:
    '''"3 entries" / "1 entry". An agent reads this to decide whether a search
    is worth trying, and a wrong plural is a small lie about the same fact.'''
    return f"{count} entries" if count != 1 else "1 entry"


class MemoryStoreError(Exception):
    """Raised when a memory operation cannot be performed."""


NO_BANK_MESSAGE = (
    "No memory bank is assigned to this agent. A human can add one under "
    "Settings > Devices & Services > Assist Memory > Add memory bank."
)


def bank_type(subentry) -> str:
    """What a bank is: injected, or searchable on demand.

    A bank written before types existed is operational — that is what it has
    been doing — so there is nothing to migrate.
    """
    value = subentry.data.get(CONF_BANK_TYPE)
    return value if value in (BANK_TYPE_OPERATIONAL, BANK_TYPE_KNOWLEDGE) else DEFAULT_BANK_TYPE


def bank_description(subentry) -> str:
    """What the owner says belongs in this bank, or "".

    Whitespace is flattened: this text is shown inline in a prompt, so a
    multi-paragraph note typed into the dialog should not arrive as one.
    """
    return " ".join(str(subentry.data.get(CONF_DESCRIPTION) or "").split())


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


def search_tokens(query: str) -> list[str]:
    """The distinct words of a query, in the order they were written.

    Keyword matching, deliberately: no embeddings, so a search is explainable
    and the same query always finds the same entries. Words shorter than the
    minimum are noise next to the text they would match inside.
    """
    tokens: list[str] = []
    for token in re.findall(r"[a-z0-9]+", query.lower()):
        if len(token) >= SEARCH_TOKEN_MIN and token not in tokens:
            tokens.append(token)
    return tokens


def search_stores(stores, query: str, limit: int = SEARCH_RESULT_LIMIT) -> list[dict]:
    """Entries across ``stores``, ranked by how many query words they contain.

    Any word counts as a hit — a person searching for two things usually wants
    entries about either — and the count decides the order. Equal scores keep
    storage order, so an answer is stable rather than arbitrary. Results carry
    their bank, because a search spans the banks a caller can reach, and the
    id, because the point of finding an entry is to be able to name it again.
    """
    tokens = search_tokens(query)
    if not tokens:
        return []

    scored = []
    for store in stores:
        for index, memory in enumerate(store.entries()):
            body = str(memory.get(ENTRY_TEXT, "")).lower()
            hits = sum(1 for token in tokens if token in body)
            if hits:
                scored.append((-hits, index, store.title, memory))

    scored.sort(key=lambda item: (item[0], item[1]))
    return [
        {
            "bank": title,
            "id": memory.get(ENTRY_ID),
            "text": memory.get(ENTRY_TEXT, ""),
            "matches": -score,
        }
        for score, _index, title, memory in scored[:limit]
    ]


async def move_entry(stores: list["MemoryStore"], entry_id: str, destination: "MemoryStore"):
    """Move one entry, by id, into another bank. Returns (source bank, entry).

    The id travels with the entry: a conversation may already refer to it, and
    ids are unique across the config entry, so a move cannot collide. That is
    also what makes promotion cheap — moving a fact into an operational bank
    puts it in the prompt, and moving it out takes it out, without anyone
    touching bank settings.

    Destination is checked and written first, so a bank that cannot hold the
    fact fails with the source still intact: that is the answer an agent can
    act on. HA's config storage has no transaction across two subentries, so
    the second write is undone by hand rather than leaving the fact in both
    banks. Locks are taken in bank-id order, so two moves in opposite
    directions cannot deadlock.
    """
    wanted = entry_id.strip()
    if destination.find(wanted):
        raise MemoryStoreError(
            f"Memory entry '{wanted}' is already in '{destination.title}'."
        )
    source = None
    found = None
    for store in stores:
        if store.bank_id == destination.bank_id:
            continue
        hit = store.find(wanted)
        if hit is not None:
            source, found = store, hit
            break
    if source is None or found is None:
        raise MemoryStoreError(
            f"No memory entry with id '{wanted}' in another bank. Names come "
            "from the memory section of your prompt or from memory_search."
        )

    moved = {**found, ENTRY_UPDATED: _now()}
    first, second = sorted((destination, source), key=lambda store: store.bank_id)
    async with first._lock, second._lock:
        memories = destination.entries()
        check_cap(budget([*memories, moved]), destination.max_chars, "move")
        memories.append(moved)
        destination._write(memories)
        try:
            kept = [
                memory
                for memory in source.entries()
                if memory.get(ENTRY_ID) != wanted
            ]
            source._write(kept)
        except Exception:
            # Put the destination back: a half-finished move is a duplicate.
            await destination.async_remove(wanted)
            raise
    return source.title, moved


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

    @property
    def bank_type(self) -> str:
        """Operational or knowledge; see ``bank_type`` for what that means."""
        return bank_type(self._subentry)

    @property
    def description(self) -> str:
        """What the owner says belongs here, or "" when they said nothing."""
        return bank_description(self._subentry)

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

    def search(self, query: str, limit: int = SEARCH_RESULT_LIMIT) -> list[dict]:
        """Entries in this bank matching the query words, best first."""
        return search_stores([self], query, limit)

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
