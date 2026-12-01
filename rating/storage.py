"""Map rating records onto the bot's existing queue table or a dedicated table."""

RATING_PARTITION_PREFIX = "RATING#"


def storage_target(environment, table_name=None):
    dedicated_table = table_name or environment.get("RATING_TABLE")
    if dedicated_table:
        return dedicated_table, "record_id"
    queue_table = "QueueTableProd" if environment.get("BOT_ENV") == "PROD" else "QueueTable"
    return queue_table, "queue_id"


def queue_storage_key(guild_id, record_id):
    # Discord guild IDs are numeric. A distinct partition isolates ratings even
    # when an ordinary queue has the exact same name as a receipt or snapshot.
    return {"guild_id": RATING_PARTITION_PREFIX + guild_id, "queue_id": record_id}


def queue_storage_item(item):
    stored = dict(item)
    guild_id = stored.pop("guild_id")
    record_id = stored.pop("record_id")
    if "queue_id" in stored:
        stored["source_queue_id"] = stored.pop("queue_id")
    stored.update(queue_storage_key(guild_id, record_id))
    return stored


def queue_logical_item(item):
    guild_id = item.get("guild_id", "")
    if not guild_id.startswith(RATING_PARTITION_PREFIX):
        raise ValueError("Expected a queue-table rating record")
    logical = dict(item)
    logical["guild_id"] = guild_id[len(RATING_PARTITION_PREFIX):]
    logical["record_id"] = logical.pop("queue_id")
    if "source_queue_id" in logical:
        logical["queue_id"] = logical.pop("source_queue_id")
    return logical
