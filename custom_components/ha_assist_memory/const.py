"""Constants for the Assist Memory integration."""

DOMAIN = "ha_assist_memory"

CONF_MAX_CHARS = "max_chars"
DEFAULT_MAX_CHARS = 5000

SUBENTRY_TYPE_BANK = "memory_bank"
CONF_BOUND_ID = "agent_registry_id"
CONF_AGENT_ENTITY_ID = "agent_entity_id"

# Memories are a list of objects, not free text. Ids are short random tokens,
# unique across the config entry:
# [{"id": "7f3k9q", "text": "...", "created": "...", "updated": "..."}]
CONF_MEMORIES = "memories"
ENTRY_ID = "id"
ENTRY_TEXT = "text"
ENTRY_CREATED = "created"
ENTRY_UPDATED = "updated"

# Only read once, to upgrade a bank written before memories were structured.
LEGACY_CONTENT_FIELD = "content"

# Accepted when a human supplies several entries as text (the set service).
ENTRY_SEPARATOR = "§"

# What a bank is. Operational is injected into every prompt, as it has always
# been; knowledge is kept out of the prompt and found on demand by keyword
# search. Type changes what is injected and nothing else — the entries, their
# ids, the cap and the edit paths are identical either way, so a bank can be
# re-typed without its contents changing meaning.
CONF_BANK_TYPE = "bank_type"
BANK_TYPE_OPERATIONAL = "operational"
BANK_TYPE_KNOWLEDGE = "knowledge"
DEFAULT_BANK_TYPE = BANK_TYPE_OPERATIONAL

# A search answer is deliberately short: returning the whole bank would be the
# injection we just turned off. Tokens below this length are noise.
SEARCH_RESULT_LIMIT = 5
SEARCH_TOKEN_MIN = 2

EVENT_MEMORY_UPDATED = "ha_assist_memory_updated"

# The human-facing surface mirrors the agent's tools: read the bank, then add,
# edit or delete one entry. Every write names the bank, and names the entry by
# the same id the agent cites.
SERVICE_LIST = "list"
SERVICE_SEARCH = "search"
SERVICE_MOVE = "move"
SERVICE_ADD = "add"
SERVICE_UPDATE = "update"
SERVICE_REMOVE = "remove"
SERVICE_SET = "set"

CONF_BANK_ID = "memory_bank_id"
CONF_ENTRY_ID = "memory_id"
CONF_CONTENT = "content"
CONF_TEXT = "text"
CONF_QUERY = "query"

# A one-line note on what belongs in a bank, written by its owner and shown to
# the agent so it can choose where a fact goes. Deliberately short: it is a
# routing hint, not memory, and it is paid for on every prompt.
CONF_DESCRIPTION = "description"
MAX_BANK_DESCRIPTION = 200

# A move names where the entry is and where it goes; one field per bank, so a
# call can't be read two ways.
CONF_TARGET_BANK_ID = "target_memory_bank_id"
