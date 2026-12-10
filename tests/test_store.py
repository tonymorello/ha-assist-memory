"""Tests for the character-capped memory store."""

import pytest

from ha_assist_memory.const import ENTRY_SEPARATOR
from ha_assist_memory.store import MemoryStore, MemoryStoreError


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "memory" / "MEMORY.md", max_chars=200)


async def test_read_empty(store):
    assert await store.async_read() == ""


async def test_add_single_entry(store):
    result = await store.async_add("User prefers concise answers.")
    assert result == "User prefers concise answers."
    assert await store.async_read() == result


async def test_add_joins_with_separator(store):
    await store.async_add("first fact")
    result = await store.async_add("second fact")
    assert result == f"first fact{ENTRY_SEPARATOR}second fact"


async def test_add_strips_and_rejects_empty(store):
    with pytest.raises(MemoryStoreError):
        await store.async_add("   ")


async def test_add_respects_cap(store):
    await store.async_add("x" * 150)
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_add("y" * 60)
    # Failed write left the file untouched
    assert await store.async_read() == "x" * 150


async def test_replace_exact_match(store):
    await store.async_add("Janet wakes on the word Janet")
    result = await store.async_replace(
        "the word Janet", "a trained wake word"
    )
    assert "a trained wake word" in result
    assert await store.async_read() == result


async def test_replace_not_found(store):
    await store.async_add("something")
    with pytest.raises(MemoryStoreError, match="not found"):
        await store.async_replace("missing text", "new text")


async def test_replace_ambiguous(store):
    await store.async_add("same text")
    await store.async_add("same text again contains same text")
    with pytest.raises(MemoryStoreError, match="multiple"):
        await store.async_replace("same text", "whatever")


async def test_replace_respects_cap(store):
    await store.async_add("short")
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_replace("short", "z" * 250)


async def test_remove_entry(store):
    await store.async_add("keep me")
    await store.async_add("drop me")
    result = await store.async_remove("drop me")
    assert result == "keep me"
    assert await store.async_read() == "keep me"


async def test_remove_last_entry_leaves_empty(store):
    await store.async_add("only fact")
    result = await store.async_remove("only fact")
    assert result == ""


async def test_remove_reflow_leaves_no_empty_entries(store):
    await store.async_add("a")
    await store.async_add("b")
    await store.async_add("c")
    await store.async_remove("b")
    content = await store.async_read()
    assert content == f"a{ENTRY_SEPARATOR}c"
    assert ENTRY_SEPARATOR + ENTRY_SEPARATOR not in content


async def test_atomic_write_survives(tmp_path):
    store = MemoryStore(tmp_path / "MEMORY.md", max_chars=1000)
    await store.async_add("durable")
    # No stray temp files left behind
    assert [p.name for p in (tmp_path).iterdir()] == ["MEMORY.md"]


async def test_set_replaces_contents_and_reflows(store):
    await store.async_add("old")
    result = await store.async_set(
        f"new entry one{ENTRY_SEPARATOR}  new entry two  "
    )
    assert await store.async_read() == f"new entry one{ENTRY_SEPARATOR}new entry two"


async def test_set_respects_cap(store):
    with pytest.raises(MemoryStoreError, match="Memory is full"):
        await store.async_set("x" * 201)


async def test_set_splits_plain_lines_into_entries(store):
    await store.async_set(
        "first fact\n\n  second fact  \n\t\nthird fact"
    )
    assert await store.async_read() == (
        f"first fact{ENTRY_SEPARATOR}second fact{ENTRY_SEPARATOR}third fact"
    )


async def test_set_marker_wins_over_line_splitting(store):
    await store.async_set(f"one § two\nthree")
    # § present: the newline inside the second entry is kept as one entry
    assert await store.async_read() == f"one § two\nthree".replace(" § ", ENTRY_SEPARATOR)


async def test_set_drops_control_characters(store):
    await store.async_set("fact\x00with\x01controls\r\nnext line")
    assert await store.async_read() == f"factwithcontrols{ENTRY_SEPARATOR}next line"


async def test_mutation_hooks_fire(store):
    fired = []
    store.on_change = lambda: fired.append(1)
    await store.async_add("fact")
    await store.async_set("rewritten")
    await store.async_clear()
    assert len(fired) == 3
