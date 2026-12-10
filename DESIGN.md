# Design notes

The README says what the integration does. This records why it is shaped this
way, including the alternatives that were considered and rejected — so that a
later change doesn't rediscover them.

## The premise

Long-term memory for an assistant is a small list of facts, kept in context all
the time, that the assistant is allowed to edit. That is the whole model, and it
comes from the Hermes Agent memory system: a capped file of declarative notes
injected into every prompt, mutated by a few tools.

Two things follow from it:

- **A cap is the design, not a limitation.** Without one, memory grows into a
  transcript and the assistant starts retrieving instead of knowing. With one, a
  full bank forces a merge or a deletion before anything new can be stored.
- **Retrieval is for what shouldn't be in context.** Some facts are worth
  having but not worth carrying every turn, so they live in a *knowledge* bank
  that the assistant knows about and reads on demand.

## No database, no embeddings

Nothing here needs a service, a vector store, or a migration. Facts are stored in
Home Assistant's own config storage, which is already backed up, already backed by
an entity registry, and already covered by the UI's config-entry model. An embedding index would add a moving part, a place to be stale, and a score nobody
can explain to a person: *these entries contained these words* is a checkable
answer.

Keyword matching is deliberately simple and deterministic — split on whitespace,
drop words shorter than two characters, match any word, rank by how many words an
entry contains, break ties by storage order, cap at five results. The same query
gives the same answer, and "why did this come back" is answerable from the entry
text alone.

## Banks are config subentries, and content lives inside them

A bank is a config subentry, and its entries are a list on that subentry:

```json
{"id": "qk2m6h", "text": "…", "created": "…", "updated": "…"}
```

This is the decision everything else depends on. Content in the bank means
deleting the bank deletes its memory (no orphaned data, no cleanup service), and
core backups cover it. It also means there is exactly one place to be right about
a fact — no side file that can drift from what the UI shows.

The alternative was a separate JSON store in the config directory. It would have
made backups conditional on a custom path, and given every bank a second identity
to keep in sync with its subentry. Rejected.

There is no migration logic. A bank written by an older version without a
`bank_type` reads as operational, and one without a `description` reads as empty.
Adding a field to a bank costs nothing and rewrites nothing.

## One API instance, all-or-nothing

Home Assistant core appends an `LLMAPIInstance.api_prompt` to the system prompt of
any conversation agent that selects that instance. So one instance named
**Memory Management** is registered once, and at each turn the calling agent is
matched to the banks assigned to it.

Selection is all-or-nothing by design: enabling the instance gives an agent both
its memory and its tools, and not selecting it leaves the agent untouched. A
per-bank instance would put the wiring burden on every agent and make "this agent
has no memory" ambiguous.

Agent identity comes from `llm_context.agent_id` (Home Assistant 2026.12+), and
assignment is stored as the agent's **immutable entity-registry id**, never its
entity id. Entity ids change when an agent is renamed or replaced; the registry id
does not. Providers that don't pass an agent identity get no memory rather than a
guess.

## Two types, one meaning

Type controls exactly one thing: whether the bank's content is injected.
Everything else — entries, ids, caps, tools, services, search — behaves the same
either way. Search reads every bank whatever its type, because a bank's type
decides what is *shown*, not what *exists*.

A type change is therefore free: it moves entries out of the prompt or into it,
and rewrites nothing.

## The prompt

Several banks bound to one agent become one prompt with one section per bank.
Merging, rather than one bank shadowing another, is what lets a personal bank and
a shared household bank coexist.

Rules the prompt follows, each of which came from something an agent got wrong:

- **Every bound bank is introduced, empty ones marked empty.** A bank an agent
  has never heard of is a bank it will never write to. Marking is per bank: a
  bank with content is never described as empty.
- **A bank can say what belongs in it.** A name is a word, and choosing between
  "household" and "work" on a word is guessing. The owner's note is shown
  wherever the bank is named — inside an injected section, beside a knowledge
  entry count, and for an empty bank, which is the clearest case. It is capped
  at 200 characters because it is paid for on every prompt.
- **A tool is stated once, not per bank.** Early versions repeated
  `memory_search`/`memory_list` on every knowledge line; the same instruction
  copied N times reads as noise. Lines carry a name and a count; the two read
  paths are stated once below the list.
- **Advice appears only when it applies.** The header's routing sentence is
  present only if some bank has a description or is empty.

The test guard for that last pair of rules is a count over the whole prompt
(`prompt.count("memory_list(") == 1`), which catches the repetition class rather
than one phrasing.

## Ids, names, and the boundary between them

Entry ids are random six-character tokens from `[2-9a-z]`, unique across the whole
config entry. A sequence counter (`m1`, `m2`, …) would need to stay in sync with
storage, and a reused id lets an old reference in a conversation silently point at
a different fact. A token that is gone stays gone.

Bank **names** are what the assistant uses; bank **subentry ids** are what you
use. That asymmetry is deliberate: the name is the only bank identifier the
assistant ever sees in its prompt, and ids come from automations and the Actions
dialog. Accepting ids in tools too would add a second spelling with no
beneficiary — the assistant has no source for an id. Names are unique because
`memory_add` takes one, and the dialog refuses a duplicate.

