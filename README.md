# Assist Memory

[![Add this integration via HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=tonymorello&repository=ha-assist-memory&category=integration)
[![Open your Home Assistant instance and start setting up the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ha_assist_memory)

Long-term memory for Home Assistant conversation assistants, stored in Home
Assistant's own configuration.

Each assistant gets one or more **memory banks**. An **operational** bank is
injected into that assistant's system prompt on every turn; a **knowledge** bank
is never injected — the assistant only learns it exists and reads it on demand.
The assistant can update its own memory through tools, and you can edit the same
entries through services.

There is no database, no embeddings service, and no separate file to back up.
Memory is small by design: a hard character cap per bank is what forces curation,
and keyword search is what makes a lookup explainable — *these entries contained
these words* — where a similarity score is not.

**Requires Home Assistant 2026.12 or newer.**

## What you get

- Memory per assistant, kept in the bank itself — Home Assistant's config
  storage is the record, so core backups cover it.
- Injection on every turn, without anything special in the conversation
  integration: the memory is served as an LLM API instance.
- Two bank types: always-in-prompt, and searchable-on-demand.
- Six tools for the assistant and seven services for you, addressing the same
  entries by the same ids.
- A usage sensor per bank, plus `state_changed` events you can automate on.
- Hard caps that fail loudly instead of truncating, and ids that never get
  reused.

## Install

**Via HACS:** the first badge opens this integration in your own instance's
HACS — on a fresh instance it adds it as a custom repository of type
Integration first. Click **Install**, then **restart Home Assistant**; the
config flow opens on its own afterwards.

**Manually:** copy `custom_components/ha_assist_memory` into your Home
Assistant config directory and restart.

## Set up

1. **Settings → Devices & Services → Add Integration → Assist Memory.** One
   entry is enough; it registers a single API instance called
   **Memory Management**.
2. **Add memory bank** (on the integration page). The dialog asks for:
   - **Memory bank name** — the name the assistant uses to write to this bank.
     Names must be unique.
   - **Assigned assistant** — the conversation agent this bank belongs to.
   - **Bank type** — *Operational — shown in every prompt*, or *Knowledge —
     searched on demand*.
   - **Maximum characters** — default 5000, allowed 200–200000.
   - **What belongs here** — optional one-line note, up to 200 characters. The
     assistant is shown this note wherever the bank is named, and it is what
     lets the assistant decide which bank a fact belongs in. A name like
     "Household" alone is a guess; a note is a decision.
3. **In that assistant's own settings**, where it chooses its language model,
   select **Memory Management**. That enables both the injection and the tools;
   leave it unselected and the agent is exactly as it was. Where that field
   lives depends on the provider integration that created the assistant — only
   providers that support API instances offer it.
4. Say something durable to the assistant. It can store it; you can read it with
   the `list` service or on the bank's sensor entity.

An assistant can hold several banks — a personal one and a shared household one,
say. They are merged into one prompt as separate sections; each keeps its own
type, size, and description. Assignments are stored by the agent's immutable
registry id, so renaming the agent, the bank, or moving the agent to a different
conversation integration does not break the link.

## What the assistant sees

This is the prompt a two-bank assistant receives (an operational bank with two
entries, a knowledge bank with two):

```text
# Long-term memory

Your memory banks are listed below. Facts already stored are shown for the banks
that hold them; treat them as known context, valid unless corrected or removed
with the memory tools. Keep memory to short declarative facts worth remembering
across conversations — not moods, not one-off details. Each entry is addressed by
the id in brackets, used with memory_update and memory_remove; memory_add names
the bank to write to, and memory_move relocates an entry between banks. Write a
fact where it belongs: a bank's description says what belongs in it, and a bank
marked empty is yours to fill — not the nearest bank that happens to have room.

## Bank: Notebook
What belongs here: Tony's own preferences and how to work with him
- [akb46g] Tony prefers short answers over explanations.
- [qk2m6h] Il dubbio sceglie sempre per il no.
[Usage: 81/5000 characters]

## Knowledge banks (not shown)
- "Household" (2 entries) — How the household is run and its members
These hold facts worth having but not carrying in every turn. Read one bank in
full with memory_list(bank="<name>"), or find specific facts with
memory_search(query). The ids either returns address entries exactly as the ones
above do.
```

Notes on that text:

- Only operational content is injected. Knowledge entries are never in the prompt;
  their names, counts, and descriptions are.
- Every bank is listed, including an empty one — an assistant that has never
  heard of a bank will never write to it.
- Usage is shown per bank so a crowded memory is visible and actionable.
- An assistant with no bank gets an empty prompt and no memory at all.

## The assistant's tools

| Tool | Arguments | Does |
| --- | --- | --- |
| `memory_add` | `content`, `bank` | Appends a fact to a named bank. |
| `memory_update` | `entry_id`, `text` | Rewrites one entry by its id. |
| `memory_remove` | `entry_id` | Deletes one entry by its id. |
| `memory_search` | `query`, optional `bank` | Keyword search; returns matching entries with their ids and banks. |
| `memory_list` | optional `bank` | Every entry of one bank, or of all of them. |
| `memory_move` | `entry_id`, `bank` | Moves an entry to another bank, keeping its id. |

- Tools take the bank **name** — the only bank identifier the assistant ever
  sees. Wrong name gets an answer listing the banks it does have.
- Naming the destination is required for `memory_add`; guessing which subject a
  fact belongs to is a silent mistake.
- `memory_move` is how a fact is promoted or retired: moving it into an
  operational bank puts it in every prompt, moving it out leaves it searchable.
  The id travels, because a conversation may already cite it.
- Search matches any query word (case-insensitive, words shorter than two
  characters dropped), ranks by how many words an entry contains, caps results at
  five, and keeps ties in storage order — the same query gives the same answer.

## Your services

The services mirror the tools, so you and the assistant address the same entries
the same way. Services name banks by **subentry id** (`memory_bank_id`), because
those come from automations and the Actions dialog.

| Service | Fields | Returns |
| --- | --- | --- |
| `list` | `memory_bank_id` | `entry_count`, `used_chars`, `max_chars`, and every entry with its id, text, and timestamps. |
| `search` | `query`, optional `memory_bank_id` | `match_count` and the matching entries. |
| `add` | `memory_bank_id`, `content` | The new entry and its id, plus the bank's usage. |
| `update` | `memory_bank_id`, `memory_id`, `text` | The edited entry and the bank's usage. |
| `remove` | `memory_bank_id`, `memory_id` | The removed id and what remains: entry count and usage. |
| `set` | `memory_bank_id`, `content` | Replaces a whole bank in one call. |
| `move` | `memory_bank_id`, `memory_id`, `target_memory_bank_id` | The moved entry, the two banks, and the destination's usage. |

The Actions dialog renders these as form fields — a bank dropdown, a fact picker,
a multiline text box — because Home Assistant builds that form from the service
*description*, not from the schema that validates the call. Field widgets are
declared in `services.yaml`, and the live dropdown options are injected at setup
with `async_set_service_schema`. Options are rebuilt whenever banks or entries
change, including entries the assistant writes, so the human surface never falls
behind the memory. `memory_id` also accepts a typed id, so output from `list` is
usable directly. Write services report their result when you ask for one
(`response_variable` in an automation); `list` always answers.

`set` is for automations that rewrite a whole bank. One fact per line is enough;
the section marker `§` works too. Empty lines and control characters are dropped,
and `set` is destructive — your backups are the recovery surface. (There is no
`clear` service: deleting a bank deletes its memory.)

## Watching a bank

Each bank has its own device and sensor entity. The state is the percentage of
its character cap in use; attributes carry `used_chars`, `max_chars`,
`bank_type`, `description`, `entries` (a count), and the rendered `content`. Entities
refresh on every write and disappear with the bank. Ordinary `state_changed`
events fire, so an automation can react to a memory edit — or to a bank that is
approaching its cap.

## Rules that hold

- **Nothing is silently truncated.** The cap is checked on the final state of
  every write. A write that would overflow fails and asks for consolidation in
  one operation instead of dropping text. The cap budgets the memory text, not
  the markup around it.
- **Ids are random six-character tokens and never reused.** The alphabet leaves
  out look-alike characters (no `0`, `O`, `1`, `l`, `i`), because a person may
  have to type one. There is no counter to keep in sync, and an id that is gone
  stays gone, so an old reference in a conversation cannot quietly point at a
  different fact.
- **Entries are addressed by id, not by matching their text**, so an edit cannot
  hit the wrong fact. Services check the bank *and* the id together: naming the
  wrong bank says so, and lists what that bank does hold.
- **Type changes what is injected, nothing else.** Entries, ids, caps, tools, and
  services behave identically either way — including search, which reads every
  bank whatever its type.
- **Writes are serialized and validated before the config is updated.** Moving
  between banks writes the destination first, so a full destination fails with
  the source intact.
- **Bank content lives in the bank**, so deleting the bank deletes its memory.
  Nightly Home Assistant backups are the recovery path.

## Writing good memories

Store short declarative facts — `The user prefers short answers` — not
instructions to the assistant. `Always answer briefly` reads as a standing directive in every
future turn. Facts worth keeping across conversations belong here; moods and
one-off details do not. The cap is the point: when a bank fills, something has to
be merged or dropped before anything new goes in.

## Troubleshooting

- **The assistant says it has no memory.** It needs two things: a bank assigned
  to it, and **Memory Management** selected in *its own* LLM API settings.
- **The assistant writes to the wrong bank.** Add a "What belongs here" note to
  each bank; that note is the only thing distinguishing them.
- **A write failed with "Memory is full".** Consolidate in one call: shorten or
  remove entries and include the new content together.
- **The Actions dialog shows a raw YAML box** instead of form fields. Home
  Assistant builds that form from `services.yaml`; an incomplete copy of the
  component directory is the usual cause.
- **An agent served by a provider that does not pass an agent identity** gets no
  memory: banks are matched to the assistant, not to the provider.

## Development

`DESIGN.md` records why the system is shaped this way — the alternatives that
were rejected and the invariants that must hold. Tests run against the same
Home Assistant version the integration requires:

```bash
uv venv .venv && uv pip install homeassistant==2026.12.1 pytest pytest-asyncio
.venv/bin/python -m pytest -q
```

`tests/test_readme.py` reads this file as data and checks it against the code:
every tool argument, service field, sensor attribute, dialog label, limit, and
the example prompt. Documentation that drifts from the integration fails CI.

## License

MIT.
