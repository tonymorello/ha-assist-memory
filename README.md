# ha-assist-memory

Per-agent long-term memory for Home Assistant assistants — modeled on the
Hermes Agent memory system: a short list of facts, always injected into the
system prompt, mutated through small tools, under a hard character cap.

No database, no embeddings. Memory that matters is small enough to carry at
all times — that is an **operational** bank, injected on every turn. Memory
worth having but not worth carrying is a **knowledge** bank: it stays out of
the prompt and is found on demand by keyword matching, which is explainable
("these entries contained these words") where an embedding score is not.

## How it works

Add the integration **once**, then add **memory banks**: each bank is a
subentry created with "Add memory bank" — a name, an assignment to a specific
assistant, a type, its own character cap, and an optional note about what
belongs in it. The integration registers a single API
instance, **"Memory Management"** — the same shape ha-ai-memory used. At each
turn the calling agent is matched to every bank assigned to it and served all
of them in one prompt:

| Instance id | UI name | What it gives the agent |
| --- | --- | --- |
| `memory` | **Memory Management** | Injects the agent's own memory into its system prompt AND exposes the write tools. |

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

One agent may hold several banks — a personal one and a shared one, say. They
are merged into a single prompt as labelled sections rather than one shadowing
the other, and `memory_add` requires the destination by name, because guessing
which subject a fact belongs to is a silent mistake.

- **Storage**: memories are a list of objects on the bank subentry —
  `{"id": "7f3k9q", "text": …, "created": …, "updated": …}`. HA's own config
  storage is the record, included in core backups; no separate files.
  Mutations are serialized with a lock and validated before the subentry is
  updated. Ids are short random tokens, unique across the whole entry: no
  counter to keep in sync, and an id that is gone stays gone, so an old
  reference in a conversation can never silently point at a different fact.
- **Cap**: hard character limit **per bank** (default 5000, set when the bank
  is created and editable in its own dialog). Checked on the final state of
  every write — an overflowing write fails and tells the agent to consolidate
  in one operation. Nothing is ever silently truncated. The cap budgets the
  memory text itself, not the `- [id]` markup we render around it.
- **Injection** (operational banks only): the prompt opens with a header that
  explains the sections and the ids. Each bank appears under its own name with
  a usage line (`[Usage: 1240/5000 characters]`) so a crowded memory is visible
  and actionable. An agent with no bank gets no prompt at all.
- **What belongs here** (optional): a sentence you write in the bank's dialog,
  shown to the agent wherever the bank is named — inside an injected section,
  or beside a knowledge bank's name and count. It is the only thing that tells
  an agent the difference between "household" and "work", so it is what makes
  choosing a destination a decision instead of a guess. Capped at 200
  characters — the dialog refuses a longer note rather than clipping it, because
  the note is paid for on every prompt.
- **Every bank is listed, empty ones as empty.** A bank the agent has never
  heard of is a bank it will never write to, so an empty bank is named and
  offered as somewhere to write rather than left out. The marking is per bank:
  a bank with content is never described as empty.
- **Knowledge banks** are never injected. Each one is *named* in the prompt —
  with its entry count, its description if it has one, or as empty and
  available to write to — because an agent that does not know a bank exists
  will neither look in it nor store anything there. How to read them is stated
  once below the list, not repeated on every line.

  Type is a view, not a rewrite. Changing it in the bank's dialog moves
  entries out of the prompt or into it; the entries, their ids, the cap, the
  tools and the services behave identically either way — including search,
  which reads every bank whatever its type.
- **Tools** (available whenever memory is selected):
  - `memory_add(content, bank)` — append a durable fact to a named bank.
  - `memory_update(entry_id, text)` — rewrite one entry by its id.
  - `memory_remove(entry_id)` — delete one entry by its id.
  - `memory_search(query, bank?)` — keyword search, returning matching entries
    with their ids and the bank each came from.
  - `memory_list(bank?)` — every entry of one bank, or of all of them. This is
    how a knowledge bank is reviewed rather than sampled, which is what makes
    consolidating or moving things out possible at all.
  - `memory_move(entry_id, bank)` — relocate an entry into another bank,
    keeping its id. Moving a fact into an operational bank promotes it into
    every prompt; moving it out leaves it searchable. Promotion is a move, not
    a setting, so nobody has to open a dialog to change what an agent carries.
  Entries are addressed by id, not by matching their text, so an edit can't
  quietly hit the wrong fact. The writes report current usage after each
  mutation.

  Matching is deliberately simple and deterministic: the query is split into
  words (case-insensitive, shorter than two characters dropped), an entry
  matches if it contains any of them, and it ranks by how many it contains.
  Ties keep storage order, so the same query gives the same answer. Results
  are capped at a few entries — a search that returns the whole bank is the
  injection that was just turned off.