Wrong arguments fail with the available options rather than a guess: an unknown
bank name lists the banks that exist; an unknown entry id lists what that bank
holds. Services check the bank *and* the id together, so naming the wrong bank
says so instead of editing a similar fact somewhere else.

## Promotion is a move

Changing what an agent carries in every prompt is `memory_move`: relocate an
entry into or out of an operational bank. The id travels, because a conversation
may already cite it. A "promote" flag on an entry would have meant a second
concept — a setting that only matters for one type — and a dialog to change it.

The service names both banks in separate fields (`memory_bank_id`,
`target_memory_bank_id`) so a call can't be read two ways; the tool names only
the destination, since the entry id already identifies the source. Moving a
personal fact into a shared bank is a person's call, not the agent's — the agent
can do it too, and both paths are the same code.

## Writes

Config storage has no transaction across subentries, so moves are written
destination-first: a destination that cannot hold the entry fails with the source
intact, and a failed removal undoes the destination write by hand. Locks are taken
in bank-id order so two opposite moves can't deadlock.

Caps are checked against the **final state** of every write, and the cap budgets
the memory text, not the `- [id]` markup rendered around it. An overflowing write
fails with a message asking for consolidation in one call. Nothing is ever
silently truncated: half a fact stored is a wrong fact stored.

## Tool and service payloads name their numbers

`memory_list` used to return `count: 1` alongside
`"usage": "86/5000 characters used in 'Notebook'."` — and the assistant reported
"1 of 5000 characters used". No prompt wording fixes a payload that contradicts
it, so every number states what it counts: `entry_count`, `match_count`,
`used_chars`/`max_chars`, and a usage sentence naming both quantities
(`"'Household': 0 entries, 0 of 5000 characters used."`). The tool and service
descriptions say so too, because that text is what a model reads before
interpreting a field.

## Human editing is services

Editing went through two rejected attempts:

- **A `todo`-domain entity per bank** — natural UI, but it invented a second
  representation of the same data and made the entity the authority on memory it
  wasn't. Rejected: "let's keep it simple."
- **Declaring selectors only in the Python service schema** — the Actions dialog
  then shows a raw YAML box. Home Assistant builds that form from
  `services.yaml` descriptions (`helpers/service.py`), and runtime options are
  injected with `async_set_service_schema`. So widgets live in `services.yaml`,
  and the dropdown options come from the same builders the validating schema
  uses, which means a picker and its validation cannot disagree. Options are
  rebuilt whenever banks or entries change — including entries the assistant
  writes — so the human surface never falls behind the memory.

There is no `clear` service: deleting a bank deletes its memory, and `set`
already covers replacing a whole bank.

## Observability

One sensor per bank, grouped under the bank's own device: the state is the
percentage of the cap in use, attributes carry the full content and counts. The
same list and the same cap are read as the prompt uses, so the percentage an
automation sees is the percentage the agent is about to hit. Writes fire ordinary
`state_changed` events.

## Rejected or deferred

- **`USERS.md`-style separate persona file.** Multiple banks on one agent already
  provide the separation, and an entry-level file would duplicate what each bank
  owns.
- **Silent truncation at the cap.** Rejected — a partial fact is a wrong fact.
- **Accepting bank ids in the assistant's tools.** Rejected as a second spelling
  with no beneficiary.
- **Per-bank LLM API instances.** Rejected; see above.
- **Storage migrations.** Not needed; new fields read as defaults.

## Home Assistant 2026.12 gotchas worth knowing

These cost real debugging time, and any flow work in this integration will meet
them again:

- **Form fields come from serialization, not validation.**
  `helpers/data_entry_flow.py` serializes the step schema with
  `probatio.codecs.fields.to_field_list(..., custom_serializer=cv.custom_serializer)`.
  Anything it can't serialize is an HTTP 500 ("Config flow could not be loaded").
  Under voluptuous-compat markers (`vol.Required`/`vol.Optional`) only bare types
  and selector objects serialize — `vol.Length(...)`, `str.strip`, and even
  `cv.string` all raise. A max-length text field therefore has to be plain `str`
  with the limit checked in the step handler. probatio-native markers do serialize
  validator chains, so mixing the two is the trap.
- **Suggested values are not attributes.** `add_suggested_values_to_schema` puts a
  prefill in the field marker's `description["suggested_value"]`. There is no
  `suggested_value` attribute to assert on.
- **Marker types aren't what you expect.** After `install_as_voluptuous`,
  `isinstance(x, vol.Required)` is False; check `type(key).__name__`.
- **`ToolResult.data` is a flat JSON object** (`helpers/llm.py`,
  `util/json.py`). `list[dict[str, str]]` is not assignable, so tool results are
  one level deep: each row carries its own `bank` rather than banks wrapping rows.
- **`services.yaml` is YAML, not JSON.** Parse it with `yaml.safe_load`.
- **The Actions form is driven by service descriptions**, never by the schema that
  validates the call.
