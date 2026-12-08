"""Lossless, analysis-friendly Discord archive generation."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import click

from ..db import MessageDB
from ..message_data import (
    derive_embed_field_rows,
    derive_embed_rows,
    derive_link_rows,
    derive_reaction_rows,
)
from ._output import emit_structured, structured_output_options


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    count = 0
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str))
            stream.write("\n")
            count += 1
        stream.flush()
        os.fsync(stream.fileno())
    return count


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> int:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        stream.flush()
        os.fsync(stream.fileno())
    return len(rows)


def _file_evidence(path: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return {"bytes": size, "sha256": digest.hexdigest()}


def _load_messages(db: MessageDB, target: str, target_kind: str) -> list[dict[str, Any]]:
    channel_ids = [target]
    if target_kind == "forum":
        channel_ids = [thread["thread_id"] for thread in db.list_threads(target)]
    if not channel_ids:
        return []
    placeholders = ", ".join("?" for _ in channel_ids)
    rows = db.conn.execute(
        f"""SELECT * FROM messages WHERE channel_id IN ({placeholders})
            ORDER BY timestamp, msg_id""",
        channel_ids,
    ).fetchall()
    messages = []
    for row in rows:
        message = dict(row)
        message["raw_json"] = (
            json.loads(message["raw_json"]) if message.get("raw_json") else None
        )
        messages.append(message)
    return messages


def _target_kind(db: MessageDB, target: str) -> str:
    state = db.get_sync_state(target)
    return state["target_kind"] if state else "channel"


def _attachment_scope(db: MessageDB, target: str, target_kind: str) -> list[dict]:
    if target_kind == "forum":
        return db.list_attachments(
            thread_ids=[thread["thread_id"] for thread in db.list_threads(target)]
        )
    return db.list_attachments(channel_id=target)


def _attachment_status(
    attachments: list[dict], output_root: Path, generation: Path
) -> tuple[bool, bool, list[str]]:
    portable = True
    valid = True
    failures = []
    root = output_root.resolve()
    for attachment in attachments:
        path_value = attachment.get("local_path")
        if attachment.get("download_status") != "downloaded" or not path_value:
            valid = False
            failures.append(f"attachment_not_downloaded:{attachment['attachment_id']}")
            continue
        path = Path(path_value)
        try:
            path.resolve().relative_to(root)
        except ValueError:
            portable = False
            valid = False
            failures.append(f"attachment_not_portable:{attachment['attachment_id']}")
            continue
        attachment["local_path"] = os.path.relpath(path.resolve(), generation.resolve())
        if not path.is_file():
            valid = False
            failures.append(f"attachment_missing:{attachment['attachment_id']}")
            continue
        evidence = _file_evidence(path)
        if (
            evidence["bytes"] != attachment.get("downloaded_bytes")
            or evidence["sha256"] != attachment.get("sha256")
        ):
            valid = False
            failures.append(f"attachment_mismatch:{attachment['attachment_id']}")
    return portable, valid, failures


def _target_synced(db: MessageDB, target_id: str) -> bool:
    """True when the full scan of one channel or thread reached both boundaries."""
    state = db.get_sync_state(target_id)
    if not (
        state
        and state["history_complete"]
        and state["last_synced_at"]
        and not state["last_error"]
    ):
        return False
    # A target with no messages has no newest ID to record; that is still complete.
    return bool(state["newest_message_id"]) or db.count(target_id) == 0


def _sync_complete(db: MessageDB, target: str, target_kind: str) -> bool:
    if target_kind != "forum":
        return _target_synced(db, target)
    forum_state = db.get_sync_state(target)
    if not forum_state or not forum_state["discovery_complete"]:
        return False
    threads = db.list_threads(target)
    return bool(threads) and all(_target_synced(db, thread["thread_id"]) for thread in threads)


@click.command("archive")
@click.argument("target")
@click.option("-o", "--output", "output_dir", required=True, type=click.Path(path_type=Path))
@structured_output_options
def archive_command(target: str, output_dir: Path, as_json: bool, as_yaml: bool):
    """Build an atomic local archive for a channel, thread, or Forum."""
    output_dir.mkdir(parents=True, exist_ok=True)
    generations = output_dir / "generations"
    generations.mkdir(exist_ok=True)
    generation_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + f"-{uuid.uuid4().hex[:8]}"
    generation = generations / generation_id
    generation.mkdir()

    with MessageDB() as db:
        target_kind = _target_kind(db, target)
        messages = _load_messages(db, target, target_kind)
        attachments = _attachment_scope(db, target, target_kind)
        threads = db.list_threads(target) if target_kind == "forum" else []
        sync_complete = _sync_complete(db, target, target_kind)

    raw_rows = [
        {
            "message_id": message["msg_id"],
            "guild_id": message.get("guild_id"),
            "channel_id": message["channel_id"],
            "channel_name": message.get("channel_name"),
            "timestamp": message["timestamp"],
            "raw_message": message["raw_json"],
        }
        for message in messages
    ]
    normalized_rows = [
        {key: value for key, value in message.items() if key != "raw_json"}
        for message in messages
    ]
    usable_messages = [message for message in messages if message["raw_json"] is not None]
    embed_rows = list(
        row for message in usable_messages for row in derive_embed_rows(message)
    )
    field_rows = list(
        row for message in usable_messages for row in derive_embed_field_rows(message)
    )
    link_rows = list(
        row for message in usable_messages for row in derive_link_rows(message)
    )
    reaction_rows = list(
        row for message in usable_messages for row in derive_reaction_rows(message)
    )
    portable, attachments_valid, failures = _attachment_status(
        attachments, output_dir, generation
    )

    counts = {
        "messages": _write_jsonl(generation / "messages.raw.jsonl", raw_rows),
        "normalized_messages": _write_jsonl(
            generation / "messages.normalized.jsonl", normalized_rows
        ),
    }
    message_fields = [
        "msg_id", "guild_id", "guild_name", "channel_id", "channel_name",
        "sender_id", "sender_name", "content", "timestamp", "message_type",
        "author_bot", "webhook_id", "application_id", "edited_timestamp",
        "reply_to_message_id", "last_fetched_at",
    ]
    counts["message_csv_rows"] = _write_csv(
        generation / "messages.csv", normalized_rows, message_fields
    )
    if threads:
        counts["threads"] = _write_jsonl(generation / "threads.jsonl", threads)
    counts["embeds"] = _write_jsonl(generation / "message-embeds.jsonl", embed_rows)
    counts["embed_fields"] = _write_csv(
        generation / "message-embed-fields.csv",
        field_rows,
        [
            "message_id", "embed_index", "field_index", "embed_title",
            "embed_description", "embed_url", "embed_author_name",
            "embed_author_url", "embed_timestamp", "embed_footer_text",
            "field_name", "field_value", "field_inline",
        ],
    )
    counts["links"] = _write_csv(
        generation / "message-links.csv",
        link_rows,
        ["message_id", "source_type", "source_index", "label", "url", "position"],
    )
    counts["reactions"] = _write_csv(
        generation / "message-reactions.csv",
        reaction_rows,
        [
            "message_id", "reaction_index", "emoji_id", "emoji_name",
            "emoji_animated", "count", "count_details_normal",
            "count_details_burst", "me", "me_burst", "burst_colors_json",
            "observed_at",
        ],
    )
    counts["attachments"] = _write_jsonl(
        generation / "attachments.jsonl", attachments
    )

    raw_complete = len(usable_messages) == len(messages)
    count_consistent = (
        counts["messages"]
        == counts["normalized_messages"]
        == counts["message_csv_rows"]
    )
    status = (
        "completed"
        if sync_complete and raw_complete and count_consistent and attachments_valid
        else "partial"
    )
    manifest = {
        "schema_version": 1,
        "target_id": target,
        "target_kind": target_kind,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "portable": portable,
        "counts": counts,
        "checks": {
            "sync_complete": sync_complete,
            "raw_complete": raw_complete,
            "count_consistent": count_consistent,
            "attachments_valid": attachments_valid,
        },
        "failures": failures,
        "files": {
            path.name: _file_evidence(path)
            for path in sorted(generation.iterdir())
            if path.is_file()
        },
    }
    _write_jsonl(generation / "manifest.json", [manifest])
    _fsync_directory(generation)
    _fsync_directory(generations)

    next_link = output_dir / f".current-{uuid.uuid4().hex}.tmp"
    next_link.symlink_to(Path("generations") / generation_id)
    os.replace(next_link, output_dir / "current")
    _fsync_directory(output_dir)

    payload = {
        "target_id": target,
        "generation": generation_id,
        "status": status,
        "path": str(generation),
    }
    if emit_structured(payload, as_json=as_json, as_yaml=as_yaml):
        return
    click.echo(f"{status}: {generation}")