## Setup

1. Install (copy `custom_components/ha_assist_memory` into your Home
   Assistant config directory), restart. Home Assistant 2026.12 or newer:
   agent identity comes from `llm_context.agent_id`, and banks are config
   subentries.
2. Add the **Assist Memory** integration — one entry.
3. Click **Add memory bank**: name it, pick the assistant it belongs to,
   choose its type (operational is the default), and set its character cap.
4. In that assistant's configuration, select **Memory Management** in the
   **LLM APIs** field to enable its memory. Leave it unselected to keep the
   agent memoryless.
5. The agent now begins every turn knowing what you put in its bank, and
   can update it when it learns something durable.

## Observability

- **Bank entities**: every memory bank gets its own device and sensor entity
  at creation, grouped under the bank in the UI. The state is the percentage
  of that bank's character cap in use; `used_chars`, `max_chars`, `bank_type`,
  `entries`, and the rendered `content` ride as attributes. Entities refresh on every
  mutation and disappear with the bank. State changes fire ordinary
  `state_changed` events, so automations can react to memory edits.
- **Editing**: the bank's settings dialog (gear → Edit) changes the bank — its
  name, its assigned assistant, its type, its cap — and not its contents. Contents are
  edited through the services below or the agent's tools; bank names must be
  unique within the integration because they are the argument `memory_add` takes.
- **Services** mirror the agent's tools, so a person and an assistant address
  the same entries the same way:
  - `list(memory_bank_id)` — the bank's entries with their ids, text and
    timestamps, plus `entry_count` and `used_chars`/`max_chars`. The two
    numbers are counted and named separately: an entry count sitting beside a
    character cap reads, to a model, like a character count. This is how you
    read an id.
  - `search(query, memory_bank_id?)` — the same keyword search the agent has,
    across every bank or one named bank, returning ids and their banks.
  - `move(memory_bank_id, memory_id, target_memory_bank_id)` — relocate an
    entry between banks, keeping its id. The destination can belong to a
    different assistant: promoting a personal fact into a shared bank is a
    person's call, not the agent's. The destination's cap applies, and a
    destination that cannot hold the fact fails with the source untouched.
  - `add(memory_bank_id, content)` — append one fact, returning the id it was
    given: the same id the assistant cites.
  - `update(memory_bank_id, memory_id, text)` — rewrite one entry; its id and
    creation date are kept.
  - `remove(memory_bank_id, memory_id)` — delete one entry, reporting what
    remains.
  - `set(memory_bank_id, content)` — replace a whole bank in one call, for
    automations. Human input is normalized: one fact per line (no need to type
    the `§` marker), or use `§` explicitly; empty lines and control characters
    are dropped. `set` is destructive — core backups are the recovery surface.
  Every service names its bank, and a write to a single entry names that entry
  by id; the pair is checked, so naming the wrong bank says so — and lists
  what that bank actually holds — instead of editing a fact somewhere else.
  The Actions dialog renders these as form fields — a bank dropdown, a fact
  picker, a multiline text box — because Home Assistant builds that form from
  the service *description*, not from the schema that validates the call: field
  widgets are declared in `services.yaml`, and the live dropdown options are
  injected at registration with `async_set_service_schema`. Declaring selectors
  only in the Python schema leaves the dialog with a raw YAML box. The options
  come from the same builders the schema uses, so a picker and its validation
  cannot disagree; the dropdowns are rebuilt whenever banks or entries change,
  including entries the agent writes, so the human surface never falls behind
  the memory. `memory_id` also accepts a typed id, so output from `list` is
  usable directly. `list` always answers; the write services report their result
  when the caller asks for a response (`response_variable` in an automation),
  which is how a script captures the id a new entry got. The same atomic write
  and cap apply as to the agent's tools: an overflowing write fails with the
  consolidation message instead of truncating. (No `clear` service: deleting a
  bank deletes its memory.)

## Notes

- Write facts as short declarative statements ("User prefers concise
  answers"), not instructions to the assistant. Imperative phrasing reads as
  a standing directive in future turns.
- The cap is the feature: it forces curation. When a bank fills, the
  agent must merge or drop entries to add anything new.
- A `USERS.md` counterpart (who the user is, separate from operational
  notes) may come later; several banks on one agent already provides the
  separation, and an entry-level dialog would only duplicate what each bank
  already owns.

## License

MIT
