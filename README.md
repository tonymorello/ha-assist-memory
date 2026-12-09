# ha-assist-memory

Per-agent long-term memory for Home Assistant assistants — modeled on the
Hermes Agent memory system: a plain markdown file, always injected into the
system prompt, mutated through small tools, under a hard character cap.

No database, no embeddings, no retrieval. Memory that matters is small enough
to carry at all times; memory too large to carry is not worth carrying.

## How it works

Add the integration **once**. It registers, for every conversation agent, two
API instances backed by the same file at `<config>/memory/<agent>/MEMORY.md`
— named after the agent, created automatically, kept in sync with the entity
registry (added, removed, renamed agents are handled):

| Instance id | UI name | What it gives the agent |
| --- | --- | --- |
| `memory_<agent>` | **Memory (agent)** | Injects the memory file into the agent's system prompt. No tools — read-only memory. |
| `memory_<agent>_write` | **Memory write (agent)** | Exposes the write tools. Injects nothing. |

Home Assistant core appends an API instance's `api_prompt` to the system
prompt of any conversation agent that selects it — so injection happens on
**every turn**, without the conversation integration doing anything special.

Selection happens **in each conversation agent's own settings**, not in this
integration:

- Select **Memory (agent)** only → remembers, cannot write.
- Select **Memory write (agent)** only → can write, sees no memory section.
- Select **both** → full read-write memory. The instances compose: each
  contributes only what the other lacks, so the memory block never appears
  twice.

Scoping is structural: an agent touches a memory only if its own
configuration selects its instance. There is no bleeding over between agents.

- **Storage**: `<config>/memory/<agent>/MEMORY.md`, named after the agent,
  created on first write. Entries separated by `§`, written atomically
  (temp file + rename), serialized with a lock.
- **Cap**: hard character limit per file (default 5000, adjustable in the
  integration's options). Checked on the final state of every write — an
  overflowing write fails and tells the agent to consolidate in one
  operation. Nothing is ever silently truncated.
- **Injection**: when the file is non-empty, the agent's prompt gets the
  contents under a framing header plus a usage line
  (`[Memory usage: 1240/5000 characters]`) so a crowded memory is visible and
  actionable.
- **Tools** (via the write instance):
  - `memory_add(content)` — append a durable fact.
  - `memory_replace(old_text, new_text)` — exact-match replacement of one entry.
  - `memory_remove(old_text)` — delete one entry.
  All report current usage after each mutation.

## Setup

1. Install (copy `custom_components/ha_assist_memory` into your Home
   Assistant config directory), restart.
2. Add the **Assist Memory** integration — one entry, no per-agent config.
3. In each assistant's configuration, select its instances in the **LLM
   APIs** field: **Memory (agent)** for read-only, **Memory write (agent)**
   for tools, both for full memory (recommended for capable models).
4. The agent now begins every turn knowing what you put in its memory, and —
   if you selected the write instance — can update it when it learns
   something durable.

## Notes

- Write facts as short declarative statements ("User prefers concise
  answers"), not instructions to the assistant. Imperative phrasing reads as
  a standing directive in future turns.
- The cap is the feature: it forces curation. When the memory fills, the
  agent must merge or drop entries to add anything new.
- A `USERS.md` counterpart (who the user is, separate from operational
  notes) may come later; the scope model already supports it.

## License

MIT
