"""Constants for the Assist Memory integration."""

DOMAIN = "ha_assist_memory"

CONF_MAX_CHARS = "max_chars"
DEFAULT_MAX_CHARS = 5000

SUBENTRY_TYPE_BANK = "memory_bank"
CONF_BOUND_ID = "agent_registry_id"
CONF_AGENT_ENTITY_ID = "agent_entity_id"
CONF_STORAGE_KEY = "storage_key"

MEMORY_DIR_NAME = "memory"
MEMORY_FILENAME = "MEMORY.md"
ENTRY_SEPARATOR = "\n§\n"
CONTENT_FIELD = "content"

EVENT_MEMORY_UPDATED = "ha_assist_memory_updated"
SERVICE_CLEAR = "clear"
SERVICE_SET = "set"
