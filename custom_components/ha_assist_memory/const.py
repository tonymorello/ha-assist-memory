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

EVENT_MEMORY_UPDATED = "ha_assist_memory_updated"

# The human-facing surface mirrors the agent's tools: read the bank, then add,
# edit or delete one entry. Every write names the bank, and names the entry by
# the same id the agent cites.
SERVICE_LIST = "list"
SERVICE_ADD = "add"
SERVICE_UPDATE = "update"
SERVICE_REMOVE = "remove"
SERVICE_SET = "set"

CONF_BANK_ID = "memory_bank_id"
CONF_ENTRY_ID = "memory_id"
CONF_CONTENT = "content"
CONF_TEXT = "text"
