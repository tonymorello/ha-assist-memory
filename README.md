# ha-assist-memory

Per-agent long-term memory for Home Assistant assistants — modeled on the
Hermes Agent memory system: a plain markdown file, always injected into the
system prompt, mutated through small tools, under a hard character cap.

No database, no embeddings, no retrieval. Memory that matters is small enough
to carry at all times; memory too large to carry is not worth carrying.

## How it works

Each config entry is one **memory scope** (one agent). The entry registers an
`llm.API` instance (`memory_<name>`); Home Assistant core appends its
`api_prompt` to the system prompt of any conversation agent that selects the
instance — so the memory is injected on **every turn**, automatically, without
the conversation integration doing anything special.

Scoping is structural: an agent sees a memory only if its own configuration
selects that memory instance. There is no bleeding over between agents.

- **Storage**: `<config>/memory/<scope>/MEMORY.md`. Entries separated by `§`,
  written atomically (temp file + rename), serialized with a lock.
- **Cap**: hard character limit per scope (default 5000). Checked on the final
  state of every write — an overflowing write fails and tells the agent to
  consolidate in one operation. Nothing is ever silently truncated.
- **Injection**: when the file is non-empty, the agent's prompt gets the
  contents under a framing header plus a usage line
  (`[Memory usage: 1240/5000 characters]`) so a crowded memory is visible and
  actionable.
- **Tools (opt-in)**: when enabled, the agent gets three write tools:
  - `memory_add(content)` — append a durable fact.
  - `memory_replace(old_text, new_text)` — exact-match replacement of one entry.
  - `memory_remove(old_text)` — delete one entry.
  Without the toggle, the agent gets the memory read-only.

## Setup

1. Install (copy `custom_components/ha_assist_memory` into your Home
   Assistant config directory), restart.
2. Add the integration — one entry per assistant, with a name, a character
   cap, and whether the write tools are exposed.
3. In your conversation agent's configuration, add the memory API instance
   `memory_<name>` to its LLM API list (alongside `assist` etc., if your
   conversation integration supports multiple API instances).
4. The agent now begins every turn knowing what you put in its memory, and —
   if tools are on — can update it when it learns something durable.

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
