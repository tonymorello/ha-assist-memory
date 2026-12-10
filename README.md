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
calling agent is matched to its assigned bank and served that bank's
content:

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
conversation integration never breaks the link. **Deleting a bank deletes
its memory** — the content lives in the bank itself and goes with it
(nightly backups are the recovery path). Agents with the API selected but
no bank get tools that explain how to add one; providers that don't pass an
entity identity get no memory.

- **Storage**: the memory content is a field of the bank subentry — HA's
  own config storage is the record, included in core backups. No separate
  files. Entries are separated by `§`; mutations are serialized with a
  lock and validated before the subentry is updated.
- **Cap**: hard character limit per bank (default 5000, adjustable in the
  integration's options). Checked on the final state of every write — an
  overflowing write fails and tells the agent to consolidate in one
  operation. Nothing is ever silently truncated.
- **Injection**: an agent with a bank always gets a framing header. With
  content it is followed by the entries and a usage line
  (`[Memory usage: 1240/5000 characters]`) so a crowded memory is visible and
  actionable; an empty bank is introduced as empty, so the tools never arrive
  without context. An agent with no bank gets no prompt at all.
- **Tools** (available whenever memory is selected):
  - `memory_add(content)` — append a durable fact.
  - `memory_replace(old_text, new_text)` — exact-match replacement of one entry.
  - `memory_remove(old_text)` — delete one entry.
  All report current usage after each mutation.

## Setup

1. Install (copy `custom_components/ha_assist_memory` into your Home
   Assistant config directory), restart. Home Assistant 2026.12 or newer:
   agent identity comes from `llm_context.agent_id`, and banks are config
   subentries.
2. Add the **Assist Memory** integration — one entry.
3. Click **Add memory bank**: name it and pick the assistant it belongs to.
4. In that assistant's configuration, select **Memory Management** in the
   **LLM APIs** field to enable its memory. Leave it unselected to keep the
   agent memoryless.
5. The agent now begins every turn knowing what you put in its bank, and
   can update it when it learns something durable.

## Observability

- **Bank entities**: every memory bank gets its own device and sensor entity
  at creation, grouped under the bank in the UI. The state is the percentage
  of the character cap in use; `used_chars`, `max_chars`, `entries`, and the
  full `content` ride as attributes. Entities refresh on every mutation and
  disappear with the bank. State changes fire ordinary `state_changed`
  events, so automations can react to memory edits
- **Editing**: the bank's settings dialog (gear → Edit) opens a two-step flow —
  re-bind the agent, then edit the memory **prefilled with its current
  content**. Config-flow forms can prefill; service dialogs structurally
  cannot (schemas are static), so the human edit path lives here.
- **Services**: `ha_assist_memory.set` replaces a bank's contents — the
  automation path. It offers a dropdown of the existing banks (kept live by
  re-registering when banks change) and a multiline content field. Human
  input is normalized: one fact per line (no need to type the `§` marker),
  or use `§` explicitly; empty lines and control characters are dropped. The
  same atomic write and cap apply as to the agent's tools. (No `clear`
  service: deleting a bank deletes its memory.) `set` is destructive — core
  backups are the recovery surface.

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
