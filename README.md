# ha-assist-memory

Per-agent long-term memory for Home Assistant assistants — modeled on the
Hermes Agent memory system: a plain markdown file, always injected into the
system prompt, mutated through small tools, under a hard character cap.

No database, no embeddings, no retrieval. Memory that matters is small enough
to carry at all times; memory too large to carry is not worth carrying.

## How it works

Add the integration **once**, then add **memory banks**: each bank is a
subentry created with "Add memory bank" — a name plus an assignment to a
specific assistant. The integration registers a single API instance,
**"Memory Management"** — the same shape ha-ai-memory used. At each turn the
calling agent is matched to its assigned bank and served that bank's file at
`<config>/memory/<bank>/MEMORY.md`:

| Instance id | UI name | What it gives the agent |
| --- | --- | --- |
| `memory` | **Memory Management** | Injects the agent's own memory file into its system prompt AND exposes the write tools. |

Home Assistant core appends an API instance's `api_prompt` to the system
prompt of any conversation agent that selects it — so injection happens on
**every turn**, without the conversation integration doing anything special.

Selection happens **in each conversation agent's own settings**, and it is
all-or-nothing: selecting **Memory Management** gives the agent its memory
(prompt + tools); not selecting it leaves the agent exactly as it was.

Bank assignment stores the agent's **immutable entity-registry id**, so
renaming the agent, renaming the bank, or moving the agent to a different
conversation integration never breaks the link — the bank's storage folder
is fixed at creation and independent of every label. **Deleting a bank
deletes its folder** (destructive — nightly backups are the recovery path);
if two banks happen to share a folder, only the last deletion removes it.
Agents with the API selected but no bank get tools that explain how to add
one; providers that don't pass an entity identity get no memory.

- **Storage**: `<config>/memory/<bank>/MEMORY.md`, named once at bank
  creation, created on first write. Entries separated by `§`, written
  atomically (temp file + rename), serialized with a lock.
- **Cap**: hard character limit per file (default 5000, adjustable in the
  integration's options). Checked on the final state of every write — an
  overflowing write fails and tells the agent to consolidate in one
  operation. Nothing is ever silently truncated.
- **Injection**: when the file is non-empty, the agent's prompt gets the
  contents under a framing header plus a usage line
  (`[Memory usage: 1240/5000 characters]`) so a crowded memory is visible and
  actionable.
- **Tools** (available whenever memory is selected):
  - `memory_add(content)` — append a durable fact.
  - `memory_replace(old_text, new_text)` — exact-match replacement of one entry.
  - `memory_remove(old_text)` — delete one entry.
  All report current usage after each mutation.

## Setup

1. Install (copy `custom_components/ha_assist_memory` into your Home
   Assistant config directory), restart.
2. Add the **Assist Memory** integration — one entry.
3. Click **Add memory bank**: name it (its folder is created from this name
   and never moves) and pick the assistant it belongs to.
4. In that assistant's configuration, select **Memory Management** in the
   **LLM APIs** field to enable its memory. Leave it unselected to keep the
   agent memoryless.
5. The agent now begins every turn knowing what you put in its bank, and
   can update it when it learns something durable.

## Observability

- **Sensors**: one diagnostic sensor per memory scope —
  `sensor.assist_memory_<scope>_memory_usage` shows the percentage of the
  character cap in use, with `used_chars`, `max_chars`, `entries`, and the
  full `content` as attributes. Sensors appear automatically when a scope
  gets its first write, refresh immediately on every mutation, and are
  removed again if the scope's directory disappears. State changes fire
  ordinary `state_changed` events, so automations can react to memory edits
  (e.g. notify when Janet's memory passes 80%).
- **Services**: `ha_assist_memory.clear` empties a memory bank, and
  `ha_assist_memory.set` replaces its contents — that's the human edit path,
  since HA entity *states* are hard-capped at 255 characters and can't hold a
  memory file (attributes can, but are read-only). Both services target a
  bank through a dropdown of your banks (kept current as banks change), not
  a typed folder name. Human input is normalized: one fact per line (no need
  to type the `§` marker), or use `§` explicitly; empty lines and control
  characters are dropped. Both services go through the same atomic write and
  cap as the agent's tools. `set` is destructive — the file itself is your
  backup surface.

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
