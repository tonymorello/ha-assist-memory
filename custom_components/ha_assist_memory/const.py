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
SERVICE_SET = "set"
