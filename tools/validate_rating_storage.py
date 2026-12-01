"""Validate an AWS describe-table response before any Lambda deployment changes.

No AWS connection or mutation: the workflow supplies the read-only CLI response.
"""
import argparse
import json
from pathlib import Path


def validate_table_description(description, sort_key="record_id"):
    table = description.get("Table", {})
    if table.get("TableStatus") != "ACTIVE":
        raise ValueError("Rating table must exist and be ACTIVE before deployment")
    keys = {key["AttributeName"]: key["KeyType"] for key in table.get("KeySchema", [])}
    if keys != {"guild_id": "HASH", sort_key: "RANGE"}:
        raise ValueError(f"Rating storage needs guild_id HASH and {sort_key} RANGE keys")
    types = {item["AttributeName"]: item["AttributeType"] for item in table.get("AttributeDefinitions", [])}
    if any(types.get(key) != "S" for key in keys):
        raise ValueError("Both rating table keys must have String (S) type")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("description", help="AWS dynamodb describe-table JSON file")
    parser.add_argument("--sort-key", choices=("record_id", "queue_id"), default="record_id")
    args = parser.parse_args()
    try:
        validate_table_description(json.loads(Path(args.description).read_text(encoding="utf-8")), args.sort_key)
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(f"Rating storage is ready: ACTIVE, guild_id (S), {args.sort_key} (S).")


if __name__ == "__main__":
    main()
